#!/usr/bin/env python3
"""
Builds docs/index.html: a styled, easy-to-read page of the bills the watcher found.

Runs right after scan.py in the GitHub Action. It:
  1. Merges today's data/latest.json into data/bills_all.json, a running list of
     every bill seen (keyed by bill_id), so the page shows current state, not just today.
  2. Puts each bill in a category and gives it a severity using simple keyword rules.
     No AI is involved, and the page says so.
  3. Writes one self-contained file, docs/index.html, in Marrick colors. The logo and
     font in page_assets/ are embedded in the file; nothing loads from other websites.
  4. If scan.py wrote data/report.md (the GitHub issue), rewrites it with New and Changed
     sections, a link to the page, and a ready-to-send plain-text email.

Usage:  python build_page.py [older_latest.json ...]
Extra files are merged first. That was used once to load the earlier scan runs.

Standard library only. It never reads or needs the API key.
Bill data from LegiScan is licensed CC BY 4.0, so the page credits LegiScan.
"""
import base64
import datetime
import html
import json
import re
import sys
from pathlib import Path

from scan import RELEVANT_TERMS  # one shared list of "this looks relevant" words

DATA = Path("data")
LATEST_FILE = DATA / "latest.json"
ALL_FILE = DATA / "bills_all.json"
DOCS = Path("docs")
PAGE_FILE = DOCS / "index.html"
REPORT_FILE = DATA / "report.md"
ASSETS = Path("page_assets")  # Marrick logo and Montserrat font, embedded into the page
PAGE_URL = "https://mackenziegwinn.github.io/legiscan-watch/"

# ---------------------------------------------------------------------------
# Settings you can change
# ---------------------------------------------------------------------------
HIGH_LIVE_DAYS = 120    # High-topic bill counts as High if its last action was this recent
HIGH_PASSED_DAYS = 90   # Any relevant bill Enrolled/Passed this recently counts as High
STALE_DAYS = 90         # Hide a bill (unless High) if the scan has seen no change in this long
FORGET_DAYS = 400       # Remove a bill from data/bills_all.json after this long with no change
MAX_WORDS = 25          # Longest "What it does" text before it gets cut
TOP_N = 6               # How many bills go in "Look at these first"
DEFAULT_RANGE = "all"    # Date filter the page opens with: "7", "30", "90", "year" or "all"
DATE_RANGES = [("7", "Last 7 days"), ("30", "Last 30 days"), ("90", "Last 90 days"),
               ("year", "This year"), ("all", "All dates")]
STATUS_ORDER = ["Prefiled", "Introduced", "Engrossed", "Enrolled", "Passed", "Vetoed", "Failed/Dead"]

# Categories in page order: (key, heading, how it could affect the business,
#   words in the search query that point here, words in the title/description that point here)
CATEGORIES = [
    ("past_medical", "Past medical expense limits",
     "Could limit recoverable medical amounts and push awards toward amounts paid.",
     ["past medical expenses"],
     ["medical expense", "past medical", "amounts paid", "amount paid", "amount actually paid",
      "reasonable value", "phantom damages", "billed amount", "recoverable medical",
      "medical damages"]),
    ("lop", "LOP / factoring discoverability",
     "Could expose LOP arrangements, referral sources and factoring prices in litigation.",
     ["letter of protection", "personal injury"],
     ["letter of protection", "letters of protection"]),
    ("financing", "Financing disclosure / licensing",
     "Could add licensing or disclosure duties if medical factoring is covered. "
     "Check for a factoring carveout.",
     ["medical factoring", "litigation financing", "litigation funding",
      "third-party litigation", "commercial financing"],
     ["factoring", "litigation financ", "litigation fund", "commercial financing",
      "third-party funding", "third party funding", "third-party litigation", "third party litigation",
      "financing transparency", "business financ", "financing agreement"]),
    ("billing", "Provider billing rules",
     "Could change how and when providers must bill, affecting LOP-based treatment.",
     ["lien"],
     ["medical lien", "provider lien", "hospital lien", "health care lien", "balance bill",
      "medical debt", "medical billing"]),
    ("tort", "Collateral source / tort reform",
     "Related tort reform that could reduce case values.",
     ["collateral source", "phantom damages"],
     ["collateral source", "tort", "damages", "civil procedure", "civil practice",
      "civil action", "civil remed", "personal injury", "wrongful death", "noneconomic",
      "admissib"]),
    ("fault", "Comparative fault",
     "Could change how fault is shared, which can reduce or bar a patient's recovery.",
     [],
     ["comparative fault", "comparative negligence", "contributory negligence",
      "determinations of fault", "apportionment of fault"]),
    ("other", "Other / needs review",
     "Matched a search, but the summary does not say how. Worth a quick look.",
     [], []),
]
HIGH_TOPICS = {"past_medical", "lop", "financing"}
TORT_SPECIFIC = ["collateral source", "phantom damages"]

# Bills whose title/description contains one of these are hidden as likely noise,
# UNLESS they also contain a STRONG_TERMS word. Add or remove words freely (lowercase).
EXCLUDE_TERMS = [
    "health plan", "single-payer", "single payer", "medicare for all", "universal health",
    "publicly financed health", "health care for residents",
    "crime victim", "victims of criminal", "victim amendments", "sexual offense",
    "relief of ", "relief/", "appropriation", "budget", "finance bill",
    "claims against the government", "suits against the government",
    "eminent domain", "death penalty", "lethal injection", "workers' compensation",
    "organic reduction", "terramation", "funeral", "compensation fund",
    "abused and neglected child", "administrative procedure", "rental car",
    "criminal and juvenile", "grand jury", "early childhood", "children, youth",
    "children and families", "department of development", "tariff act", "los angeles river",
]
STRONG_TERMS = [
    "letter of protection", "factoring", "litigation financ", "litigation fund",
    "medical expense", "past medical", "collateral source", "phantom damages",
    "medical lien", "provider lien", "hospital lien",
]

STATUS_LIVE = {0, 1, 2, 3, 4}
STATUS_DEAD = {5, 6}
STATUS_RANK = {4: 5, 3: 4, 2: 3, 1: 2, 0: 1}

STATE_NAMES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan",
    "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey",
    "NM": "New Mexico", "NY": "New York", "NC": "North Carolina", "ND": "North Dakota",
    "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "PR": "Puerto Rico",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee",
    "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming", "US": "Federal (Congress)",
}

ATTRIBUTION = "Bill data from LegiScan (https://legiscan.com), CC BY 4.0"
TODAY = datetime.datetime.now(datetime.timezone.utc).date()


# ---------------------------------------------------------------------------
# Running store
# ---------------------------------------------------------------------------
def load_json(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def merge(store, latest):
    """Fold one latest.json into the store. Newer runs win; first_seen is kept.
    For bills we already had, note what changed (status, latest action, wording)."""
    run = latest.get("run_date") or TODAY.isoformat()
    for rec in latest.get("new_or_changed") or []:
        bill_id = str(rec.get("bill_id"))
        old = store.get(bill_id)
        if old and old.get("last_changed", "") > run:
            continue
        new = dict(rec)
        if old and old.get("change_hash") == rec.get("change_hash"):
            new["changes"] = old.get("changes", [])  # same version seen again (a re-run)
        elif old:
            new["changes"] = describe_changes(old, rec)
        elif rec.get("reason") == "changed":
            new["changes"] = ["Updated on LegiScan (earlier details were not saved)"]
        else:
            new["changes"] = []
        if old and not new.get("introduced_date") and old.get("introduced_date"):
            new["introduced_date"] = old["introduced_date"]
        new["first_seen"] = old.get("first_seen", run) if old else run
        new["last_changed"] = run
        store[bill_id] = new


def describe_changes(old, new):
    out = []
    if old.get("status") != new.get("status"):
        out.append(f"Status {old.get('status')} → {new.get('status')}")
    if new.get("last_action") and (old.get("last_action"), old.get("last_action_date")) != \
            (new.get("last_action"), new.get("last_action_date")):
        out.append(f"New action {nice_date(new.get('last_action_date'))}: "
                   f"{shorten(' '.join(str(new['last_action']).split()), 12)}")
    if (old.get("title"), old.get("description")) != (new.get("title"), new.get("description")):
        out.append("Title or summary reworded")
    return out or ["Details updated on LegiScan (text, votes or sponsors)"]


def merge_introduced(store, latest):
    """Add introduced dates that scan.py looked up with spare calls (not a change)."""
    for item in latest.get("introduced_dates") or []:
        rec = store.get(str(item.get("bill_id")))
        if rec is not None and not rec.get("introduced_date"):
            rec["introduced_date"] = item.get("introduced_date") or ""  # "" = looked up, none found


def forget_old(store):
    for bill_id in list(store):
        if days_since(store[bill_id].get("last_changed")) > FORGET_DAYS:
            del store[bill_id]


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------
def parse_date(value):
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def days_since(value):
    day = parse_date(value)
    return (TODAY - day).days if day else 10_000


def text_of(rec):
    return f"{rec.get('title') or ''} {rec.get('description') or ''}".lower()


def has_any(text, terms):
    return any(term in text for term in terms)


def classify(rec):
    """Return (category_key, severity, hidden_reason or None)."""
    text = text_of(rec)
    queries = " ".join(rec.get("matched_queries") or []).lower()
    status = rec.get("status_code")
    dead = status in STATUS_DEAD
    cat_terms = [t for c in CATEGORIES for t in c[4]]
    relevant = has_any(text, RELEVANT_TERMS) or has_any(text, cat_terms)

    if has_any(text, EXCLUDE_TERMS) and not has_any(text, STRONG_TERMS):
        return "other", "Low", "Likely noise: matched the exclude list"

    # Pick a category in three passes: specific words in the title/description first,
    # then which search query found the bill, then broad tort words as a last resort.
    category = "other"
    if relevant:
        passes = [
            lambda c: has_any(text, [t for t in c[4] if c[0] != "tort" or t in TORT_SPECIFIC]),
            lambda c: has_any(queries, c[3]),
            lambda c: has_any(text, c[4]),
        ]
        category = next((c[0] for test in passes for c in CATEGORIES if test(c)), "other")

    if dead or category == "other":
        severity = "Low"
    elif category in HIGH_TOPICS and status in STATUS_LIVE and \
            days_since(rec.get("last_action_date") or rec.get("status_date")) <= HIGH_LIVE_DAYS:
        severity = "High"
    elif status in (3, 4) and days_since(rec.get("status_date")) <= HIGH_PASSED_DAYS:
        severity = "High"
    else:
        severity = "Medium"

    if dead and category not in HIGH_TOPICS:
        return category, severity, "Died, lower-priority topic"
    if severity != "High" and days_since(rec.get("last_changed")) > STALE_DAYS:
        return category, severity, f"No change seen in {STALE_DAYS}+ days"
    return category, severity, None


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------
ABBREVIATIONS = {"u.s", "sec", "no", "st", "mr", "mrs", "ms", "dr", "inc", "co", "ch",
                 "art", "gen", "stat", "rev", "jr", "vs", "v"}


def first_sentence(text):
    for match in re.finditer(r"\.\s+(?=[A-Z(\"])", text):
        before = text[:match.start()].split()
        last = before[-1].lower().rstrip(".") if before else ""
        if last in ABBREVIATIONS or len(last) == 1:
            continue
        return text[:match.start() + 1]
    return text


def shorten(text, max_words=MAX_WORDS):
    words = text.split()
    if len(words) <= max_words:
        return text
    return " ".join(words[:max_words]).rstrip(",;:-") + "…"


def headline(rec):
    """Short 'what it does' line from the description (or title)."""
    title = " ".join(str(rec.get("title") or "").split())
    text = " ".join(str(rec.get("description") or "").split()) or title
    text = re.sub(r"\s*\((?:Formerly|See)[^)]*\)?", "", text)       # Iowa cross-references
    text = re.sub(r"\s*\([A-Z0-9 .,+\-/$]{6,}\)", "", text)        # "(EN SEE FISC NOTE ...)"
    if "--" in text:                                                # "COURTS -- EVIDENCE - Repeals..."
        text = text.split("--")[-1].strip()
        if " - " in text:
            text = text.split(" - ", 1)[1]
    so_as_to = re.search(r"\bso as to\s+(.*)", text, re.I)           # "An Act to amend ... so as to X"
    if so_as_to:
        text = so_as_to.group(1)
    text = re.sub(r"^(?:a bill for an act|an act|a bill)\s+(?=relating to\b)", "", text, flags=re.I)
    text = re.split(r";\s+(?:and\s+)?by\s+(?:adding|amending)\b", text, flags=re.I)[0]
    sentence = first_sentence(text).strip()
    # Long lists of code sections ("To amend sections 9.15, 313.12, ...") read badly: use the title.
    if len(re.findall(r"\d", sentence)) > 12 or len(sentence) < 12:
        sentence = title or sentence
    if sentence.isupper():
        sentence = sentence.capitalize()
    sentence = sentence[:1].upper() + sentence[1:]
    return shorten(sentence)


def nice_date(value):
    day = parse_date(value)
    return f"{day:%b} {day.day}, {day.year}" if day else ""


def safe_url(url):
    url = str(url or "")
    return url if re.match(r"^https?://", url) else ""


def bill_sort_key(rec):
    state = rec.get("state") or ""
    federal = state == "US"
    name = STATE_NAMES.get(state, state)
    number = rec.get("bill_number") or ""
    parts = [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", number)]
    last = parse_date(rec.get("last_action_date") or rec.get("status_date"))
    newest_first = -last.toordinal() if last else 0
    return (federal, name, newest_first, [(isinstance(p, int), p) for p in parts])


def status_class(rec):
    code = rec.get("status_code")
    if code in STATUS_DEAD:
        return "st-dead"
    if code in (3, 4):
        return "st-passed"
    if code == 2:
        return "st-engrossed"
    return "st-live"


def mountain_now():
    now = datetime.datetime.now(datetime.timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        local = now.astimezone(ZoneInfo("America/Denver"))
        return f"{local:%b} {local.day}, {local.year}, {local:%I:%M %p}".replace(" 0", " ") + \
               f" {local.tzname()}"
    except Exception:  # noqa: BLE001  (no time zone data: fall back to UTC)
        return f"{now:%b} {now.day}, {now.year}, {now:%H:%M} UTC"


# ---------------------------------------------------------------------------
# Preparing bills for the page and the issue
# ---------------------------------------------------------------------------
SEV_RANK = {"High": 0, "Medium": 1, "Low": 2}
SEV_EMOJI = {"High": "🔴", "Medium": "🟠", "Low": "🟡"}
CAT_TITLE = {c[0]: c[1] for c in CATEGORIES}
CAT_ORDER = {c[0]: i for i, c in enumerate(CATEGORIES)}


def scan_marks(latest):
    """{bill_id: "new" | "changed"} for the bills in one latest.json."""
    return {str(r.get("bill_id")): r.get("reason") or "new" for r in latest.get("new_or_changed") or []}


def update_batch(batch, latest):
    """The "latest changes" shown on the page: the most recent scan that found something.
    A scan that finds nothing leaves it alone, so new bills stay highlighted until a later
    scan has something to replace them with. Two scans on the same date are combined."""
    marks = scan_marks(latest)
    if not marks:
        return
    run = latest.get("run_date") or TODAY.isoformat()
    if batch.get("run_date") != run:
        batch.clear()
        batch.update(run_date=run, bills={})
    batch["bills"].update(marks)


def prepare(store, latest):
    """Classify every stored bill. Returns a dict of lists used by the page and the issue."""
    marks = latest  # {bill_id: "new" | "changed"}
    sections = {c[0]: [] for c in CATEGORIES}
    sections["dead"] = []
    hidden, in_latest = [], []
    for bill_id, stored in store.items():
        rec = dict(stored)
        category, severity, hidden_reason = classify(rec)
        rec.update(_cat=category, _sev=severity, _headline=headline(rec),
                   _impact=next(c[2] for c in CATEGORIES if c[0] == category),
                   _why=hidden_reason,
                   _latest=marks.get(bill_id, ""))
        if rec["_latest"]:
            in_latest.append(rec)
        if hidden_reason:
            hidden.append(rec)
        elif rec.get("status_code") in STATUS_DEAD:
            sections["dead"].append(rec)
        else:
            sections[category].append(rec)
    shown = [r for recs in sections.values() for r in recs]
    return {"sections": sections, "hidden": hidden, "shown": shown,
            "latest": sorted(in_latest, key=latest_sort_key)}


def latest_sort_key(rec):
    return (rec["_latest"] != "new", SEV_RANK[rec["_sev"]], CAT_ORDER.get(rec["_cat"], 99),
            bill_sort_key(rec))


def state_name(rec):
    state = rec.get("state") or ""
    return STATE_NAMES.get(state, state)


def changes_text(rec):
    if rec["_latest"] != "changed":
        return ""
    return "; ".join(rec.get("changes") or ["Details updated on LegiScan"])


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------
e = html.escape


def asset_data_uri(name, mime):
    path = ASSETS / name
    if not path.exists():
        return ""
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode()


CSS = """
:root{--navy:#1F3266;--navy2:#2B4583;--deep:#0D1838;--green:#77A340;--greend:#4F7A22;--greensoft:#EAF3DF;
--mist:#F3F6FA;--grid:#D9E1EB;--text:#141B33;--muted:#56657C;--shadow:0 10px 34px rgba(13,24,56,.10);
--f:"Montserrat","Helvetica Neue",Arial,sans-serif}
*{box-sizing:border-box}
[hidden]{display:none!important}
html{scroll-behavior:smooth;scroll-padding-top:136px}
body{margin:0;font-family:var(--f);color:var(--text);background:#fff;-webkit-font-smoothing:antialiased;font-size:15px;line-height:1.5}
a{color:var(--navy2)}
.wrap{max-width:1380px;margin:0 auto;padding:0 clamp(14px,4vw,56px)}
#top{position:sticky;top:0;z-index:50;background:rgba(255,255,255,.97);backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px);border-bottom:1px solid var(--grid);box-shadow:0 2px 12px rgba(13,24,56,.06)}
#top .wrap{display:flex;align-items:center;gap:16px;height:66px}
#top img{height:40px;display:block}
#top .name{color:var(--navy);font-weight:600;font-size:12px;letter-spacing:.18em;text-transform:uppercase;border-left:1px solid var(--grid);padding-left:16px;white-space:nowrap}
#top nav{margin-left:auto;display:flex;gap:4px}
#top nav a{color:var(--navy);text-decoration:none;font-weight:600;font-size:12px;letter-spacing:.12em;text-transform:uppercase;padding:8px 12px;border-radius:999px;white-space:nowrap}
#top nav a:hover{color:var(--greend);background:var(--greensoft)}
.hero{background:linear-gradient(160deg,var(--deep),var(--navy) 75%);color:#fff;position:relative;overflow:hidden;padding:clamp(36px,6vw,80px) 0 clamp(32px,4.5vw,56px)}
.hero::before,.hero::after{content:"";position:absolute;border-radius:50%;pointer-events:none}
.hero::before{width:62vw;height:62vw;right:-20vw;top:-30vw;background:radial-gradient(circle,rgba(119,163,64,.34),transparent 65%)}
.hero::after{width:46vw;height:46vw;left:-16vw;bottom:-28vw;background:radial-gradient(circle,rgba(73,110,190,.45),transparent 65%)}
.hero .wrap{position:relative;z-index:1}
.eyebrow{display:block;font-weight:700;font-size:12px;letter-spacing:.2em;text-transform:uppercase;color:var(--greend);margin-bottom:10px}
.hero .eyebrow{color:#B5D98A}
h1{font-size:clamp(30px,4.8vw,62px);font-weight:600;line-height:1.08;letter-spacing:-.015em;margin:0}
.sub{max-width:62ch;margin:14px 0 0;font-size:clamp(15px,1.35vw,19px);color:rgba(255,255,255,.84)}
.rule{display:block;width:72px;height:5px;border-radius:3px;background:var(--green);margin:16px 0 18px}
.stats{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:12px;margin-top:28px}
.stat{display:block;background:rgba(255,255,255,.07);border:1px solid rgba(255,255,255,.17);border-radius:18px;padding:16px 18px;text-decoration:none;color:#fff;transition:background .25s,transform .25s}
a.stat:hover{background:rgba(255,255,255,.14);transform:translateY(-3px)}
.stat b{display:block;font-size:clamp(28px,3.2vw,44px);font-weight:600;line-height:1;letter-spacing:-.02em}
.stat span{display:block;margin-top:8px;font-size:11px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;color:rgba(255,255,255,.72)}
.stat.new b{color:#B5D98A}.stat.chg b{color:#FFD37A}.stat.high b{color:#FF9F95}.stat.med b{color:#FFC07A}.stat.low b{color:#EDE39A}
.note{margin-top:22px;border-left:6px solid var(--green);background:rgba(255,255,255,.08);padding:12px 18px;border-radius:0 14px 14px 0;font-size:13.5px;color:rgba(255,255,255,.88);max-width:920px}
.sec{padding:clamp(34px,4.5vw,60px) 0}
.mist{background:var(--mist)}
h2{font-size:clamp(23px,2.7vw,36px);font-weight:600;line-height:1.15;letter-spacing:-.015em;color:var(--navy);margin:0;display:flex;align-items:center;flex-wrap:wrap;gap:12px}
.count{font-size:13px;font-weight:700;background:var(--greensoft);color:var(--greend);border-radius:999px;padding:3px 12px;letter-spacing:.02em}
.lead{color:var(--muted);margin:8px 0 18px;max-width:80ch}
.lead b{color:var(--navy)}
.firstlist{list-style:none;margin:0;padding:0;display:grid;gap:16px;grid-template-columns:repeat(auto-fill,minmax(290px,1fr))}
.fcard{background:#fff;border:1px solid #E4EAF2;border-radius:22px;box-shadow:var(--shadow);padding:20px 22px;position:relative;transition:transform .3s,box-shadow .3s}
.fcard:hover{transform:translateY(-4px);box-shadow:0 18px 44px rgba(13,24,56,.15)}
.fcard .big{position:absolute;right:18px;top:8px;font-size:58px;font-weight:700;line-height:1;color:transparent;-webkit-text-stroke:2px #C9DBB2}
.fcard h3{margin:10px 0 6px;font-size:19px;font-weight:600;color:var(--navy);letter-spacing:-.01em}
.fcard h3 a{color:inherit;text-decoration:none}.fcard h3 a:hover{text-decoration:underline}
.fcard p{margin:0 0 12px;color:#33405A;font-size:14px}
.fcard .row{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.empty{background:#fff;border:1.5px dashed var(--grid);border-radius:16px;padding:16px 18px;color:var(--muted);margin:0}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin:4px 0 16px}
.chips a{font-weight:600;font-size:12px;letter-spacing:.08em;text-transform:uppercase;padding:9px 14px;border-radius:999px;border:1.5px solid var(--grid);background:#fff;color:var(--navy);text-decoration:none;transition:.2s}
.chips a:hover{border-color:var(--green);color:var(--greend)}
.chips a span{color:var(--muted);font-weight:700}
.filterbar{position:sticky;top:66px;z-index:40;background:rgba(243,246,250,.97);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);border-bottom:1px solid var(--grid);box-shadow:0 4px 14px rgba(13,24,56,.05)}
.filterbar .wrap{display:flex;flex-wrap:wrap;gap:10px 18px;align-items:center;padding-top:10px;padding-bottom:10px}
.filterbar .ftitle{font-size:11px;font-weight:800;letter-spacing:.16em;text-transform:uppercase;color:var(--greend)}
.ml{font-size:11px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;color:var(--muted)}
details.ms{position:relative}
details.ms>summary{list-style:none;cursor:pointer;display:flex;align-items:center;gap:8px;padding:7px 12px;border:1.5px solid var(--grid);border-radius:10px;background:#fff;white-space:nowrap}
details.ms>summary::-webkit-details-marker{display:none}
details.ms>summary::after{content:"";width:7px;height:7px;border-right:2px solid var(--navy);border-bottom:2px solid var(--navy);transform:rotate(45deg) translateY(-2px);margin-left:2px}
details.ms>summary b{font-size:14px;font-weight:600;color:var(--navy)}
details.ms.on>summary{border-color:var(--green);background:var(--greensoft)}
details.ms .menu{position:absolute;top:calc(100% + 6px);left:0;z-index:70;background:#fff;border:1px solid var(--grid);border-radius:12px;box-shadow:0 16px 40px rgba(13,24,56,.18);padding:6px;min-width:230px;max-height:340px;overflow:auto}
details.ms .menu label{display:flex;align-items:center;gap:10px;padding:7px 10px;border-radius:8px;cursor:pointer;font-size:14px;color:var(--text)}
details.ms .menu label:hover{background:var(--mist)}
details.ms .menu input{width:16px;height:16px;accent-color:var(--green)}
details.ms .menu span{flex:1}
details.ms .menu i{font-style:normal;font-size:12px;font-weight:700;color:var(--muted)}
.fdate{display:flex;align-items:center;gap:8px}
.filterbar select{font:600 14px var(--f);padding:8px 10px;border:1.5px solid var(--grid);border-radius:10px;background:#fff;color:var(--navy);cursor:pointer}
.filterbar select.on{border-color:var(--green);background:var(--greensoft)}
.filterbar select:focus,details.ms>summary:focus-visible{outline:2px solid var(--green);outline-offset:1px}
.date{font-weight:600;color:var(--navy)}
.fstatus{font-size:13.5px;color:var(--navy);font-weight:600}
.fclear{font:700 11px var(--f);letter-spacing:.12em;text-transform:uppercase;padding:8px 14px;border-radius:999px;border:1.5px solid var(--navy);background:#fff;color:var(--navy);cursor:pointer}
.fclear:hover{background:var(--navy);color:#fff}
.filter-empty{margin-top:4px}
.cat{padding:clamp(26px,3.5vw,44px) 0 0}
.cat .eyebrow{margin-bottom:6px}
.tbl{width:100%;border-collapse:separate;border-spacing:0;table-layout:fixed;background:#fff;border:1px solid var(--grid);border-radius:16px;overflow:hidden;box-shadow:0 4px 18px rgba(13,24,56,.06)}
.tbl th{background:var(--navy);color:#fff;font-size:11px;letter-spacing:.1em;text-transform:uppercase;font-weight:700;text-align:left;padding:12px;border-right:1px solid rgba(255,255,255,.16)}
.tbl td{padding:11px 12px;border-top:1px solid var(--grid);border-right:1px solid var(--grid);vertical-align:top;overflow-wrap:break-word;font-size:14px}
.tbl tr>:last-child{border-right:0}
.tbl tbody tr:nth-child(even) td{background:#F7F9FC}
.tbl tbody tr.latest td{background:#F3F8EC}
.tbl tbody tr.latest td:first-child{box-shadow:inset 5px 0 0 var(--green)}
.tbl tbody tr.chg td{background:#FFF6E6}
.tbl tbody tr.chg td:first-child{box-shadow:inset 5px 0 0 #D08A1E}
.tbl .bill{font-weight:700;white-space:nowrap;color:var(--navy)}
.tbl .small{display:block;color:var(--muted);font-size:12.5px;margin-top:4px}
.tbl td.links a{display:block;margin-bottom:4px;font-weight:600}
.pill{display:inline-block;border-radius:999px;padding:2px 10px;font-size:12px;font-weight:700;white-space:nowrap;border:1px solid;letter-spacing:.01em}
.sev-High{background:#FDE3E1;color:#8C1D15;border-color:#F0A59E}
.sev-Medium{background:#FFE9D0;color:#8A3B00;border-color:#F4B26B}
.sev-Low{background:#F5F1D6;color:#5A4F14;border-color:#DCD39A}
.st-live{background:#E3EAF8;color:#1F3266;border-color:#B3C3E6}
.st-engrossed{background:#DDF1EE;color:#0F5148;border-color:#93D3C7}
.st-passed{background:#ECE5FE;color:#43208F;border-color:#BBA8F2}
.st-dead{background:#ECEEF1;color:#454C59;border-color:#C5CAD2}
.topic{display:inline-block;font-size:11.5px;font-weight:700;letter-spacing:.03em;padding:2px 9px;border-radius:6px;background:#E8ECF6;color:var(--navy)}
.mark{display:inline-block;font-size:10.5px;font-weight:800;letter-spacing:.12em;text-transform:uppercase;padding:3px 8px;border-radius:6px;color:#fff;white-space:nowrap}
.mark.new{background:var(--greend)}.mark.changed{background:#B26A00}
.changes{color:#7A4A00;font-weight:600}
details.fold{margin-top:clamp(26px,3.5vw,44px);border-top:1px solid var(--grid);padding-top:18px}
details.fold>summary{cursor:pointer;list-style:none}
details.fold>summary::-webkit-details-marker{display:none}
details.fold>summary h2::after{content:"+";font-size:1.2em;color:var(--green);line-height:1;transition:transform .3s}
details.fold[open]>summary h2::after{transform:rotate(45deg)}
.hidden-list{margin:12px 0 0;padding-left:20px;font-size:14px;columns:2 420px;column-gap:40px}
.hidden-list li{margin:4px 0;break-inside:avoid}
.hidden-list .why{color:var(--muted)}
footer{background:var(--mist);border-top:1px solid var(--grid);color:var(--muted);padding:34px 0 40px;margin-top:clamp(40px,5vw,70px);font-size:13.5px}
footer .wrap{display:flex;justify-content:space-between;align-items:flex-end;gap:24px;flex-wrap:wrap}
footer img{height:40px;display:block;margin-bottom:10px}
footer a{color:var(--navy2)}
@media (max-width:1100px){#top nav{display:none}html{scroll-padding-top:136px}.stats{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media (max-width:820px){
 #top .name{display:none}
 .filterbar{position:relative}
 details.ms{flex:1 1 140px}
 details.ms .menu{min-width:220px;max-width:88vw}
 .fdate{flex:1 1 100%}
 .fdate select{flex:1;min-width:0}
 .stats{grid-template-columns:repeat(2,minmax(0,1fr))}
 .tbl,.tbl tbody,.tbl tr,.tbl td{display:block;width:auto}
 .tbl{border:0;background:transparent;box-shadow:none;border-radius:0;overflow:visible}
 .tbl colgroup,.tbl thead{display:none}
 .tbl tbody tr{background:#fff;border:1px solid var(--grid);border-radius:14px;margin:0 0 12px;padding:10px 12px;box-shadow:0 4px 14px rgba(13,24,56,.06)}
 .tbl tbody tr:nth-child(even) td,.tbl tbody tr td{background:transparent}
 .tbl tbody tr.latest{background:#F3F8EC;border-left:5px solid var(--green)}
 .tbl tbody tr.chg{background:#FFF6E6;border-left-color:#D08A1E}
 .tbl tbody tr.latest td:first-child{box-shadow:none}
 .tbl td{border:0;padding:4px 0;display:grid;grid-template-columns:92px minmax(0,1fr);gap:10px}
 .tbl td::before{content:attr(data-label);font-weight:700;color:var(--muted);font-size:11px;letter-spacing:.08em;text-transform:uppercase;padding-top:2px}
 .tbl td.links a{display:inline;margin-right:14px}
 .tbl td.affect{display:none}
 .tbl tr:not(.chg) td.changed{display:none}
}
@media print{#top,.chips,.filterbar{display:none}.hero{background:var(--navy)}details.fold>summary h2::after{display:none}}
"""

JS = """
(function(){
  var bar=document.getElementById('filters'); if(!bar) return; bar.hidden=false;
  function $(id){return document.getElementById(id);}
  function all(q,root){return Array.prototype.slice.call((root||document).querySelectorAll(q));}
  var field=$('f-dfield'), range=$('f-range'), status=$('f-status'), clr=$('f-clear');
  var DEFAULT_RANGE='""" + DEFAULT_RANGE + """';
  var groups={}; all('details.ms').forEach(function(d){groups[d.dataset.key]=d;});
  function picked(key){return all('input:checked',groups[key]).map(function(i){return i.value;});}
  function iso(d){return d.toISOString().slice(0,10);}
  function cutoff(){
    var r=range.value, now=new Date();
    if(r==='all') return '';
    if(r==='year') return now.getFullYear()+'-01-01';
    return iso(new Date(now.getTime()-parseInt(r,10)*864e5));
  }
  function apply(){
    var sel={status:picked('status'), state:picked('state'), sev:picked('sev')}, cut=cutoff();
    function ok(el, opts){
      opts=opts||{};
      if(sel.state.length && sel.state.indexOf(el.dataset.state)<0) return false;
      if(opts.stateOnly) return true;
      if(sel.sev.length && sel.sev.indexOf(el.dataset.sev)<0) return false;
      if(sel.status.length && sel.status.indexOf(el.dataset.status)<0) return false;
      if(cut && !opts.noDate && el.dataset.fresh!=='1'){ var d=field.value==='intro'?el.dataset.intro:el.dataset.last; if(!d||d<cut) return false; }
      return true;
    }
    var sev={High:0,Medium:0,Low:0}, shown=0, total=0, nNew=0, nChg=0;
    var nc=0; all('#first .fcard').forEach(function(c){var y=ok(c);c.hidden=!y;if(y)nc++;});
    var fn=$('first-none'); if(fn) fn.hidden=nc>0;
    all('[data-fsec]').forEach(function(sec){
      var n=0, isLatest=sec.id==='latest';
      all('tbody tr',sec).forEach(function(tr){
        if(!isLatest) total++;
        var y=ok(tr,{noDate:isLatest}); tr.hidden=!y; if(!y) return; n++;
        if(isLatest){ if(tr.classList.contains('chg')) nChg++; else nNew++; }
        else { sev[tr.dataset.sev]++; shown++; }
      });
      var b=sec.querySelector('.count'); if(b) b.textContent=n;
      var chip=document.querySelector('.chips a[href="#'+sec.id+'"]');
      if(chip){ chip.querySelector('span').textContent=n; chip.hidden=n===0; }
      if(isLatest){
        var em=sec.querySelector('.filter-empty'); if(em) em.hidden=n>0;
        var tbl=sec.querySelector('.tbl'); if(tbl) tbl.hidden=n===0;
      } else sec.hidden=n===0;
      if(sec.tagName==='DETAILS' && n && (sel.state.length||sel.status.length)) sec.open=true;
    });
    var nh=0; all('#not-shown li').forEach(function(li){var y=ok(li,{stateOnly:true});li.hidden=!y;if(y)nh++;});
    var hb=document.querySelector('#not-shown .count'); if(hb) hb.textContent=nh;
    var ns=$('not-shown'); if(ns) ns.hidden=nh===0;
    var nchip=document.querySelector('.chips a[href="#not-shown"]');
    if(nchip){ nchip.querySelector('span').textContent=nh; nchip.hidden=nh===0; }
    var set=function(id,v){var el=$(id); if(el) el.textContent=v;};
    set('s-new',nNew); set('s-chg',nChg); set('s-High',sev.High); set('s-Medium',sev.Medium);
    set('s-Low',sev.Low); set('s-all',shown);
    Object.keys(groups).forEach(function(k){
      var p=all('input:checked',groups[k]), sum=groups[k].querySelector('[data-sum]');
      sum.textContent=p.length===0?'All':p.length===1?p[0].dataset.name:p.length+' selected';
      groups[k].classList.toggle('on',p.length>0);
    });
    range.classList.toggle('on',range.value!=='all');
    var narrowed=sel.status.length||sel.state.length||sel.sev.length||range.value!=='all';
    clr.hidden=!narrowed;
    var when=range.value==='all'?'':' · '+(field.value==='intro'?'introduced':'last action')+
      (range.value==='year'?' this year':' in the '+range.options[range.selectedIndex].text.toLowerCase());
    status.textContent='Showing '+shown+' of '+total+' bills'+when;
    var q=new URLSearchParams();
    ['status','state','sev'].forEach(function(k){ if(sel[k].length) q.set(k,sel[k].join(',')); });
    if(field.value!=='last') q.set('date',field.value);
    if(range.value!==DEFAULT_RANGE) q.set('range',range.value);
    var qs=q.toString(); history.replaceState(null,'',location.pathname+(qs?'?'+qs:'')+location.hash);
  }
  all('details.ms input').forEach(function(i){i.addEventListener('change',apply);});
  field.addEventListener('change',apply); range.addEventListener('change',apply);
  clr.addEventListener('click',function(){
    all('details.ms input').forEach(function(i){i.checked=false;}); field.value='last'; range.value='all'; apply();
  });
  document.addEventListener('click',function(ev){
    all('details.ms[open]').forEach(function(d){ if(!d.contains(ev.target)) d.open=false; });
  });
  all('details.ms').forEach(function(d){d.addEventListener('toggle',function(){
    if(d.open) all('details.ms[open]').forEach(function(o){ if(o!==d) o.open=false; });
  });});
  var params=new URLSearchParams(location.search);
  ['status','state','sev'].forEach(function(k){
    var v=(params.get(k)||'').split(',');
    all('input',groups[k]).forEach(function(i){ i.checked=v.indexOf(i.value)>=0; });
  });
  if(params.get('date')==='intro') field.value='intro';
  if(params.get('range')) range.value=params.get('range');
  apply();
  function openTarget(){var t=location.hash&&document.getElementById(location.hash.slice(1));
    if(t&&t.tagName==='DETAILS') t.open=true;}
  window.addEventListener('hashchange',openTarget); openTarget();
})();
"""


def link(url, label):
    url = safe_url(url)
    if not url:
        return ""
    return f'<a href="{e(url)}" target="_blank" rel="noopener noreferrer">{e(label)}</a>'


def status_html(rec):
    when = nice_date(rec.get("last_action_date") or rec.get("status_date"))
    action = shorten(" ".join(str(rec.get("last_action") or "").split()), 9)
    return (f'<span class="pill {status_class(rec)}">{e(str(rec.get("status") or ""))}</span>'
            f'<span class="small">{e(when)}</span>'
            + (f'<span class="small">{e(action)}</span>' if action else ""))


def mark_html(rec):
    if not rec["_latest"]:
        return ""
    label = "New" if rec["_latest"] == "new" else "Changed"
    return f'<span class="mark {rec["_latest"]}">{label}</span>'


# Columns: (key, header, width %, function returning cell HTML)
COLUMNS = {
    "change": ("Change", 9, lambda r: mark_html(r)),
    "state": ("State", 10, lambda r: e(state_name(r))),
    "bill": ("Bill", 9, lambda r: f'<span class="bill">{e(r.get("bill_number") or "")}</span>'
             + (f'<span class="small">{mark_html(r)}</span>' if r["_latest"] else "")),
    "billonly": ("Bill", 9, lambda r: f'<span class="bill">{e(r.get("bill_number") or "")}</span>'),
    "topic": ("Topic", 13, lambda r: f'<span class="topic">{e(CAT_TITLE[r["_cat"]])}</span>'),
    "sev": ("Severity", 9, lambda r: f'<span class="pill sev-{r["_sev"]}">{r["_sev"]}</span>'),
    "what": ("What it does", 22, lambda r: e(r["_headline"])),
    "changed": ("What changed", 18, lambda r: f'<span class="changes">{e(changes_text(r))}</span>'
                if r["_latest"] == "changed" else '<span class="small">New to the watch list</span>'),
    "affect": ("How it could affect Marrick", 13, lambda r: e(r["_impact"])),
    "status": ("Status", 9, lambda r: f'<span class="pill {status_class(r)}">'
               f'{e(str(r.get("status") or ""))}</span>'),
    "intro": ("Introduced", 9, lambda r: e(nice_date(r.get("introduced_date")))
              or '<span class="small">–</span>'),
    "last": ("Last action", 12, lambda r: '<b class="date">{}</b>'.format(
        e(nice_date(r.get("last_action_date") or r.get("status_date"))))
        + ('<span class="small">{}</span>'.format(
            e(shorten(" ".join(str(r.get("last_action") or "").split()), 9)))
           if r.get("last_action") else "")),
    "links": ("Links", 10, lambda r: link(r.get("url"), "Read the bill")
              + link(r.get("state_link"), "State page")),
}
CATEGORY_COLUMNS = ["state", "bill", "sev", "what", "affect", "status", "intro", "last", "links"]
LATEST_COLUMNS = ["change", "state", "billonly", "topic", "sev", "what", "changed", "last", "links"]


def filter_attrs(rec):
    return (f'data-state="{e(rec.get("state") or "")}" data-sev="{rec["_sev"]}" '
            f'data-status="{e(str(rec.get("status") or ""))}" '
            f'data-intro="{e(str(rec.get("introduced_date") or "")[:10])}" '
            f'data-last="{e(str(rec.get("last_action_date") or rec.get("status_date") or "")[:10])}"'
            + (' data-fresh="1"' if rec.get("_latest") else ""))


def table(recs, columns, sort_key=bill_sort_key):
    total = sum(COLUMNS[c][1] for c in columns)
    cols = "".join(f'<col style="width:{COLUMNS[c][1] * 100 / total:.1f}%">' for c in columns)
    head = "".join(f"<th>{e(COLUMNS[c][0])}</th>" for c in columns)
    rows = []
    for r in sorted(recs, key=sort_key):
        cells = []
        for c in columns:
            label, _w, render = COLUMNS[c]
            css = {"links": "links", "affect": "affect", "changed": "changed"}.get(c)
            cells.append('<td data-label="{}"{}><div>{}</div></td>'.format(
                e("Affects" if c == "affect" else label), f' class="{css}"' if css else "", render(r)))
        css = {"new": ' class="latest"', "changed": ' class="latest chg"'}.get(r["_latest"], "")
        rows.append(f'<tr{css} {filter_attrs(r)}>'
                    + "".join(cells) + "</tr>")
    return (f'<table class="tbl"><colgroup>{cols}</colgroup><thead><tr>{head}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>')


def multi_select(key, label, options):
    """A dropdown of checkboxes. options: list of (value, text, count)."""
    items = "".join(f'<label><input type="checkbox" value="{e(v)}" data-name="{e(t)}"> '
                    f'<span>{e(t)}</span><i>{n}</i></label>' for v, t, n in options)
    return (f'<details class="ms" data-key="{key}"><summary><span class="ml">{e(label)}</span>'
            f'<b data-sum>All</b></summary><div class="menu">{items}</div></details>')


def filter_bar(shown):
    states = sorted({r.get("state") for r in shown if r.get("state")},
                    key=lambda s: (s == "US", STATE_NAMES.get(s, s)))
    count = lambda field, value: sum(1 for r in shown if (r.get(field) if field != "_sev"
                                                          else r["_sev"]) == value)
    statuses = [s for s in STATUS_ORDER if count("status", s)]
    ranges = "".join(f'<option value="{v}"{" selected" if v == DEFAULT_RANGE else ""}>{t}</option>'
                     for v, t in DATE_RANGES)
    return ('<div class="filterbar" id="filters" hidden><div class="wrap">'
            '<span class="ftitle">Filter</span>'
            + multi_select("status", "Status", [(s, s, count("status", s)) for s in statuses])
            + multi_select("state", "State", [(s, STATE_NAMES.get(s, s), count("state", s))
                                               for s in states])
            + multi_select("sev", "Concern", [(v, v, count("_sev", v))
                                               for v in ("High", "Medium", "Low")])
            + '<div class="fdate"><span class="ml">Date</span>'
            '<select id="f-dfield" aria-label="Which date"><option value="last">Last action</option>'
            '<option value="intro">Introduced</option></select>'
            f'<select id="f-range" aria-label="Date range">{ranges}</select></div>'
            '<span class="fstatus" id="f-status" aria-live="polite"></span>'
            '<button type="button" class="fclear" id="f-clear">Clear filters</button>'
            '</div></div>')


def build_html(prep, latest):
    sections, hidden, shown = prep["sections"], prep["hidden"], prep["shown"]
    latest_shown = [r for r in prep["latest"] if not r["_why"]]
    latest_hidden = [r for r in prep["latest"] if r["_why"]]
    n_new = sum(1 for r in latest_shown if r["_latest"] == "new")
    n_chg = len(latest_shown) - n_new
    counts = {s: sum(1 for r in shown if r["_sev"] == s) for s in ("High", "Medium", "Low")}
    top = sorted((r for r in shown if r["_sev"] == "High"),
                 key=lambda r: (STATUS_RANK.get(r.get("status_code"), 0),
                                r.get("last_action_date") or ""), reverse=True)[:TOP_N]
    order = [(c[0], c[1], c[2]) for c in CATEGORIES] + [
        ("dead", "For awareness: died this session",
         "Dead or vetoed bills on the top topics. Similar bills often come back next session.")]
    run_date = nice_date(latest.get("run_date"))
    logo_src = asset_data_uri("marrick-logo.png", "image/png")
    font = asset_data_uri("montserrat.woff", "font/woff")
    font_css = ('@font-face{font-family:"Montserrat";font-weight:100 900;font-style:normal;'
                f'font-display:swap;src:url({font}) format("woff")}}') if font else ""
    logo = (f'<img src="{logo_src}" alt="Marrick">' if logo_src
            else '<strong style="color:#1F3266;font-size:20px">MARRICK</strong>')

    out = [f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>Marrick Legislative Watch</title>
<style>{font_css}{CSS}</style></head><body>
<header id="top"><div class="wrap">{logo}<span class="name">Legislative Watch</span>
<nav aria-label="Sections"><a href="#first">Look first</a><a href="#latest">New &amp; changed</a>
<a href="#browse">By topic</a></nav></div></header>
<section class="hero"><div class="wrap">
<span class="eyebrow">Legislative watch &middot; updated {e(mountain_now())}</span>
<h1>Bills that could affect Marrick</h1>
<span class="rule"></span>
<p class="sub">Every state legislature and Congress, scanned daily on LegiScan.
Sorted by topic, then by state. New bills are highlighted green, changed bills amber.</p>
<div class="stats">
<a class="stat new" href="#latest"><b id="s-new">{n_new}</b><span>New, found {e(run_date) or "latest scan"}</span></a>
<a class="stat chg" href="#latest"><b id="s-chg">{n_chg}</b><span>Changed, found {e(run_date) or "latest scan"}</span></a>
<a class="stat high" href="#first"><b id="s-High">{counts["High"]}</b><span>High</span></a>
<a class="stat med" href="#browse"><b id="s-Medium">{counts["Medium"]}</b><span>Medium</span></a>
<a class="stat low" href="#browse"><b id="s-Low">{counts["Low"]}</b><span>Low</span></a>
<a class="stat" href="#browse"><b id="s-all">{len(shown)}</b><span>Bills on the page</span></a>
</div>
<p class="note"><strong>Auto-generated from LegiScan keyword search. Not reviewed by a person.</strong>
Descriptions come from bill titles, not full text. Topics and severity come from simple keyword
rules, so open the bill before acting on it.</p>
</div></section>
"""]

    out.append(filter_bar(shown))

    # Look at these first
    out.append('<section class="sec" id="first"><div class="wrap">'
               '<span class="eyebrow">Start here</span><h2>Look at these first</h2>'
               '<p class="lead">The High-severity bills: top topics, still moving, or recently passed.</p>')
    if top:
        out.append('<ol class="firstlist">')
        for i, r in enumerate(top, 1):
            name = f"{state_name(r)} {r.get('bill_number') or ''}"
            title = link(r.get("url"), name) or e(name)
            out.append(f'<li class="fcard" {filter_attrs(r)}><span class="big">{i}</span>{mark_html(r)}'
                       f'<h3>{title}</h3><p>{e(r["_headline"])}</p><div class="row">'
                       f'<span class="pill sev-High">High</span>'
                       f'<span class="pill {status_class(r)}">{e(str(r.get("status") or ""))}</span>'
                       f'<span class="topic">{e(CAT_TITLE[r["_cat"]])}</span></div></li>')
        out.append("</ol>")
        out.append('<p class="empty filter-empty" id="first-none" hidden>'
                   'No High-concern bills match these filters.</p>')
    else:
        out.append('<p class="empty">No High-severity bills right now.</p>')
    out.append("</div></section>")

    # New & changed in the latest scan
    out.append(f'<section class="sec mist" id="latest" data-fsec><div class="wrap">'
               f'<span class="eyebrow">Latest changes &middot; found {e(run_date)}</span>'
               f'<h2>New &amp; changed <span class="count">{len(latest_shown)}</span></h2>'
               f'<p class="lead"><b>{n_new} new</b> and <b>{n_chg} changed</b> bills found on {e(run_date)}. '
               f'They stay highlighted until a later scan finds something new. New rows are green and '
               f'changed rows are amber, here and in the topic tables below, and date filters never hide them.'
               + (f" {len(latest_hidden)} more {plural(len(latest_hidden), 'match', 'matches')} "
                  f"looked like noise and {plural(len(latest_hidden), 'is', 'are')} listed at the bottom."
                  if latest_hidden else "") + "</p>")
    out.append(table(latest_shown, LATEST_COLUMNS, latest_sort_key) if latest_shown
               else '<p class="empty">Nothing new or changed in the latest scan.</p>')
    out.append('<p class="empty filter-empty" hidden>No new or changed bills match these filters.</p>')
    out.append("</div></section>")

    # Browse by topic
    out.append('<section class="sec" id="browse" style="padding-bottom:0"><div class="wrap">'
               '<span class="eyebrow">Browse</span><h2>All bills by topic</h2>'
               '<p class="lead">Each topic is sorted by state (federal last), and within each state the newest last action comes first. Highlighted new and changed bills always stay visible, whatever date range you pick.</p><nav class="chips" '
               'aria-label="Jump to a topic">')
    for number, (key, title, _impact) in enumerate(order, 1):
        out.append(f'<a href="#cat-{key}">{number}. {e(title)} <span>{len(sections[key])}</span></a>')
    if hidden:
        out.append(f'<a href="#not-shown">Not shown <span>{len(hidden)}</span></a>')
    out.append("</nav>")

    for number, (key, title, impact) in enumerate(order, 1):
        recs = sections[key]
        heading = f'<h2>{e(title)} <span class="count">{len(recs)}</span></h2>'
        body = (table(recs, CATEGORY_COLUMNS) if recs
                else '<p class="empty">Nothing here right now.</p>')
        lead = f'<p class="lead"><b>Why it matters:</b> {e(impact)}</p>' if key != "dead" \
            else f'<p class="lead">{e(impact)}</p>'
        if key == "dead":
            out.append(f'<details class="cat fold" id="cat-{key}" data-fsec><summary>'
                       f'<span class="eyebrow">Topic {number} &middot; collapsed</span>{heading}</summary>'
                       f'{lead}{body}</details>')
        else:
            out.append(f'<section class="cat" id="cat-{key}" data-fsec><span class="eyebrow">Topic {number}</span>'
                       f'{heading}{lead}{body}</section>')

    if hidden:
        out.append(f'<details class="fold" id="not-shown"><summary><span class="eyebrow">For the record'
                   f'</span><h2>Not shown above <span class="count">{len(hidden)}</span></h2></summary>'
                   '<p class="lead">Likely noise, died on a lower-priority topic, or no change in a '
                   'long time. Listed so nothing disappears silently.</p><ul class="hidden-list">')
        for r in sorted(hidden, key=bill_sort_key):
            name = f"{state_name(r)} {r.get('bill_number') or ''}"
            out.append(f'<li data-state="{e(r.get("state") or "")}">{link(r.get("url"), name) or e(name)}: '
                       f'{e(shorten(str(r.get("title") or ""), 14))} '
                       f'<span class="why">({e(r["_why"])})</span></li>')
        out.append("</ul></details>")

    out.append(f"""</div></section>
<footer><div class="wrap"><div>{logo}
Generated automatically each day from public bill information. Not legal advice.</div>
<div>Bill data from <a href="https://legiscan.com" target="_blank" rel="noopener noreferrer">LegiScan</a>,
licensed <a href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noopener noreferrer">CC BY 4.0</a>.</div>
</div></footer>
<script>{JS}</script>
</body></html>
""")
    return "".join(out)


# ---------------------------------------------------------------------------
# GitHub issue body (data/report.md) and the plain-text email
# ---------------------------------------------------------------------------
def md(text):
    return str(text or "").replace("|", "\\|").replace("\n", " ")


def plural(n, one, many):
    return one if n == 1 else many


def email_text(prep, latest):
    """Short plain-text email: only counts by concern level and the page link (no bill details)."""
    items = [r for r in prep["latest"] if not r["_why"]]
    run = nice_date(latest.get("run_date"))

    def line(marker, label, group):
        by = {s: sum(1 for r in group if r["_sev"] == s) for s in ("High", "Medium", "Low")}
        return (f"{marker} {label}: {len(group)}   "
                f"(🔴 {by['High']} High · 🟠 {by['Medium']} Medium · 🟡 {by['Low']} Low)")

    new = [r for r in items if r["_latest"] == "new"]
    changed = [r for r in items if r["_latest"] == "changed"]
    return "\n".join([
        f"Subject: Legislative Watch: {len(new)} new, {len(changed)} changed ({run})", "",
        "Hi all,", "",
        "Today's LegiScan scan found:", "",
        line("🆕", "New bills", new),
        line("🔄", "Changed bills", changed), "",
        "See what they are and how they could affect us (color-coded, sorted by topic and state):",
        PAGE_URL, "",
        "Auto-generated from LegiScan keyword search; not reviewed by a person.",
    ])


def build_report(prep, latest):
    items = [r for r in prep["latest"] if not r["_why"]]
    new = [r for r in items if r["_latest"] == "new"]
    changed = [r for r in items if r["_latest"] == "changed"]
    noise = [r for r in prep["latest"] if r["_why"]]
    run = nice_date(latest.get("run_date"))
    lines = [f"## Legislative Watch: {len(new)} new, {len(changed)} changed ({run})", "",
             f"**[Open the full Legislative Watch page]({PAGE_URL})**: color-coded, sorted by topic "
             "and state, with these bills highlighted.", ""]
    if latest.get("deferred_to_next_run"):
        lines += [f"_{latest['deferred_to_next_run']} more bills are waiting for the next run._", ""]

    def bill_cell(r):
        name = f"{state_name(r)} {r.get('bill_number') or ''}"
        url = safe_url(r.get("url"))
        return f"[**{md(name)}**]({url})" if url else f"**{md(name)}**"

    for title, group in (("🆕 New bills", new), ("🔄 Changed bills", changed)):
        if not group:
            continue
        lines += [f"### {title} ({len(group)})", ""]
        if group is changed:
            lines += ["| Severity | Bill | Topic | What changed | What it does |",
                      "|---|---|---|---|---|"]
        else:
            lines += ["| Severity | Bill | Topic | What it does | Status |", "|---|---|---|---|---|"]
        for r in group:
            sev = f"{SEV_EMOJI[r['_sev']]} {r['_sev']}"
            status = f"{r.get('status')}, {nice_date(r.get('last_action_date') or r.get('status_date'))}"
            mid = (f"{md(changes_text(r))} | {md(r['_headline'])}" if group is changed
                   else f"{md(r['_headline'])} | {md(status)}")
            lines.append(f"| {sev} | {bill_cell(r)} | {md(CAT_TITLE[r['_cat']])} | {mid} |")
        lines.append("")
    if not items:
        lines += ["Nothing relevant was new or changed in this scan.", ""]
    if noise:
        lines += [f"<details><summary>{len(noise)} more matched the search but "
                  f"{plural(len(noise), 'looks', 'look')} like noise "
                  "(click to see)</summary>", ""]
        for r in sorted(noise, key=bill_sort_key):
            lines.append(f"- {bill_cell(r)}: {md(shorten(str(r.get('title') or ''), 14))} "
                         f"({md(r['_why'])})")
        lines += ["", "</details>", ""]
    lines += ["### Ready-to-send email text", "",
              "Plain text with counts only, so it looks the same in any email app. Bill details are on the page.", "", "```text",
              email_text(prep, latest), "```", "",
              "_Auto-generated from LegiScan keyword search. Not reviewed by a person._  ",
              f"_{ATTRIBUTION}._"]
    return "\n".join(lines)[:60000]  # GitHub issue bodies max out near 65,000 characters


def main():
    store_doc = load_json(ALL_FILE, {"bills": {}})
    store = store_doc.get("bills", {})
    batch = store_doc.get("latest_batch") or {"run_date": "", "bills": {}}
    for extra in sys.argv[1:]:
        older = load_json(Path(extra), {})
        merge(store, older)
        update_batch(batch, older)
    latest = load_json(LATEST_FILE, {})
    merge(store, latest)
    merge_introduced(store, latest)
    update_batch(batch, latest)
    forget_old(store)
    ALL_FILE.write_text(json.dumps({"attribution": ATTRIBUTION, "latest_batch": batch,
                                    "bills": store}, indent=2, sort_keys=True))

    # The page highlights the latest changes (kept until a scan finds something new).
    prep = prepare(store, batch.get("bills", {}))
    DOCS.mkdir(exist_ok=True)
    (DOCS / ".nojekyll").touch()  # tell GitHub Pages to serve the file as is
    PAGE_FILE.write_text(build_html(prep, {"run_date": batch.get("run_date")}))
    # scan.py writes report.md only when something is new; we only improve it, never create it,
    # so the issue still opens exactly when it did before. The issue covers this scan only.
    if REPORT_FILE.exists():
        REPORT_FILE.write_text(build_report(prepare(store, scan_marks(latest)), latest))
    print(f"Page built: {len(store)} bills in store, {len(prep['shown'])} on the page, "
          f"{len(prep['latest'])} highlighted from {batch.get('run_date') or 'no scan yet'}")


if __name__ == "__main__":
    main()
