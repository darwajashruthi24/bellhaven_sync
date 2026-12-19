"""Daily job: scrape -> pull CRM -> match -> queue proposals.

Never writes to the CRM. Writing only happens from the review app, one
approved proposal at a time.

    python -m bhsync.pipeline
"""
from __future__ import annotations

import json
import sys
from datetime import date

from . import config, store
from .crm import CRM
from .matcher import build_proposals
from .scraper import scrape


def find_parent_id(accounts: list[dict], name: str) -> str:
    hits = [a for a in accounts if a["name"].strip().lower() == name.strip().lower()]
    if len(hits) != 1:
        raise SystemExit(f"Expected exactly one parent account named {name!r}, found {len(hits)}")
    return hits[0]["account_id"]


def run() -> dict:
    if not config.CRM_TOKEN:
        raise SystemExit("Set BH_CRM_TOKEN (env var or .env file)")
    con = store.connect(config.DB_PATH)
    run_id = store.start_run(con)

    locations = [l.to_dict() for l in scrape(config.SITE_BASE)]
    if len(locations) < 5:  # guard against a broken scrape inactivating half the CRM
        raise SystemExit(f"Scrape returned only {len(locations)} locations - aborting, nothing queued.")
    crm = CRM(config.CRM_BASE, config.CRM_TOKEN)
    accounts, contacts = crm.accounts(), crm.contacts()
    parent_id = find_parent_id(accounts, config.PARENT_NAME)

    today = date.today().isoformat()
    config.SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    (config.SNAPSHOT_DIR / f"{today}_locations.json").write_text(json.dumps(locations, indent=2))
    (config.SNAPSHOT_DIR / f"{today}_accounts.json").write_text(json.dumps(accounts, indent=2))

    proposals, report = build_proposals(locations, accounts, contacts, parent_id, today=today)
    new, known, stale = store.upsert_proposals(con, run_id, proposals)
    store.finish_run(con, run_id, len(locations), len(accounts), new, known, stale, report)

    counts: dict = {}
    for r in report:
        counts[r["classification"]] = counts.get(r["classification"], 0) + 1
    summary = {"run_id": run_id, "locations": len(locations), "accounts": len(accounts),
               "classification": counts, "proposals_generated": len(proposals),
               "new_in_queue": new, "already_known_skipped": known, "stale": stale}
    print(json.dumps(summary, indent=2))
    return summary


if __name__ == "__main__":
    sys.exit(0 if run() else 1)
