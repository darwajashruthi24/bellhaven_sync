"""Scrape every Bellhaven community from the public website.

Discovery is deliberately belt-and-braces: we walk the paginated directory
*and* collect any /communities/<slug> link found on the home and about pages.
(On the current site the newest community, Findlay, is only linked from the
home-page announcement and is missing from the paginated directory.)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, asdict, field
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from .normalize import clean

UA = {"User-Agent": "bellhaven-crm-sync/1.0 (+data hygiene bot)"}
DETAIL_RE = re.compile(r"^/communities/[a-z0-9-]+/?$")
ADDR_RE = re.compile(r"^(?P<city>.+?),\s*(?P<state>[A-Z]{2})\s+(?P<zip>\d{5}(?:-\d{4})?)$")


@dataclass
class Location:
    slug: str
    url: str
    name: str
    street: str
    city: str
    state: str
    zip: str
    care_offerings: list[str] = field(default_factory=list)
    administrator: str = ""
    phone: str = ""

    def to_dict(self):
        return asdict(self)


def _get(session: requests.Session, url: str) -> str:
    r = session.get(url, headers=UA, timeout=30)
    r.raise_for_status()
    return r.text


def _detail_links(html: str) -> set[str]:
    soup = BeautifulSoup(html, "html.parser")
    return {a["href"].rstrip("/") for a in soup.select("a[href]") if DETAIL_RE.match(a["href"])}


def discover_slugs(base: str, session: requests.Session) -> list[str]:
    links: set[str] = set()
    url, seen = urljoin(base, "/communities"), set()
    while url and url not in seen and len(seen) < 50:
        seen.add(url)
        html = _get(session, url)
        links |= _detail_links(html)
        soup = BeautifulSoup(html, "html.parser")
        nxt = next((a for a in soup.select(".pager a, a[rel=next]") if "next" in a.get_text().lower()), None)
        url = urljoin(base, nxt["href"]) if nxt else None
    for extra in ("/", "/about"):
        try:
            links |= _detail_links(_get(session, urljoin(base, extra)))
        except requests.RequestException:
            pass
    return sorted(links)


def parse_detail(html: str, url: str) -> Location:
    soup = BeautifulSoup(html, "html.parser")
    name = clean(soup.select_one(".wrap h1, h1").get_text())
    fields: dict[str, object] = {}
    for dt in soup.select("dl.detail dt"):
        dd = dt.find_next_sibling("dd")
        label = clean(dt.get_text()).lower()
        if label.startswith("care"):
            fields["care"] = [clean(b.get_text()) for b in dd.select(".badge")] or [clean(dd.get_text())]
        elif label == "address":
            fields["address"] = [clean(x) for x in dd.stripped_strings]
        else:
            fields[label] = clean(dd.get_text(" "))
    addr = fields.get("address") or []
    street = addr[0] if addr else ""
    m = ADDR_RE.match(addr[-1]) if len(addr) >= 2 else None
    if not m:
        raise ValueError(f"Could not parse address {addr!r} at {url}")
    slug = url.rstrip("/").rsplit("/", 1)[-1]
    return Location(
        slug=slug, url=url, name=name, street=street,
        city=m["city"], state=m["state"], zip=m["zip"],
        care_offerings=list(fields.get("care") or []),
        administrator=str(fields.get("administrator", "")),
        phone=str(fields.get("phone", "")),
    )


def scrape(base: str) -> list[Location]:
    s = requests.Session()
    out = []
    for path in discover_slugs(base, s):
        url = urljoin(base, path)
        out.append(parse_detail(_get(s, url), url))
    # Defensive de-dupe in case two slugs render the same community.
    uniq = {}
    for loc in out:
        uniq.setdefault((loc.name.lower(), loc.street.lower(), loc.zip), loc)
    return list(uniq.values())
