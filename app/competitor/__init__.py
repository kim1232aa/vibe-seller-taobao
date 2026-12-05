"""Read-only competitor shop watching: slow scans, local snapshots, diffs.

F2 of the gap backlog. The reference tools (群英会 ``GoodsRanking`` /
``ShopManagement`` / ``ShopTreasure``, 一刻 ``GetSycmGoodsList``) prove the
feature exists but never document a competitor-shop endpoint, so this package
reads only what a normal visitor's browser shows on the shop's public listing
page. It calls no internal API, forges no signature, and stops for a human on
any challenge. Price alerting is deliberately out of scope (backlog D3).
"""

from app.competitor.benchmark import (
    BENCHMARK_PLATFORMS,
    OWN_SOURCE_LABELS,
    PEER_SOURCE_LABELS,
    STATUS_LABELS,
    BenchmarkValidationError,
    benchmark_catalog,
    compute_benchmark_metrics,
    normalize_platform,
)
from app.competitor.benchmark_csv import (
    inspect_csv_payload,
    parse_csv_import,
    parse_rows_import,
)
from app.competitor.benchmark_export import (
    build_sample_csv,
    export_benchmark_csv_bytes,
)
from app.competitor.benchmark_store import BenchmarkStore
from app.competitor.diff import SnapshotDiff, diff_snapshots, price_value
from app.competitor.extract import (
    ShopListCapture,
    detect_challenge,
    items_from_dom,
    items_from_payload,
    merge_items,
)
from app.competitor.policy import (
    ScanCooldown,
    ScanPaused,
    ScanPolicy,
    ShopPacer,
)
from app.competitor.service import CompetitorService, ScanOutcome
from app.competitor.shop_url import (
    ShopRef,
    ShopUrlError,
    page_url,
    parse_shop_input,
)
from app.competitor.snapshot import ShopItem, ShopSnapshot
from app.competitor.store import ShopRecord, SnapshotStore

__all__ = [
    'BENCHMARK_PLATFORMS',
    'BenchmarkStore',
    'BenchmarkValidationError',
    'CompetitorService',
    'OWN_SOURCE_LABELS',
    'PEER_SOURCE_LABELS',
    'STATUS_LABELS',
    'ScanCooldown',
    'ScanOutcome',
    'ScanPaused',
    'ScanPolicy',
    'ShopItem',
    'ShopListCapture',
    'ShopPacer',
    'ShopRecord',
    'ShopRef',
    'ShopSnapshot',
    'ShopUrlError',
    'SnapshotDiff',
    'SnapshotStore',
    'benchmark_catalog',
    'build_sample_csv',
    'compute_benchmark_metrics',
    'detect_challenge',
    'diff_snapshots',
    'export_benchmark_csv_bytes',
    'inspect_csv_payload',
    'items_from_dom',
    'items_from_payload',
    'merge_items',
    'normalize_platform',
    'page_url',
    'parse_csv_import',
    'parse_rows_import',
    'parse_shop_input',
    'price_value',
]
