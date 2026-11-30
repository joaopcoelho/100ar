"""Numbers for the /stats/ back-office page.

Real: cost, tokens, hindsight-guard and photo-check results, read from each
edition's meta (written by generate.py).
Sample: visits. No analytics is connected; sample_visits() makes deterministic
placeholder numbers so the page shows how monitoring would look. Replace it
with a real source (e.g. an analytics API) to make them real.

The experiment (target, deadline, decision rule, guardrails) is set in
site.json under "experiment".
"""
import datetime as dt
import random

# USD per million tokens, list price. Keep in step with the model in generate.yml.
PRICES = {"claude-sonnet-5-5": (2.00, 10.00)}

DEFAULT_EXPERIMENT = {
    "name": "Does it get read?",
    "metric": "visits",
    "start": "2026-11-30",
    "deadline": "2026-12-28",
    "target": 1000,
    "stop_below": 400,
    "at_risk_within": 0.15,
    "max_cost_per_edition": 1.00,
    "max_dropped_share": 0.10,
    "sample_min_days": 14,
}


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
        "tokens_in": (m.get("tokens") or {}).get("input"),
        "tokens_out": (m.get("tokens") or {}).get("output"),
        "cost": run_cost(m),
        "kept": sum(1 for g in guard if g.get("kept") and not g.get("rewritten")),
        "rewritten": sum(1 for g in guard if g.get("kept") and g.get("rewritten")),
        "dropped": sum(1 for g in guard if not g.get("kept")),
        "photos_ok": sum(1 for c in checks if c.get("is_photo") and c.get("matches_story")),
        "photos": len(checks),
    }


def sample_visits(start: dt.date, as_of: dt.date) -> list[dict]:
    """Placeholder daily visits from start to as_of. Each day is seeded by its own
    date, so a day's number never changes once it has appeared."""
    out = []
    for i in range((as_of - start).days + 1):
        d = start + dt.timedelta(days=i)
        rng = random.Random(d.isoformat())
        v = 14 + 2.6 * i + (6 if d.weekday() < 5 else 0) + rng.gauss(0, 3)
        out.append({"date": d, "label": f"{d.day} {d:%b}", "visits": max(0, round(v))})
    return out


def status_of(projected: float, target: float, within: float) -> tuple[str, str]:
    if projected >= target:
        return "ok", "On track"
    if projected >= target * (1 - within):
        return "risk", "At risk"
    return "off", "Off track"


def guard_status(ok: bool) -> tuple[str, str]:
    return ("ok", "Within limit") if ok else ("off", "Over limit")


def chart(daily: list, start: dt.date, deadline: dt.date, target: float, projected: float) -> dict:
    """SVG geometry for cumulative visits vs. target, with the projection to the deadline."""
    W, H, L, R, T, B = 380, 210, 38, 10, 14, 26
    span = (deadline - start).days or 1
    ymax = max(target, projected) * 1.08

    def x(d):
        return L + (W - L - R) * (d - start).days / span

    def y(v):
        return T + (H - T - B) * (1 - v / ymax)

    cum, pts = 0, []
    for p in daily:
        cum += p["visits"]
        pts.append({"x": round(x(p["date"]), 1), "y": round(y(cum), 1), "label": p["label"], "cum": cum, "visits": p["visits"]})
    step = 250 if ymax > 600 else 100
    ticks = [{"v": v, "y": round(y(v), 1)} for v in range(0, int(ymax) + 1, step)]
    xt = [start + dt.timedelta(days=k) for k in range(0, span + 1, 7)]
    if xt[-1] != deadline:
        xt.append(deadline)
    return {
        "w": W, "h": H, "l": L, "r": W - R, "t": T, "b": H - B,
        "actual": " ".join(f"{p['x']},{p['y']}" for p in pts),
        "points": pts,
        "last": pts[-1] if pts else None,
        "target": {"x1": x(start), "y1": y(0), "x2": x(deadline), "y2": y(target)},
        "proj": {"x2": round(x(deadline), 1), "y2": round(y(projected), 1)},
        "target_y": round(y(target), 1),
        "yticks": ticks,
        "xticks": [{"x": round(x(d), 1), "label": f"{d.day} {d:%b}"} for d in xt],
    }


def build(editions: list, today: dt.date, site: dict | None = None) -> dict:
    ex = {**DEFAULT_EXPERIMENT, **((site or {}).get("experiment") or {})}
    start = dt.date.fromisoformat(ex["start"])
    deadline = dt.date.fromisoformat(ex["deadline"])

    rows = [edition_row(e) for e in editions]
    gen = [r for r in rows if r["generated"] and r["cost"] is not None]
    cost = sum(r["cost"] for r in gen)
    cost_avg = cost / len(gen) if gen else 0
    kept = sum(r["kept"] for r in gen)
    rewritten = sum(r["rewritten"] for r in gen)
    dropped = sum(r["dropped"] for r in gen)
    notes = kept + rewritten + dropped

    # Sample visits. Simulated at least sample_min_days into the experiment so the
    # chart has a shape on launch day; after that it follows the real calendar.
    as_of = min(deadline, max(today, start + dt.timedelta(days=ex["sample_min_days"] - 1)))
    daily = sample_visits(start, as_of)
    total = sum(d["visits"] for d in daily)
    last7 = daily[-7:]
    pace = sum(d["visits"] for d in last7) / len(last7)
    days_left = (deadline - as_of).days
    projected = round(total + pace * days_left)
    st_key, st_label = status_of(projected, ex["target"], ex["at_risk_within"])
    if projected >= ex["target"]:
        call = "Continue"
    elif projected < ex["stop_below"]:
        call = "Stop"
    else:
        call = "Rethink"

    peak = max(d["visits"] for d in daily[-14:]) or 1
    bars = [{**d, "h": d["visits"] / peak} for d in daily[-14:]]

    # Visits per edition: spread the total over editions, deterministic.
    rng = random.Random(as_of.isoformat())
    weights = [rng.uniform(0.5, 1.5) for _ in editions]
    per_edition = {e["date"]: round(total * w / sum(weights)) for e, w in zip(editions, weights)}
    for r in rows:
        r["visits"] = per_edition.get(r["date"], 0)

    dropped_share = dropped / notes if notes else 0
    return {
        "today": today,
        "ex": ex,
        "start": start,
        "deadline": deadline,
        "as_of": as_of,
        "simulated_ahead": as_of > today,
        "visits_total": total,
        "visits_last7": sum(d["visits"] for d in last7),
        "pace": pace,
        "days_left": days_left,
        "projected": projected,
        "status": st_key,
        "status_label": st_label,
        "call": call,
        "chart": chart(daily, start, deadline, ex["target"], projected),
        "bars": bars,
        "guardrails": [
            {"name": "Cost per edition", "actual": f"${cost_avg:.2f}", "limit": f"≤ ${ex['max_cost_per_edition']:.2f}",
             "status": guard_status(cost_avg <= ex["max_cost_per_edition"])},
            {"name": "Hindsight notes dropped by the fact check", "actual": f"{dropped_share:.0%} ({dropped} of {notes})",
             "limit": f"≤ {ex['max_dropped_share']:.0%}", "status": guard_status(dropped_share <= ex["max_dropped_share"])},
        ],
        "rows": list(reversed(rows)),
        "n_generated": len(gen),
        "cost_total": cost,
        "cost_avg": cost_avg,
        "cost_month": cost_avg * 30,
        "kept": kept,
        "rewritten": rewritten,
        "dropped": dropped,
        "photos_ok": sum(r["photos_ok"] for r in gen),
        "photos": sum(r["photos"] for r in gen),
        "cost_per_visit": cost / total if total else 0,
        "prices": PRICES,
    }
