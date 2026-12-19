import csv
from pathlib import Path
F = Path(__file__).parent / "fixtures"
BH = "0015QAPLGS3FVYEEEM"

def _tsv(name):
    with open(F / name, newline="") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))

def accounts():
    out = []
    for r in _tsv("accounts.tsv"):
        r["lifetime_revenue"] = float(r["lifetime_revenue"]); r["outstanding_ar"] = float(r["outstanding_ar"])
        r.update(chow_current_account="", duplicate_of_account="", note="")
        out.append(r)
    return out

def contacts():
    return _tsv("contacts.tsv")

def locations():
    out = []
    for r in _tsv("locations.tsv"):
        street, rest = [x.strip() for x in r["address"].split("/")]
        city, sz = rest.rsplit(",", 1); state, zp = sz.split()
        out.append(dict(slug=r["slug"], url="https://site/communities/" + r["slug"], name=r["name"], street=street,
                        city=city.strip(), state=state, zip=zp, care_offerings=r["offerings"].split("|"),
                        administrator=r["administrator"], phone=r["phone"]))
    return out
