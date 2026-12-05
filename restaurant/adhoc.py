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

