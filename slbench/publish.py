"""Atomic publish: dbt builds warehouse.next.duckdb, then it is renamed over warehouse.duckdb.
Readers only open warehouse.duckdb read_only, so a rebuild never blocks or corrupts them: a reader that
already has the old file open keeps its inode, and a reader that connects afterwards gets the new one."""
from __future__ import annotations

import os
from pathlib import Path

LIVE = "warehouse.duckdb"
NEXT = "warehouse.next.duckdb"


def clear_next(warehouse_dir: Path) -> None:
    """Drop a half-built next file from a crashed build, so a rebuild starts clean."""
    for suffix in ("", ".wal"):
        (warehouse_dir / (NEXT + suffix)).unlink(missing_ok=True)


def publish(warehouse_dir: Path) -> Path:
    """os.replace next over live. Refuses when the build left a WAL (the writer was not closed cleanly)."""
    nxt, live = warehouse_dir / NEXT, warehouse_dir / LIVE
    if (warehouse_dir / (NEXT + ".wal")).exists():
        raise RuntimeError(f"{NEXT}.wal exists: the build did not close cleanly; refusing to publish")
    os.replace(nxt, live)
    return live
