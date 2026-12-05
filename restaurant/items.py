"""
Item master table: load, lookup, classify new items, review/update.

The items table (items.csv) is the single source of truth for:
  - Sales category assignment
  - Pastry / dessert / menu flags
  - Kapé Kaya item handling

New items discovered during data loading trigger an LLM classification
and produce a review report for manual approval.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pandas as pd
import requests

from . import config as cfg


# ---------------------------------------------------------------------------
# Exception for review-then-continue workflow
# ---------------------------------------------------------------------------

class NewItemsClassified(Exception):
    """Raised when new items were LLM-classified and need review before continuing."""

    def __init__(self, new_items_df: pd.DataFrame, review_path: str):
        self.new_items_df = new_items_df
        self.review_path = review_path
        n = len(new_items_df)
        super().__init__(
            f"{n} new items classified by LLM. "
            f"Review {review_path}, correct items.csv if needed, then re-run."
        )


# ---------------------------------------------------------------------------
# Load / cache
# ---------------------------------------------------------------------------

_ITEMS_DF: pd.DataFrame | None = None


def load_items(data_dir: str = ".") -> pd.DataFrame:
    """Load items.csv, caching the result."""
    global _ITEMS_DF
    if _ITEMS_DF is None:
        path = Path(data_dir) / "items.csv"
        _ITEMS_DF = pd.read_csv(path)
        for col in ("kape", "pastry", "dessert", "menu_flag"):
            _ITEMS_DF[col] = _ITEMS_DF[col].astype(bool)
    return _ITEMS_DF


def reload_items(data_dir: str = ".") -> pd.DataFrame:
    """Force-reload items.csv."""
    global _ITEMS_DF
    _ITEMS_DF = None
    return load_items(data_dir)


def _build_lookup(items: pd.DataFrame) -> dict[tuple[str, bool], dict]:
    """Build (menu_item, kape) -> row dict lookup."""
    lookup = {}
    for _, row in items.iterrows():
        key = (row["menu_item"], bool(row["kape"]))
        lookup[key] = row.to_dict()
    return lookup


# ---------------------------------------------------------------------------
# Classification lookup
# ---------------------------------------------------------------------------

def classify_item(
    menu_item: str,
    kape: bool,
    items: pd.DataFrame,
) -> dict | None:
    """Look up an item. Returns row dict or None."""
    lookup = _build_lookup(items)
    return lookup.get((menu_item, kape))


def classify_sales_row(
    menu_item: str,
    kape_service: bool,
    existing_cat: str | None,
    items: pd.DataFrame,
) -> str | None:
    """Return sales category for a row using items table."""
    if kape_service:
        result = classify_item(menu_item, True, items)
        if result is not None:
            return result["sales_category"]
    result = classify_item(menu_item, False, items)
    if result is not None:
        return result["sales_category"]
    return existing_cat if existing_cat == existing_cat else None


# ---------------------------------------------------------------------------
# LLM classification of new items
# ---------------------------------------------------------------------------

_LLM_PROMPT = """You are classifying menu items for a Filipino restaurant called Kaya. Classify each item as exactly one of:
- "dessert": sweet pastries, cakes, pies, flans, cookies, donuts, brownies, ice cream, mochi, etc.
- "savory_pastry": savory baked goods: pandesal, focaccia, baguette, pot pies, savory sandos/baos, fougasse, etc.
- "not_pastry": regular entrees, appetizers, salads, any food that's not a pastry/baked good/dessert
- "beverage": alcoholic and non-alcoholic drinks, coffee-based drinks
- "retail": clothing, books, merchandise
- "menu": set menus, tasting menus, special event menus
- "unsure": anything you aren't sure how to categorize
Return ONLY a JSON object mapping each item name to its classification. No explanation.

Here are items already known to be pastries (mix of dessert and savory):
{known_pastries}

Items to Classify:
{items}
"""


def _map_llm_class(cls: str) -> tuple[str, bool, bool, bool]:
    """LLM class -> (sales_category, pastry, dessert, menu_flag)."""
    if cls == "dessert":
        return ("Food", True, True, False)
    if cls == "savory_pastry":
        return ("Food", True, False, False)
    if cls in ("not_pastry", "unsure"):
        return ("Food", False, False, False)
    if cls in ("menu", "event_menu"):
        return ("Food", False, False, True)
    if cls in ("event_merch", "merch", "retail"):
        return ("Retail", False, False, False)
    if cls == "beverage":
        return ("NA Beverage", False, False, False)
    if cls in ("Liquor", "Wine", "Beer", "NA Beverage"):
        return (cls, False, False, False)
    return ("Food", False, False, False)


def classify_new_items(
    new_items: list[str],
    items_df: pd.DataFrame,
    data_dir: str = ".",
) -> pd.DataFrame:
    """Classify unknown items via Gemini, append to items.csv, raise for review.

    Returns DataFrame of newly added rows.
    Raises NewItemsClassified so the pipeline stops for review.
    """
    if not new_items:
        return pd.DataFrame()

    known_pastries = sorted(
        items_df.loc[items_df["pastry"], "menu_item"].unique()
    )

    url = (
        "https://generativelanguage.googleapis.com/v1beta/"
        f"models/gemini-3.8-flash:generateContent?key={cfg.GEMINI_KEY}"
    )
    prompt = _LLM_PROMPT.format(
        known_pastries=json.dumps(known_pastries, indent=2),
        items=json.dumps(new_items, indent=2),
    )

    llm_results = {}
    for attempt in range(5):
        try:
            resp = requests.post(
                url,
                json={"contents": [{"parts": [{"text": prompt}]}]},
                timeout=300,
            )
            if resp.status_code == 503:
                wait = 2 ** attempt
                print(f"  LLM 503, retrying in {wait}s...")
                time.sleep(wait)
                continue
            resp.raise_for_status()
            text = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
            if text.startswith("```"):
                text = text.split("\n", 1)[1].rsplit("```", 1)[0]
            llm_results = json.loads(text)
            break
        except requests.exceptions.ReadTimeout:
            print(f"  LLM timeout, retrying ({attempt + 1}/5)...")
            time.sleep(5)
    else:
        print("WARNING: LLM classification failed after 5 attempts.")
        print("New items assigned sales_category='Food' for manual review.")

    # Build new rows
    next_id = items_df["item_id"].max() + 1
    new_rows = []
    for item in new_items:
        cls = llm_results.get(item, "unsure")
        sc, pastry, dessert, menu_flag = _map_llm_class(cls)
        new_rows.append({
            "item_id": next_id,
            "menu_item": item,
            "sales_category": sc,
            "kape": False,
            "pastry": pastry,
            "dessert": dessert,
            "menu_flag": menu_flag,
            "source": "llm",
        })
        next_id += 1

    new_df = pd.DataFrame(new_rows)

    # Append to items.csv
    updated = pd.concat([items_df, new_df], ignore_index=True)
    out_path = Path(data_dir) / "items.csv"
    updated.to_csv(out_path, index=False)

    # Reset cache
    global _ITEMS_DF
    _ITEMS_DF = None

    # Generate review report and raise
    review_path = _generate_review_report(new_df, data_dir)
    raise NewItemsClassified(new_df, review_path)


def _generate_review_report(
    new_items_df: pd.DataFrame,
    data_dir: str = ".",
) -> str:
    """Write review CSV and print summary. Returns filepath."""
    path = Path(data_dir) / "items_review.csv"
    new_items_df.to_csv(path, index=False)

    print(f"\n{'='*60}")
    print("NEW ITEMS CLASSIFIED — REVIEW REQUIRED")
    print(f"{'='*60}")
    print(f"{len(new_items_df)} new items classified by LLM.")
    print(f"Review file: {path}")
    print()
    for _, row in new_items_df.iterrows():
        flags = []
        if row["pastry"]:
            flags.append("pastry")
        if row["dessert"]:
            flags.append("dessert")
        if row["menu_flag"]:
            flags.append("menu")
        flag_str = f" [{', '.join(flags)}]" if flags else ""
        print(f"  {row['menu_item']:40s}  -> {row['sales_category']}{flag_str}")
    print(f"\nCorrect items.csv if needed, then re-run the pipeline.")
    print(f"{'='*60}")
    return str(path)


# ---------------------------------------------------------------------------
# Update utility
# ---------------------------------------------------------------------------

def update_item(
    menu_item: str,
    data_dir: str = ".",
    kape: bool = False,
    **updates,
) -> None:
    """Update fields for an item in items.csv.

    Usage:
        update_item("Cheesecake", sales_category="Food", dessert=True)
        update_item("Pandesal", pastry=True, dessert=False)
    """
    items = load_items(data_dir)
    mask = (items["menu_item"] == menu_item) & (items["kape"] == kape)

    if mask.sum() == 0:
        print(f"Item not found: {menu_item} (kape={kape})")
        return

    for col, val in updates.items():
        if col not in items.columns:
            print(f"Unknown column: {col}")
            continue
        items.loc[mask, col] = val

    items.loc[mask, "source"] = "manual"

    path = Path(data_dir) / "items.csv"
    items.to_csv(path, index=False)

    global _ITEMS_DF
    _ITEMS_DF = None

    print(f"Updated {menu_item} (kape={kape}): {updates}")
