"""The datasets the harness can run. Each one names its dbt project, golden SQL dir, lake path and how a tier
becomes lake data and dbt vars. Tier names are unique across datasets, so run ids and results layout are shared."""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from slbench import lake

if TYPE_CHECKING:
    from slbench.tiers import Tier

ROOT = Path(__file__).resolve().parent.parent
FLEETS = ("yellow", "green", "fhvhv")


@dataclass(frozen=True)
class Dataset:
    name: str
    dbt_dir: Path
    golden_dir: Path
    lake_path: str                            # under lake_root; the bucket (or .lake/) holds one per dataset
    ensure: Callable[["Tier", str], object]   # (tier, scratch_dir); idempotent
    dbt_vars: Callable[["Tier"], dict]
    lake_rows: Callable[[object], int | None]  # raw rows the tier reads, from what ensure returned
    domain: str                               # what the agent eval's system prompt says the data is about
    where_example: str                        # a MetricFlow `where` filter on this dataset, shown to the semantic arm


def months(window: tuple[str, str]) -> list[str]:
    """Inclusive YYYY-MM range."""
    (y, m), (ye, me) = (tuple(map(int, w.split("-"))) for w in window)
    if not (1 <= m <= 12 and 1 <= me <= 12):
        raise ValueError(f"bad month in window {window}")
    out = []
    while (y, m) <= (ye, me):
        out.append(f"{y}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _tpcds_vars(tier: Tier) -> dict:
    return {"lake_root": tier.lake_prefix.rsplit("/", 1)[0],   # not Path: it would turn s3:// into s3:/
            "sf": f"{tier.sf:g}"}


def _taxi_vars(tier: Tier) -> dict:
    ye, me = map(int, tier.window[1].split("-"))
    return {"lake_root": tier.lake_prefix, "fleets": list(tier.fleets), "months": months(tier.window),
            "window_start": f"{tier.window[0]}-01", "window_end": f"{ye}-{me:02d}-{calendar.monthrange(ye, me)[1]}"}


DATASETS = {
    "tpcds": Dataset("tpcds", ROOT / "dbt", ROOT / "golden_sql", "tpcds/v2", lake.ensure_tpcds, _tpcds_vars,
                     lambda m: m.row_counts["store_sales"], "a retailer (store, catalog and inventory data)",
                     "{{ Dimension('item__category') }} = 'Books'"),
    "taxi": Dataset("taxi", ROOT / "dbt_taxi", ROOT / "golden_sql_taxi", "taxi/v1", lake.ensure_taxi, _taxi_vars,
                    lambda m: sum(f.rows or 0 for f in m.values()),
                    "NYC taxi and for-hire vehicle trips (yellow cabs, green cabs and high-volume for-hire vehicles)",
                    "{{ Dimension('pickup_zone__borough') }} = 'Queens'"),
}
