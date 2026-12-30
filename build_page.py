#!/usr/bin/env python3
"""
Builds docs/index.html: a styled, easy-to-read page of the bills the watcher found.

Runs right after scan.py in the GitHub Action. It:
  1. Merges today's data/latest.json into data/bills_all.json, a running list of
     every bill seen (keyed by bill_id), so the page shows current state, not just today.
  2. Puts each bill in a category and gives it a severity using simple keyword rules.
     No AI is involved, and the page says so.
  3. Writes one self-contained file, docs/index.html (inline CSS, a few lines of
     optional JavaScript for the filters, no outside fonts, scripts or images).

Usage:  python build_page.py [older_latest.json ...]
Extra files are merged first. That was used once to load the earlier scan runs.

Standard library only. It never reads or needs the API key.
Bill data from LegiScan is licensed CC BY 4.0, so the page credits LegiScan.
"""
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

# ---------------------------------------------------------------------------
# Settings you can change
# ---------------------------------------------------------------------------
HIGH_LIVE_DAYS = 120    # High-topic bill counts as High if its last action was this recent
HIGH_PASSED_DAYS = 90   # Any relevant bill Enrolled/Passed this recently counts as High
STALE_DAYS = 90         # Hide a bill (unless High) if the scan has seen no change in this long
FORGET_DAYS = 400       # Remove a bill from data/bills_all.json after this long with no change
MAX_WORDS = 25          # Longest "What it does" text before it gets cut
TOP_N = 5               # How many bills go in "Look at these first"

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
    """Fold one latest.json into the store. Newer runs win; first_seen is kept."""
    run = latest.get("run_date") or TODAY.isoformat()
    for rec in latest.get("new_or_changed") or []:
        bill_id = str(rec.get("bill_id"))
        old = store.get(bill_id)
        if old and old.get("last_changed", "") > run:
            continue
        new = dict(rec)
        new["first_seen"] = old.get("first_seen", run) if old else run
        new["last_changed"] = run
        store[bill_id] = new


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
        return "other", "Low", "Likely noise (matched the exclude list)"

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
    return (federal, name, [(isinstance(p, int), p) for p in parts])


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
# HTML
# ---------------------------------------------------------------------------
e = html.escape

CSS = """
:root{--ink:#1d2433;--muted:#566072;--line:#c3cbd8;--head:#e4eaf3;--zebra:#f5f7fb;--bg:#eef1f5;--brand:#16325c}
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;color:var(--ink);background:var(--bg)}
a{color:#1a4fa0}
.wrap{max-width:1320px;margin:0 auto;padding:0 20px}
header.top{background:var(--brand);color:#fff;padding:18px 0 16px}
header.top h1{margin:0;font-size:26px;letter-spacing:.01em}
header.top p{margin:4px 0 0;color:#d3ddef}
.note{background:#fff8e1;border:1px solid #efd27a;border-left:5px solid #d99a00;padding:9px 14px;border-radius:6px;margin:16px 0}
.glance{display:grid;grid-template-columns:minmax(240px,320px) 1fr;gap:18px;background:#fff;border:1px solid var(--line);border-radius:10px;padding:16px;margin-bottom:14px}
.glance h2{font-size:16px;margin:0 0 8px}
.counts{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
.count{border-radius:8px;padding:10px 6px;text-align:center;font-weight:600;border:1px solid}
.count b{display:block;font-size:30px;line-height:1.1}
.count.High{background:#fde3e1;color:#8c1d15;border-color:#f0a59e}
.count.Medium{background:#ffead2;color:#8a3b00;border-color:#f4b26b}
.count.Low{background:#f3f2df;color:#4c4a33;border-color:#d6d3a8}
.first ol{margin:0;padding-left:22px}
.first li{margin:5px 0}
.first .none{color:var(--muted);margin:0}
.jump{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 12px}
.jump a{background:#fff;border:1px solid var(--line);border-radius:999px;padding:4px 11px;text-decoration:none;color:var(--brand);font-size:14px}
.jump a:hover{background:var(--head)}
.jump a span{color:var(--muted)}
.filters{display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin:0 0 16px;font-size:14px}
.filters select{font:inherit;padding:4px 6px;border:1px solid var(--line);border-radius:6px;background:#fff}
.cat{margin:0 0 26px}
.cat h2{font-size:20px;display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:0 0 2px}
.num{background:var(--brand);color:#fff;border-radius:50%;width:28px;height:28px;display:inline-grid;place-items:center;font-size:14px;flex:none}
.badge{background:#dde4ef;border-radius:999px;padding:1px 10px;font-size:14px;font-weight:600}
.impact{margin:0 0 8px;color:var(--muted)}
details.cat>summary{cursor:pointer;list-style:none}
details.cat>summary::-webkit-details-marker{display:none}
details.cat>summary h2::after{content:"Show";font-size:13px;font-weight:600;color:#1a4fa0;border:1px solid var(--line);border-radius:6px;padding:1px 8px;background:#fff}
details.cat[open]>summary h2::after{content:"Hide"}
table{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--line);table-layout:fixed}
th,td{border:1px solid var(--line);padding:8px 10px;vertical-align:top;text-align:left;overflow-wrap:break-word}
th{background:var(--head);font-size:12.5px;text-transform:uppercase;letter-spacing:.04em;color:#2d3646}
tbody tr:nth-child(even){background:var(--zebra)}
tbody tr.today{background:#fff6d6;box-shadow:inset 5px 0 0 #d99a00}
col.c-state{width:11%}col.c-bill{width:8%}col.c-sev{width:9.5%}col.c-what{width:25.5%}col.c-affect{width:22%}col.c-status{width:13%}col.c-links{width:11%}
.pill{display:inline-block;border-radius:999px;padding:1px 9px;font-size:12.5px;font-weight:700;white-space:nowrap;border:1px solid}
.sev-High{background:#fde3e1;color:#8c1d15;border-color:#f0a59e}
.sev-Medium{background:#ffead2;color:#8a3b00;border-color:#f4b26b}
.sev-Low{background:#f3f2df;color:#4c4a33;border-color:#d6d3a8}
.st-live{background:#e2ecfd;color:#173f7a;border-color:#a8c3ef}
.st-engrossed{background:#ddf3ef;color:#0f5148;border-color:#93d3c7}
.st-passed{background:#ece5fe;color:#43208f;border-color:#bba8f2}
.st-dead{background:#eceef1;color:#454c59;border-color:#c5cad2}
.tag{display:inline-block;margin-top:4px;font-size:11.5px;font-weight:700;color:#7a4b00;background:#ffe9a8;border-radius:4px;padding:0 5px}
.small{display:block;color:var(--muted);font-size:12.5px;margin-top:3px}
.bill{font-weight:700;white-space:nowrap}
td.links a{display:block;margin-bottom:3px}
.hidden-list{margin:8px 0 0;padding-left:20px;font-size:14px}
.hidden-list li{margin:3px 0}
.hidden-list .why{color:var(--muted)}
.empty{background:#fff;border:1px dashed var(--line);border-radius:8px;padding:12px;color:var(--muted)}
footer{border-top:1px solid var(--line);margin-top:30px;padding:14px 0 30px;color:var(--muted);font-size:13.5px}
@media (max-width:820px){
 .wrap{padding:0 12px}
 header.top h1{font-size:22px}
 .glance{grid-template-columns:1fr}
 table,tbody,tr,td{display:block;width:auto}
 table{border:0;background:transparent}
 colgroup,thead{display:none}
 tbody tr,tbody tr:nth-child(even){background:#fff;border:1px solid var(--line);border-radius:8px;margin:0 0 10px;padding:8px 10px}
 tbody tr.today{background:#fff6d6}
 td{border:0;padding:3px 0;display:grid;grid-template-columns:88px minmax(0,1fr);gap:8px}
 td::before{content:attr(data-label);font-weight:600;color:var(--muted);font-size:12.5px;padding-top:1px}
 td.links a{display:inline;margin-right:12px}
 td[data-label="Could affect us"]{display:none}
}
@media print{.jump,.filters{display:none}details.cat>summary h2::after{display:none}}
"""

JS = """
(function(){
  var box=document.getElementById('filters'); if(!box) return; box.hidden=false;
  var st=document.getElementById('f-state'), sv=document.getElementById('f-sev'),
      none=document.getElementById('no-match');
  function apply(){
    var total=0;
    document.querySelectorAll('.cat').forEach(function(sec){
      var n=0;
      sec.querySelectorAll('tbody tr').forEach(function(tr){
        var ok=(!st.value||tr.dataset.state===st.value)&&(!sv.value||tr.dataset.sev===sv.value);
        tr.hidden=!ok; if(ok) n++;
      });
      sec.hidden=(n===0); var b=sec.querySelector('.badge'); if(b) b.textContent=n; total+=n;
      if(sec.tagName==='DETAILS' && (st.value||sv.value) && n) sec.open=true;
    });
    none.hidden=total>0;
  }
  st.addEventListener('change',apply); sv.addEventListener('change',apply);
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


def row(rec, latest_run):
    state = rec.get("state") or ""
    status_date = nice_date(rec.get("last_action_date") or rec.get("status_date"))
    action = shorten(" ".join(str(rec.get("last_action") or "").split()), 9)
    tag = ""
    if rec.get("last_changed") == latest_run:
        tag = '<span class="tag">{}</span>'.format(
            "NEW in latest scan" if rec.get("reason") == "new" else "CHANGED in latest scan")
    cells = [
        ("State", e(STATE_NAMES.get(state, state))),
        ("Bill", f'<span class="bill">{e(rec.get("bill_number") or "")}</span>{tag}'),
        ("Severity", f'<span class="pill sev-{rec["_sev"]}">{rec["_sev"]}</span>'),
        ("What it does", e(rec["_headline"])),
        ("Could affect us", e(rec["_impact"])),
        ("Status", f'<span class="pill {status_class(rec)}">{e(str(rec.get("status") or ""))}</span>'
                   f'<span class="small">{e(status_date)}</span>'
                   + (f'<span class="small">{e(action)}</span>' if action else "")),
        ("Links", link(rec.get("url"), "Read the bill") + link(rec.get("state_link"), "State page")),
    ]
    tds = "".join('<td data-label="{}"{}><div>{}</div></td>'.format(
        e(label), ' class="links"' if label == "Links" else "", content) for label, content in cells)
    css = ' class="today"' if tag else ""
    return f'<tr{css} data-state="{e(state)}" data-sev="{rec["_sev"]}">{tds}</tr>'


def table(recs, latest_run):
    head = ("<thead><tr><th>State</th><th>Bill</th><th>Severity</th><th>What it does</th>"
            "<th>How it could affect Marrick</th><th>Status</th><th>Links</th></tr></thead>")
    cols = "".join(f'<col class="c-{c}">' for c in
                   ("state", "bill", "sev", "what", "affect", "status", "links"))
    body = "".join(row(r, latest_run) for r in sorted(recs, key=bill_sort_key))
    return f"<table><colgroup>{cols}</colgroup>{head}<tbody>{body}</tbody></table>"


def build_html(store, latest):
    latest_run = latest.get("run_date", "")
    sections = {c[0]: [] for c in CATEGORIES}
    sections["dead"] = []
    hidden = []
    for rec in store.values():
        rec = dict(rec)
        category, severity, hidden_reason = classify(rec)
        impact = next(c[2] for c in CATEGORIES if c[0] == category)
        rec.update(_cat=category, _sev=severity, _impact=impact, _headline=headline(rec))
        if hidden_reason:
            rec["_why"] = hidden_reason
            hidden.append(rec)
        elif rec.get("status_code") in STATUS_DEAD:
            sections["dead"].append(rec)
        else:
            sections[category].append(rec)

    shown = [r for recs in sections.values() for r in recs]
    counts = {s: sum(1 for r in shown if r["_sev"] == s) for s in ("High", "Medium", "Low")}
    top = sorted((r for r in shown if r["_sev"] == "High"),
                 key=lambda r: (STATUS_RANK.get(r.get("status_code"), 0),
                                r.get("last_action_date") or ""), reverse=True)[:TOP_N]

    order = [(c[0], c[1], c[2]) for c in CATEGORIES] + [
        ("dead", "For awareness: died this session",
         "Dead or vetoed bills on the top topics. Similar bills often come back next session.")]

    out = []
    out.append(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>Marrick Legislative Watch</title>
<style>{CSS}</style></head><body>
<header class="top"><div class="wrap">
<h1>Marrick Legislative Watch</h1>
<p>Updated {e(mountain_now())} &middot; {len(shown)} bills shown &middot;
latest scan ({e(nice_date(latest_run))}): {len(latest.get("new_or_changed") or [])} new or changed</p>
</div></header>
<main class="wrap">
<p class="note"><strong>Auto-generated from LegiScan keyword search. Not reviewed by a person.</strong>
Descriptions come from bill titles, not full text. Categories and severity come from simple
keyword rules, so always open the bill before acting on it.</p>
<section class="glance" aria-label="At a glance">
<div><h2>At a glance</h2><div class="counts">""")
    for sev in ("High", "Medium", "Low"):
        out.append(f'<div class="count {sev}"><b>{counts[sev]}</b>{sev}</div>')
    out.append('</div></div><div class="first"><h2>Look at these first</h2>')
    if top:
        out.append("<ol>")
        for r in top:
            url = safe_url(r.get("url"))
            name = f'{e(STATE_NAMES.get(r.get("state"), r.get("state") or ""))} {e(r.get("bill_number") or "")}'
            name = f'<a href="{e(url)}" target="_blank" rel="noopener noreferrer"><strong>{name}</strong></a>' \
                if url else f"<strong>{name}</strong>"
            out.append(f'<li>{name}: {e(r["_headline"])} '
                       f'<span class="pill {status_class(r)}">{e(str(r.get("status") or ""))}</span></li>')
        out.append("</ol>")
    else:
        out.append('<p class="none">No High-severity bills right now.</p>')
    out.append("</div></section>")

    out.append('<nav class="jump" aria-label="Jump to a category">')
    for number, (key, title, _impact) in enumerate(order, 1):
        out.append(f'<a href="#cat-{key}">{number}. {e(title)} <span>({len(sections[key])})</span></a>')
    if hidden:
        out.append(f'<a href="#not-shown">Not shown <span>({len(hidden)})</span></a>')
    out.append("</nav>")

    states = sorted({r.get("state") for r in shown if r.get("state")},
                    key=lambda s: (s == "US", STATE_NAMES.get(s, s)))
    out.append('<div class="filters" id="filters" hidden>'
               '<label>State <select id="f-state"><option value="">All states</option>')
    out.extend(f'<option value="{e(s)}">{e(STATE_NAMES.get(s, s))}</option>' for s in states)
    out.append('</select></label><label>Severity <select id="f-sev"><option value="">All</option>'
               '<option>High</option><option>Medium</option><option>Low</option></select></label></div>'
               '<p class="empty" id="no-match" hidden>No bills match these filters.</p>')

    for number, (key, title, impact) in enumerate(order, 1):
        recs = sections[key]
        heading = (f'<h2><span class="num">{number}</span>{e(title)} '
                   f'<span class="badge">{len(recs)}</span></h2>')
        body = table(recs, latest_run) if recs else '<p class="empty">Nothing here right now.</p>'
        if key == "dead":
            out.append(f'<details class="cat" id="cat-{key}"><summary>{heading}</summary>'
                       f'<p class="impact">{e(impact)}</p>{body}</details>')
        else:
            out.append(f'<section class="cat" id="cat-{key}">{heading}'
                       f'<p class="impact">{e(impact)}</p>{body}</section>')

    if hidden:
        out.append(f'<details id="not-shown"><summary><strong>Not shown above ({len(hidden)})</strong>: '
                   'likely noise, died on a lower-priority topic, or no change in a long time. '
                   'Listed so nothing disappears silently.</summary><ul class="hidden-list">')
        for r in sorted(hidden, key=bill_sort_key):
            name = f'{STATE_NAMES.get(r.get("state"), r.get("state") or "")} {r.get("bill_number") or ""}'
            label = link(r.get("url"), name) or e(name)
            out.append(f'<li>{label}: {e(shorten(str(r.get("title") or ""), 14))} '
                       f'<span class="why">({e(r["_why"])})</span></li>')
        out.append("</ul></details>")

    out.append(f"""</main>
<footer><div class="wrap">
Bill data from <a href="https://legiscan.com" target="_blank" rel="noopener noreferrer">LegiScan</a>,
licensed <a href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noopener noreferrer">CC BY 4.0</a>.
Generated automatically each day from public bill information. Not legal advice.
</div></footer>
<script>{JS}</script>
</body></html>
""")
    return "".join(out)


def main():
    store_doc = load_json(ALL_FILE, {"bills": {}})
    store = store_doc.get("bills", {})
    for extra in sys.argv[1:]:
        merge(store, load_json(Path(extra), {}))
    latest = load_json(LATEST_FILE, {})
    merge(store, latest)
    forget_old(store)

    ALL_FILE.write_text(json.dumps({"attribution": ATTRIBUTION, "bills": store},
                                   indent=2, sort_keys=True))
    DOCS.mkdir(exist_ok=True)
    (DOCS / ".nojekyll").touch()  # tell GitHub Pages to serve the file as is
    PAGE_FILE.write_text(build_html(store, latest))
    print(f"Page built: {len(store)} bills in store, written to {PAGE_FILE}")


if __name__ == "__main__":
    main()
