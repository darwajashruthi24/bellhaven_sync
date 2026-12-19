"""Apply an approved proposal to the CRM.

Safety properties
  * Drift guard: before each update we re-read the account and compare the
    fields listed in `expect`. If someone changed the record since the proposal
    was generated we stop instead of overwriting their work.
  * Resumable: ids of accounts we create are saved after every step, so a
    retry after a partial failure never creates a second account.
"""
from __future__ import annotations

from . import store
from .crm import CRM, CRMError


class DriftError(RuntimeError):
    pass


def _norm(v):
    return "" if v is None else str(v)


def apply(con, crm: CRM, proposal: dict) -> dict:
    result = proposal.get("result") or {}
    refs: dict = result.setdefault("refs", {})
    steps: list = result.setdefault("steps", [])
    done = {s["i"] for s in steps if s.get("ok")}

    for i, op in enumerate(proposal["ops"]):
        if i in done:
            continue
        if op["op"] == "create":
            if op["ref"] in refs:  # created on a previous attempt
                continue
            body = {k: v for k, v in op["set"].items() if v != ""}
            existing = crm.find_created(body["name"], body.get("billing_street", ""))
            if existing:  # created earlier but the id was never recorded (e.g. crash mid-request)
                new_id = existing["account_id"]
            else:
                resp = crm.create_account(body) or {}
                new_id = resp.get("account_id") or (resp.get("data") or {}).get("account_id")
                if not new_id:
                    found = crm.find_created(body["name"], body.get("billing_street", ""))
                    new_id = found and found["account_id"]
            if not new_id:
                raise CRMError(f"Create returned no account_id: {resp}")
            refs[op["ref"]] = new_id
            steps.append({"i": i, "ok": True, "op": "create", "account_id": new_id})
            store.save_result(con, proposal["id"], result)
        elif op["op"] == "update":
            current = crm.get_account(op["account_id"])
            for f, exp in (op.get("expect") or {}).items():
                if _norm(current.get(f)) != _norm(exp):
                    raise DriftError(f'{op["account_id"]}.{f} is now "{current.get(f)}" (expected "{exp}"). '
                                     "CRM changed since this proposal was generated; re-run the pipeline.")
            body = {k: (refs[v[1:]] if isinstance(v, str) and v.startswith("$") else v)
                    for k, v in op["set"].items()}
            crm.update_account(op["account_id"], body)
            steps.append({"i": i, "ok": True, "op": "update", "account_id": op["account_id"], "set": body})
            store.save_result(con, proposal["id"], result)
    return result
