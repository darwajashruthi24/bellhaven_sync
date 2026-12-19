"""Thin client for the CRM sandbox API."""
from __future__ import annotations

import time

import requests

MUTABLE = {
    "name", "parent_id", "status", "note", "care_type", "phone", "billing_street",
    "billing_city", "billing_state", "billing_zip", "chow_current_account",
    "duplicate_of_account",
}


class CRMError(RuntimeError):
    pass


class CRM:
    def __init__(self, base: str, token: str):
        self.base = base.rstrip("/")
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Content-Type": "application/json"})

    def _req(self, method: str, path: str, **kw):
        for attempt in range(4):
            r = self.s.request(method, self.base + path, timeout=30, **kw)
            if r.status_code in (429, 502, 503, 504) and attempt < 3:
                time.sleep(1.5 * (attempt + 1))
                continue
            if r.status_code >= 400:
                raise CRMError(f"{method} {path} -> {r.status_code}: {r.text[:400]}")
            return r.json()

    def _paged(self, path: str, **params):
        out, page = [], 1
        while True:
            body = self._req("GET", path, params={**params, "page": page, "page_size": 100})
            data = body.get("data", [])
            out.extend(data)
            if not data or len(out) >= body.get("total", 0):
                return out
            page += 1

    def accounts(self):
        return self._paged("/accounts")

    def contacts(self):
        return self._paged("/contacts")

    def get_account(self, account_id: str):
        return self._req("GET", f"/accounts/{account_id}")

    def create_account(self, fields: dict):
        return self._req("POST", "/accounts", json=fields)

    def find_created(self, name: str, street: str):
        """Account this tool already created for the same name+street (makes create idempotent)."""
        from .normalize import norm_street
        for a in self._paged("/accounts", q=name):
            if (a.get("created_by_candidate") and a["name"].strip().lower() == name.strip().lower()
                    and norm_street(a.get("billing_street")) == norm_street(street)):
                return a
        return None

    def update_account(self, account_id: str, fields: dict):
        bad = set(fields) - MUTABLE
        if bad:
            raise CRMError(f"Refusing to send non-mutable fields {bad}")
        return self._req("PATCH", f"/accounts/{account_id}", json=fields)
