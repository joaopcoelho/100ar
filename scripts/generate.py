#!/usr/bin/env python3
"""Generate editions/<date>/edition.json for the SvD issue of <date> (a 1926 date).

Pipeline
  1. fetch   find the issue on KB, check it is open, list pages            (kb.py)
  2. map     Claude looks at all page thumbnails → which pages to read
  3. read    Claude reads each chosen page in zoomed tiles → candidate stories
  4. compose Claude applies prompts/rules.md → 5 posts + "in other news"
  5. photos  close-up of each chosen photo → Claude gives a tight box and checks it is a
             real picture of the story → crop from KB (IIIF region) → img/*.jpg
  6. guard   each Hindsight fact must be supported by a verbatim quote from the linked
             Wikipedia article; if not, one rewrite from the article (also quoted); else dropped
  7. write   edition.json (+ meta: model, tokens per step, guard results), validated by build.py

Debug output (thumbnails, tiles, every model response) goes to work/<date>/.

Usage: generate.py [YYYY-MM-DD] [--model M] [--tiles 2x3] [--force]
       default date = today in Stockholm minus 100 years
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import re
import sys
import unicodedata
import urllib.parse
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build  # noqa: E402
import kb  # noqa: E402
from claude_api import Claude, image, text  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
RULES = (ROOT / "prompts" / "rules.md").read_text()
MAX_READ_PAGES = 6
# exit codes the workflow understands (anything else non-zero = real failure)
EXIT_EXISTS, EXIT_LOCKED, EXIT_NO_ISSUE = 10, 11, 12

# ---------------------------------------------------------------- tool schemas
MAP_TOOL = {
    "name": "map_issue",
    "description": "Classify the pages of this newspaper issue and choose which to read closely.",
    "input_schema": {
        "type": "object",
        "properties": {
            "pages": {"type": "array", "items": {"type": "object", "properties": {
                "n": {"type": "integer"},
                "kind": {"type": "string", "enum": ["news_front", "editorial", "news", "local", "society", "sport",
                                                     "business", "ads", "feature", "culture", "other"]},
                "note": {"type": "string", "description": "a few words on what is on the page"}},
                "required": ["n", "kind"]}},
            "read": {"type": "array", "items": {"type": "integer"}, "maxItems": MAX_READ_PAGES,
                     "description": "page numbers to read closely, most important first: the main news front, "
                                    "the page with the lead editorial, and pages likely to hold local incidents, "
                                    "society news (weddings, birthdays) and odd ads or features"},
            "price": {"type": ["string", "null"], "description": "cover price as printed, e.g. '15 öre', if legible"},
        },
        "required": ["pages", "read"],
    },
}

READ_TOOL = {
    "name": "report_page",
    "description": "Report the items on this newspaper page.",
    "input_schema": {
        "type": "object",
        "properties": {
            "stories": {"type": "array", "items": {"type": "object", "properties": {
                "headline_sv": {"type": "string", "description": "headline as printed (Swedish), or a short label if none"},
                "summary_en": {"type": "string", "description": "2-3 factual sentences in English on what the item says. Only what is legible."},
                "quote": {"type": ["string", "null"], "description": "a short striking phrase from the item, translated to English, under 8 words"},
                "section": {"type": "string", "enum": ["news", "editorial", "local", "society", "foreign", "culture",
                                                        "science", "sport", "business", "ad", "feature", "other"]},
                "is_lead_editorial": {"type": "boolean"},
                "prominence": {"type": "integer", "minimum": 1, "maximum": 5,
                               "description": "5 = biggest headline/most space on the page, 1 = small item"},
                "position": {"type": "string", "description": "where on the page, one or two words: top, centre, bottom, top left, …"},
                "photo": {"type": ["object", "null"], "description": "only a real photograph or drawn illustration of the subject. "
                          "Never a headline, text block, logo or ad lettering.", "properties": {
                    "tile": {"type": "string", "description": "tile name the photo is in, e.g. r1c2"},
                    "x": {"type": "number"}, "y": {"type": "number"}, "w": {"type": "number"}, "h": {"type": "number"},
                    "description": {"type": "string"}},
                    "required": ["tile", "x", "y", "w", "h", "description"]},
            }, "required": ["headline_sv", "summary_en", "section", "is_lead_editorial", "prominence", "position"]}},
        },
        "required": ["stories"],
    },
}

COMPOSE_TOOL = {
    "name": "write_edition",
    "description": "Write today's edition from the candidate stories, following the editorial rules exactly.",
    "input_schema": {
        "type": "object",
        "properties": {
            "posts": {"type": "array", "minItems": 5, "maxItems": 5, "items": {"type": "object", "properties": {
                "story_id": {"type": "string"},
                "headline": {"type": "string", "description": "one emoji + about one line"},
                "dateline": {"type": "string", "description": "place or section, one or two words, e.g. Stockholm, Brussels, Science, Editorial"},
                "text": {"type": "string", "description": "one or two short sentences starting with the same emoji"},
                "hindsight": {"type": "object", "properties": {
                    "text": {"type": "string", "description": "ONE fact about what happened later, one sentence"},
                    "wiki": {"type": "string", "description": "https://en.wikipedia.org/wiki/<Article> that states this fact"}},
                    "required": ["text", "wiki"]}},
                "required": ["story_id", "headline", "dateline", "text", "hindsight"]}},
            "other_news": {"type": "array", "minItems": 3, "maxItems": 4, "items": {"type": "object", "properties": {
                "story_id": {"type": "string"},
                "lead": {"type": "string", "description": "2-4 words ending in a full stop"},
                "text": {"type": "string", "description": "one line"}},
                "required": ["story_id", "lead", "text"]}},
        },
        "required": ["posts", "other_news"],
    },
}

GUARD_TOOL = {
    "name": "verdict",
    "description": "Check a Hindsight claim against the article. If it is not supported, write a replacement from the article.",
    "input_schema": {
        "type": "object",
        "properties": {
            "supported": {"type": "boolean"},
            "quote": {"type": "string", "description": "the exact sentence from the article that supports the claim, copied verbatim; empty if not supported"},
            "reason": {"type": "string"},
            "claim_year": {"type": "integer", "description": "the year the claimed event happened; for an ongoing state ('still … today') use 2026"},
            "rewrite": {"type": ["object", "null"], "description": "only if the claim is NOT supported or is not after the newspaper date: "
                        "one fact about what happened LATER than the newspaper date to the subject of the story, stated in the "
                        "article; null if the article has none",
                        "properties": {
                            "text": {"type": "string", "description": "one short sentence, plain and factual"},
                            "quote": {"type": "string", "description": "the exact sentence from the article that states it, copied verbatim"},
                            "year": {"type": "integer", "description": "the year it happened (2026 for 'still … today')"}},
                        "required": ["text", "quote", "year"]},
        },
        "required": ["supported", "quote", "reason", "claim_year", "rewrite"],
    },
}

PHOTO_TOOL = {
    "name": "photo_box",
    "description": "Find the exact edges of the photograph or illustration in this close-up of a newspaper page.",
    "input_schema": {
        "type": "object",
        "properties": {
            "is_photo": {"type": "boolean", "description": "true only for a real photograph or drawn illustration, not text, headlines, logos or ad lettering"},
            "matches_story": {"type": "boolean", "description": "true if the picture shows the subject of the story (its caption or placement ties it to the story)"},
            "x": {"type": "number", "description": "left edge, % of close-up width"},
            "y": {"type": "number", "description": "top edge, % of close-up height"},
            "w": {"type": "number", "description": "width, % of close-up width"},
            "h": {"type": "number", "description": "height, % of close-up height"},
            "reason": {"type": "string"}},
        "required": ["is_photo", "matches_story", "x", "y", "w", "h", "reason"],
    },
}


# ---------------------------------------------------------------- helpers
class Run:
    def __init__(self, date: str, model: str, tiles: str):
        self.date = date
        self.out = ROOT / "editions" / date
        self.work = ROOT / "work" / date
        self.work.mkdir(parents=True, exist_ok=True)
        (self.work / "calls").mkdir(exist_ok=True)
        cols, rows = (int(v) for v in tiles.lower().split("x"))
        self.tiles = kb.tiles(cols, rows)
        self.claude = Claude(model, log=self._log)
        self.notes: list[str] = []
        self.photo_checks: list[dict] = []
        self.skipped: list[dict] = []

    def _log(self, step: str, req: dict, resp: dict):
        safe = re.sub(r"[^\w.-]", "_", step)
        (self.work / "calls" / f"{safe}.json").write_text(json.dumps({"request": req, "response": resp}, ensure_ascii=False, indent=1))

    def note(self, msg: str):
        print(msg, flush=True)
        self.notes.append(msg)


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).lower()
    s = re.sub(r"[‘’“”\"'`]", "", s)
    return re.sub(r"\s+", " ", s).strip()


def wiki_extract(url: str) -> str:
    m = re.fullmatch(r"https://([a-z]{2,3}(?:-[a-z]+)?)\.wikipedia\.org/wiki/(.+)", url)
    if not m:
        return ""
    lang, title = m.group(1), urllib.parse.unquote(m.group(2)).split("#")[0]
    api = (f"https://{lang}.wikipedia.org/w/api.php?action=query&prop=extracts&explaintext=1&redirects=1"
           f"&format=json&formatversion=2&titles={urllib.parse.quote(title)}")
    _, body = kb.get(api)  # same UA; Wikipedia ignores the Referer
    pages = json.loads(body).get("query", {}).get("pages", [])
    if not pages or pages[0].get("missing"):
        return ""
    return pages[0].get("extract", "")


def to_jpeg(raw: bytes, max_w: int = 700, quality: int = 70) -> bytes:
    try:
        from PIL import Image
    except ImportError:
        return raw
    im = Image.open(io.BytesIO(raw)).convert("RGB")
    if im.width > max_w:
        im = im.resize((max_w, round(im.height * max_w / im.width)), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality, optimize=True, progressive=True)
    return buf.getvalue()


# ---------------------------------------------------------------- steps
def step_map(run: Run, issue: kb.Issue) -> dict:
    content = [text(f"These are all {len(issue.pages)} pages of Svenska Dagbladet, {run.date}, as small thumbnails. "
                    "Classify each page and choose up to "
                    f"{MAX_READ_PAGES} pages to read closely. In 1926 SvD, page 1 is often all ads and the news "
                    "front is a later page under its own masthead; the lead editorial is usually on the page after it.")]
    for p in issue.pages:
        jpg = issue.image(p, "full", "670,")
        (run.work / f"thumb-{p.n:02d}.jpg").write_bytes(jpg)
        content += [text(f"Page {p.n}:"), image(jpg)]
    res = run.claude.call("1-map", "You map the layout of historical newspaper issues.", content, MAP_TOOL, max_tokens=3000)
    valid = {p.n for p in issue.pages}
    res["read"] = [n for n in dict.fromkeys(res.get("read", [])) if n in valid][:MAX_READ_PAGES]
    if not res["read"]:
        raise RuntimeError("map step chose no pages")
    run.note(f"map: read pages {res['read']}")
    return res


def step_read(run: Run, issue: kb.Issue, n: int, kind: str) -> list[dict]:
    page = next(p for p in issue.pages if p.n == n)
    content = [text(f"Svenska Dagbladet, {run.date}, page {n} ({kind}). The page is shown as {len(run.tiles)} "
                    "overlapping tiles, named r<row>c<col>, left to right, top to bottom. Report every distinct "
                    "editorial item, notable ad or notice on the page (skip routine classifieds and listings). "
                    "Give photo boxes in percent of the tile they are in. Only report what you can actually read.")]
    regions = {}
    for name, region in run.tiles:
        jpg = issue.image(page, kb.pct(region), kb.fit(page, region, 1600))
        (run.work / f"p{n:02d}-{name}.jpg").write_bytes(jpg)
        regions[name] = region
        content += [text(f"Tile {name}:"), image(jpg)]
    res = run.claude.call(f"2-read-p{n:02d}", "You read historical Swedish newspapers accurately.", content, READ_TOOL, max_tokens=8000)
    stories = []
    for i, s in enumerate(res.get("stories", []), 1):
        s["id"] = f"p{n}-{i}"
        s["page"] = n
        ph = s.get("photo")
        if ph and ph.get("tile") in regions:  # tile % → page %
            tx, ty, tw, th = regions[ph["tile"]]
            box = (tx + ph["x"] * tw / 100, ty + ph["y"] * th / 100, ph["w"] * tw / 100, ph["h"] * th / 100)
            box = tuple(round(max(0.0, min(100.0, v)), 2) for v in box)
            s["photo"] = {"region": box, "description": ph.get("description", "")} if box[2] > 2 and box[3] > 2 else None
        else:
            s["photo"] = None
        stories.append(s)
    run.note(f"read p{n}: {len(stories)} items, {sum(1 for s in stories if s['photo'])} with photo")
    return stories


def check_compose(res: dict, by_id: dict) -> list[str]:
    errs = []
    posts = res.get("posts", [])
    if len(posts) != 5:
        errs.append(f"need exactly 5 posts, got {len(posts)}")
    for p in posts + res.get("other_news", []):
        if p.get("story_id") not in by_id:
            errs.append(f"unknown story_id {p.get('story_id')!r}")
    if len(posts) == 5 and posts[4].get("story_id") in by_id:
        s = by_id[posts[4]["story_id"]]
        if not (s.get("is_lead_editorial") or s.get("section") == "editorial"):
            errs.append("post #5 must be the lead editorial")
    photo_ids = [i for i, s in by_id.items() if s.get("photo") and s.get("section") != "ad"]
    if photo_ids and posts and posts[0].get("story_id") in by_id and not by_id[posts[0]["story_id"]].get("photo"):
        errs.append("post #1 must be the story with the main photo (stories with photos: " + ", ".join(photo_ids) + ")")
    for p in posts:
        if not build.WIKI.fullmatch(p.get("hindsight", {}).get("wiki", "")):
            errs.append(f"{p.get('story_id')}: wiki must be https://en.wikipedia.org/wiki/<Article>")
    return errs


def step_compose(run: Run, stories: list[dict], kinds: dict) -> dict:
    by_id = {s["id"]: s for s in stories}
    slim = [{k: s.get(k) for k in ("id", "page", "headline_sv", "summary_en", "quote", "section", "is_lead_editorial",
                                    "prominence", "position")} | {"page_kind": kinds.get(s["page"]),
                                                                  "has_photo": bool(s.get("photo"))} for s in stories]
    prompt = (f"Write the edition for Svenska Dagbladet, {run.date}, from these candidate items:\n\n"
              + json.dumps(slim, ensure_ascii=False, indent=0))
    errs: list[str] = []
    for attempt in (1, 2):
        msg = prompt if not errs else prompt + "\n\nYour previous answer broke these rules, fix them:\n- " + "\n- ".join(errs)
        res = run.claude.call(f"3-compose-{attempt}", RULES, [text(msg)], COMPOSE_TOOL, max_tokens=4000)
        errs = check_compose(res, by_id)
        if not errs:
            return res
        run.note(f"compose attempt {attempt}: {errs}")
    raise RuntimeError(f"compose failed: {errs}")


def step_photos(run: Run, issue: kb.Issue, story: dict, slug: str) -> dict | None:
    """Rough box from the read step → close-up with margin → Claude gives a tight box and checks it
    is a real picture of this story → final crop. Returns None if the picture doesn't pass."""
    ph = story.get("photo")
    if not ph:
        return None
    page = next(p for p in issue.pages if p.n == story["page"])
    x, y, w, h = ph["region"]
    mx, my = max(2.0, w * 0.3), max(2.0, h * 0.3)  # margin so the whole picture is inside
    ex, ey = max(0.0, x - mx), max(0.0, y - my)
    ew, eh = min(100.0 - ex, w + 2 * mx), min(100.0 - ey, h + 2 * my)
    wide = (round(ex, 2), round(ey, 2), round(ew, 2), round(eh, 2))
    close = issue.image(page, kb.pct(wide), kb.fit(page, wide, 1400))
    (run.work / f"photo-{slug}-wide.jpg").write_bytes(close)
    v = run.claude.call(
        f"5-photo-{slug}", "You crop pictures out of scanned newspaper pages precisely.",
        [text(f"Story: {story['headline_sv']} — {story['summary_en']}\n"
              f"Expected picture: {ph.get('description', '')}\n"
              "Give the tight box of that one picture in this close-up: include the picture itself only, not its caption, "
              "headlines, body text or neighbouring pictures."), image(close)],
        PHOTO_TOOL, max_tokens=600)
    run.photo_checks.append({"slug": slug, "story_id": story["id"], **v})
    if not (v.get("is_photo") and v.get("matches_story")) or v.get("w", 0) < 5 or v.get("h", 0) < 5:
        run.note(f"photo {slug}: rejected ({v.get('reason')})")
        return None
    bx, by = max(0.0, v["x"]), max(0.0, v["y"])
    bw, bh = min(100.0 - bx, v["w"]), min(100.0 - by, v["h"])
    box = (round(ex + bx * ew / 100, 3), round(ey + by * eh / 100, 3), round(bw * ew / 100, 3), round(bh * eh / 100, 3))
    px_w = page.width * box[2] / 100 if page.width else 700
    raw = issue.image(page, kb.pct(box), f"{int(min(700, px_w))},")  # never upscale
    (run.out / "img").mkdir(parents=True, exist_ok=True)
    (run.out / "img" / f"{slug}.jpg").write_bytes(to_jpeg(raw))
    return {"file": f"img/{slug}.jpg", "alt": ph.get("description") or story["headline_sv"]}


def optional(run: Run, what: str, fn, *args, default=None):
    """Run an enrichment step (photo, hindsight, one page). Any failure, including API errors or the
    token budget, leaves that piece out and is logged. Only essential steps may stop the run."""
    try:
        return fn(*args)
    except Exception as e:  # noqa: BLE001 — deliberately broad: enrichment must never fail the edition
        msg = f"{type(e).__name__}: {e}"[:300]
        run.note(f"{what}: left out ({msg})")
        run.skipped.append({"what": what, "error": msg})
        return default


def step_guard(run: Run, post: dict, story: dict) -> dict:
    """Keep the Hindsight claim if the linked article states it (verbatim quote). Otherwise take one
    rewrite written from the article, again only with a verbatim quote. Otherwise drop it."""
    h = post.get("hindsight") or {}
    result = {"story_id": post["story_id"], "claim": h.get("text"), "wiki": h.get("wiki"), "kept": False, "rewritten": False}
    try:
        article = wiki_extract(h.get("wiki", ""))
    except Exception as e:  # network trouble → drop, don't fail the edition
        article, result["error"] = "", str(e)[:200]
    if not article:
        result["reason"] = "article not found"
        return result
    article = article[:60_000]
    v = run.claude.call(
        f"4-guard-{post['story_id']}",
        "You check facts strictly against a source text. Support means the text states the claim; related "
        "information is not enough. Hindsight means something that happened AFTER the newspaper date; earlier history "
        "does not count. Quotes must be copied character for character from the article.",
        [text(f"Newspaper date: {run.date}\nStory: {story['headline_sv']} — {story['summary_en']}\n\n"
              f"Claim: {h['text']}\n\nArticle ({h['wiki']}):\n{article}")],
        GUARD_TOOL, max_tokens=800)

    def found(q):
        return bool(q) and norm(q)[:200] in norm(article)

    paper_year = int(run.date[:4])

    def later(year):  # Hindsight is what happened after the paper; 1527 is not hindsight for 1926
        return isinstance(year, int) and year >= paper_year

    result.update(supported=v.get("supported"), quote=v.get("quote"), reason=v.get("reason"), claim_year=v.get("claim_year"))
    if v.get("supported") and found(v.get("quote")) and later(v.get("claim_year")):
        result.update(kept=True, text=h["text"])
        return result
    if v.get("supported") and not later(v.get("claim_year")):
        result["reason"] = f"before the paper's date ({v.get('claim_year')})"
    rw = v.get("rewrite") or {}
    if rw.get("text") and found(rw.get("quote")) and later(rw.get("year")):
        result.update(kept=True, rewritten=True, text=rw["text"].strip(), quote=rw["quote"], year=rw.get("year"))
    else:
        result["rewrite_rejected"] = rw or None
    return result


# ---------------------------------------------------------------- main
def generate(date: str, model: str, tiles: str = "2x3", force: bool = False) -> Path:
    run = Run(date, model, tiles)
    path = run.out / "edition.json"
    if path.exists() and not force:
        raise SystemExit(f"{path} exists (use --force to regenerate)")

    issue = kb.find_issue(date)
    run.note(f"issue {issue.dark} nr {issue.issue_nr}, {len(issue.pages)} pages, viewer id {issue.tidningar_id}")

    m = step_map(run, issue)
    kinds = {p["n"]: p["kind"] for p in m["pages"]}
    stories = [s for n in m["read"] for s in optional(run, f"read page {n}", step_read, run, issue, n, kinds.get(n, "?"), default=[])]
    if not stories:
        raise RuntimeError("no page could be read")
    (run.work / "stories.json").write_text(json.dumps(stories, ensure_ascii=False, indent=1))

    comp = step_compose(run, stories, kinds)
    by_id = {s["id"]: s for s in stories}

    if run.out.exists() and force:
        for f in (run.out / "img").glob("*.jpg"):
            f.unlink()
    run.out.mkdir(parents=True, exist_ok=True)

    front = next((n for n, k in kinds.items() if k == "news_front"), None)
    posts, guard = [], []
    for i, p in enumerate(comp["posts"]):
        s = by_id[p["story_id"]]
        g = optional(run, f"hindsight post{i + 1}", step_guard, run, p, s,
                     default={"story_id": p["story_id"], "kept": False, "rewritten": False, "reason": "check failed"})
        guard.append(g)
        post = {
            "id": re.sub(r"[^a-z0-9]+", "-", p["story_id"].lower()),
            "headline": p["headline"].strip(),
            "dateline": "Editorial" if i == 4 else p["dateline"].strip(),
            "text": p["text"].strip(),
            "photo": optional(run, f"photo post{i + 1}", step_photos, run, issue, s, f"post{i + 1}"),
            "hindsight": {"text": g["text"], "wiki": p["hindsight"]["wiki"]} if g["kept"] else None,
            "page": s["page"],
            "position": "editorial" if i == 4 else s.get("position", ""),
            "hot": bool(i < 3 and s["page"] == front),
        }
        posts.append({k: v for k, v in post.items() if v is not None})
        status = "rewritten from article" if g["rewritten"] else "kept" if g["kept"] else f"DROPPED ({g.get('reason')})"
        run.note(f"post {i + 1}: {post['headline']} | photo {'yes' if post['photo'] else 'no'} | hindsight {status}")

    lead = posts[0].get("photo")  # None if #1's picture failed the photo check
    other = [{"lead": o["lead"].strip(), "text": o["text"].strip(), "page": by_id[o["story_id"]]["page"]} for o in comp["other_news"]]
    edition = {
        "date": date,
        "paper": {"name": "Svenska Dagbladet", "issue_nr": issue.issue_nr, "price": m.get("price"),
                  "tidningar_id": issue.tidningar_id, "dark_id": issue.dark},
        "lead_photo": lead,
        "lead_page": posts[0]["page"],
        "posts": posts,
        "other_news": {"page": other[0]["page"] if other else posts[0]["page"], "items": other},
        "tomorrow": "",
        "meta": {
            "source": "generated",
            "generated_at": dt.datetime.now(ZoneInfo("Europe/Stockholm")).isoformat(timespec="seconds"),
            "model": model, "tiles": tiles, "pages_read": m["read"],
            "tokens": {"input": run.claude.input_tokens, "output": run.claude.output_tokens, "by_step": run.claude.usage},
            "guard": guard, "photo_checks": run.photo_checks, "skipped": run.skipped, "notes": run.notes,
        },
    }
    edition = {k: v for k, v in edition.items() if v is not None}
    path.write_text(json.dumps(edition, ensure_ascii=False, indent=2) + "\n")
    build.Edition(path)  # validate (5 posts, editorial last, photos exist, wiki links)
    run.note(f"wrote {path} — tokens in {run.claude.input_tokens:,} / out {run.claude.output_tokens:,}")
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("date", nargs="?")
    ap.add_argument("--model", default="claude-sonnet-5-5")
    ap.add_argument("--tiles", default="2x3")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    today = dt.datetime.now(ZoneInfo("Europe/Stockholm")).date()
    date = a.date or today.replace(year=today.year - 100).isoformat()
    if (ROOT / "editions" / date / "edition.json").exists() and not a.force:
        print(f"EXISTS: edition for {date} already there, nothing to do")
        sys.exit(EXIT_EXISTS)
    try:
        generate(date, a.model, a.tiles, a.force)
    except kb.Locked as e:
        print(f"LOCKED: {e}")
        sys.exit(EXIT_LOCKED)
    except kb.NotFound as e:
        print(f"NO ISSUE: {e}")
        sys.exit(EXIT_NO_ISSUE)


if __name__ == "__main__":
    main()
