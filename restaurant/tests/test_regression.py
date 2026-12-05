"""
Regression tests for the items-table refactor.

Compares pipeline output against archived baseline copies to verify
that the refactor doesn't change results.

Setup:
  1. Before making changes, copy these files to archive/ within sales_data:
       sales.csv -> archive/sales.csv
       orders.csv -> archive/orders.csv
       summary.csv -> archive/summary.csv
       summary_transposed.csv -> archive/summary_transposed.csv
  2. Run the new pipeline to generate fresh output.
  3. Run this script: python -m restaurant.test_regression --data-dir .

What it checks:
  - sales.csv: row count, Sales Category distribution, Net Receivable totals
  - orders.csv: row count, Experience Category distribution, Amount totals
  - summary.csv: all numeric cells within tolerance
  - Spot-check: specific weekly report values if archived reports exist
"""
import sys
sys.path.insert(0, r"C:\Users\spear\projects\restaurant")

import argparse
import os
from pathlib import Path

import numpy as np
import pandas as pd


def _load_pair(data_dir: str, filename: str):
    """Load new and archived versions of a file."""
    new_path = Path(data_dir) / filename
    old_path = Path(data_dir) / "archive_comp" / filename
    if not old_path.exists():
        print(f"  SKIP: {old_path} not found")
        return None, None
    new = pd.read_csv(new_path, low_memory=False)
    old = pd.read_csv(old_path, low_memory=False)
    return new, old


def test_sales(data_dir: str) -> list[str]:
    """Compare sales.csv old vs new."""
    failures = []
    new, old = _load_pair(data_dir, "sales.csv")
    if new is None:
        return ["sales.csv: archive not found"]

    # Row count
    if len(new) != len(old):
        failures.append(f"sales row count: {len(old)} -> {len(new)}")

    # Sales Category distribution
    old_cats = old["Sales Category"].value_counts().sort_index()
    new_cats = new["Sales Category"].value_counts().sort_index()
    all_cats = sorted(set(old_cats.index) | set(new_cats.index))
    for cat in all_cats:
        o = old_cats.get(cat, 0)
        n = new_cats.get(cat, 0)
        if o != n:
            failures.append(f"sales category '{cat}': {o} -> {n}")

    # Total Net Receivable by category
    if "Net Receivable" in old.columns and "Net Receivable" in new.columns:
        old_rev = old.groupby("Sales Category")["Net Receivable"].sum()
        new_rev = new.groupby("Sales Category")["Net Receivable"].sum()
        for cat in all_cats:
            o = old_rev.get(cat, 0.0)
            n = new_rev.get(cat, 0.0)
            if abs(o - n) > 0.01:
                failures.append(
                    f"sales Net Receivable '{cat}': ${o:.2f} -> ${n:.2f} "
                    f"(delta ${n - o:.2f})"
                )

    # NaN sales categories
    old_nan = old["Sales Category"].isna().sum()
    new_nan = new["Sales Category"].isna().sum()
    if old_nan != new_nan:
        failures.append(f"sales NaN categories: {old_nan} -> {new_nan}")

    return failures


def test_orders(data_dir: str) -> list[str]:
    """Compare orders.csv old vs new."""
    failures = []
    new, old = _load_pair(data_dir, "orders.csv")
    if new is None:
        return ["orders.csv: archive not found"]

    if len(new) != len(old):
        failures.append(f"orders row count: {len(old)} -> {len(new)}")

    # Experience Category distribution
    if "Experience Category" in old.columns:
        old_exp = old["Experience Category"].value_counts().sort_index()
        new_exp = new["Experience Category"].value_counts().sort_index()
        for cat in sorted(set(old_exp.index) | set(new_exp.index)):
            o = old_exp.get(cat, 0)
            n = new_exp.get(cat, 0)
            if o != n:
                failures.append(f"orders experience '{cat}': {o} -> {n}")

    # Total Amount
    old_amt = old["Amount"].sum()
    new_amt = new["Amount"].sum()
    if abs(old_amt - new_amt) > 0.01:
        failures.append(f"orders total Amount: ${old_amt:.2f} -> ${new_amt:.2f}")

    return failures


def test_summary(data_dir: str, tol: float = 0.01) -> list[str]:
    """Compare summary.csv old vs new."""
    failures = []
    new, old = _load_pair(data_dir, "summary.csv")
    if new is None:
        return ["summary.csv: archive not found"]

    # Align on index column
    idx_col = old.columns[0]
    old = old.set_index(idx_col)
    new = new.set_index(idx_col)

    # Check same rows
    missing_rows = set(old.index) - set(new.index)
    extra_rows = set(new.index) - set(old.index)
    if missing_rows:
        failures.append(f"summary missing rows: {missing_rows}")
    if extra_rows:
        failures.append(f"summary extra rows: {extra_rows}")

    # Compare shared rows and columns
    shared_rows = sorted(set(old.index) & set(new.index))
    shared_cols = sorted(set(old.columns) & set(new.columns))

    diffs = 0
    for row in shared_rows:
        for col in shared_cols:
            o_val = old.loc[row, col]
            n_val = new.loc[row, col]
            try:
                o_f = float(o_val)
                n_f = float(n_val)
                if abs(o_f - n_f) > tol:
                    if diffs < 200:  # cap output
                        failures.append(
                            f"summary [{row}][{col}]: {o_f:.2f} -> {n_f:.2f}"
                        )
                    diffs += 1
            except (ValueError, TypeError):
                pass

    if diffs > 20:
        failures.append(f"  ... and {diffs - 200} more summary diffs")

    return failures


def test_weekly_reports(data_dir: str) -> list[str]:
    """Spot-check archived weekly reports if they exist."""
    failures = []
    archive_dir = Path(data_dir) / "archive_comp"

    # Look for any .xlsx files in archive
    xlsx_files = list(archive_dir.glob("*.xlsx"))
    if not xlsx_files:
        return ["No archived weekly reports found (not an error)"]

    for xlsx_path in xlsx_files:
        new_path = Path(data_dir).parent / "Weekly_Reports" / xlsx_path.name
        if not new_path.exists():
            # Try to find it somewhere
            failures.append(f"Archived report {xlsx_path.name}: no new version to compare")
            continue

        try:
            old_wb = pd.read_excel(xlsx_path, sheet_name=None)
            new_wb = pd.read_excel(new_path, sheet_name=None)

            for sheet in old_wb:
                if sheet not in new_wb:
                    failures.append(f"{xlsx_path.name}/{sheet}: missing in new")
                    continue
                old_df = old_wb[sheet]
                new_df = new_wb[sheet]
                # Compare numeric columns
                for col in old_df.select_dtypes(include=[np.number]).columns:
                    if col in new_df.columns:
                        old_sum = old_df[col].sum()
                        new_sum = new_df[col].sum()
                        if abs(old_sum - new_sum) > 0.01:
                            failures.append(
                                f"{xlsx_path.name}/{sheet}/{col}: "
                                f"{old_sum:.2f} -> {new_sum:.2f}"
                            )
        except Exception as e:
            failures.append(f"{xlsx_path.name}: error reading - {e}")

    return failures


def main():
    parser = argparse.ArgumentParser(description="Regression tests for items refactor")
    parser.add_argument("--data-dir", default=".", help="Sales data directory")
    args = parser.parse_args()

    data_dir = args.data_dir
    all_pass = True

    for name, test_fn in [
        ("Sales", test_sales),
        ("Orders", test_orders),
        ("Summary", test_summary),
        ("Weekly Reports", test_weekly_reports),
    ]:
        print(f"\n--- {name} ---")
        failures = test_fn(data_dir)
        if not failures:
            print("  PASS")
        else:
            all_pass = False
            for f in failures:
                print(f"  FAIL: {f}")

    print(f"\n{'='*40}")
    if all_pass:
        print("ALL TESTS PASSED")
    else:
        print("SOME TESTS FAILED - review above")
    print(f"{'='*40}")


if __name__ == "__main__":
    main()
