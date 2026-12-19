"""Normalisation helpers used for matching website locations to CRM accounts.

Everything here is deterministic and dependency-free so it can be unit tested
against captured fixtures.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

# USPS-style suffix / directional abbreviations. Both sides of a comparison are
# reduced to the short form, so "1125 Logan Boulevard" == "1125 Logan Blvd".
_STREET_ABBR = {
    "street": "st", "avenue": "ave", "av": "ave", "road": "rd", "drive": "dr",
    "lane": "ln", "boulevard": "blvd", "court": "ct", "place": "pl",
    "parkway": "pkwy", "highway": "hwy", "circle": "cir", "terrace": "ter",
    "pike": "pike", "pk": "pike", "trail": "trl", "square": "sq", "way": "way",
    "north": "n", "south": "s", "east": "e", "west": "w",
    "northwest": "nw", "northeast": "ne", "southwest": "sw", "southeast": "se",
    "suite": "ste", "apartment": "apt",
}

_PO_BOX = re.compile(r"^\s*p\.?\s*o\.?\s*box\b", re.I)


def clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())


def norm_street(s: str | None) -> str:
    s = (s or "").lower().replace(".", " ").replace(",", " ").replace("#", " ")
    toks = [_STREET_ABBR.get(t, t) for t in re.split(r"\s+", s) if t]
    return " ".join(toks)


def is_po_box(s: str | None) -> bool:
    return bool(_PO_BOX.match(s or ""))


def norm_city(s: str | None) -> str:
    s = (s or "").lower().replace(".", "")
    s = re.sub(r"\bsaint\b", "st", s)
    return re.sub(r"\s+", " ", s).strip()


def norm_zip(s: str | None) -> str:
    m = re.match(r"\s*(\d{5})", s or "")
    return m.group(1) if m else ""


def norm_state(s: str | None) -> str:
    return (s or "").strip().upper()


_NAME_SYNONYMS = {
    "&": "and", "rehab": "rehabilitation", "centre": "center",
    "healthcare": "health care",
}
# Words that say nothing about *which* facility it is.
_GENERIC = {
    "the", "of", "at", "and", "bellhaven", "senior", "living", "care", "center",
    "health", "nursing", "rehabilitation", "assisted", "memory", "campus",
    "community", "communities", "home", "retirement",
}


def norm_name(s: str | None) -> str:
    s = (s or "").lower().replace("&", " & ")
    s = re.sub(r"[^a-z0-9& ]+", " ", s)
    toks = []
    for t in s.split():
        toks.extend(_NAME_SYNONYMS.get(t, t).split())
    if toks and toks[0] == "the":
        toks = toks[1:]
    return " ".join(toks)


def distinctive_tokens(s: str | None) -> set[str]:
    return {t for t in norm_name(s).split() if t not in _GENERIC}


def name_similarity(a: str, b: str) -> float:
    """0..1. Max of whole-string ratio and distinctive-token Jaccard."""
    na, nb = norm_name(a), norm_name(b)
    seq = SequenceMatcher(None, na, nb).ratio()
    ta, tb = distinctive_tokens(a), distinctive_tokens(b)
    jac = len(ta & tb) / len(ta | tb) if (ta | tb) else 0.0
    return round(max(seq, jac), 3)


def norm_phone(s: str | None) -> str:
    d = re.sub(r"\D", "", s or "")
    return d[-10:]


# Website "care offerings" -> CRM care_type picklist.
CARE_MAP = {
    "assisted living": "Assisted Living",
    "memory support": "Memory Care",
    "memory care": "Memory Care",
    "short-term rehabilitation & nursing": "Skilled Nursing",
    "short-term rehabilitation and nursing": "Skilled Nursing",
    "skilled nursing": "Skilled Nursing",
    "independent living": "Independent Living",
}


def map_care(offerings: list[str]) -> list[str]:
    out = []
    for o in offerings:
        v = CARE_MAP.get(o.strip().lower())
        if v and v not in out:
            out.append(v)
    return out
