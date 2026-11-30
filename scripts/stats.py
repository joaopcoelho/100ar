"""Numbers for the /stats/ back-office page.

Real: cost, tokens, hindsight-guard and photo-check results, read from each
edition's meta (written by generate.py).
Sample: visits and referrers. No analytics is connected; sample_visits() makes
deterministic placeholder numbers so the page shows how monitoring would look.
Replace it with a real source (e.g. an analytics API) to make them real.
"""
import datetime as dt
import random

# USD per million tokens, list price. Keep in step with the model in generate.yml.
PRICES = {"claude-sonnet-5-5": (2.00, 10.00)}


def run_cost(meta: dict) -> float | None:
    t = meta.get("tokens") or {}
    p = PRICES.get(meta.get("model"))
    if not t or not p:
        return None
    return t["input"] / 1e6 * p[0] + t["output"] / 1e6 * p[1]


def edition_row(e) -> dict:
    m = e.get("meta") or {}
    guard = m.get("guard") or []
    checks = m.get("photo_checks") or []
    return {
        "date": e["date"],
        "date_short": e["date_short"],
        "generated": m.get("source") == "generated",
        "generated_at": (m.get("generated_at") or "")[:16].replace("T", " "),
        "model": m.get("model"),
        "tokens_in": (m.get("tokens") or {}).get("input"),
        "tokens_out": (m.get("tokens") or {}).get("output"),
        "cost": run_cost(m),
        "kept": sum(1 for g in guard if g.get("kept") and not g.get("rewritten")),
        "rewritten": sum(1 for g in guard if g.get("kept") and g.get("rewritten")),
        "dropped": sum(1 for g in guard if not g.get("kept")),
        "photos_ok": sum(1 for c in checks if c.get("is_photo") and c.get("matches_story")),
        "photos": len(checks),
        "skipped": len(m.get("skipped") or []),
    }


def sample_visits(today: dt.date, editions: list, days: int = 14) -> dict:
    """Deterministic placeholder traffic: same numbers on every rebuild of the same day."""
    rng = random.Random(today.isoformat())
    daily = []
    for i in range(days):
        d = today - dt.timedelta(days=days - 1 - i)
        base = 6 + i * 2.2 + (9 if d.weekday() < 5 else 0)
        daily.append({"date": d, "label": f"{d.day} {d:%b}", "visits": max(0, round(base + rng.gauss(0, 4)))})
    total = sum(x["visits"] for x in daily)
    weights = [rng.uniform(0.5, 1.5) for _ in editions]
    per_edition = {e["date"]: round(total * w / sum(weights)) for e, w in zip(editions, weights)}
    refs = [("Direct / shared links", 0.46), ("LinkedIn", 0.24), ("Slack", 0.18), ("GitHub", 0.07), ("Other", 0.05)]
    return {
        "daily": daily,
        "last7": sum(x["visits"] for x in daily[-7:]),
        "total": total,
        "per_edition": per_edition,
        "referrers": [{"name": n, "visits": round(total * s)} for n, s in refs],
    }


def build(editions: list, today: dt.date) -> dict:
    rows = [edition_row(e) for e in editions]
    gen = [r for r in rows if r["generated"] and r["cost"] is not None]
    cost = sum(r["cost"] for r in gen)
    sample = sample_visits(today, editions)
    for r in rows:
        r["visits"] = sample["per_edition"].get(r["date"], 0)
    peak = max(x["visits"] for x in sample["daily"]) or 1
    for x in sample["daily"]:
        x["h"] = x["visits"] / peak
    return {
        "today": today,
        "rows": list(reversed(rows)),
        "n_generated": len(gen),
        "cost_total": cost,
        "cost_avg": cost / len(gen) if gen else 0,
        "cost_month": (cost / len(gen) * 30) if gen else 0,
        "kept": sum(r["kept"] for r in gen),
        "rewritten": sum(r["rewritten"] for r in gen),
        "dropped": sum(r["dropped"] for r in gen),
        "photos_ok": sum(r["photos_ok"] for r in gen),
        "photos": sum(r["photos"] for r in gen),
        "visits": sample,
        "cost_per_visit": cost / sample["total"] if sample["total"] else 0,
        "prices": PRICES,
    }
