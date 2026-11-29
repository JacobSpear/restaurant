"""
Data quality tests for the restaurant pipeline.

Run after build_datasets() produces orders and sales DataFrames.
Can be run standalone or via pytest:

    uv run pytest restaurant/tests/test_data_quality.py -v

Or called directly from a notebook / pipeline script:

    from restaurant.tests.test_data_quality import run_all_checks
    warnings = run_all_checks(orders, sales, cfg)
"""

from __future__ import annotations

import glob
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd


# ── Helpers ──────────────────────────────────────────────────────────────────

class DataQualityWarning:
    """A single data quality issue."""
    def __init__(self, test: str, severity: str, message: str, details: Any = None):
        self.test = test
        self.severity = severity  # "error", "warning", or "info"
        self.message = message
        self.details = details

    def __repr__(self):
        tag = {"error": "ERROR", "warning": "WARN", "info": "INFO"}.get(self.severity, "?")
        return f"[{tag}] {self.test}: {self.message}"


def _get_config_item_sets(cfg) -> dict[str, set]:
    """Collect all item-classification sets from config."""
    sets = {}
    for attr in [
        "FOOD_ITEMS", "LIQUOR_ITEMS", "BEER_ITEMS", "WINE_ITEMS",
        "NA_BEV_ITEMS", "RETAIL_ITEMS", "WALKIN_TASTING_ITEMS",
        "TOGO_BOTTLES", "MERCH", "TASTING_BOTTLES", "TASTING_PAIRINGS",
        "DESSERT_CAKE", "PACKAGED_FOOD", "RICE", "OTHER_TOCK_FOOD",
        "EVENT_UPGRADE",
    ]:
        val = getattr(cfg, attr, None)
        if val is not None:
            sets[attr] = set(val) if not isinstance(val, set) else val
    # Also include normalization targets
    for canonical, variants in getattr(cfg, "ITEM_NORMALIZATION", {}).items():
        sets.setdefault("ITEM_NORMALIZATION_variants", set()).update(variants)
        sets.setdefault("ITEM_NORMALIZATION_variants", set()).add(canonical)
    # pastry_dict
    pd_val = getattr(cfg, "pastry_dict", None)
    if pd_val is not None:
        sets["pastry_dict"] = set(pd_val) if not isinstance(pd_val, set) else pd_val
    return sets


def _monthly_dupe_stats(df: pd.DataFrame, label: str) -> pd.DataFrame:
    """Compute per-month duplication stats for a DataFrame with a Date column."""
    date_col = "Date" if "Date" in df.columns else "Order Date" if "Order Date" in df.columns else None
    if date_col is None:
        return pd.DataFrame()

    df = df.copy()
    df["_month"] = df[date_col].astype(str).str[:7]

    stats = []
    for month, grp in df.groupby("_month"):
        total = len(grp)
        unique = len(grp.drop_duplicates())
        dupe_pct = (1 - unique / total) * 100 if total > 0 else 0
        stats.append({
            "month": month, "total": total, "unique": unique,
            "dupe_pct": round(dupe_pct, 1), "source": label,
        })
    return pd.DataFrame(stats)


def _find_data_dir() -> Path:
    """Locate the sales_data directory.

    Walks up from the CWD looking for sales_data/, then tries the
    standard location relative to the project root.
    """
    # If we're already inside sales_data, use CWD
    cwd = Path.cwd()
    if (cwd / "sales.csv").exists():
        return cwd

    # Walk up
    for parent in [cwd, *cwd.parents]:
        candidate = parent / "sales_data"
        if candidate.is_dir() and (candidate / "sales.csv").exists():
            return candidate

    # Fallback: same dir as CWD
    return cwd


def _find_raw_toast_csvs(data_dir: Path) -> list[Path]:
    """Return sorted list of toast_MM_YYYY.csv files in data_dir."""
    return sorted(data_dir.glob("toast_*.csv"))


def _find_raw_toast_order_csvs(data_dir: Path) -> list[Path]:
    """Return sorted list of ToastOrdersQ*.csv files in data_dir."""
    return sorted(data_dir.glob("ToastOrders*.csv"))


# ── Check 1: No null Sales_Category ────────────────────────────────────────

def check_no_null_sales_category(sales: pd.DataFrame) -> list[DataQualityWarning]:
    """Every sales line item must have a Sales_Category after pipeline processing."""
    results = []

    # Handle both raw and sanitized column names
    cat_col = "Sales_Category" if "Sales_Category" in sales.columns else "Sales Category"
    item_col = "Menu_Item" if "Menu_Item" in sales.columns else "Menu Item"
    menu_col = "Menu"

    if cat_col not in sales.columns:
        results.append(DataQualityWarning(
            "null_sales_category", "error",
            f"Sales_Category column not found (columns: {list(sales.columns)[:10]}...)",
        ))
        return results

    nulls = sales[sales[cat_col].isna()]
    if len(nulls) > 0:
        uncategorized = (
            nulls.groupby([item_col, menu_col])
            .size()
            .reset_index(name="count")
            .sort_values("count", ascending=False)
        )
        items_list = [
            f"  {row[item_col]} (menu: {row[menu_col]}, {row['count']}x)"
            for _, row in uncategorized.head(20).iterrows()
        ]
        results.append(DataQualityWarning(
            "null_sales_category", "error",
            f"{len(nulls)} rows ({len(uncategorized)} distinct items) have no Sales_Category. "
            f"Add them to the appropriate config set (FOOD_ITEMS, BEER_ITEMS, etc.).",
            details=uncategorized,
        ))
        for line in items_list:
            print(line)
    return results


# ── Check 2: No suspicious duplication (processed data) ────────────────────

def check_no_duplicate_rows(
    sales: pd.DataFrame,
    raw_sales: pd.DataFrame | None = None,
) -> list[DataQualityWarning]:
    """Check for suspicious duplication by comparing unique-row ratios month over month.

    Instead of flagging individual duplicate keys (which are normal in POS data —
    e.g. two identical drinks on one order), this test:
    1. Computes % of fully-identical rows per month for both raw and processed data
    2. Flags any month whose duplication rate is >2 std devs above the mean
    3. Compares raw vs processed to catch pipeline-introduced duplicates
    """
    results = []

    # --- Processed sales ---
    proc_stats = _monthly_dupe_stats(sales, "processed")

    if len(proc_stats) > 3:
        mean_pct = proc_stats["dupe_pct"].mean()
        std_pct = proc_stats["dupe_pct"].std()
        threshold = mean_pct + 2 * std_pct

        outliers = proc_stats[proc_stats["dupe_pct"] > threshold]
        if len(outliers) > 0:
            months = ", ".join(
                f"{r['month']} ({r['dupe_pct']}%)" for _, r in outliers.iterrows()
            )
            results.append(DataQualityWarning(
                "duplicate_rows_processed", "warning",
                f"Processed sales: {len(outliers)} month(s) have unusually high "
                f"duplication (>{threshold:.1f}%): {months}. "
                f"Mean: {mean_pct:.1f}%, StdDev: {std_pct:.1f}%",
                details=proc_stats,
            ))

    # --- Raw sales (if provided) ---
    if raw_sales is not None and len(raw_sales) > 0:
        raw_stats = _monthly_dupe_stats(raw_sales, "raw")

        if len(raw_stats) > 3:
            mean_pct = raw_stats["dupe_pct"].mean()
            std_pct = raw_stats["dupe_pct"].std()
            threshold = mean_pct + 2 * std_pct

            outliers = raw_stats[raw_stats["dupe_pct"] > threshold]
            if len(outliers) > 0:
                months = ", ".join(
                    f"{r['month']} ({r['dupe_pct']}%)" for _, r in outliers.iterrows()
                )
                results.append(DataQualityWarning(
                    "duplicate_rows_raw", "warning",
                    f"Raw sales: {len(outliers)} month(s) have unusually high "
                    f"duplication (>{threshold:.1f}%): {months}",
                    details=raw_stats,
                ))

        # --- Compare raw vs processed ---
        if len(raw_stats) > 0 and len(proc_stats) > 0:
            merged = proc_stats.merge(raw_stats, on="month", suffixes=("_proc", "_raw"))
            merged["pct_diff"] = merged["dupe_pct_proc"] - merged["dupe_pct_raw"]

            pipeline_dupes = merged[merged["pct_diff"] > 5]
            if len(pipeline_dupes) > 0:
                months = ", ".join(
                    f"{r['month']} (raw:{r['dupe_pct_raw']}% -> proc:{r['dupe_pct_proc']}%)"
                    for _, r in pipeline_dupes.iterrows()
                )
                results.append(DataQualityWarning(
                    "pipeline_introduces_dupes", "error",
                    f"Pipeline increases duplication in {len(pipeline_dupes)} month(s): {months}. "
                    f"Check data_loaders.py merge/concat logic.",
                ))

    if not results:
        results.append(DataQualityWarning(
            "duplicate_rows", "info",
            f"Duplication rates look normal across all months. "
            f"Processed mean: {proc_stats['dupe_pct'].mean():.1f}%",
        ))

    return results


# ── Check 3: Raw Toast sales CSV duplication ────────────────────────────────

def check_raw_toast_sales_duplication(data_dir: Path) -> list[DataQualityWarning]:
    """Check each raw toast_MM_YYYY.csv for anomalous duplication.

    Catches problems at the source — e.g. a CSV exported twice and
    concatenated, or a partial re-export appended to an existing file.
    """
    results = []
    csv_files = _find_raw_toast_csvs(data_dir)

    if not csv_files:
        results.append(DataQualityWarning(
            "raw_toast_sales_duplication", "warning",
            f"No toast_*.csv files found in {data_dir}",
        ))
        return results

    per_file_stats = []
    for path in csv_files:
        df = pd.read_csv(path, encoding="ISO-8859-1")
        total = len(df)
        if total == 0:
            continue
        unique = len(df.drop_duplicates())
        dupe_pct = (1 - unique / total) * 100
        per_file_stats.append({
            "file": path.name,
            "total_rows": total,
            "unique_rows": unique,
            "dupe_pct": round(dupe_pct, 1),
        })

    if not per_file_stats:
        return results

    stats_df = pd.DataFrame(per_file_stats)
    mean_pct = stats_df["dupe_pct"].mean()
    std_pct = stats_df["dupe_pct"].std()

    # Flag files with dupe rate >2 std devs above the mean,
    # OR with dupe rate above 50% (absolute red flag — likely double-export)
    threshold = mean_pct + 2 * std_pct if std_pct == std_pct and std_pct > 0 else 50.0
    outliers = stats_df[(stats_df["dupe_pct"] > threshold) | (stats_df["dupe_pct"] > 50)]

    if len(outliers) > 0:
        files = ", ".join(
            f"{r['file']} ({r['dupe_pct']}%, {r['total_rows'] - r['unique_rows']} dupes)"
            for _, r in outliers.iterrows()
        )
        results.append(DataQualityWarning(
            "raw_toast_sales_duplication", "error",
            f"{len(outliers)} raw Toast sales CSV(s) have suspicious duplication: {files}. "
            f"Baseline mean: {mean_pct:.1f}%, threshold: {threshold:.1f}%",
            details=stats_df,
        ))

    # Also check for cross-file overlap: same rows appearing in multiple CSVs.
    # This catches a month's data accidentally included in two files.
    if len(csv_files) >= 2:
        # Use Order Id + Order Date + Menu Item + Net Price as a fingerprint
        all_rows = []
        for path in csv_files:
            df = pd.read_csv(path, encoding="ISO-8859-1")
            fp_cols = [c for c in ["Order Id", "Order Date", "Menu Item", "Net Price"] if c in df.columns]
            if len(fp_cols) >= 3:
                chunk = df[fp_cols].copy()
                chunk["_source_file"] = path.name
                all_rows.append(chunk)

        if all_rows:
            combined = pd.concat(all_rows, ignore_index=True)
            fp_cols = [c for c in combined.columns if c != "_source_file"]
            duped = combined[combined.duplicated(subset=fp_cols, keep=False)]

            if len(duped) > 0:
                # Group by which files overlap
                cross_file = duped.groupby(fp_cols)["_source_file"].apply(set).reset_index()
                cross_file = cross_file[cross_file["_source_file"].apply(len) > 1]

                if len(cross_file) > 0:
                    file_pairs = Counter()
                    for _, row in cross_file.iterrows():
                        pair = tuple(sorted(row["_source_file"]))
                        file_pairs[pair] += 1

                    pair_strs = [
                        f"{a} & {b} ({n} shared rows)" for (a, b), n in file_pairs.most_common(5)
                    ]
                    results.append(DataQualityWarning(
                        "raw_toast_cross_file_overlap", "error",
                        f"Found rows duplicated across different raw CSVs: "
                        + "; ".join(pair_strs),
                        details=file_pairs,
                    ))

    if not results:
        results.append(DataQualityWarning(
            "raw_toast_sales_duplication", "info",
            f"All {len(csv_files)} raw Toast sales CSVs look clean. "
            f"Mean dupe rate: {mean_pct:.1f}%",
        ))

    return results


# ── Check 4: Raw Toast order CSV duplication ────────────────────────────────

def check_raw_toast_orders_duplication(data_dir: Path) -> list[DataQualityWarning]:
    """Check each raw ToastOrdersQ*.csv for anomalous duplication.

    Order CSVs are quarterly and have one row per order (not per line item),
    so any duplication beyond a tiny fraction is suspicious.
    """
    results = []
    csv_files = _find_raw_toast_order_csvs(data_dir)

    if not csv_files:
        results.append(DataQualityWarning(
            "raw_toast_orders_duplication", "warning",
            f"No ToastOrders*.csv files found in {data_dir}",
        ))
        return results

    per_file_stats = []
    for path in csv_files:
        df = pd.read_csv(path, encoding="ISO-8859-1")
        total = len(df)
        if total == 0:
            continue
        # For orders, check by Order Id — should be unique per file
        if "Order Id" in df.columns:
            id_dupes = df["Order Id"].duplicated().sum()
        else:
            id_dupes = 0
        unique = len(df.drop_duplicates())
        dupe_pct = (1 - unique / total) * 100
        per_file_stats.append({
            "file": path.name,
            "total_rows": total,
            "unique_rows": unique,
            "dupe_pct": round(dupe_pct, 1),
            "duplicate_order_ids": id_dupes,
        })

    if not per_file_stats:
        return results

    stats_df = pd.DataFrame(per_file_stats)

    # For order CSVs, even a small dupe rate is suspect
    bad_files = stats_df[stats_df["dupe_pct"] > 1.0]
    if len(bad_files) > 0:
        files = ", ".join(
            f"{r['file']} ({r['dupe_pct']}%)" for _, r in bad_files.iterrows()
        )
        results.append(DataQualityWarning(
            "raw_toast_orders_duplication", "warning",
            f"{len(bad_files)} raw Toast order CSV(s) have >1% row duplication: {files}",
            details=stats_df,
        ))

    # Check for duplicate Order Ids
    id_dupe_files = stats_df[stats_df["duplicate_order_ids"] > 0]
    if len(id_dupe_files) > 0:
        files = ", ".join(
            f"{r['file']} ({r['duplicate_order_ids']} duped IDs)"
            for _, r in id_dupe_files.iterrows()
        )
        results.append(DataQualityWarning(
            "raw_toast_orders_id_duplication", "warning",
            f"Duplicate Order Ids in {len(id_dupe_files)} file(s): {files}",
            details=stats_df,
        ))

    # Cross-file overlap: same Order Ids in overlapping quarters
    if len(csv_files) >= 2:
        all_ids = []
        for path in csv_files:
            df = pd.read_csv(path, encoding="ISO-8859-1")
            if "Order Id" in df.columns:
                ids = df[["Order Id"]].copy()
                ids["_source_file"] = path.name
                all_ids.append(ids)

        if all_ids:
            combined = pd.concat(all_ids, ignore_index=True)
            duped = combined[combined.duplicated(subset=["Order Id"], keep=False)]
            cross = duped.groupby("Order Id")["_source_file"].apply(set).reset_index()
            cross = cross[cross["_source_file"].apply(len) > 1]

            if len(cross) > 0:
                file_pairs = Counter()
                for _, row in cross.iterrows():
                    pair = tuple(sorted(row["_source_file"]))
                    file_pairs[pair] += 1

                pair_strs = [
                    f"{a} & {b} ({n} shared Order Ids)"
                    for (a, b), n in file_pairs.most_common(5)
                ]
                results.append(DataQualityWarning(
                    "raw_toast_orders_cross_file_overlap", "warning",
                    f"Order Ids duplicated across quarterly CSVs: "
                    + "; ".join(pair_strs)
                    + ". Check for overlapping date ranges in exports.",
                    details=file_pairs,
                ))

    if not results:
        results.append(DataQualityWarning(
            "raw_toast_orders_duplication", "info",
            f"All {len(csv_files)} raw Toast order CSVs look clean.",
        ))

    return results


# ── Check 5: Config coverage ───────────────────────────────────────────────

def check_config_coverage(sales: pd.DataFrame, cfg) -> list[DataQualityWarning]:
    """Flag items not in any config set, and config entries not in sales."""
    results = []

    item_col = "Menu_Item" if "Menu_Item" in sales.columns else "Menu Item"
    cat_col = "Sales_Category" if "Sales_Category" in sales.columns else "Sales Category"

    all_items_in_sales = set(sales[item_col].dropna().unique())
    config_sets = _get_config_item_sets(cfg)
    all_config_items = set()
    for s in config_sets.values():
        all_config_items |= s

    # Items in sales with no category and not in any config set
    if cat_col in sales.columns:
        uncategorized_mask = sales[cat_col].isna()
    else:
        uncategorized_mask = pd.Series(False, index=sales.index)
    uncategorized_items = set(sales.loc[uncategorized_mask, item_col].dropna().unique())
    unknown_items = uncategorized_items - all_config_items
    if unknown_items:
        results.append(DataQualityWarning(
            "config_coverage", "warning",
            f"{len(unknown_items)} items appear in sales but aren't in any config set "
            f"and have no Sales_Category. These need to be classified.",
            details=sorted(unknown_items),
        ))

    # Config entries that never appear in sales (stale config)
    stale = all_config_items - all_items_in_sales
    norm_canonicals = set(getattr(cfg, "ITEM_NORMALIZATION", {}).keys())
    norm_canonicals |= set(getattr(cfg, "ITEM_NORMALIZATION_SUBSTRING", {}).keys())
    stale -= norm_canonicals
    if stale:
        stale_by_set = {}
        for set_name, items in config_sets.items():
            overlap = items & stale
            if overlap:
                stale_by_set[set_name] = sorted(overlap)
        results.append(DataQualityWarning(
            "config_coverage", "warning",
            f"{len(stale)} config entries never appear in sales data. "
            f"Menu may have changed.",
            details=stale_by_set,
        ))

    return results


# ── Check 6: Distribution sanity ───────────────────────────────────────────

def check_distribution_sanity(sales: pd.DataFrame) -> list[DataQualityWarning]:
    """Flag days where a category's order share is wildly outside its norm."""
    results = []

    oid_col = "Order_Id" if "Order_Id" in sales.columns else "Order Id"
    cat_col = "Sales_Category" if "Sales_Category" in sales.columns else "Sales Category"
    date_col = "Date"

    if cat_col not in sales.columns or date_col not in sales.columns:
        return results

    daily = (
        sales.groupby([date_col, cat_col])[oid_col]
        .nunique()
        .reset_index(name="n_orders")
    )
    daily_total = (
        sales.groupby(date_col)[oid_col]
        .nunique()
        .reset_index(name="total_orders")
    )
    daily = daily.merge(daily_total, on=date_col)
    daily["share"] = daily["n_orders"] / daily["total_orders"]

    cat_stats = (
        daily.groupby(cat_col)["share"]
        .agg(["mean", "std", "count"])
        .reset_index()
    )

    anomalies = []
    for _, row in cat_stats.iterrows():
        cat = row[cat_col]
        mu = row["mean"]
        sigma = row["std"]
        if sigma == 0 or np.isnan(sigma) or row["count"] < 14:
            continue

        cat_daily = daily[daily[cat_col] == cat]
        outliers = cat_daily[abs(cat_daily["share"] - mu) > 3 * sigma]
        for _, orow in outliers.iterrows():
            anomalies.append({
                "date": orow[date_col],
                "category": cat,
                "share": f"{orow['share']*100:.0f}%",
                "expected": f"{mu*100:.0f}% +/- {sigma*100:.0f}%",
                "orders": orow["n_orders"],
            })

    if anomalies:
        anom_df = pd.DataFrame(anomalies).sort_values("date", ascending=False)
        results.append(DataQualityWarning(
            "distribution_sanity", "warning",
            f"{len(anomalies)} day-category combinations are statistical outliers "
            f"(>3 std devs from historical mean). Review for misclassification.",
            details=anom_df,
        ))

    return results


# ── Runner ───────────────────────────────────────────────────────────────────

def run_all_checks(
    orders: pd.DataFrame,
    sales: pd.DataFrame,
    cfg,
    data_dir: str | Path | None = None,
    fail_on_error: bool = False,
) -> list[DataQualityWarning]:
    """Run all data quality checks and return warnings.

    Parameters
    ----------
    orders : DataFrame
        Processed orders from build_datasets.
    sales : DataFrame
        Processed sales from build_datasets.
    cfg : module
        The config module.
    data_dir : str or Path, optional
        Directory containing raw CSVs. If None, auto-detected.
    fail_on_error : bool
        If True, raise an exception on any "error" severity finding.
    """
    if data_dir is None:
        resolved_dir = _find_data_dir()
    else:
        resolved_dir = Path(data_dir)

    all_warnings: list[DataQualityWarning] = []

    checks = [
        ("No null Sales_Category",          check_no_null_sales_category,          (sales,)),
        ("No duplicate rows (processed)",    check_no_duplicate_rows,               (sales,)),
        ("Raw Toast sales duplication",      check_raw_toast_sales_duplication,     (resolved_dir,)),
        ("Raw Toast orders duplication",     check_raw_toast_orders_duplication,    (resolved_dir,)),
        ("Config coverage",                  check_config_coverage,                 (sales, cfg)),
        ("Distribution sanity",             check_distribution_sanity,              (sales,)),
    ]

    print("Running data quality checks...")
    print()

    for name, fn, args in checks:
        print(f"  {name}...", end=" ")
        try:
            warnings = fn(*args)
            all_warnings.extend(warnings)
            errors = [w for w in warnings if w.severity == "error"]
            warns = [w for w in warnings if w.severity == "warning"]
            if not errors and not warns:
                print("OK")
            else:
                parts = []
                if errors:
                    parts.append(f"{len(errors)} error(s)")
                if warns:
                    parts.append(f"{len(warns)} warning(s)")
                print(", ".join(parts))
                for w in warnings:
                    if w.severity == "info":
                        continue
                    print(f"    {w}")
                    if w.details is not None and isinstance(w.details, pd.DataFrame):
                        print(w.details.head(10).to_string(index=False))
                    elif w.details is not None:
                        detail_str = str(w.details)
                        if len(detail_str) > 500:
                            detail_str = detail_str[:500] + "..."
                        print(f"    Details: {detail_str}")
        except Exception as e:
            print(f"FAILED ({e})")
            all_warnings.append(DataQualityWarning(name, "error", f"Test crashed: {e}"))

    print()
    total_errors = sum(1 for w in all_warnings if w.severity == "error")
    total_warns = sum(1 for w in all_warnings if w.severity == "warning")
    print(f"Summary: {total_errors} error(s), {total_warns} warning(s)")

    if fail_on_error and total_errors > 0:
        raise RuntimeError(
            f"Data quality check failed with {total_errors} error(s). "
            f"Fix the issues above before proceeding."
        )

    return all_warnings


# ── pytest integration ───────────────────────────────────────────────────────

def _load_pipeline_data():
    """Load sales.csv and orders.csv + config for pytest."""
    import importlib

    try:
        cfg = importlib.import_module("restaurant.config")
    except ImportError:
        cfg = importlib.import_module("config")

    data_dir = _find_data_dir()
    sales = pd.read_csv(data_dir / "sales.csv", low_memory=False)
    orders = pd.read_csv(data_dir / "orders.csv", low_memory=False)
    return orders, sales, cfg, data_dir


def test_pipeline_no_null_category():
    _, sales, _, _ = _load_pipeline_data()
    warnings = check_no_null_sales_category(sales)
    errors = [w for w in warnings if w.severity == "error"]
    assert not errors, f"Null categories found: {errors}"


def test_pipeline_no_duplicates():
    _, sales, _, _ = _load_pipeline_data()
    warnings = check_no_duplicate_rows(sales)
    errors = [w for w in warnings if w.severity == "error"]
    assert not errors, f"Duplicate issues found: {errors}"


def test_pipeline_raw_toast_sales_duplication():
    _, _, _, data_dir = _load_pipeline_data()
    warnings = check_raw_toast_sales_duplication(data_dir)
    errors = [w for w in warnings if w.severity == "error"]
    assert not errors, f"Raw Toast sales duplication: {errors}"


def test_pipeline_raw_toast_orders_duplication():
    _, _, _, data_dir = _load_pipeline_data()
    warnings = check_raw_toast_orders_duplication(data_dir)
    errors = [w for w in warnings if w.severity == "error"]
    assert not errors, f"Raw Toast orders duplication: {errors}"


def test_pipeline_config_coverage():
    _, sales, cfg, _ = _load_pipeline_data()
    warnings = check_config_coverage(sales, cfg)
    errors = [w for w in warnings if w.severity == "error"]
    assert not errors, f"Config coverage errors: {errors}"


def test_pipeline_distribution_sanity():
    _, sales, _, _ = _load_pipeline_data()
    warnings = check_distribution_sanity(sales)
    errors = [w for w in warnings if w.severity == "error"]
    assert not errors, f"Distribution anomalies: {errors}"
