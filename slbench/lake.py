"""Raw TPC-DS data in S3 (or a local dir for runner=local). One way to produce it: dsdgen with the pinned
DuckDB, so every tier's data comes from the same generator version.

Layout:  {lake_prefix}/{table}/data_{n}.parquet  +  {lake_prefix}/_manifest.json
"""
from __future__ import annotations

import json
import shutil
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import duckdb

from slbench.tiers import Tier


@dataclass(frozen=True)
class LakeManifest:
    """Written last, so its presence means the lake prefix is complete. Re-runs check it and skip."""
    sf: float
    duckdb_version: str
    row_counts: dict[str, int]                # per table, from the generating connection
    bytes_total: int
    generate_s: float                         # dsdgen wall time (single-threaded: 131 s at SF10, measured)
    export_s: float


def _local_dir(tier: Tier) -> Path:
    if tier.lake_prefix.startswith("s3://"):
        raise NotImplementedError("S3 lake: same flow as local with COPY ... TO 's3://...' and boto3 manifest IO")
    return Path(tier.lake_prefix)


def read_manifest(prefix: Path) -> LakeManifest | None:
    f = prefix / "_manifest.json"
    return LakeManifest(**json.loads(f.read_text())) if f.exists() else None


def ensure_tpcds(tier: Tier, scratch_dir: str) -> LakeManifest:
    """Idempotent: returns the existing manifest when it matches tier.sf and the pinned DuckDB version.

    A crash mid-run leaves files but no manifest; the next run overwrites the prefix and finishes.
    """
    prefix = _local_dir(tier)
    if (m := read_manifest(prefix)) and m.sf == tier.sf and m.duckdb_version == duckdb.__version__:
        print(f"lake: {prefix} complete (manifest present), skipping generation")
        return m
    shutil.rmtree(prefix, ignore_errors=True)
    prefix.mkdir(parents=True)
    Path(scratch_dir).mkdir(parents=True, exist_ok=True)
    gen = Path(scratch_dir) / "gen.duckdb"
    gen.unlink(missing_ok=True)
    con = duckdb.connect(str(gen))
    con.execute(f"SET memory_limit='{tier.memory_limits[0]}'; SET preserve_insertion_order=false")
    con.execute("INSTALL tpcds; LOAD tpcds")
    t0 = time.perf_counter()
    con.execute(f"CALL dsdgen(sf={tier.sf})")
    generate_s = time.perf_counter() - t0
    tables = [r[0] for r in con.execute("SHOW TABLES").fetchall()]
    t0 = time.perf_counter()
    for t in tables:
        con.execute(f"COPY {t} TO '{prefix / t}' (FORMAT parquet, COMPRESSION zstd, FILE_SIZE_BYTES '512MB', "
                    "OVERWRITE_OR_IGNORE)")
    export_s = time.perf_counter() - t0
    counts = {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables}
    con.close()
    gen.unlink(missing_ok=True)
    m = LakeManifest(tier.sf, duckdb.__version__, counts, sum(f.stat().st_size for f in prefix.rglob("*.parquet")),
                     generate_s, export_s)
    (prefix / "_manifest.json").write_text(json.dumps(asdict(m)))
    return m
