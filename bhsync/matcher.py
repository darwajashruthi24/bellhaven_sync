"""Match website locations to CRM accounts and turn the differences into
reviewable proposals.

Pure function of (locations, accounts, contacts, parent_id): no I/O, so it is
fully testable from fixtures and safe to re-run.

Classification per website location
  confident_match   exactly one live CRM account, nothing to change
  match_needs_fix   matched, but name/address/care type/parent/duplicates need work
  new_location      no CRM account -> create one under Bellhaven
Per CRM account under Bellhaven that the website no longer lists
  orphan            -> CHOW / re-parent if another owner's account exists at the
                       same address, otherwise flag Needs Review
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict

from .normalize import (
    is_po_box, map_care, name_similarity, norm_city, norm_name, norm_phone,
    norm_state, norm_street, norm_zip,
)

PARENT_SUFFIX = "(parent account)"


# --------------------------------------------------------------------------- helpers
def is_parent(acct: dict, child_parent_ids: set[str]) -> bool:
    return acct["name"].lower().endswith(PARENT_SUFFIX) or acct["account_id"] in child_parent_ids


def has_billing_history(a: dict) -> bool:
    """SOP: revenue history AND outstanding AR > 0 -> preserve old account (CHOW)."""
    return float(a.get("lifetime_revenue") or 0) > 0 and float(a.get("outstanding_ar") or 0) > 0


def is_live(a: dict) -> bool:
    """A record that still represents the facility (not a retired dup / pre-CHOW record)."""
    return not a.get("duplicate_of_account") and not a.get("chow_current_account")


def same_address(loc: dict, a: dict) -> bool:
    if not a.get("billing_street") or norm_street(a["billing_street"]) != norm_street(loc["street"]):
        return False
    same_zip = norm_zip(a.get("billing_zip")) == norm_zip(loc["zip"])
    same_city = (norm_city(a.get("billing_city")) == norm_city(loc["city"])
                 and norm_state(a.get("billing_state")) == norm_state(loc["state"]))
    return same_zip or same_city


def fingerprint(kind: str, key: str, ops: list[dict]) -> str:
    """Stable identity of a proposal. Notes and drift guards are excluded so that
    rewording a note does not resurrect a decision that was already made."""
    core = [{k: ({f: v for f, v in o[k].items() if f != "note"} if isinstance(o[k], dict) else o[k])
             for k in sorted(o) if k != "expect"} for o in ops]
    raw = json.dumps({"kind": kind, "key": key, "ops": core}, sort_keys=True)
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def _append_note(existing: str, new: str) -> str:
    existing = (existing or "").strip()
    return new if not existing else (existing if new in existing else f"{existing}\n{new}")


def _crm_view(a: dict, parents: dict) -> dict:
    return {
        "account_id": a["account_id"], "name": a["name"],
        "parent": parents.get(a.get("parent_id"), a.get("parent_id") or "(none)"),
        "address": f'{a.get("billing_street","")}, {a.get("billing_city","")}, {a.get("billing_state","")} {a.get("billing_zip","")}',
        "care_type": a.get("care_type", ""), "status": a.get("status", ""), "phone": a.get("phone", ""),
        "lifetime_revenue": a.get("lifetime_revenue", 0), "outstanding_ar": a.get("outstanding_ar", 0),
    }


def _loc_view(loc: dict) -> dict:
    return {
        "name": loc["name"], "address": f'{loc["street"]}, {loc["city"]}, {loc["state"]} {loc["zip"]}',
        "care_offerings": ", ".join(loc.get("care_offerings", [])),
        "administrator": loc.get("administrator", ""), "phone": loc.get("phone", ""), "url": loc.get("url", ""),
        "parent": "Bellhaven Senior Living (listed on its website)",
    }


def new_account_fields(loc: dict, parent_id: str, note: str) -> dict:
    care = map_care(loc.get("care_offerings", []))
    return {
        "name": loc["name"], "parent_id": parent_id, "status": "Active",
        "billing_street": loc["street"], "billing_city": loc["city"],
        "billing_state": loc["state"], "billing_zip": loc["zip"],
        "care_type": care[0] if care else "", "phone": loc.get("phone", ""), "note": note,
    }


# --------------------------------------------------------------------------- main
def build_proposals(locations: list[dict], accounts: list[dict], contacts: list[dict],
                    bellhaven_parent_id: str, today: str = "") -> tuple[list[dict], list[dict]]:
    """Returns (proposals, location_report)."""
    child_parent_ids = {a["parent_id"] for a in accounts if a.get("parent_id")}
    parents = {a["account_id"]: a["name"] for a in accounts if is_parent(a, child_parent_ids)}
    by_id = {a["account_id"]: a for a in accounts}
    facilities = [a for a in accounts if a["account_id"] not in parents]
    live = [a for a in facilities if is_live(a)]
    contacts_by_acct = defaultdict(list)
    for c in contacts:
        contacts_by_acct[c["account_id"]].append(c)
    BH = bellhaven_parent_id
    bh_name = parents.get(BH, BH)

    proposals: list[dict] = []
    report: list[dict] = []
    claimed: dict[str, str] = {}  # account_id -> slug

    def admin_match(loc, a):
        adm = (loc.get("administrator") or "").strip().lower()
        return bool(adm) and any(c["name"].strip().lower() == adm for c in contacts_by_acct[a["account_id"]])

    def phone_match(loc, a):
        return bool(norm_phone(loc.get("phone"))) and norm_phone(loc.get("phone")) == norm_phone(a.get("phone"))

    def add(kind, title, key, ops, *, slug="", account_id="", confidence="high",
            recommendation="approve", summary="", evidence=None, reasons=None):
        proposals.append({
            "fingerprint": fingerprint(kind, key, ops), "kind": kind, "title": title,
            "slug": slug, "account_id": account_id, "confidence": confidence,
            "recommendation": recommendation, "summary": summary,
            "evidence": evidence or {}, "reasons": reasons or [], "ops": ops,
        })

    for loc in locations:
        lv = _loc_view(loc)
        # ---- 1. candidate search -----------------------------------------
        cluster = [a for a in live if same_address(loc, a)]
        method = "address"
        rejected = []
        weak: list[dict] = []
        if not cluster:
            # Same name in the same city but CRM holds a non-physical (PO box/blank)
            # street -> same facility, address needs fixing. If CRM holds a
            # *different physical* street we require corroboration (admin or phone).
            for a in live:
                same_city = (norm_city(a.get("billing_city")) == norm_city(loc["city"])
                             and norm_state(a.get("billing_state")) == norm_state(loc["state"]))
                sim = name_similarity(loc["name"], a["name"])
                if not same_city and sim >= 0.95:
                    rejected.append(f'{a["name"]} ({a["account_id"]}) has the same name but is in '
                                    f'{a.get("billing_city")}, {a.get("billing_state")} - different facility.')
                    continue
                if not same_city or sim < 0.6:
                    continue
                street_ok = not a.get("billing_street") or is_po_box(a["billing_street"])
                corroborated = admin_match(loc, a) or phone_match(loc, a)
                if sim >= 0.9 and (street_ok or corroborated):
                    cluster.append(a)
                else:
                    if sim >= 0.9:
                        weak.append(a)
                    rejected.append(
                        f'{a["name"]} ({a["account_id"]}) is in the same city with a similar name '
                        f'(similarity {sim}) but sits at {a.get("billing_street")}, its administrator/phone '
                        f'do not match the website - treated as a different facility.')
            method = "name+city" if cluster else "none"

        # ---- 2. no match -> create ----------------------------------------
        if not cluster:
            note = f"Created from bellhaven website ({loc.get('url','')})."
            ops = [{"op": "create", "ref": "new", "set": new_account_fields(loc, BH, note)}]
            add("create_account", f'New location: {loc["name"]}', loc["slug"], ops, slug=loc["slug"],
                confidence="high" if not rejected else "medium",
                summary=f'No CRM account found for {loc["name"]} ({loc["city"]}, {loc["state"]}). '
                        f'Create it under {bh_name}.',
                evidence={"website": lv, "crm": []},
                reasons=["No live CRM account at this street address."] + rejected)
            # Surface the look-alike as its own (low-confidence) proposal so a human
            # explicitly rules on it instead of the matcher silently deciding.
            for a in weak:
                cur_parent = parents.get(a.get("parent_id"), "no parent")
                changes = {"name": loc["name"], "billing_street": loc["street"], "billing_zip": loc["zip"]}
                ops = [{"op": "update", "account_id": a["account_id"],
                        "set": {"parent_id": BH, **changes} if not has_billing_history(a) else changes,
                        "expect": {"parent_id": a.get("parent_id", ""), "billing_street": a.get("billing_street", "")}}]
                add("possible_match", f'Possible match (weak): {loc["name"]} ↔ {a["name"]}', loc["slug"] + ":" + a["account_id"],
                    ops, slug=loc["slug"], account_id=a["account_id"], confidence="low", recommendation="reject",
                    summary=f'Same city and near-identical name, but the CRM account is at {a.get("billing_street")} '
                            f'under {cur_parent}, and neither administrator nor phone matches. Approving would treat '
                            f'it as the same facility (re-parent + rename + move address). Recommended: reject, and '
                            f'approve the "New location" proposal instead. Do not approve both.',
                    evidence={"website": lv, "crm": [_crm_view(a, parents)]},
                    reasons=[f'Name similarity {name_similarity(loc["name"], a["name"])}.',
                             f'Street differs: website "{loc["street"]}" vs CRM "{a.get("billing_street")}".',
                             "No contact on the account matches the website administrator; phone differs."])
            report.append({"slug": loc["slug"], "name": loc["name"], "classification": "new_location",
                           "account_id": "", "method": method})
            continue

        # ---- 3. pick the surviving record ---------------------------------
        def rank(a):
            return (
                float(a.get("lifetime_revenue") or 0) > 0,       # billing history must survive
                admin_match(loc, a),
                a.get("parent_id") == BH,
                len(contacts_by_acct[a["account_id"]]) > 0,
                bool(a.get("parent_id")),
                name_similarity(loc["name"], a["name"]),
                a.get("status") == "Active",
                a["account_id"],                                 # deterministic tie-break
            )
        cluster.sort(key=rank, reverse=True)
        surv, losers = cluster[0], cluster[1:]
        for a in cluster:
            if a["account_id"] in claimed:
                reasons = [f'Account also matched {claimed[a["account_id"]]}']
                add("conflict", f'Ambiguous match: {loc["name"]}', loc["slug"], [], slug=loc["slug"],
                    account_id=a["account_id"], confidence="low", recommendation="review",
                    summary="Two website locations matched the same CRM account; resolve manually.",
                    evidence={"website": lv, "crm": [_crm_view(a, parents)]}, reasons=reasons)
            claimed[a["account_id"]] = loc["slug"]

        sv = _crm_view(surv, parents)
        sim = name_similarity(loc["name"], surv["name"])
        corroboration = []
        if admin_match(loc, surv):
            corroboration.append(f'Website administrator "{loc["administrator"]}" is a contact on this account.')
        if phone_match(loc, surv):
            corroboration.append("Phone number matches the website.")
        base_reasons = [f"Matched by {'street address' if method == 'address' else 'name + city'}; "
                        f"name similarity {sim}."] + corroboration
        conf = "high" if (method == "address" and (sim >= 0.85 or corroboration)) else "medium"
        needs_fix = False
        chow = surv.get("parent_id") != BH and has_billing_history(surv)

        # ---- 4. duplicates --------------------------------------------------
        for d in losers:
            needs_fix = True
            note = (f"Duplicate of {surv['account_id']} ({surv['name']}): same facility as website "
                    f"location '{loc['name']}' at {loc['street']}, {loc['city']} {loc['state']}.")
            n_contacts = len(contacts_by_acct[d["account_id"]])
            if n_contacts:
                note += f" {n_contacts} contact(s) remain on this record."
            ops = [{"op": "update", "account_id": d["account_id"],
                    "set": {"duplicate_of_account": surv["account_id"], "status": "Inactive",
                            "note": _append_note(d.get("note", ""), note)},
                    "expect": {"duplicate_of_account": d.get("duplicate_of_account", ""), "status": d.get("status")}}]
            add("mark_duplicate", f'Duplicate: {d["name"]} → {surv["name"]}', d["account_id"], ops,
                slug=loc["slug"], account_id=d["account_id"], confidence=conf,
                summary=f'"{d["name"]}" ({parents.get(d.get("parent_id"), "no parent")}) is a second record for '
                        f'the same facility. Keep {surv["account_id"]}, mark this one Inactive + duplicate_of.',
                evidence={"website": lv, "crm": [sv, _crm_view(d, parents)]},
                reasons=[f"Same street address as surviving record {surv['account_id']}.",
                         "Survivor chosen by: billing history > administrator contact match > already under "
                         "Bellhaven > has contacts > has a parent > name similarity."]
                        + ([f'⚠ Duplicate has billing history (revenue {d.get("lifetime_revenue")}, AR '
                            f'{d.get("outstanding_ar")}) - check with billing.'] if float(d.get("lifetime_revenue") or 0) else []))

        # ---- 5. parent ------------------------------------------------------
        if surv.get("parent_id") != BH:
            needs_fix = True
            cur_parent = parents.get(surv.get("parent_id"), "no parent")
            sop = (f'SOP check: lifetime_revenue={surv.get("lifetime_revenue")}, '
                   f'outstanding_ar={surv.get("outstanding_ar")}.')
            if chow:
                note = (f"CHOW: facility moved from {cur_parent} to {bh_name}. Prior account "
                        f"{surv['account_id']} retained for billing (open AR).")
                ops = [
                    {"op": "create", "ref": "new", "set": new_account_fields(loc, BH, note)},
                    {"op": "update", "account_id": surv["account_id"], "set": {"chow_current_account": "$new"},
                     "expect": {"chow_current_account": surv.get("chow_current_account", ""),
                                "parent_id": surv.get("parent_id", "")}},
                ]
                add("chow", f'Change of ownership: {loc["name"]} ({cur_parent} → Bellhaven)', surv["account_id"],
                    ops, slug=loc["slug"], account_id=surv["account_id"], confidence=conf,
                    summary=f'Website lists {loc["name"]} as Bellhaven, CRM has it under {cur_parent}. Account has '
                            f'revenue AND open AR, so per SOP: leave it untouched, create a new account under '
                            f'Bellhaven and point chow_current_account at it.',
                    evidence={"website": lv, "crm": [sv]}, reasons=base_reasons + [sop + " → CHOW path."])
            else:
                ops = [{"op": "update", "account_id": surv["account_id"],
                        "set": {"parent_id": BH, **({"status": "Active"} if surv.get("status") != "Active" else {})},
                        "expect": {"parent_id": surv.get("parent_id", "")}}]
                add("reparent", f'Re-parent: {surv["name"]} ({cur_parent} → Bellhaven)', surv["account_id"], ops,
                    slug=loc["slug"], account_id=surv["account_id"], confidence=conf,
                    summary=f'Website lists this community under Bellhaven; CRM parent is {cur_parent}. '
                            f'No revenue-with-open-AR, so re-parent the existing account directly.',
                    evidence={"website": lv, "crm": [sv]}, reasons=base_reasons + [sop + " → direct re-parent."])

        # ---- 6. field fixes (never on an account going through CHOW) --------
        if not chow:
            changes = {}
            if loc["name"].strip() != surv["name"].strip():
                changes["name"] = loc["name"]
            if norm_street(loc["street"]) != norm_street(surv.get("billing_street")):
                changes["billing_street"] = loc["street"]
            if norm_city(loc["city"]) != norm_city(surv.get("billing_city")):
                changes["billing_city"] = loc["city"]
            if norm_state(loc["state"]) != norm_state(surv.get("billing_state")):
                changes["billing_state"] = loc["state"]
            if norm_zip(loc["zip"]) != norm_zip(surv.get("billing_zip")):
                changes["billing_zip"] = loc["zip"]
            care = map_care(loc.get("care_offerings", []))
            if care and surv.get("care_type") not in care:
                changes["care_type"] = care[0]
            if changes:
                needs_fix = True
                ops = [{"op": "update", "account_id": surv["account_id"], "set": changes,
                        "expect": {k: surv.get(k, "") for k in changes}}]
                bits = []
                for k, v in changes.items():
                    bits.append(f'{k}: "{surv.get(k, "")}" → "{v}"')
                reasons = list(base_reasons)
                if "billing_street" in changes and is_po_box(surv.get("billing_street")):
                    reasons.append("CRM street is a PO box; website gives the physical address. "
                                   "Reject if billing intentionally uses the PO box.")
                if "name" in changes and sim < 0.6:
                    reasons.append("Name differs substantially (rebrand) - match rests on address"
                                   + (" and contact/phone corroboration." if corroboration else " only."))
                add("update_fields", f'Update {surv["name"]}', surv["account_id"], ops, slug=loc["slug"],
                    account_id=surv["account_id"], confidence=conf if not (sim < 0.6 and not corroboration) else "medium",
                    summary="; ".join(bits), evidence={"website": lv, "crm": [sv]}, reasons=reasons)

        report.append({"slug": loc["slug"], "name": loc["name"],
                       "classification": "match_needs_fix" if needs_fix else "confident_match",
                       "account_id": surv["account_id"], "method": method, "confidence": conf,
                       "duplicates": [d["account_id"] for d in losers]})

    # ---- 7. Bellhaven accounts no longer on the website ---------------------
    for a in facilities:
        if a.get("parent_id") != BH or not is_live(a) or a["account_id"] in claimed:
            continue
        if a.get("status") == "Inactive":
            continue
        av = _crm_view(a, parents)
        other = [o for o in live if o["account_id"] != a["account_id"] and o.get("parent_id") not in ("", None, BH)
                 and norm_street(o.get("billing_street")) == norm_street(a.get("billing_street"))
                 and norm_zip(o.get("billing_zip")) == norm_zip(a.get("billing_zip"))]
        sop = f'SOP check: lifetime_revenue={a.get("lifetime_revenue")}, outstanding_ar={a.get("outstanding_ar")}.'
        if other:
            o = other[0]
            new_parent = o["parent_id"]
            new_parent_name = parents.get(new_parent, new_parent)
            if has_billing_history(a):
                ops = [{"op": "update", "account_id": a["account_id"], "set": {"chow_current_account": o["account_id"]},
                        "expect": {"chow_current_account": "", "parent_id": a.get("parent_id")}}]
                add("chow", f'Change of ownership: {a["name"]} (Bellhaven → {new_parent_name})', a["account_id"], ops,
                    account_id=a["account_id"],
                    summary=f'Not on the Bellhaven website; {new_parent_name} already has an account for this '
                            f'address ({o["name"]}). Open AR, so keep this account as-is and point '
                            f'chow_current_account at {o["account_id"]} (no new account needed).',
                    evidence={"website": None, "crm": [av, _crm_view(o, parents)]},
                    reasons=["Absent from every page of the Bellhaven community directory.",
                             f'Same street + zip as {o["name"]} under {new_parent_name}.', sop + " → CHOW path."])
            else:
                note = f"No longer listed by Bellhaven; same address as {o['account_id']} ({o['name']}) - possible duplicate."
                ops = [{"op": "update", "account_id": a["account_id"],
                        "set": {"parent_id": new_parent, "note": _append_note(a.get("note", ""), note)},
                        "expect": {"parent_id": a.get("parent_id")}}]
                add("reparent", f'Re-parent: {a["name"]} (Bellhaven → {new_parent_name})', a["account_id"], ops,
                    account_id=a["account_id"], confidence="medium",
                    summary=f"Not on the Bellhaven website; {new_parent_name} has an account at this address.",
                    evidence={"website": None, "crm": [av, _crm_view(o, parents)]},
                    reasons=[f'Same street + zip as {o["name"]}.', sop + " → direct re-parent."])
        elif a.get("status") != "Needs Review":
            note = ("Not listed on the Bellhaven Senior Living website (community directory checked"
                    + (f" {today}" if today else "") + "). Possibly sold or closed - confirm new owner before re-parenting.")
            ops = [{"op": "update", "account_id": a["account_id"],
                    "set": {"status": "Needs Review", "note": _append_note(a.get("note", ""), note)},
                    "expect": {"status": a.get("status")}}]
            add("orphan_review", f'Not on website: {a["name"]}', a["account_id"], ops, account_id=a["account_id"],
                confidence="medium", summary="Under the Bellhaven parent in CRM but no longer on the website, and no "
                "other owner's account exists at this address. Flag for a human to research.",
                evidence={"website": None, "crm": [av]},
                reasons=["Absent from the paginated directory and from home/about page links.",
                         "Parent left unchanged: we know Bellhaven no longer lists it, not who owns it now."])
        report.append({"slug": "", "name": a["name"], "classification": "orphan", "account_id": a["account_id"]})

    return proposals, report
