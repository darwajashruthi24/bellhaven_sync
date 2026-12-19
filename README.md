# Bellhaven ⇄ CRM ownership sync

A daily job that pulls every community from the Bellhaven Senior Living website, works out which CRM account it belongs to, and turns each difference into a proposal. A reviewer approves or rejects each one in a small local web app. **The pipeline never writes to the CRM. Only the Approve button does.**

```
website ──scraper──▶ locations ─┐
                                ├─▶ matcher (pure function) ─▶ proposals ─▶ SQLite queue ─▶ review app ─▶ CRM API
CRM API ──accounts, contacts────┘                                              ▲  (fingerprints)      (approve only)
                                                                    daily cron / GitHub Actions
```

## Quick start (Windows, PowerShell)

```powershell
cd bellhaven_sync
python -m venv .venv; .venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env        # then put your token in BH_CRM_TOKEN
python -m pytest -q tests     # 8 offline tests against captured fixtures
python -m bhsync.pipeline     # scrape + match + queue (read-only)
python -m bhsync.app          # http://127.0.0.1:5000
```

On macOS or Linux, use `source .venv/bin/activate` and `cp` instead.

## Layout

| File | Role |
|---|---|
| `bhsync/scraper.py` | Crawls the paginated `/communities` directory **plus** any community links on `/` and `/about`. Then it parses each detail page for name, street, city, state, zip, care offerings, administrator and phone. |
| `bhsync/normalize.py` | Normalizes street suffixes and directionals (`Boulevard→blvd`, `Northwest→nw`, `Pk→pike`), names (`&→and`, `Rehab→Rehabilitation`, `Centre→Center`), zips and phones. Also maps website care offerings to the CRM picklist. |
| `bhsync/matcher.py` | A pure function: (locations, accounts, contacts, parent id) → proposals plus a per-location report. It does no I/O, so it is fully unit-tested. |
| `bhsync/store.py` | SQLite tables for `runs` and `proposals`. `fingerprint` is UNIQUE. |
| `bhsync/executor.py` | Applies one approved proposal. It has a drift guard and can resume after a failure. |
| `bhsync/app.py` | Flask review UI with Queue, Approved, Rejected, Failed, Stale and Run report tabs, and a "Run pipeline now" button. |
| `bhsync/pipeline.py` | The daily entry point. It also saves dated snapshots of the scrape and the CRM pull to `data/snapshots/`. |
| `.github/workflows/daily-sync.yml`, `schedule.cron` | Schedule configuration. |
| `tests/` | Fixtures captured from the live site and the CRM on 2026-12-17, plus the tests. |

## Matching rules

For each website location:

1. **Address match (primary key).** The normalized street must match, plus either the same zip or the same city and state. Formatting differences such as `199 Barks Road West` vs `199 Barks Rd W` count as the same address and are **not** rewritten. Only accounts that are still "live" are considered, meaning `duplicate_of_account` and `chow_current_account` are both empty. Retired records therefore never match again.
2. **Name + city fallback.** This applies only when no address matches. An account in the same city with a near-identical name (similarity ≥ 0.9) is accepted if either:
   - the CRM street isn't a physical address (blank or a PO Box), or
   - the website administrator is a contact on the account, or the phone matches.

   Otherwise the account becomes a **weak match**. This is a separate, low-confidence proposal with the recommendation "reject", so a human rules on it explicitly.
3. **No match → create** a new account under Bellhaven. Look-alikes that were considered and rejected appear in the evidence.
4. **Several accounts at one address → duplicates.** The survivor is chosen by these rules, in order:
   1. it has billing history
   2. the website administrator is one of its contacts
   3. it is already under Bellhaven
   4. it has any contacts
   5. it has any parent
   6. name similarity
   7. account id (as a deterministic tie-break)

   Each loser gets `duplicate_of_account = survivor`, `status = Inactive`, and a note. The note also says how many contacts are left on the losing record.
5. **Parent.** If the survivor isn't under Bellhaven, the CHOW SOP applies:
   - **lifetime_revenue > 0 AND outstanding_ar > 0 → CHOW.** The old account is left untouched. A new account is created under Bellhaven from the website data. Then the old account's `chow_current_account` is set to the new id. No other proposal ever edits that old account.
   - **Otherwise → re-parent directly.**
6. **Field fixes.** The name is updated when it differs from the website. Street, city, state and zip are updated only when they differ *after* normalization. `care_type` is updated only when it isn't one of the mapped website offerings. Phone and administrator are not in scope; they are used only as corroborating evidence.

For CRM accounts under the Bellhaven parent that the website no longer lists:

- **Another owner already has an account at the same street and zip:**
  - If the account has revenue and open AR, set `chow_current_account` on the Bellhaven account to that existing account. A third record would just be a duplicate, so none is created.
  - Otherwise, re-parent it to the other owner.
- **No such account:** set `status = Needs Review` and add a note. The parent is **left alone**. We know Bellhaven dropped the community, but not who owns it now. Guessing would put a wrong link in front of sales, and a "Needs Review" flag is honest.

## What the first run finds (2026-12-17 data)

35 website locations: 12 confident matches, 19 matches that need fixes, and 4 new locations. There are also 3 Bellhaven accounts no longer on the site. That produces 32 proposals:

| Kind | Count | Items |
|---|---|---|
| CHOW (SOP) | 3 | **Tiffin** (revenue 84,000 / AR 12,400) and **Marietta** (51,250 / 3,800) are under Cedar Trail: new Bellhaven accounts are created and the old ones keep their parent. **Sandusky** has left Bellhaven (130,000 / 5,200): Millstone already has *Millstone Care of Sandusky* at the same address, so the chow pointer goes to that existing account. |
| Re-parent | 4 | **Lima** (Harborview; revenue 47,000 but AR 0, so direct), **Findlay** (no parent; AR 0), **Zanesville** (Cedar Trail), **Kettering** survivor (Harborview). |
| Duplicates | 7 | Port Clinton, Erie, and Monroe ×2 (leftover Harborview/Cedar Trail records), Kettering ×2, and the Owosso double entry. |
| Field fixes | 11 | Names for Grove City, Sycamore Ridge, Arbors/Dayton, Ashland, Kettering, Zanesville, Chagrin Falls (was *Riverbend Manor*), Willow Creek (was *Sunny Acres*) and Chesterton (was *Chesterton Senior Commons*). Ashtabula's street goes from PO Box to physical address. Portsmouth's zip goes from 45626 to 45662. |
| New accounts | 4 | Batavia, Carlisle PA, Union Square (New Albany), Amberly Manor (Hudson OH). |
| Weak match | 1 | *Union Square Senior Living* (Juniper Point, 240 Market St). **Recommend reject**: different street, administrator and phone, so it is a different building. |
| Not on website | 2 | Alliance and Coldwater → Needs Review. |

Traps the matcher avoids, all covered by tests:

- **Bellhaven of Carlisle** (PA) is not **Bellhaven of New Carlisle** (OH).
- **Amberly Manor** on the site is in Hudson, OH. The CRM *Amberly Manor* is in Colorado Springs under Juniper Point.
- The Juniper *Union Square Senior Living* is not *Bellhaven at Union Square*.
- **Bellhaven Meadows of Findlay** is missing from the paginated directory. It is linked only from the home-page announcement, so a directory-only scraper reports 34 locations instead of 35.

## Suggested review and 2-minute demo

1. Run `python -m bhsync.pipeline`. It should report 35 locations, 121 accounts and 32 new proposals. Then open the app and click **Run report** to show how all 35 locations are classified.
2. **Approve** a CHOW item, such as *Bellhaven of Tiffin*. Show the revenue/AR row, the SOP line, and the "What will be written" block. Approve it, then open the old account in the CRM browser (link in the card): the parent is still Cedar Trail and `chow_current_account` points to the new Bellhaven account.
3. **Reject** the *Weak match: Bellhaven at Union Square ↔ Union Square Senior Living*. Point out the different street, administrator and phone. Approve the matching "New location" proposal instead.
4. Click **Run pipeline now**. The flash message should say 0 new proposals: the remaining pending items are only counted as already known, and nothing you decided comes back.
5. Work through the rest. Every other item is approve-able on this data. The only one I'd think twice about is Ashtabula (see below).

## Judgment calls

- **Survivor for Kettering.** None of the three records has revenue or contacts. I kept *Kettering Care Centre* because it is already inside the acquired Harborview hierarchy, which the About page says Bellhaven absorbed in 2025. Any of the three would be defensible.
- **Ashtabula PO Box.** The account matched on name + city because a PO Box says nothing about location. I proposed the physical address. If billing really wants the PO Box, reject it. The decision is remembered.
- **Sunny Acres → Bellhaven Willow Creek.** This rename is *medium* confidence. The address and care type match exactly, but there is no contact to corroborate it.
- **Harborview parent account.** Once its children move, Harborview has no live facilities. I left the parent account alone rather than inactivating it, because it is still useful history.
- **Contacts on duplicate records** stay where they are, and the note on each duplicate says so. Moving contacts would be the next feature.

## Safety and re-run behavior

- **Idempotent.** Each proposal has a fingerprint: a hash of its kind, its key (account id or location slug) and the field values it would write. Notes and drift guards are excluded from the hash. A fingerprint that has ever been queued is never inserted again, so approved and rejected items never come back. After approval, the CRM itself no longer differs, so the matcher stops generating the item anyway. A test checks this: after approving everything, a second run proposes nothing except the already-rejected items, and the store suppresses those.
- **Stale handling.** A pending proposal that the latest run no longer generates moves to "Stale". This happens when someone fixed the CRM by hand or the website changed. It returns to the queue if it is needed again.
- **Drift guard.** Every update carries the values it expects to overwrite. The executor re-reads the account first and refuses to write if the account has changed since the proposal was made.
- **Resumable CHOW.** The id of the newly created account is saved before the second step runs. If the second step fails, Retry finishes it without creating another account. This is also tested.
- **Mutual exclusion.** "New account" and "Weak match" for the same location can't both be approved.
- **Scrape sanity check.** If fewer than 5 locations come back, the run aborts. A broken page must not trigger a wave of "not on website" flags.

## Schedule

- `.github/workflows/daily-sync.yml` runs daily at 10:17 UTC (05:17 ET). It runs the tests, then the pipeline (read-only), and commits `data/bhsync.db` back to the repo so the fingerprints persist between runs. In production this would be a shared Postgres table that the review app reads too.
- `schedule.cron` has the equivalent crontab line and a Windows `schtasks` command for running both the job and the review app on one machine.

## How I checked the AI-written code

I captured the live website and CRM into `tests/fixtures/`. Before writing the matcher, I worked out the expected answer for every one of the 35 locations and the 121 accounts by hand. The tests assert that answer: classification counts, the exact CHOW and re-parent sets, every duplicate→survivor pair, and the traps above. They also test end-to-end convergence, the drift guard, CHOW retry and the scraper parser, using an in-memory fake CRM that applies the sandbox's validation rules. Those rules come from probing the API: the mutable field list, the allowed `status` values, and the requirement that `parent_id` exists.

Time spent: _fill in_
