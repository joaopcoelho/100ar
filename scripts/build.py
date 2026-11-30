#!/usr/bin/env python3
"""Render every editions/<date>/edition.json into a static site in _site/.

_site/
  index.html            latest edition (same page as /<date>/)
  <1926-date>/index.html + img/
  archive/index.html
  about/index.html
  style.css
"""
import datetime as dt
import json
import re
import shutil
import sys
from pathlib import Path

from jinja2 import ChainableUndefined, Environment, FileSystemLoader

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stats  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "_site"
YEARS = 100
# Hindsight links will come from model output: only plain Wikipedia article URLs get through.
WIKI = re.compile(r"https://[a-z]{2,3}(-[a-z]+)?\.wikipedia\.org/wiki/[^\s\"'<>]+")


def fmt_long(d: dt.date) -> str:
    return f"{d:%A} {d.day} {d:%B %Y}"


def fmt_short(d: dt.date) -> str:
    return f"{d.day} {d:%b %Y}"


class Edition(dict):
    """edition.json plus derived fields the template needs."""

    def __init__(self, path: Path):
        super().__init__(json.loads(path.read_text()))
        self.dir = path.parent
        d = dt.date.fromisoformat(self["date"])
        today = d.replace(year=d.year + YEARS)
        self.update(
            date_long=fmt_long(d),
            date_short=fmt_short(d),
            today_long=f"{today:%A} {today.day} {today:%b %Y}",
            tomorrow_long=fmt_long(d + dt.timedelta(days=1)),
            og_description=" · ".join(p["headline"] for p in self["posts"][:3]),
        )
        self.validate()

    def __getattr__(self, k):  # lets Jinja use e.paper.name
        try:
            return self[k]
        except KeyError as exc:
            raise AttributeError(k) from exc

    def page_url(self, n: int) -> str:
        tid = self["paper"].get("tidningar_id")
        if tid:
            return f"https://tidningar.kb.se/{tid}/part/1/page/{n}"
        return f"https://tidningar.kb.se/search?q=%22svenska%20dagbladet%22&from={self['date']}&to={self['date']}"

    def validate(self):
        posts = self["posts"]
        if len(posts) != 5:
            raise ValueError(f"{self['date']}: expected 5 posts, got {len(posts)}")
        if posts[-1].get("dateline") != "Editorial":
            raise ValueError(f"{self['date']}: #5 must be the lead editorial")
        files = [self["lead_photo"]["file"]] if self.get("lead_photo") else []
        files += [p["photo"]["file"] for p in posts if p.get("photo")]
        for f in files:
            if not (self.dir / f).exists():
                raise ValueError(f"{self['date']}: missing {f}")
        for p in posts:
            url = (p.get("hindsight") or {}).get("wiki")
            if url and not WIKI.fullmatch(url):
                raise ValueError(f"{self['date']}/{p.get('id')}: wiki link must be https://<lang>.wikipedia.org/wiki/..., got {url!r}")


# The design uses no emoji; older editions were written with an emoji lead.
EMOJI = re.compile("[\U0001F000-\U0001FAFF\U0001F1E6-\U0001F1FF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D\u20E3]+")


def no_emoji(s: str) -> str:
    return re.sub(r"\s{2,}", " ", EMOJI.sub("", s)).strip()


def wrap(obj):
    """Make nested dicts attribute-accessible for Jinja, and drop emoji from text."""
    if isinstance(obj, str):
        return no_emoji(obj)
    if isinstance(obj, dict) and not isinstance(obj, Edition):
        return type("D", (dict,), {"__getattr__": lambda s, k: s.get(k)})({k: wrap(v) for k, v in obj.items()})
    if isinstance(obj, list):
        return [wrap(v) for v in obj]
    return obj


def main():
    site = json.loads((ROOT / "site.json").read_text())
    editions = []
    for p in sorted((ROOT / "editions").glob("*/edition.json")):
        e = Edition(p)
        if e.get("hidden"):  # set "hidden": true in edition.json to leave a day out of the site
            continue
        for k, v in list(e.items()):
            e[k] = wrap(v)
        editions.append(e)
    if not editions:
        sys.exit("no editions")

    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True, undefined=ChainableUndefined)
    tpl = env.get_template("edition.html.j2")

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir()
    shutil.copy(ROOT / "templates" / "style.css", OUT / "style.css")
    (OUT / ".nojekyll").touch()
    if site.get("cname"):
        (OUT / "CNAME").write_text(site["cname"] + "\n")

    for i, e in enumerate(editions):
        prev = editions[i - 1] if i > 0 else None
        nxt = editions[i + 1] if i + 1 < len(editions) else None
        d = OUT / e["date"]
        d.mkdir()
        if (e.dir / "img").exists():
            shutil.copytree(e.dir / "img", d / "img")
        ctx = dict(e=e, prev=prev, next=nxt, site=site)
        (d / "index.html").write_text(tpl.render(root="../", base="", **ctx))
        if nxt is None:  # latest edition is also the home page
            (OUT / "index.html").write_text(tpl.render(root="", base=f"{e['date']}/", **ctx))

    for name in ("archive", "about"):
        (OUT / name).mkdir()
        html = env.get_template(f"{name}.html.j2").render(editions=list(reversed(editions)), site=site)
        (OUT / name / "index.html").write_text(html)

    (OUT / "backoffice").mkdir()
    st = stats.build(editions, dt.date.today(), site)
    (OUT / "backoffice" / "index.html").write_text(env.get_template("backoffice.html.j2").render(s=st, site=site))
    # /stats/ was the back office's first address; keep old links working.
    (OUT / "stats").mkdir()
    (OUT / "stats" / "index.html").write_text(
        '<!DOCTYPE html><meta charset="utf-8"><meta http-equiv="refresh" content="0; url=../backoffice/">'
        '<link rel="canonical" href="../backoffice/"><a href="../backoffice/">Back office</a>\n')

    print(f"built {len(editions)} edition(s) → {OUT}")


if __name__ == "__main__":
    main()
