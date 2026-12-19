import copy
import itertools
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fixtures_loader as fx  # noqa: E402
from bhsync import executor, store  # noqa: E402
from bhsync.crm import MUTABLE  # noqa: E402
from bhsync.matcher import build_proposals  # noqa: E402
from bhsync.scraper import parse_detail  # noqa: E402


class FakeCRM:
    """In-memory stand-in for the sandbox API with the same validation rules."""
    def __init__(self, accounts):
        self.acc = {a["account_id"]: copy.deepcopy(a) for a in accounts}
        self._ids = (f"001NEW{i:012d}" for i in itertools.count())
        self.calls = []

    def get_account(self, i):
        return copy.deepcopy(self.acc[i])

    def create_account(self, f):
        assert f.get("name")
        i = next(self._ids)
        self.acc[i] = {"account_id": i, "lifetime_revenue": 0, "outstanding_ar": 0, "chow_current_account": "",
                       "duplicate_of_account": "", "note": "", "parent_id": "", "created_by_candidate": True, **f}
        self.calls.append(("POST", i, f))
        return self.acc[i]

    def find_created(self, name, street):
        return next((a for a in self.acc.values() if a.get("created_by_candidate") and a["name"] == name
                     and a.get("billing_street") == street), None)

    def update_account(self, i, f):
        assert set(f) <= MUTABLE and f
        if "parent_id" in f:
            assert f["parent_id"] in self.acc
        self.acc[i].update(f)
        self.calls.append(("PATCH", i, f))
        return self.acc[i]


def run(accounts):
    return build_proposals(fx.locations(), accounts, fx.contacts(), fx.BH)


def by_kind(props, kind):
    return [p for p in props if p["kind"] == kind]


def test_classification_counts():
    _, rep = run(fx.accounts())
    c = {}
    for r in rep:
        c[r["classification"]] = c.get(r["classification"], 0) + 1
    assert c == {"confident_match": 12, "match_needs_fix": 19, "new_location": 4, "orphan": 3}


def test_sop_chow_vs_reparent():
    props, _ = run(fx.accounts())
    chow = {p["account_id"] for p in by_kind(props, "chow")}
    # Tiffin & Marietta: revenue + open AR -> CHOW. Sandusky: leaving Bellhaven, open AR -> CHOW to Millstone.
    assert chow == {"001U6RW32TY0WSXZZB", "001A34WFSUYHCRBLFT", "001SXSF4ELF0Z2LGDM"}
    reparent = {p["account_id"] for p in by_kind(props, "reparent")}
    # Lima has revenue but AR=0, Findlay revenue/AR=0, Zanesville & Kettering no revenue -> direct.
    assert reparent == {"001LGFPBJY4N9MB6KL", "001UKEFGADQ8YCZ4YM", "001H1JMVZWP46D5VUF", "001WR41PYNWXCAE2X4"}
    # CHOW accounts get no other edits.
    touched = {o.get("account_id") for p in props if p["kind"] != "chow" for o in p["ops"]}
    assert not (chow & touched)


def test_traps_are_not_matched():
    props, rep = run(fx.accounts())
    new = {p["slug"] for p in by_kind(props, "create_account")}
    assert new == {"bellhaven-of-batavia", "bellhaven-of-carlisle", "bellhaven-at-union-square", "amberly-manor"}
    all_ids = {o.get("account_id") for p in props if p["kind"] != "possible_match" for o in p["ops"]}
    assert "001GNU41AVXZRLLJ9P" not in all_ids  # Juniper's Union Square, different street
    assert "0015D74ZLRY810RGY5" not in all_ids  # Amberly Manor, Colorado
    assert "001AQGPZ5G5VRES536" not in all_ids  # New Carlisle is not Carlisle


def test_duplicates():
    props, _ = run(fx.accounts())
    dups = {p["account_id"]: p["ops"][0]["set"]["duplicate_of_account"] for p in by_kind(props, "mark_duplicate")}
    assert dups == {
        "001JD2MWRA74LTSN24": "001UELXDAKFRKB8932", "001BLYF02K97SZLZHH": "001CVBBCSDM7YHN220",
        "001B7XZAA3AFALS9GP": "001WR41PYNWXCAE2X4", "0016KTS1UAWBRXS09J": "001WR41PYNWXCAE2X4",
        "00159PL81N38KM4FHM": "001U1750VLVJAGG1S5", "0011AB44D05WLA9HTX": "001U1750VLVJAGG1S5",
        "001QU150PM4Z15UA71": "001EGU7BMJ942ZTRE6",
    }


def test_end_to_end_idempotent(tmp_path):
    con = store.connect(str(tmp_path / "t.db"))
    crm = FakeCRM(fx.accounts())
    props, _ = run(list(crm.acc.values()))
    rid = store.start_run(con)
    new, known, stale = store.upsert_proposals(con, rid, props)
    assert (new, known) == (len(props), 0)

    # Re-run before any decision: nothing new.
    rid = store.start_run(con)
    assert store.upsert_proposals(con, rid, run(list(crm.acc.values()))[0])[0] == 0

    # Reject one, approve everything else.
    pending = store.list_by_status(con, ("pending",))
    rejected = next(p for p in pending if p["account_id"] == "001NXP9X46CWEPSLSV")  # PO box -> say we keep it
    store.set_decision(con, rejected["id"], "rejected", "t", "billing uses PO box")
    weak = [p for p in pending if p["kind"] == "possible_match"]
    assert [w["account_id"] for w in weak] == ["001GNU41AVXZRLLJ9P"]
    for w in weak:
        store.set_decision(con, w["id"], "rejected", "t", "different street -> different facility")
    skip = {rejected["id"]} | {w["id"] for w in weak}
    for p in pending:
        if p["id"] not in skip:
            executor.apply(con, crm, store.get(con, p["id"]))
            store.set_decision(con, p["id"], "approved", "t", "")

    # CHOW: old accounts untouched except the pointer; new accounts under Bellhaven.
    for old in ("001U6RW32TY0WSXZZB", "001A34WFSUYHCRBLFT"):
        a = crm.acc[old]
        assert a["parent_id"] == "001FWSQ30SFW6S7604" and a["chow_current_account"].startswith("001NEW")
        assert crm.acc[a["chow_current_account"]]["parent_id"] == fx.BH
    assert crm.acc["001SXSF4ELF0Z2LGDM"]["parent_id"] == fx.BH
    assert crm.acc["001SXSF4ELF0Z2LGDM"]["chow_current_account"] == "0017JP8Z1UQ763BVK3"

    # Converged: the matcher wants nothing except the rejected item, which the store suppresses.
    props2, rep2 = run(list(crm.acc.values()))
    assert [p["fingerprint"] for p in props2] == [rejected["fingerprint"]]
    rid = store.start_run(con)
    assert store.upsert_proposals(con, rid, props2) == (0, 1, 0)
    assert all(r["classification"] in ("confident_match", "orphan") for r in rep2 if r["slug"] != "bellhaven-of-ashtabula")


def test_drift_guard(tmp_path):
    con = store.connect(str(tmp_path / "t.db"))
    crm = FakeCRM(fx.accounts())
    props, _ = run(list(crm.acc.values()))
    store.upsert_proposals(con, store.start_run(con), props)
    p = next(x for x in store.list_by_status(con, ("pending",)) if x["kind"] == "reparent")
    crm.acc[p["account_id"]]["parent_id"] = "00139TNDS8HNLUZ5A6"  # someone edited it meanwhile
    with pytest.raises(executor.DriftError):
        executor.apply(con, crm, p)


def test_chow_retry_does_not_double_create(tmp_path):
    con = store.connect(str(tmp_path / "t.db"))
    crm = FakeCRM(fx.accounts())
    store.upsert_proposals(con, store.start_run(con), run(list(crm.acc.values()))[0])
    p = next(x for x in store.list_by_status(con, ("pending",)) if x["kind"] == "chow" and x["account_id"] == "001U6RW32TY0WSXZZB")
    real = crm.update_account
    crm.update_account = lambda *a: (_ for _ in ()).throw(RuntimeError("network"))
    with pytest.raises(RuntimeError):
        executor.apply(con, crm, p)
    crm.update_account = real
    executor.apply(con, crm, store.get(con, p["id"]))
    assert sum(1 for c in crm.calls if c[0] == "POST") == 1


DETAIL = """<html><body><div class="wrap"><h1>Bellhaven of Maplewood</h1><dl class="detail">
<dt>Address</dt><dd>210 Orchard Lane<br>Maplewood, OH 44280</dd>
<dt>Care Offerings</dt><dd><span class="badge">Assisted Living</span><span class="badge">Memory Support</span></dd>
<dt>Administrator</dt><dd>Nadia Duval</dd><dt>Phone</dt><dd>(614) 250-9447</dd></dl></div></body></html>"""


def test_parse_detail():
    loc = parse_detail(DETAIL, "https://x/communities/bellhaven-of-maplewood")
    assert (loc.name, loc.street, loc.city, loc.state, loc.zip) == ("Bellhaven of Maplewood", "210 Orchard Lane", "Maplewood", "OH", "44280")
    assert loc.care_offerings == ["Assisted Living", "Memory Support"]
    assert loc.administrator == "Nadia Duval" and loc.slug == "bellhaven-of-maplewood"
