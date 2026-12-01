"""Tier config: the only thing that changes between scales. Parsed once at the boundary."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NewType

import yaml

from slbench.datasets import DATASETS, FLEETS, months

TierName = NewType("TierName", str)          # "xs" | "s" | "m" | "l" | "xl" | "break", keys of tiers.yml
ByteSize = NewType("ByteSize", str)          # DuckDB size literal, e.g. "100GB"; validated by parse_byte_size

R7GD_RAM_GIB = {"large": 16, "xlarge": 32, "2xlarge": 64, "4xlarge": 128, "8xlarge": 256, "12xlarge": 384,
                "16xlarge": 512}
LOCAL_LAKE_ROOT = ".lake"                    # runner=local; relative to the directory holding tiers.yml
_TIER_KEYS = {"dataset", "window", "fleets", "sf", "runner", "instance_type", "memory_limit", "memory_limit_sweep", "threads", "expect",
              "query_timeout_s", "warm_repeats", "readers", "enabled"}
_DEFAULT_KEYS = {"lake_root", "query_timeout_s", "warm_repeats"}
_UNITS = {"KB": 10**3, "MB": 10**6, "GB": 10**9, "TB": 10**12, "KIB": 2**10, "MIB": 2**20, "GIB": 2**30}


@dataclass(frozen=True)
class LocalRunner:
    kind: Literal["local"] = "local"


@dataclass(frozen=True)
class Ec2Runner:
    instance_type: str                        # must be an r7gd.* (local NVMe is the spill disk; see launch.py)
    kind: Literal["ec2"] = "ec2"


Runner = LocalRunner | Ec2Runner


@dataclass(frozen=True)
class Expect:
    """A prediction (a guess) about one saved query at this tier. memory_limit=None means every cap."""
    query: str
    outcome: Literal["ok", "oom", "timeout", "error"]
    memory_limit: ByteSize | None = None


@dataclass(frozen=True)
class Tier:
    name: TierName
    sf: float | None                          # TPC-DS scale factor; the one knob that moves data volume. None for taxi
    runner: Runner
    memory_limits: tuple[ByteSize, ...]       # one entry, or the sweep for the break tier; never empty
    threads: int | None                       # None = DuckDB default (all cores)
    lake_prefix: str                          # tpcds: f"{lake_root}/tpcds/v2/sf={sf}"; taxi: f"{lake_root}/taxi/v1". Derived
    query_timeout_s: int
    warm_repeats: int
    expect: tuple[Expect, ...] = ()
    readers: tuple[int, ...] = (1,)           # concurrent read_only processes to measure; (1,) = no concurrency phase
    enabled: bool = True                      # False: kept in tiers.yml, skipped by `make bench-all`
    dataset: str = "tpcds"                    # key of datasets.DATASETS
    window: tuple[str, str] | None = None     # taxi: first and last month, YYYY-MM, inclusive
    fleets: tuple[str, ...] = ()              # taxi: subset of datasets.FLEETS


def parse_byte_size(s: str) -> int:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([A-Za-z]+)", s.strip())
    if not m or m[2].upper() not in _UNITS:
        raise ValueError(f"bad byte size {s!r}")
    return int(float(m[1]) * _UNITS[m[2].upper()])


def load_tiers(path: Path, account_id: str) -> dict[TierName, Tier]:
    """Parse tiers.yml into Tier values. All validation lives here; nothing downstream re-checks.

    Rejects: unknown keys, an unknown dataset, sf on a taxi tier or window/fleets on a tpcds one (and the
    reverse: each dataset's own knobs are required), ec2 runner without instance_type, non-r7gd instance types, memory_limit and
    memory_limit_sweep both set, sweep values larger than the instance's RAM.
    """
    raw = yaml.safe_load(path.read_text())
    defaults = raw.get("defaults", {})
    if extra := set(defaults) - _DEFAULT_KEYS:
        raise ValueError(f"unknown defaults keys {sorted(extra)}")
    tiers: dict[TierName, Tier] = {}
    for name, t in raw["tiers"].items():
        if extra := set(t) - _TIER_KEYS:
            raise ValueError(f"tier {name}: unknown keys {sorted(extra)}")
        t = {**{k: v for k, v in defaults.items() if k != "lake_root"}, **t}
        dataset = t.get("dataset", "tpcds")
        if dataset not in DATASETS:
            raise ValueError(f"tier {name}: dataset must be one of {sorted(DATASETS)}, got {dataset!r}")
        own = {"tpcds": {"sf"}, "taxi": {"window", "fleets"}}[dataset]
        if wrong := (own ^ ({"sf", "window", "fleets"} & set(t))):
            raise ValueError(f"tier {name}: dataset {dataset} takes exactly {sorted(own)}; fix {sorted(wrong)}")
        sf = float(t["sf"]) if dataset == "tpcds" else None
        window = tuple(map(str, t["window"])) if dataset == "taxi" else None
        fleets = tuple(t["fleets"]) if dataset == "taxi" else ()
        if dataset == "taxi":
            try:
                ok = len(window) == 2 and months(window) != []
            except ValueError:
                ok = False
            if not ok or not fleets or not set(fleets) <= set(FLEETS):
                raise ValueError(f"tier {name}: taxi needs window [first, last] as YYYY-MM with first <= last "
                                 f"and fleets from {FLEETS}, got {window} {fleets}")
        if t["runner"] == "local":
            runner: Runner = LocalRunner()
            lake_root = str((path.parent / LOCAL_LAKE_ROOT).resolve())
        elif t["runner"] == "ec2":
            itype = t.get("instance_type")
            if not itype or not itype.startswith("r7gd."):
                raise ValueError(f"tier {name}: ec2 runner needs an r7gd.* instance_type, got {itype!r}")
            runner = Ec2Runner(itype)
            lake_root = defaults["lake_root"].format(account_id=account_id)
        else:
            raise ValueError(f"tier {name}: runner must be local or ec2")
        if ("memory_limit" in t) == ("memory_limit_sweep" in t):
            raise ValueError(f"tier {name}: set exactly one of memory_limit, memory_limit_sweep")
        limits = tuple(ByteSize(str(m)) for m in (t.get("memory_limit_sweep") or [t["memory_limit"]]))
        for m in limits:
            parse_byte_size(m)
            if isinstance(runner, Ec2Runner):
                ram = R7GD_RAM_GIB[runner.instance_type.split(".")[1]] * 2**30
                if parse_byte_size(m) > ram:
                    raise ValueError(f"tier {name}: memory limit {m} exceeds {runner.instance_type} RAM")
        expect = tuple(Expect(e["query"], e["outcome"], e.get("memory_limit")) for e in t.get("expect", []))
        for e in expect:
            if e.outcome not in ("ok", "oom", "timeout", "error") or (e.memory_limit and e.memory_limit not in limits):
                raise ValueError(f"tier {name}: bad expect {e}")
        readers = tuple(t.get("readers", [1]))
        if not readers or any(not isinstance(n, int) or n < 1 for n in readers):
            raise ValueError(f"tier {name}: readers must be a non-empty list of positive ints, got {readers}")
        tiers[TierName(name)] = Tier(TierName(name), sf, runner, limits, t.get("threads"),
                                     f"{lake_root}/{DATASETS[dataset].lake_path}" + (f"/sf={sf:g}" if sf is not None else ""),
                                     int(t["query_timeout_s"]), int(t["warm_repeats"]), expect, readers,
                                     bool(t.get("enabled", True)), dataset, window, fleets)
    return tiers
