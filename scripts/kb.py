"""KB Svenska tidningar access for Svenska Dagbladet (SvD).

What we know (probed 2026-11-30, see probe-log*.csv):
- tidningar.kb.se/search is server-rendered (~1.4 MB) and contains the package id
  (dark-NNNNN) of each hit, even for issues that are still locked.
- data.kb.se/<dark>.jsonld lists the page images (.jp2) of a package.
- The IIIF image server returns a 281x297 PNG placeholder unless the request carries
  Referer: https://tidningar.kb.se/ . Locked issues return the placeholder regardless,
  so "open" == response is image/jpeg.
- ALTO OCR returns 403 for 1926. KB has OK'd this personal daily use.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

UA = "100ar-sedan/0.2 (personal non-commercial project; github.com/joaopcoelho/100ar)"
REFERER = "https://tidningar.kb.se/"
SVD_PREFIX = "bib13434192_"  # SvD's libris control number in file names
IIIF = "https://data.kb.se/iiif/3/{dark}%2F{file}"


class Locked(Exception):
    """The issue exists but is not open yet."""


class NotFound(Exception):
    """No SvD issue for this date."""


def get(url: str, accept: str | None = None, tries: int = 3, timeout: int = 60) -> tuple[str, bytes]:
    headers = {"User-Agent": UA, "Referer": REFERER}
    if accept:
        headers["Accept"] = accept
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.headers.get("Content-Type", ""), r.read()
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429:
                raise RuntimeError(f"HTTP {e.code} for {url}") from None
            last = e
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
        time.sleep(2 * (i + 1))
    raise RuntimeError(f"GET failed after {tries} tries: {url}: {last}")


@dataclass
class Page:
    n: int
    file: str
    width: int = 0
    height: int = 0


@dataclass
class Issue:
    date: str
    dark: str
    issue_nr: int | None
    pages: list[Page] = field(default_factory=list)
    tidningar_id: str | None = None

    def iiif(self, page: Page, region: str = "full", size: str = "max") -> str:
        return f"{IIIF.format(dark=self.dark, file=page.file)}/{region}/{size}/0/default.jpg"

    def image(self, page: Page, region: str = "full", size: str = "max") -> bytes:
        ct, body = get(self.iiif(page, region, size))
        if not ct.startswith("image/jpeg"):
            raise Locked(f"{self.date} p{page.n}: got {ct} ({len(body)} bytes), issue not open")
        return body

    def page_url(self, n: int) -> str:
        if self.tidningar_id:
            return f"https://tidningar.kb.se/{self.tidningar_id}/part/1/page/{n}"
        return search_url(self.date)


def search_url(date: str) -> str:
    return f"https://tidningar.kb.se/search?q=%22svenska%20dagbladet%22&from={date}&to={date}"


def find_issue(date: str) -> Issue:
    """Find the SvD issue for a date, list its pages and check it is open."""
    _, body = get(search_url(date))
    html = body.decode("utf-8", "replace")
    darks = list(dict.fromkeys(re.findall(r"dark-\d+", html)))
    if not darks:
        raise NotFound(f"no search hits for {date}")

    ymd = date.replace("-", "")
    for dark in darks:  # hits can include other papers that mention SvD
        _, pkg = get(f"https://data.kb.se/{dark}.jsonld", accept="application/ld+json")
        text = pkg.decode("utf-8", "replace")
        files = sorted(set(re.findall(rf"{SVD_PREFIX}{ymd}_\d+_(\d+)_(\d{{4}})\.jp2", text)))
        if not files:
            continue
        nr = int(files[0][0])
        names = sorted(set(re.findall(rf"{SVD_PREFIX}{ymd}_\d+_\d+_\d{{4}}\.jp2", text)))
        pages = [Page(n=int(f[-8:-4]), file=f) for f in names]
        issue = Issue(date=date, dark=dark, issue_nr=nr, pages=sorted(pages, key=lambda p: p.n))
        issue.tidningar_id = _tidningar_id(html, dark)
        _check_open(issue)
        return issue
    raise NotFound(f"no SvD package among hits for {date}: {darks}")


def _check_open(issue: Issue) -> None:
    p = issue.pages[0]
    issue.image(p, "full", "200,")  # raises Locked on placeholder
    _, info = get(f"{IIIF.format(dark=issue.dark, file=p.file)}/info.json")
    meta = json.loads(info)
    for page in issue.pages:  # SvD pages share a format; fetch per page only if needed
        page.width, page.height = meta["width"], meta["height"]


def _tidningar_id(html: str, dark: str) -> str | None:
    """The viewer id (e.g. r936qnw33tkltbn) sits near the dark id in the search payload.
    Verify a candidate by checking that its viewer page mentions the dark id."""
    i = html.find(dark)
    window = html[max(0, i - 4000): i + 4000]
    for cand in dict.fromkeys(re.findall(r"(?<![a-z0-9])([a-z][a-z0-9]{14})(?![a-z0-9])", window)):
        if cand.isalpha():
            continue  # ordinary words
        try:
            _, page = get(f"https://tidningar.kb.se/{cand}/part/1/page/1", tries=1, timeout=30)
        except Exception:
            continue
        if dark.encode() in page:
            return cand
    return None


def tiles(cols: int = 2, rows: int = 3, overlap: float = 0.06) -> list[tuple[str, tuple[float, float, float, float]]]:
    """Page regions (in %) for reading small print: name -> (x, y, w, h)."""
    out = []
    w = 100 / cols + overlap * 100
    h = 100 / rows + overlap * 100
    for r in range(rows):
        for c in range(cols):
            x = max(0.0, min(100 - w, c * 100 / cols - overlap * 50))
            y = max(0.0, min(100 - h, r * 100 / rows - overlap * 50))
            out.append((f"r{r + 1}c{c + 1}", (round(x, 2), round(y, 2), round(w, 2), round(h, 2))))
    return out


def pct(region: tuple[float, float, float, float]) -> str:
    """IIIF percent region. Fixed-point so tiny values never become '1e-05'."""
    return "pct:" + ",".join(f"{v:.3f}".rstrip("0").rstrip(".") for v in region)


def fit(page: Page, region: tuple[float, float, float, float], max_px: int) -> str:
    """IIIF size that fits within max_px but never exceeds the region's own pixel size.
    (IIIF 3 servers may reject sizes that would upscale the region.)"""
    if not page.width:
        return f"!{max_px},{max_px}"
    w = max(1, int(page.width * region[2] / 100))
    h = max(1, int(page.height * region[3] / 100))
    return f"!{min(max_px, w)},{min(max_px, h)}"
