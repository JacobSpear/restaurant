import sys
sys.path.insert(0, r"C:\Users\spear\projects\restaurant")
from restaurant import config as cfg
import pandas as pd
import os
import numpy as np
import math
import datetime
import argparse
from datetime import date, timedelta
import statsmodels.api as sm
from openpyxl import load_workbook
from openpyxl.styles import PatternFill, Font, NamedStyle, Alignment
import requests
import time

import json
from google import genai

data_dir = "C:/Users/spear/OneDrive/Рабочий стол/Kaya/sales_data"
# Load data if not provided
sales = pd.read_csv(os.path.join(data_dir, "sales.csv"), low_memory=False)

food = sales[( (sales["Sales Category"] == "Food"))]
uncat = sales[(  (sales["Sales Category"].isna()))]


# --- config ---
API_KEY = cfg.GEMINI_KEY

food_unique = list(food['Menu Item'].unique())
uncat_unique = list(uncat['Menu Item'].unique())

PROMPT = """\
You are classifying menu items for a Filipino restaurant called Kaya. Classify each item as exactly one of:
- "dessert": sweet pastries, cakes, pies, flans, cookies, donuts, brownies, ice cream, mochi, etc.
- "savory_pastry": savory baked goods: pandesal, focaccia, baguette, pot pies, savory sandos/baos, fougasse, etc.
- "not_pastry": regular entrees, appetizers, salads, any food that's not a pastry/baked good/dessert
- "beverage": alcoholic and non-alcoholic drinks, coffee-based drinks as well
- "retail": clothing and books
- "unsure": anything you aren't sure how to categorize
Return ONLY a JSON object mapping each item name to its classification. No explanation.

Here are items already known to be pastries (mix of dessert and savory):
{known_pastries}

Items to Classify:
{items}
"""

def classify(items: list[str], batch_size: int = 150) -> dict[str, str]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent?key={cfg.GEMINI_KEY}"
    result = {}
    for i in range(0, len(items), batch_size):
        time.sleep(5) 
        print(f"Batch {i}")
        batch = items[i : i + batch_size]
        prompt = PROMPT.format(known_pastries=json.dumps(sorted(cfg.pastry_dict), indent=2),items=json.dumps(batch, indent=2))
        resp = requests.post(url, json={
            "contents": [{"parts": [{"text": prompt}]}]
        }, timeout=300)
        resp.raise_for_status()
        text = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1].rsplit("```", 1)[0]
        batch_result = json.loads(text)
        result.update(batch_result)
        print(f"  classified {len(result)} / {len(items)}")
    return result

classifications_food = classify(uncat_unique)
cfdf = pd.DataFrame(list(classifications_food.items()),columns=["dish","class"])


out = os.path.join(cfg.SALES_DIR, "uncat_food.json")
with open(out, "w") as f:
    json.dump(classifications_food, f, indent=2)
for item, label in sorted(classifications_food.items(), key=lambda x: (x[1], x[0])):
    print(f"  {label:15s}  {item}")

import pandas as pd

old_sales = pd.read_csv(os.path.join(cfg.SALES_DIR,"archive_comp/sales.csv"), low_memory=False)
new_sales = pd.read_csv(os.path.join(cfg.SALES_DIR,"sales.csv"), low_memory=False)

d = "2026-08-23"

# Compare category totals for that date
old_day = old_sales[old_sales["Date"] == d]
new_day = new_sales[new_sales["Date"] == d]

print("OLD category totals:")
print(old_day.groupby("Sales Category")["Net Receivable"].sum().sort_index())
print(f"\nNEW category totals:")
print(new_day.groupby("Sales Category")["Net Receivable"].sum().sort_index())

# Find items that changed category
old_items = old_day[["Menu Item", "Sales Category", "Net Receivable"]].copy()
new_items = new_day[["Menu Item", "Sales Category", "Net Receivable"]].copy()
old_items.columns = ["Menu Item", "old_cat", "old_rev"]
new_items.columns = ["Menu Item", "new_cat", "new_rev"]

# Group by item + category
old_grp = old_items.groupby(["Menu Item", "old_cat"])["old_rev"].sum().reset_index()
new_grp = new_items.groupby(["Menu Item", "new_cat"])["new_rev"].sum().reset_index()

merged = pd.merge(
    old_grp, new_grp,
    left_on="Menu Item", right_on="Menu Item",
    how="outer",
)

# Show items where category changed
changed = merged[merged["old_cat"] != merged["new_cat"]]
print(f"\nItems with changed category on {d}:")
print(changed.to_string(index=False))

import pandas as pd

old = pd.read_csv(os.path.join(cfg.SALES_DIR,"archive_comp/sales.csv"), low_memory=False)
new = pd.read_csv(os.path.join(cfg.SALES_DIR,"sales.csv"), low_memory=False)

print(f"Old rows: {len(old):,}")
print(f"New rows: {len(new):,}")
print(f"Row diff: {len(new) - len(old):,}")

print(f"\nOld Net Receivable total: {old['Net Receivable'].sum():,.2f}")
print(f"New Net Receivable total: {new['Net Receivable'].sum():,.2f}")
print(f"Diff: {new['Net Receivable'].sum() - old['Net Receivable'].sum():,.2f}")

# Check if row counts differ by date
old_by_date = old.groupby("Date").size().rename("old_count")
new_by_date = new.groupby("Date").size().rename("new_count")
counts = pd.concat([old_by_date, new_by_date], axis=1).fillna(0)
counts["diff"] = counts["new_count"] - counts["old_count"]
big_diffs = counts[counts["diff"].abs() > 10].sort_values("diff", ascending=False)
print(f"\nDates with >10 row count difference:")
print(big_diffs.to_string())

# Check Net Receivable by date
old_rev = old.groupby("Date")["Net Receivable"].sum().rename("old_rev")
new_rev = new.groupby("Date")["Net Receivable"].sum().rename("new_rev")
revs = pd.concat([old_rev, new_rev], axis=1).fillna(0)
revs["diff"] = revs["new_rev"] - revs["old_rev"]
big_rev = revs[revs["diff"].abs() > 1000].sort_values("diff", ascending=False)
print(f"\nDates with >$1K revenue difference:")
print(big_rev.to_string())

# Dates in new but not old (and vice versa)
old_dates = set(old["Date"].unique())
new_dates = set(new["Date"].unique())
print(f"\nDates only in new: {sorted(new_dates - old_dates)}")
print(f"Dates only in old: {sorted(old_dates - new_dates)}")

# Compare the actual summary CSVs directly
old_summ = pd.read_csv(os.path.join(cfg.SALES_DIR, "archive_comp/summary.csv"), index_col=0)
new_summ = pd.read_csv(os.path.join(cfg.SALES_DIR, "summary.csv"), index_col=0)

# Look at the Toast Net row specifically
print("Old Toast Net:")
print(old_summ.loc["Toast Net"])
print("\nNew Toast Net:")
print(new_summ.loc["Toast Net"])

# Check if summary date ranges differ
print("\nOld columns:", list(old_summ.columns[:5]), "...", list(old_summ.columns[-5:]))
print("New columns:", list(new_summ.columns[:5]), "...", list(new_summ.columns[-5:]))
print(f"\nOld # weeks: {len(old_summ.columns)}")
print(f"New # weeks: {len(new_summ.columns)}")

shared_cols = [c for c in old_summ.columns if c in new_summ.columns and c != "Total"]
print("Old shared total:", old_summ[shared_cols].loc["Toast Net"].sum())
print("New shared total:", new_summ[shared_cols].loc["Toast Net"].sum())