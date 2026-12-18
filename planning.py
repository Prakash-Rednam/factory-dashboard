"""Demand forecast, material shortage, work-order risk and reorder suggestion.

The forecast is statistical (trend smoothing, plus seasonality when there are
two years of weekly history). Put your ERP exports in the data folder as CSV.
"""
import csv
import math
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

DATA = Path(__file__).parent / "data"
WEEKS = 8


def rows(name):
    path = DATA / name
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def monday(text):
    d = date.fromisoformat(text.strip())
    return d - timedelta(days=d.weekday())


def forecast(history, weeks):
    """history: weekly quantities, oldest first."""
    season = [1.0] * 52
    if len(history) >= 104:
        average = sum(history) / len(history) or 1
        for i in range(52):
            same = history[i::52]
            season[i] = (sum(same) / len(same) / average) or 1
    level, trend = history[0] / season[0], 0.0
    for i, qty in enumerate(history[1:], 1):
        old = level
        level = 0.3 * qty / season[i % 52] + 0.7 * (level + trend)
        trend = 0.1 * (level - old) + 0.9 * trend
    n = len(history)
    return [max(0.0, (level + trend * (h + 1)) * season[(n + h) % 52]) for h in range(weeks)]


def plan():
    sales = defaultdict(lambda: defaultdict(float))
    for r in rows("demand_history.csv"):
        sales[r["product"]][monday(r["week"])] += float(r["qty"])
    if not sales:
        return {"error": "data/demand_history.csv is missing or empty"}
    last = max(w for p in sales.values() for w in p)
    future = [last + timedelta(weeks=i + 1) for i in range(WEEKS)]

    schedule = defaultdict(float)
    for r in rows("customer_schedule.csv"):
        schedule[r["product"], monday(r["week"])] += float(r["qty"])

    demand = {}
    for product, by_week in sales.items():
        first = min(by_week)
        history = [by_week.get(first + timedelta(weeks=i), 0.0)
                   for i in range((last - first).days // 7 + 1)]
        # use the larger of our forecast and the customer's schedule
        demand[product] = [round(max(f, schedule[product, w]))
                           for f, w in zip(forecast(history, WEEKS), future)]

    bom = defaultdict(dict)
    for r in rows("bom.csv"):
        bom[r["product"]][r["material"]] = float(r["qty_per_unit"])
    need = defaultdict(lambda: [0.0] * WEEKS)
    for product, weekly in demand.items():
        for material, per in bom[product].items():
            for i, qty in enumerate(weekly):
                need[material][i] += qty * per

    receipts = defaultdict(lambda: [0.0] * WEEKS)
    for r in rows("open_receipts.csv"):
        week = monday(r["week"])
        index = 0 if week < future[0] else (week - future[0]).days // 7  # overdue counts in week 1
        if index < WEEKS:
            receipts[r["material"]][index] += float(r["qty"])

    materials, stock = [], {}
    for r in rows("stock.csv"):
        name, on_hand = r["material"], float(r["on_hand"])
        safety, moq = float(r["safety_stock"]), float(r["min_order_qty"])
        lead = int(r["lead_time_weeks"])
        stock[name] = on_hand
        balance, projected = on_hand, []
        for i in range(WEEKS):
            balance += receipts[name][i] - need[name][i]
            projected.append(round(balance))
        short = next((i for i, v in enumerate(projected) if v < 0), None)
        low = next((i for i, v in enumerate(projected) if v < safety), None)
        order, order_by = 0, ""
        if low is not None:
            horizon = min(WEEKS, low + lead + 2)
            deficit = safety - min(projected[low:horizon])
            order = math.ceil(max(deficit, moq))
            late = low - lead
            order_by = "NOW (within lead time)" if late <= 0 else str(future[late] - timedelta(weeks=1))
        materials.append({
            "material": name, "on_hand": on_hand, "projected": projected,
            "status": "SHORTAGE" if short is not None else "LOW" if low is not None else "OK",
            "shortage_week": str(future[short]) if short is not None else "",
            "order_qty": order, "order_by": order_by})

    # give material to work orders in order of due date
    available = dict(stock)
    orders, received = [], 0
    for r in sorted(rows("work_orders.csv"), key=lambda r: r["due_week"]):
        due = monday(r["due_week"])
        while received < WEEKS and future[received] <= due:
            for name, by_week in receipts.items():
                available[name] = available.get(name, 0) + by_week[received]
            received += 1
        wanted = {m: per * float(r["qty"]) for m, per in bom.get(r["product"], {}).items()}
        missing = [m for m, q in wanted.items() if available.get(m, 0) < q]
        if not missing:
            for m, q in wanted.items():
                available[m] -= q
        orders.append({"work_order": r["work_order"], "product": r["product"], "qty": r["qty"],
                       "due_week": str(due), "missing": ", ".join(missing),
                       "status": "NO BOM" if not wanted else "AT RISK" if missing else "OK"})

    return {"weeks": [str(w) for w in future], "demand": demand,
            "materials": materials, "work_orders": orders}
