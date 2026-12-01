"""Run the whole generator with KB, Wikipedia and Claude faked. No network, no API key.

python tests/test_offline.py
"""
import io
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
os.environ.setdefault("ANTHROPIC_API_KEY", "test")

from PIL import Image  # noqa: E402

import claude_api  # noqa: E402
import generate  # noqa: E402
import kb  # noqa: E402

DATE = "1999-01-02"  # fake date so we never touch a real edition
DARK = "dark-99999"
TID = "r1abc2def3ghi4j"
FILES = [f"bib13434192_19990102_11632_301_{n:04d}.jp2" for n in range(1, 7)]
ARTICLE = "Astrid of Sweden was Queen of the Belgians. She was killed in a car accident in 1935, aged 29."


def jpeg(w=400, h=300):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (200, 190, 170)).save(buf, "JPEG")
    return buf.getvalue()


calls = []
FAIL = {"photo": False, "guard": False, "page5": False}


def fake_get(url, accept=None, tries=3, timeout=60):
    calls.append(url)
    if "tidningar.kb.se/search" in url:
        return "text/html", f'<script>window.__NUXT__={{hits:[{{id:"{TID}",pkg:"{DARK}"}}, {{pkg:"dark-11111"}}]}}</script>'.encode()
    if url.startswith(f"https://tidningar.kb.se/{TID}/"):
        return "text/html", f"viewer {DARK}".encode()
    if url.startswith("https://tidningar.kb.se/"):
        return "text/html", b"other"
    if url == "https://data.kb.se/dark-11111.jsonld":
        return "application/ld+json", b'{"hasPart": ["bib99999999_19990102_1_1_0001.jp2"]}'
    if url == f"https://data.kb.se/{DARK}.jsonld":
        return "application/ld+json", json.dumps({"hasPart": FILES + [f.replace(".jp2", "_alto.xml") for f in FILES]}).encode()
    if url.endswith("/info.json"):
        return "application/json", b'{"width": 5360, "height": 7495}'
    if "/iiif/3/" in url:
        if FAIL["photo"] and "pct:" in url and "!1600" not in url and "!1400" not in url and "!" not in url.rsplit("/", 3)[-3]:
            raise RuntimeError(f"HTTP 400 for {url}")  # final photo crop rejected by KB
        return "image/jpeg", jpeg()
    if "wikipedia.org/w/api.php" in url:
        if "Astrid" in url:
            return "application/json", json.dumps({"query": {"pages": [{"title": "Astrid", "extract": ARTICLE}]}}).encode()
        return "application/json", json.dumps({"query": {"pages": [{"title": "X", "extract": "Unrelated text about other things."}]}}).encode()
    raise AssertionError(f"unexpected url {url}")


def story(h, sec, prom, pos, editorial=False, photo=None):
    return {"headline_sv": h, "summary_en": f"{h} summary.", "quote": None, "section": sec,
            "is_lead_editorial": editorial, "prominence": prom, "position": pos, "photo": photo}


compose_attempts = []


def fake_call(self, step, system, content, tool, max_tokens=8000, model=None):
    self.usage.append({"step": step, "model": self.model, "input_tokens": 1000, "output_tokens": 100})
    if self.log:
        self.log(step, {"tool": tool["name"]}, {"ok": True})
    if step == "1-map":
        n_img = sum(1 for c in content if c["type"] == "image")
        assert n_img == 6, n_img
        return {"pages": [{"n": 1, "kind": "ads"}, {"n": 3, "kind": "news_front"}, {"n": 4, "kind": "editorial"},
                          {"n": 5, "kind": "local"}], "read": [3, 4, 99, 3, 5], "price": "15 öre"}
    if step.startswith("2-read-p03"):
        assert sum(1 for c in content if c["type"] == "image") == 6
        return {"stories": [
            story("Prinsessan Astrid", "news", 5, "centre", photo={"tile": "r2c1", "x": 10, "y": 10, "w": 50, "h": 60, "description": "Portrait of Princess Astrid"}),
            story("Kometer", "science", 3, "top"),
            story("Hastighet", "local", 4, "top", photo={"tile": "r1c2", "x": 20, "y": 20, "w": 30, "h": 30, "description": "Some other man"}),
            story("Tiny logo", "ad", 1, "bottom", photo={"tile": "r3c2", "x": 0, "y": 0, "w": 1, "h": 1, "description": "logo"}),
        ]}
    if step.startswith("2-read-p04"):
        return {"stories": [story("Den 2 jan.", "editorial", 5, "top", editorial=True), story("Läkerol", "ad", 2, "bottom")]}
    if step.startswith("2-read-p05") and FAIL["page5"]:
        raise RuntimeError("API 529: overloaded")
    if step.startswith("2-read-p05"):
        return {"stories": [story("Slagsmål", "local", 2, "top"), story("Bröllop", "society", 2, "bottom")]}
    if step.startswith("3-compose"):
        compose_attempts.append(step)
        posts = [
            {"story_id": "p3-2", "headline": "☄️ Comets", "dateline": "Science", "text": "☄️ Two comets.",
             "hindsight": {"text": "Later found 67P.", "wiki": "https://en.wikipedia.org/wiki/67P"}},
            {"story_id": "p3-1", "headline": "👑 Astrid", "dateline": "Brussels", "text": "👑 Wedding.",
             "hindsight": {"text": "Killed in a car crash in 1935, aged 29.", "wiki": "https://en.wikipedia.org/wiki/Astrid_of_Sweden"}},
            {"story_id": "p3-3", "headline": "🚕 Speed", "dateline": "Stockholm", "text": "🚕 30 km/h.",
             "hindsight": {"text": "Vision Zero.", "wiki": "https://en.wikipedia.org/wiki/Vision_Zero"}},
            {"story_id": "p4-2", "headline": "🍬 Läkerol", "dateline": "Ads", "text": "🍬 Clergy endorse Läkerol.",
             "hindsight": {"text": "Still sold.", "wiki": "javascript:alert(1)"}},
            {"story_id": "p4-1", "headline": "💸 Editorial", "dateline": "Opinion", "text": "💸 Dilettantism.",
             "hindsight": {"text": "Gold parity.", "wiki": "https://en.wikipedia.org/wiki/Gold_standard"}},
        ]
        if len(compose_attempts) == 1:  # first answer breaks rules: #1 has no photo, bad wiki
            return {"posts": posts, "other_news": [{"story_id": "p5-1", "lead": "Brawl.", "text": "Sabres."},
                                                    {"story_id": "nope", "lead": "X.", "text": "y"},
                                                    {"story_id": "p5-2", "lead": "Wedding.", "text": "Dinner for 90."}]}
        posts[0], posts[1] = posts[1], posts[0]
        posts[3]["hindsight"]["wiki"] = "https://en.wikipedia.org/wiki/L%C3%A4kerol"
        return {"posts": posts, "other_news": [{"story_id": "p5-1", "lead": "Brawl.", "text": "Sabres."},
                                                {"story_id": "p4-2", "lead": "Clergy endorse Läkerol.", "text": "Twenty leaders."},
                                                {"story_id": "p5-2", "lead": "Wedding.", "text": "Dinner for 90."}]}
    if step.startswith("5-photo"):
        assert sum(1 for c in content if c["type"] == "image") == 1
        if "Hastighet" in content[0]["text"]:  # picture belongs to another story → rejected
            return {"is_photo": True, "matches_story": False, "x": 0, "y": 0, "w": 50, "h": 50, "reason": "other person"}
        return {"is_photo": True, "matches_story": True, "x": 20, "y": 15, "w": 60, "h": 70, "reason": "portrait"}
    if step.startswith("4-guard") and FAIL["guard"]:
        raise RuntimeError("API 500: internal error")
    if step.startswith("4-guard"):
        claim = content[0]["text"].split("Claim: ", 1)[1].split("\n")[0]
        assert "Newspaper date: 1999-01-02" in content[0]["text"]
        if "car crash" in claim:
            return {"supported": True, "quote": "She was killed in a car accident in 1935, aged 29.", "reason": "states it",
                    "claim_year": 2005, "rewrite": None}  # fake paper date is 1999
        if "67P" in claim:  # fake support quote → rejected, but the rewrite quotes the article verbatim → kept
            return {"supported": True, "quote": "Comas Solà discovered 67P.", "reason": "made up", "claim_year": 1969,
                    "rewrite": {"text": "Rewritten fact.", "quote": "Unrelated text about other things.", "year": 2001}}
        if "Vision Zero" in claim:  # rewrite with an invented quote → dropped
            return {"supported": False, "quote": "", "reason": "not stated", "claim_year": 1997,
                    "rewrite": {"text": "Bad.", "quote": "Not in the article.", "year": 2000}}
        if "Gold parity" in claim:  # supported but BEFORE the paper's date; rewrite also too early → dropped
            return {"supported": True, "quote": "Unrelated text about other things.", "reason": "states it", "claim_year": 1527,
                    "rewrite": {"text": "Dissolved.", "quote": "Unrelated text about other things.", "year": 1527}}
        return {"supported": False, "quote": "", "reason": "not stated", "claim_year": 2000, "rewrite": None}
    raise AssertionError(step)


def main():
    kb.get = fake_get
    claude_api.Claude.call = fake_call
    out = ROOT / "editions" / DATE
    work = ROOT / "work" / DATE
    for d in (out, work):
        shutil.rmtree(d, ignore_errors=True)
    try:
        # tile maths
        t = kb.tiles(2, 3)
        assert len(t) == 6 and all(0 <= x and x + w <= 100.001 and 0 <= y and y + h <= 100.001 for _, (x, y, w, h) in t), t

        path = generate.generate(DATE, "fake-model")
        e = json.loads(path.read_text())
        posts = e["posts"]
        assert e["paper"] == {"name": "Svenska Dagbladet", "issue_nr": 301, "price": "15 öre", "tidningar_id": TID, "dark_id": DARK}
        assert len(compose_attempts) == 2, compose_attempts
        assert posts[0]["headline"].startswith("👑") and posts[0]["photo"]["file"] == "img/post1.jpg"
        assert e["lead_photo"]["file"] == "img/post1.jpg"
        assert (out / "img" / "post1.jpg").exists()
        assert posts[4]["dateline"] == "Editorial" and posts[4]["position"] == "editorial"
        kept = [p["id"] for p in posts if "hindsight" in p]
        assert kept == ["p3-1", "p3-2"], kept  # supported+quoted, and one valid rewrite; invented quotes dropped
        assert posts[1]["hindsight"]["text"] == "Rewritten fact."
        assert posts[0]["hindsight"]["text"] == "Killed in a car crash in 1935, aged 29."
        assert [g["rewritten"] for g in e["meta"]["guard"]] == [False, True, False, False, False]
        assert "photo" not in posts[2], "photo of another story must be rejected"
        checks = e["meta"]["photo_checks"]
        assert [c["slug"] for c in checks] == ["post1", "post3"], checks
        # final crop = close-up box mapped back to the page: rough (x,y,w,h) -> margin -> tight box
        crop = [u for u in calls if "pct:" in u and u.endswith(",/0/default.jpg") and "!1400" not in u]
        assert len(crop) == 1, crop
        assert posts[0]["hot"] and not posts[4]["hot"]
        assert e["meta"]["pages_read"] == [3, 4, 5]
        assert e["meta"]["tokens"]["input"] == 1000 * len(e["meta"]["tokens"]["by_step"])
        assert all("Referer" for _ in calls)
        assert not any("/iiif/3/" in u and "/full/max/" in u for u in calls), "never fetch full-size pages"
        photo_req = [u for u in calls if "pct:" in u and u.endswith(",/0/default.jpg")]
        assert photo_req and all(int(u.rsplit("/", 3)[-3].rstrip(",")) <= 700 for u in photo_req), photo_req
        g5 = e["meta"]["guard"][4]
        assert not g5["kept"] and "before the paper" in g5["reason"], g5
        print("guard:", [(g["story_id"], g["kept"], g.get("reason")) for g in e["meta"]["guard"]])

        # renders with the real site builder
        import build
        build.main()
        html = (ROOT / "_site" / DATE / "index.html").read_text()
        assert "Astrid" in html and "👑" not in html and f"tidningar.kb.se/{TID}/part/1/page/3" in html and "javascript:" not in html
        print("OK: offline pipeline + render")

        # enrichment failures must not fail the edition
        shutil.rmtree(out, ignore_errors=True)
        compose_attempts.clear()
        FAIL.update(photo=True, guard=True, page5=False)
        e = json.loads(generate.generate(DATE, "fake-model", force=True).read_text())
        assert not any("photo" in p for p in e["posts"]) and "lead_photo" not in e
        assert not any("hindsight" in p for p in e["posts"])
        assert len(e["meta"]["skipped"]) == 6, e["meta"]["skipped"]  # 1 photo + 5 hindsight
        print("OK: photo + hindsight failures → edition without them")
    finally:
        shutil.rmtree(out, ignore_errors=True)
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
