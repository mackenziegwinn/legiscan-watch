#!/usr/bin/env python3
"""
Marrick LegiScan watcher.

Runs once a day (via GitHub Actions). It:
  1. Runs a handful of full-text searches across ALL states (getSearchRaw).
  2. Compares each bill's change_hash to what it saw last time (data/state.json).
  3. Fetches full detail (getBill) only for bills that are new or changed.
  4. Uses any getBill calls left over (out of MAX_DETAIL_CALLS) to look up the
     introduced date of bills already in data/bills_all.json that do not have one yet.
  5. Writes data/latest.json (what is new/changed today) and data/state.json.

Uses only the Python standard library. The API key comes from the
LEGISCAN_API_KEY environment variable (a GitHub secret). Never put it in a file.

Query budget (free key = 10,000/month): ~10 searches + up to MAX_DETAIL_CALLS
getBill calls per day, so at most about 2,100/month at the defaults.
Bill data from LegiScan is licensed CC BY 4.0: credit LegiScan when you use it.
"""
import datetime
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.legiscan.com/"
KEY = os.environ.get("LEGISCAN_API_KEY", "").strip()

DATA = Path("data")
STATE_FILE = DATA / "state.json"
LATEST_FILE = DATA / "latest.json"
REPORT_FILE = DATA / "report.md"
ALL_FILE = DATA / "bills_all.json"  # running list kept by build_page.py

# Only keep search hits at or above this relevance (0-100). Lower = more bills, more queries.
MIN_RELEVANCE = float(os.environ.get("MIN_RELEVANCE", "60"))
# Max getBill calls per run. Extra bills roll over to the next day (highest relevance first).
MAX_DETAIL_CALLS = int(os.environ.get("MAX_DETAIL_CALLS", "60"))
# LegiScan asks for roughly 2 requests/second at most; stay well under.
SLEEP_SECONDS = 0.7
# year=2 means "current" sessions. (1=all, 3=recent, 4=prior)
SEARCH_YEAR = 2

# Edit this list freely. Quote phrases; AND / OR are supported by LegiScan full-text search.
QUERIES = [
    '"letter of protection"',
    '"medical factoring"',
    '"litigation financing" OR "litigation funding" OR "third-party litigation"',
    '"past medical expenses" AND "reasonable value"',
    '"past medical expenses" AND "amount paid"',
    '"collateral source"',
    '"phantom damages"',
    '"medical lien" OR "provider lien" OR "hospital lien"',
    '"commercial financing" AND disclosure AND "medical"',
]

STATUS_TEXT = {0: "Prefiled", 1: "Introduced", 2: "Engrossed", 3: "Enrolled",
               4: "Passed", 5: "Vetoed", 6: "Failed/Dead"}

# Words that make a bill look relevant to Marrick when they appear in its title/description.
RELEVANT_TERMS = [
    "letter of protection", "factoring", "litigation financing", "litigation funding",
    "third-party litigation", "third party litigation", "medical expenses", "past medical",
    "collateral source", "phantom", "medical lien", "provider lien", "tort", "damages",
    "medical debt", "commercial financing",
]

queries_used = 0


def scrub(text):
    return str(text).replace(KEY, "***") if KEY else str(text)


def call(op, **params):
    """One LegiScan API call. Checks status, retries on network errors, never prints the key."""
    global queries_used
    params.update(key=KEY, op=op)
    url = API + "?" + urllib.parse.urlencode(params)
    data = None
    request = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; MarrickLegiscanWatch/1.0; internal bill monitor)",
        "Accept": "application/json",
    })
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=60) as resp:
                data = json.load(resp)
            break
        except Exception as exc:  # noqa: BLE001
            print(f"  attempt {attempt + 1} for {op} failed: {scrub(exc)}", flush=True)
            if attempt == 2:
                raise RuntimeError(f"{op} failed: {scrub(exc)}") from None
            time.sleep(5 * (attempt + 1))
    queries_used += 1
    time.sleep(SLEEP_SECONDS)
    if data.get("status") != "OK":
        raise RuntimeError(f"{op} returned status={data.get('status')} "
                           f"{scrub(data.get('alert', ''))}")
    return data


def find_bills(node, out):
    """Collect every dict that looks like a search hit, whatever the nesting."""
    if isinstance(node, dict):
        if "bill_id" in node and "change_hash" in node:
            out.append(node)
            return
        for value in node.values():
            find_bills(value, out)
    elif isinstance(node, list):
        for value in node:
            find_bills(value, out)


def to_float(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"bills": {}}


def summarize_bill(bill, reason, found):
    history = bill.get("history") or []
    last = max(history, key=lambda h: h.get("date", ""), default={})
    dates = [h["date"] for h in history if h.get("date")]
    session = bill.get("session") or {}
    status = bill.get("status")
    return {
        "bill_id": str(bill.get("bill_id")),
        "state": bill.get("state"),
        "bill_number": bill.get("bill_number"),
        "title": bill.get("title"),
        "description": bill.get("description"),
        "status_code": status,
        "status": STATUS_TEXT.get(status, str(status)),
        "status_date": bill.get("status_date"),
        "introduced_date": min(dates) if dates else None,  # earliest action in the bill's history
        "last_action_date": last.get("date"),
        "last_action": last.get("action"),
        "session": session.get("session_name"),
        "url": bill.get("url"),
        "state_link": bill.get("state_link"),
        "change_hash": bill.get("change_hash"),
        "reason": reason,  # "new" or "changed"
        "relevance": found["relevance"],
        "matched_queries": sorted(set(found["queries"])),
    }


def is_dead(rec):
    return rec.get("status_code") == 6


def looks_relevant(rec):
    text = f"{rec.get('title') or ''} {rec.get('description') or ''}".lower()
    return any(term in text for term in RELEVANT_TERMS)


def bill_line(rec):
    desc = (rec.get("description") or rec.get("title") or "").strip()
    if len(desc) > 280:
        desc = desc[:277] + "..."
    marker = "NEW" if rec["reason"] == "new" else "CHANGED"
    return (f"- **{rec['state']} {rec['bill_number']}** [{marker}] ({rec['status']}, "
            f"last action {rec.get('last_action_date')}: {rec.get('last_action')})\n"
            f"  {rec.get('title')}\n"
            f"  {desc}\n"
            f"  {rec.get('session')} | LegiScan: {rec.get('url')} | State site: {rec.get('state_link')}")


def build_report(reported, today, deferred_count):
    active = [r for r in reported if not is_dead(r)]
    sections = [
        ("Active and likely relevant", [r for r in active if looks_relevant(r)]),
        ("Active, keywords not in the summary (may be noise, check quickly)",
         [r for r in active if not looks_relevant(r)]),
        ("Dead or failed this session (for awareness, expect refiling)",
         [r for r in reported if is_dead(r)]),
    ]
    lines = [f"LegiScan daily scan {today}: {len(reported)} new or changed bills "
             f"({deferred_count} more waiting for the next run).", ""]
    for title, items in sections:
        if not items:
            continue
        items.sort(key=lambda r: r["relevance"], reverse=True)
        lines.append(f"## {title} ({len(items)})")
        lines.append("")
        for rec in items:
            lines.append(bill_line(rec))
        lines.append("")
    lines.append("Bill data from LegiScan (https://legiscan.com), CC BY 4.0.")
    body = "\n".join(lines)
    return body[:60000]  # GitHub issue bodies max out near 65,000 characters


def main():
    if not KEY:
        sys.exit("LEGISCAN_API_KEY is not set")
    DATA.mkdir(exist_ok=True)
    today = datetime.date.today().isoformat()
    state = load_state()
    bills = state["bills"]
    errors = []

    # 1. Searches
    found = {}
    for query in QUERIES:
        try:
            data = call("getSearchRaw", state="ALL", query=query, year=SEARCH_YEAR)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"search {query}: {scrub(exc)}")
            if len(errors) >= 2 and not found:
                errors.append("Stopping early: first two searches failed")
                break
            continue
        result = data.get("searchresult", data)
        summary = result.get("summary", {}) if isinstance(result, dict) else {}
        if to_float(summary.get("page_total"), 1) > 1:
            errors.append(f"search {query}: more than one page of results; only page 1 read")
        hits = []
        find_bills(result, hits)
        for hit in hits:
            bill_id = str(hit["bill_id"])
            relevance = to_float(hit.get("relevance"), 100.0)
            if relevance < MIN_RELEVANCE:
                continue
            entry = found.setdefault(bill_id, {
                "change_hash": hit.get("change_hash"), "relevance": relevance, "queries": []})
            entry["relevance"] = max(entry["relevance"], relevance)
            entry["queries"].append(query)

    # 2. Decide which bills need detail
    todo = []
    for bill_id, entry in found.items():
        previous = bills.get(bill_id)
        if previous is None:
            todo.append((bill_id, "new"))
        elif previous.get("change_hash") != entry["change_hash"]:
            todo.append((bill_id, "changed"))
    todo.sort(key=lambda item: found[item[0]]["relevance"], reverse=True)
    to_fetch, deferred = todo[:MAX_DETAIL_CALLS], todo[MAX_DETAIL_CALLS:]

    # 3. Fetch detail for those
    reported = []
    for bill_id, reason in to_fetch:
        try:
            bill = call("getBill", id=bill_id).get("bill", {})
        except Exception as exc:  # noqa: BLE001
            errors.append(f"getBill {bill_id}: {scrub(exc)}")
            continue
        reported.append(summarize_bill(bill, reason, found[bill_id]))
        previous = bills.get(bill_id, {})
        bills[bill_id] = {
            # Store the hash as seen in search results: that is what we compare against next run.
            "change_hash": found[bill_id]["change_hash"],
            "first_seen": previous.get("first_seen", today),
            "last_reported": today,
        }

    # 3b. Spare getBill calls: fill in introduced dates for bills already on the page.
    # These are not reported as new or changed; build_page.py just adds the date.
    introduced = []
    spare = MAX_DETAIL_CALLS - len(to_fetch)
    if spare > 0 and ALL_FILE.exists():
        try:
            stored = json.loads(ALL_FILE.read_text()).get("bills", {})
        except ValueError:
            stored = {}
        fetched = {bill_id for bill_id, _ in to_fetch}
        missing = [b for b, rec in stored.items() if "introduced_date" not in rec and b not in fetched]
        for bill_id in missing[:spare]:
            try:
                bill = call("getBill", id=bill_id).get("bill", {})
            except Exception as exc:  # noqa: BLE001
                errors.append(f"getBill {bill_id} (introduced date): {scrub(exc)}")
                continue
            dates = [h["date"] for h in bill.get("history") or [] if h.get("date")]
            introduced.append({"bill_id": bill_id, "introduced_date": min(dates) if dates else None})

    # 4. Write results (always, so the repo gets a commit every day)
    latest = {
        "run_date": today,
        "attribution": "Bill data from LegiScan (https://legiscan.com), CC BY 4.0",
        "queries_used_this_run": queries_used,
        "search_hits_above_threshold": len(found),
        "new_or_changed": reported,
        "deferred_to_next_run": len(deferred),
        "introduced_dates": introduced,
        "errors": errors,
    }
    REPORT_FILE.unlink(missing_ok=True)
    if reported:
        REPORT_FILE.write_text(build_report(reported, today, len(deferred)))
    LATEST_FILE.write_text(json.dumps(latest, indent=2))
    STATE_FILE.write_text(json.dumps(state, indent=2, sort_keys=True))
    print(f"{today}: {len(found)} hits, {len(reported)} reported, "
          f"{len(deferred)} deferred, {queries_used} queries, {len(errors)} errors")
    for message in errors:
        print("ERROR:", message)
    if errors and not reported and not found:
        sys.exit("All searches failed; see data/latest.json")


if __name__ == "__main__":
    main()
