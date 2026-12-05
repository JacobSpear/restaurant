"""
One-time script to build the items master table.

Sources:
  - classifications_food.json (LLM classifications)
  - sales.csv with Order Date timestamps (for kape detection)
  - config.py sets (fallback for items not in LLM classifications)

Run once, review items.csv, then use the new pipeline.
"""
import sys
sys.path.insert(0, r"C:\Users\spear\projects\restaurant")
import importlib, restaurant.config as cfg
importlib.reload(cfg)
from restaurant import config as cfg
import pandas as pd
import json
import os
import datetime

data_dir = cfg.SALES_DIR

# --- Load inputs ---
with open(os.path.join(data_dir, "classifications_food.json")) as f:
    llm_class = json.load(f)

sales = pd.read_csv(os.path.join(data_dir, "sales.csv"), low_memory=False)

# --- Determine kape from order timestamps, not Sales Category ---
# Kape = Saturday, 8am-1pm, 2026+
KAPE_CUTOFF = datetime.date(2025,12,13)

def is_kape_time(order_date_str):
    """Check if an Order Date string falls in a kape window."""
    try:
        dt = datetime.datetime.strptime(order_date_str, "%m/%d/%y %I:%M %p")
    except (ValueError, TypeError):
        return False
    if dt.date() < KAPE_CUTOFF:
        return False
    is_kape_day = (dt.weekday() == 5) or (dt.strftime("%Y-%m-%d") in cfg.KAPE_EXTRA_DATES)
    if not is_kape_day:  # Saturday
        return False
    return 8 <= dt.hour < 15

# Tag each sales row as kape or not
if "Order Date" in sales.columns:
    sales["_kape"] = sales["Order Date"].apply(is_kape_time)
else:
    sales["_kape"] = False

# Get unique (Menu Item, kape_flag) pairs
kape_pairs = sales[sales["_kape"]][["Menu Item"]].drop_duplicates()
kape_pairs = set(kape_pairs["Menu Item"].dropna())

non_kape_pairs = sales[~sales["_kape"]][["Menu Item"]].drop_duplicates()
non_kape_pairs = set(non_kape_pairs["Menu Item"].dropna())

# Items appearing in both contexts
dual_items = kape_pairs & non_kape_pairs
print(f"Kape-only items: {len(kape_pairs - non_kape_pairs)}")
print(f"Non-kape-only items: {len(non_kape_pairs - kape_pairs)}")
print(f"Dual (both) items: {len(dual_items)}")
for item in sorted(dual_items):
    print(f"  {item}")

# --- Classification -> (sales_category, pastry, dessert, menu_flag) ---
def map_llm(cls):
    if cls == "dessert":
        return ("Food", True, True, False)
    if cls == "savory_pastry":
        return ("Food", True, False, False)
    if cls == "not_pastry":
        return ("Food", False, False, False)
    if cls in ("menu", "event_menu"):
        return ("Food", False, False, True)
    if cls in ("event_merch", "merch"):
        return ("Retail", False, False, False)
    if cls in ("Liquor", "Wine", "Beer", "NA Beverage", "Kapé Beverage"):
        return (cls, False, False, False)
    return (None, False, False, False)


def classify_item(item):
    """Determine (sales_category, pastry, dessert, menu_flag, source) for an item.

    Priority: LLM classification > pastry_dict > config sets > existing sales cat.
    """
    # 1. LLM classification (highest priority for food items)
    if item in llm_class:
        sc, pastry, dessert, menu_flag = map_llm(llm_class[item])
        # If LLM says it's food but it's also in pastry_dict, trust LLM's
        # finer dessert/savory_pastry distinction
        source = "llm"
          # Override: if LLM missed it but pastry_dict knows it's a pastry
        if not pastry and item in cfg.pastry_dict:
            pastry, dessert = True, True
            source = "llm+pastry_dict"
        if sc is not None:
            return (sc, pastry, dessert, menu_flag, source)

    # 2. pastry_dict (these are all pastries — treat as dessert by default
    #    since the set is predominantly desserts; savory ones should have been
    #    caught by the LLM classification above)
    if item in cfg.pastry_dict:
        return ("Food", True, True, False, "config_pastry")

    # 3. Config beverage/retail sets
    if item in cfg.LIQUOR_ITEMS:
        return ("Liquor", False, False, False, "config")
    if item in cfg.BEER_ITEMS:
        return ("Beer", False, False, False, "config")
    if item in cfg.WINE_ITEMS:
        return ("Wine", False, False, False, "config")
    if item in cfg.NA_BEV_ITEMS:
        return ("NA Beverage", False, False, False, "config")
    if item in cfg.RETAIL_ITEMS:
        return ("Retail", False, False, False, "config")
    if item in cfg.KAPE_BEV:
        return ("Kapé Beverage", False, False, False, "config")
    if item in cfg.KAPE_MERCH:
        return ("Retail", False, False, False, "config")
    if item in cfg.KAPE_PASTRY:
        return ("Food", True, True, False, "config")

    # 4. FOOD_ITEMS (non-pastry food, unless already caught above)
    if item in cfg.FOOD_ITEMS:
        return ("Food", False, False, False, "config")

    # 5. TASTING_EXPERIENCES -> menu flag
    if item in cfg.TASTING_EXPERIENCES:
        return ("Food", False, False, True, "config")

    # 6. Fall back to whatever sales category exists in the data
    item_sales = sales.loc[sales["Menu Item"] == item, "Sales Category"]
    existing_cats = item_sales.dropna().unique()
    if len(existing_cats) > 0:
        # Pick the most common non-null category
        sc = item_sales.value_counts().index[0]
        return (sc, False, False, False, "existing")

    return (None, False, False, False, "unknown")


# --- Build the items table ---
all_items = set(sales["Menu Item"].dropna().unique())
rows = []

for item in sorted(all_items):
    sc, pastry, dessert, menu_flag, source = classify_item(item)

    # TASTING_EXPERIENCES override: always set menu_flag
    if item in cfg.TASTING_EXPERIENCES:
        menu_flag = True

    # Determine which contexts this item appears in
    in_kape = item in kape_pairs
    in_non_kape = item in non_kape_pairs

    if in_non_kape:
        rows.append({
            "menu_item": item,
            "sales_category": sc,
            "kape": False,
            "pastry": pastry,
            "dessert": dessert,
            "menu_flag": menu_flag,
            "source": source,
        })

    if in_kape:
        # Kape row — sales category might differ (e.g. Kapé Beverage)
        kape_sc = sc
        if item in cfg.KAPE_BEV:
            kape_sc = "Kapé Beverage"
        rows.append({
            "menu_item": item,
            "sales_category": kape_sc,
            "kape": True,
            "pastry": pastry,
            "dessert": dessert,
            "menu_flag": menu_flag,
            "source": source,
        })

# --- Assign IDs and sort ---
items_df = pd.DataFrame(rows)
items_df = items_df.sort_values(["sales_category", "menu_item", "kape"]).reset_index(drop=True)
items_df.insert(0, "item_id", range(1, len(items_df) + 1))

# --- Save ---
out_path = os.path.join(data_dir, "items.csv")
items_df.to_csv(out_path, index=False)
print(f"\nSaved {len(items_df)} items to {out_path}")

# --- Summary ---
print(f"\nBy sales_category:")
print(items_df["sales_category"].value_counts().to_string())
print(f"\nBy source:")
print(items_df["source"].value_counts().to_string())
print(f"\nPastry items: {items_df['pastry'].sum()}")
print(f"Dessert items: {items_df['dessert'].sum()}")
print(f"Menu flag items: {items_df['menu_flag'].sum()}")
print(f"Kape items: {items_df['kape'].sum()}")

# Items in FOOD_ITEMS that are also pastries
food_and_pastry = cfg.FOOD_ITEMS & cfg.pastry_dict
if food_and_pastry:
    print(f"\nItems in both FOOD_ITEMS and pastry_dict ({len(food_and_pastry)}):")
    for item in sorted(food_and_pastry):
        row = items_df[items_df["menu_item"] == item].iloc[0] if len(items_df[items_df["menu_item"] == item]) > 0 else None
        if row is not None:
            print(f"  {item:40s} pastry={row['pastry']}  dessert={row['dessert']}  source={row['source']}")
