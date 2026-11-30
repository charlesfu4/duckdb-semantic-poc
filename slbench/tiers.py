"""Tier config: the only thing that changes between scales. Parsed once at the boundary."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NewType

TierName = NewType("TierName", str)          # "xs" | "s" | "m" | "l" | "xl" | "break", keys of tiers.toml
ByteSize = NewType("ByteSize", str)          # DuckDB size literal, e.g. "100GB"; validated by parse_byte_size


@dataclass(frozen=True)
class LocalRunner:
    kind: Literal["local"] = "local"


@dataclass(frozen=True)
class Ec2Runner:
    instance_type: str                        # must be an r7gd.* (local NVMe is the spill disk; see launch.py)
    kind: Literal["ec2"] = "ec2"


Runner = LocalRunner | Ec2Runner


@dataclass(frozen=True)
class Tier:
    name: TierName
    sf: float                                 # TPC-DS scale factor; the one knob that moves data volume
    runner: Runner
    memory_limits: tuple[ByteSize, ...]       # one entry, or the sweep for the break tier; never empty
    threads: int | None                       # None = DuckDB default (all cores)
    lake_prefix: str                          # f"{lake_root}/sf={sf}", derived, never configured directly
    query_timeout_s: int
    warm_repeats: int


def load_tiers(path: Path, account_id: str) -> dict[TierName, Tier]:
    """Parse tiers.toml into Tier values. All validation lives here; nothing downstream re-checks.

    Rejects: unknown keys, ec2 runner without instance_type, non-r7gd instance types, memory_limit and
    memory_limit_sweep both set, sweep values larger than the instance's RAM.
    """
    raw = tomllib.loads(path.read_text())
    # TODO: merge [defaults] under each [tiers.*]; build Runner from runner/instance_type;
    #       memory_limits = tuple(sweep) if sweep else (memory_limit,);
    #       lake_prefix = defaults.lake_root.format(account_id=account_id) + f"/sf={sf:g}"
    raise NotImplementedError
