"""Raw data in S3 (or a local dir for runner=local).

TPC-DS: one way to produce it, dsdgen with the pinned DuckDB, so every tier's data comes from the same generator version.
Layout:  {lake_prefix}/{table}/data_{n}.parquet  +  {lake_prefix}/_manifest.json  (lake_prefix is a local dir or s3://)

NYC taxi: the TLC files from CloudFront, stored unchanged (schema drift is dbt staging's job, not the loader's).
Layout:  {lake_prefix}/{fleet}/month=YYYY-MM/{fleet}_tripdata_YYYY-MM.parquet  +  _manifest.json beside each file
         {lake_prefix}/zones/taxi_zone_lookup.csv  +  _manifest.json
"""
from __future__ import annotations

import json
import shutil
import time
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import duckdb

from slbench import aws

if TYPE_CHECKING:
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


def read_manifest(prefix: Path) -> LakeManifest | None:
    f = prefix / "_manifest.json"
    return LakeManifest(**json.loads(f.read_text())) if f.exists() else None


def read_s3_manifest(s3, bucket: str, key_prefix: str) -> LakeManifest | None:
    text = aws.read_text(s3, bucket, f"{key_prefix}/_manifest.json")
    return LakeManifest(**json.loads(text)) if text else None


def _generate(tier: Tier, out_dir: Path, scratch_dir: str) -> LakeManifest:
    """dsdgen with the pinned DuckDB, then zstd Parquet into out_dir/<table>/. Returns the (unwritten) manifest."""
    out_dir.mkdir(parents=True)
    Path(scratch_dir).mkdir(parents=True, exist_ok=True)
    gen = Path(scratch_dir) / "gen.duckdb"
    gen.unlink(missing_ok=True)
    con = duckdb.connect(str(gen))
    con.execute(f"SET memory_limit='{tier.memory_limits[0]}'; SET preserve_insertion_order=false")
    con.execute(f"SET temp_directory='{Path(scratch_dir) / 'gen_spill'}'")
    con.execute("INSTALL tpcds; LOAD tpcds")
    t0 = time.perf_counter()
    con.execute(f"CALL dsdgen(sf={tier.sf})")
    generate_s = time.perf_counter() - t0
    tables = [r[0] for r in con.execute("SHOW TABLES").fetchall()]
    t0 = time.perf_counter()
    for t in tables:
        con.execute(f"COPY {t} TO '{out_dir / t}' (FORMAT parquet, COMPRESSION zstd, FILE_SIZE_BYTES '512MB', "
                    "OVERWRITE_OR_IGNORE)")
    export_s = time.perf_counter() - t0
    counts = {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables}
    con.close()
    gen.unlink(missing_ok=True)
    return LakeManifest(tier.sf, duckdb.__version__, counts,
                        sum(f.stat().st_size for f in out_dir.rglob("*.parquet")), generate_s, export_s)


def _publish(s3, stage: Path, bucket: str, key_prefix: str, m: LakeManifest) -> None:
    """Clear the prefix (a crashed run may have left files), upload, and write the manifest last."""
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"{key_prefix}/"):
        if keys := [{"Key": o["Key"]} for o in page.get("Contents", [])]:
            s3.delete_objects(Bucket=bucket, Delete={"Objects": keys})
    for f in sorted(stage.rglob("*.parquet")):
        s3.upload_file(str(f), bucket, f"{key_prefix}/{f.relative_to(stage).as_posix()}")
    s3.put_object(Bucket=bucket, Key=f"{key_prefix}/_manifest.json", Body=json.dumps(asdict(m)).encode())


def ensure_tpcds(tier: Tier, scratch_dir: str, s3=None) -> LakeManifest:
    """Idempotent: returns the existing manifest when it matches tier.sf and the pinned DuckDB version.

    A crash mid-run leaves files but no manifest; the next run clears the prefix and finishes.
    S3 lakes generate into scratch_dir/stage (instance-store NVMe on the box) and upload; `s3` is a boto3 client.
    """
    remote = tier.lake_prefix.startswith("s3://")
    if remote:
        bucket, key_prefix = aws.split_s3(tier.lake_prefix)
        s3 = s3 or aws.session().client("s3")
        existing = read_s3_manifest(s3, bucket, key_prefix)
    else:
        existing = read_manifest(Path(tier.lake_prefix))
    if existing and existing.sf == tier.sf and existing.duckdb_version == duckdb.__version__:
        print(f"lake: {tier.lake_prefix} complete (manifest present), skipping generation")
        return existing
    out_dir = Path(scratch_dir) / "stage" if remote else Path(tier.lake_prefix)
    shutil.rmtree(out_dir, ignore_errors=True)
    m = _generate(tier, out_dir, scratch_dir)
    if remote:
        _publish(s3, out_dir, bucket, key_prefix, m)
        shutil.rmtree(out_dir, ignore_errors=True)
    else:
        (out_dir / "_manifest.json").write_text(json.dumps(asdict(m)))
    return m


CLOUDFRONT = "https://d37ci6vzurychx.cloudfront.net"


@dataclass(frozen=True)
class RawFileManifest:
    """Written after the file, so its presence means the file is complete. Re-runs check it and skip."""
    url: str
    bytes: int
    rows: int | None                          # parquet footer count; None for the zone CSV
    download_s: float


def _ensure_raw(prefix: str, rel_dir: str, name: str, url: str, scratch_dir: str, s3=None) -> RawFileManifest:
    """One raw file at {prefix}/{rel_dir}/{name}: skip when its manifest exists, else download, then manifest last.
    Local lakes download into place; S3 lakes download to scratch_dir/stage and upload."""
    remote = prefix.startswith("s3://")
    if remote:
        bucket, key_prefix = aws.split_s3(prefix)
        text = aws.read_text(s3, bucket, f"{key_prefix}/{rel_dir}/_manifest.json")
        existing = RawFileManifest(**json.loads(text)) if text else None
    else:
        f = Path(prefix) / rel_dir / "_manifest.json"
        existing = RawFileManifest(**json.loads(f.read_text())) if f.exists() else None
    if existing:
        print(f"lake: {prefix}/{rel_dir} complete (manifest present), skipping download")
        return existing
    out = (Path(scratch_dir) / "stage" if remote else Path(prefix)) / rel_dir
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    part = out / (name + ".part")
    with urllib.request.urlopen(url) as r, part.open("wb") as fh:
        shutil.copyfileobj(r, fh)
    part.rename(out / name)
    download_s = time.perf_counter() - t0
    rows = (duckdb.connect().execute("SELECT count(*) FROM read_parquet(?)", [str(out / name)]).fetchone()[0]
            if name.endswith(".parquet") else None)
    m = RawFileManifest(url, (out / name).stat().st_size, rows, download_s)
    if remote:
        s3.upload_file(str(out / name), bucket, f"{key_prefix}/{rel_dir}/{name}")
        s3.put_object(Bucket=bucket, Key=f"{key_prefix}/{rel_dir}/_manifest.json", Body=json.dumps(asdict(m)).encode())
        shutil.rmtree(out, ignore_errors=True)
    else:
        (out / "_manifest.json").write_text(json.dumps(asdict(m)))
    print(f"lake: downloaded {url} ({m.bytes / 1e6:.0f} MB, {download_s:.1f} s)")
    return m


def ensure_taxi(tier: Tier, scratch_dir: str, s3=None) -> dict[str, RawFileManifest]:
    """Idempotent: downloads every missing (fleet, month) of the tier's window plus the zone lookup, keyed by rel_dir.
    Months already in the lake are never touched, so a larger tier reuses a smaller tier's files."""
    from slbench.datasets import months
    remote = tier.lake_prefix.startswith("s3://")
    s3 = s3 or (aws.session().client("s3") if remote else None)
    out = {"zones": _ensure_raw(tier.lake_prefix, "zones", "taxi_zone_lookup.csv",
                                f"{CLOUDFRONT}/misc/taxi_zone_lookup.csv", scratch_dir, s3)}
    for fleet in tier.fleets:
        for month in months(tier.window):
            name = f"{fleet}_tripdata_{month}.parquet"
            rel = f"{fleet}/month={month}"
            out[rel] = _ensure_raw(tier.lake_prefix, rel, name, f"{CLOUDFRONT}/trip-data/{name}", scratch_dir, s3)
    return out
