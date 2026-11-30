"""Raw TPC-DS data in S3 (or a local dir for runner=local). One way to produce it: dsdgen with the pinned
DuckDB, so every tier's data comes from the same generator version.

Layout:  {lake_prefix}/{table}/data_{n}.parquet  +  {lake_prefix}/_manifest.json
"""
from __future__ import annotations

from dataclasses import dataclass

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


def ensure_tpcds(tier: Tier, scratch_dir: str) -> LakeManifest:
    """Idempotent: returns the existing manifest when it matches tier.sf and the pinned DuckDB version.

    A crash mid-run leaves files but no manifest; the next run overwrites the prefix and finishes.
    """
    # TODO:
    #   m = read_manifest(tier.lake_prefix); if m and m.sf == tier.sf and m.duckdb_version == duckdb.__version__: return m
    #   con = duckdb.connect(f"{scratch_dir}/gen.duckdb")      # file-backed so dsdgen can spill to NVMe
    #   con.execute(f"SET memory_limit='{tier.memory_limits[0]}'; SET preserve_insertion_order=false")
    #   con.execute(f"CALL dsdgen(sf={tier.sf})")
    #   for table in tables: COPY table TO '{prefix}/{table}' (FORMAT parquet, COMPRESSION zstd,
    #                                    FILE_SIZE_BYTES '512MB', OVERWRITE_OR_IGNORE)   # many files -> parallel S3 reads
    #   write _manifest.json last
    raise NotImplementedError
