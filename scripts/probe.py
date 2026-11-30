#!/usr/bin/env python3
"""Probe KB from wherever this runs (GitHub Actions runner, Mac, VPS).

Answers two open questions:
  1. Can this machine reach tidningar.kb.se, data.kb.se (+ IIIF) and data-thelma.kb.se?
  2. When does the issue from exactly 100 years ago unlock? (IIIF returns image/jpeg
     when open, a small image/png placeholder when locked.)

Appends one row per run to probe-log.csv. Stdlib only.
Usage: probe.py [YYYY-MM-DD ...]   (default: today-100y and tomorrow-100y)
"""
import csv
import datetime as dt
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

UA = "100ar-sedan-probe/0.1 (personal side project; contact via github)"
LOG = Path(__file__).resolve().parent.parent / "probe-log.csv"
SEARCH = "https://tidningar.kb.se/search?q=%22svenska%20dagbladet%22&from={d}&to={d}"


def get(url, accept=None, n=200_000):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **({"Accept": accept} if accept else {})})
    t = time.time()
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read(n), round(time.time() - t, 2)
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", ""), e.read(2000), round(time.time() - t, 2)
    except Exception as e:  # DNS, TLS, timeout, bot blocker resets
        return 0, type(e).__name__, str(e).encode(), round(time.time() - t, 2)


def probe_day(day: dt.date) -> dict:
    row = {"target": day.isoformat()}
    st, ct, body, secs = get(SEARCH.format(d=day))
    text = body.decode("utf-8", "replace")
    row.update(search_status=st, search_secs=secs, search_botwall=int("BotStopper" in text or "anubis" in text.lower()))
    darks = sorted(set(re.findall(r"dark-\d+", text)))
    row["dark_ids"] = " ".join(darks)
    if not darks:
        return row

    dark = darks[0]
    st, ct, body, secs = get(f"https://data.kb.se/{dark}.jsonld", accept="application/ld+json")
    row.update(package_status=st, package_secs=secs)
    jp2 = sorted(set(re.findall(r"[\w-]+_0001\.jp2", body.decode("utf-8", "replace"))))
    alto = re.findall(r"[\w-]+_0001_alto\.xml", body.decode("utf-8", "replace"))
    row["page1"] = jp2[0] if jp2 else ""
    if not jp2:
        return row

    iiif = f"https://data.kb.se/iiif/3/{dark}%2F{jp2[0]}/full/200,/0/default.jpg"
    st, ct, body, secs = get(iiif)
    row.update(iiif_status=st, iiif_type=ct, iiif_bytes=len(body), unlocked=int(ct.startswith("image/jpeg")))
    if alto:
        st, *_ = get(f"https://data.kb.se/{dark}/{alto[0]}", n=500)
        row["alto_status"] = st
    return row


def main():
    now = dt.datetime.now(ZoneInfo("Europe/Stockholm"))
    if len(sys.argv) > 1:
        days = [dt.date.fromisoformat(a) for a in sys.argv[1:]]
    else:
        t = now.date().replace(year=now.year - 100)
        days = [t, t + dt.timedelta(days=1)]

    base = {"run_at_stockholm": now.isoformat(timespec="seconds")}
    st, ct, _, secs = get("https://data-thelma.kb.se/search?q=svenska&limit=1", accept="application/json")
    base.update(thelma_status=st, thelma_type=ct.split(";")[0])

    rows = [{**base, **probe_day(d)} for d in days]
    fields = ["run_at_stockholm", "target", "search_status", "search_secs", "search_botwall", "dark_ids",
              "package_status", "package_secs", "page1", "iiif_status", "iiif_type", "iiif_bytes",
              "unlocked", "alto_status", "thelma_status", "thelma_type"]
    new = not LOG.exists()
    with LOG.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)
    print(json.dumps(rows, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
