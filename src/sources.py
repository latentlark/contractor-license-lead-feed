"""Official state contractor-license sources. Each source yields normalized license rows (see common.FIELDS).

WA  Washington L&I contractor licenses (Socrata data.wa.gov m8qx-ubtq)
TX  Texas TDLR all licenses (Socrata data.texas.gov 7358-krk7), contractor-level license types only
CA  California CSLB Public Data Portal "List by Classification" (xlsx download, up to 10 classes per file)
AZ  Arizona ROC public contractor search (official Salesforce site, anonymous guest calls)
OR  Oregon CCB active licenses (Socrata data.oregon.gov g77e-6bhs)
"""
from __future__ import annotations

import asyncio
import json
import html as _html
import os
import re
import tempfile
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import httpx

from .common import (OR_TYPE_NAMES, TRADES, TX_CONTRACTOR_TYPES, blank_row, county_zips, norm_city, norm_county,
                     norm_status, now_iso, parse_date, phone_e164, street_allowed, today, trades_for, years_since,
                     zip5, zip_county, looks_entity, looks_person)

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36'
HEADERS = {'User-Agent': UA, 'Accept-Language': 'en-US,en;q=0.9'}

CA_CODES = ['A', 'B', 'B-2', 'C-2', 'C-4', 'C-5', 'C-6', 'C-7', 'C-8', 'C-9', 'C-10', 'C-11', 'C-12', 'C-13', 'C-15', 'C-16',
            'C-17', 'C-20', 'C-21', 'C-22', 'C-23', 'C-27', 'C-28', 'C-29', 'C-31', 'C-32', 'C-33', 'C-34', 'C-35', 'C-36',
            'C-38', 'C-39', 'C-42', 'C-43', 'C-45', 'C-46', 'C-47', 'C-49', 'C-50', 'C-51', 'C-53', 'C-54', 'C-55', 'C-57',
            'C-60', 'C-61', 'C-61/D-3', 'C-61/D-4', 'C-61/D-6', 'C-61/D-9', 'C-61/D-10', 'C-61/D-12', 'C-61/D-16',
            'C-61/D-21', 'C-61/D-24', 'C-61/D-28', 'C-61/D-29', 'C-61/D-30', 'C-61/D-31', 'C-61/D-34', 'C-61/D-35',
            'C-61/D-38', 'C-61/D-39', 'C-61/D-40', 'C-61/D-41', 'C-61/D-42', 'C-61/D-49', 'C-61/D-50', 'C-61/D-52',
            'C-61/D-53', 'C-61/D-56', 'C-61/D-59', 'C-61/D-62', 'C-61/D-63', 'C-61/D-64', 'C-61/D-65', 'ASB', 'HAZ']


def ca_key(code: str) -> str:
    return re.sub(r'[\s\-]', '', str(code or '').upper())


CA_BY_KEY = {ca_key(c): c for c in CA_CODES}
CA_TRADE_BY_KEY: dict[str, list[str]] = {}
for _t, _s in TRADES.items():
    for _c in _s.get('ca', []):
        CA_TRADE_BY_KEY.setdefault(ca_key(_c), []).append(_t)

SOURCES = {
    'WA': {'name': 'Washington L&I Contractor License Data', 'url': 'https://data.wa.gov/d/m8qx-ubtq',
           'license': 'Open Data Commons Public Domain Dedication and License (PDDL)', 'freshness': 'daily'},
    'TX': {'name': 'Texas TDLR All Licenses', 'url': 'https://data.texas.gov/d/7358-krk7',
           'license': 'Texas Open Data Portal public data (source: TDLR license file)', 'freshness': 'daily'},
    'CA': {'name': 'California CSLB Public Data Portal (List by Classification)',
           'url': 'https://www.cslb.ca.gov/onlineservices/dataportal/ListByClassification',
           'license': 'California public record, free CSLB download', 'freshness': 'live at download time'},
    'AZ': {'name': 'Arizona Registrar of Contractors public contractor search', 'url': 'https://azroc.my.site.com/AZRoc/s/contractor-search',
           'license': 'Arizona public record (ROC contractor search)', 'freshness': 'live'},
    'OR': {'name': 'Oregon CCB Active Licenses', 'url': 'https://data.oregon.gov/d/g77e-6bhs',
           'license': 'Public Domain U.S. Government', 'freshness': 'daily'},
}


class SourceError(Exception):
    """A state source failed after retries. The run continues with the other states."""


class SkipState(Exception):
    """The state cannot serve this filter combination (explained to the user, not an error)."""


@dataclass
class Filters:
    states: list[str]
    trades: list[str] = field(default_factory=list)       # canonical trades
    terms: list[str] = field(default_factory=list)        # free-text classification terms / codes
    cities: list[str] = field(default_factory=list)       # normalized upper
    zips: list[str] = field(default_factory=list)
    counties: list[str] = field(default_factory=list)     # normalized upper, no "COUNTY"
    statuses: list[str] | None = None                     # normalized; None = any
    issued_after: str | None = None
    issued_before: str | None = None

    def key_dict(self) -> dict[str, Any]:
        return {'states': sorted(self.states), 'trades': sorted(self.trades), 'terms': sorted(t.upper() for t in self.terms),
                'cities': sorted(self.cities), 'zips': sorted(self.zips), 'counties': sorted(self.counties),
                'issuedAfter': self.issued_after, 'issuedBefore': self.issued_before}


@dataclass
class Ctx:
    client: httpx.AsyncClient
    deadline: float                     # time.monotonic() deadline for this state
    log: Any = None
    proxy_client: httpx.AsyncClient | None = None
    requests: int = 0
    bytes: int = 0
    retries: int = 0
    notes: list[str] = field(default_factory=list)
    detail: Any = None                  # optional async per-row detail fetcher (AZ)
    complete: bool = False              # set True when the source scanned every matching record
    source_url: str | None = None
    # test hooks
    base_urls: dict[str, str] = field(default_factory=dict)

    def left(self) -> float:
        return self.deadline - time.monotonic()


# ---------------------------------------------------------------- matching (client-side, all states)

def row_matches(row: dict[str, Any], f: Filters, check_status: bool) -> bool:
    if f.trades or f.terms:
        ok = bool(set(row.get('trades') or []) & set(f.trades))
        if not ok and f.terms:
            hay = f" {row.get('classification') or ''} | {row.get('licenseType') or ''} ".upper()
            codes = _ca_codes_of(row) if row.get('state') == 'CA' else set()
            ok = any(t.upper() in hay or ca_key(t) in codes for t in f.terms)
        if not ok:
            return False
    if f.cities and norm_city(row.get('city')) not in f.cities:
        return False
    if f.zips and (row.get('zip') or '') not in f.zips:
        return False
    if f.counties and norm_county(row.get('county')) not in f.counties:
        return False
    if f.issued_after or f.issued_before:
        d = row.get('issueDate')
        if not d:
            return False
        if f.issued_after and d < f.issued_after:
            return False
        if f.issued_before and d > f.issued_before:
            return False
    if check_status and f.statuses is not None and row.get('status') not in f.statuses:
        return False
    return True


def _ca_codes_of(row: dict[str, Any]) -> set[str]:
    return {ca_key(c) for c in re.split(r'[|,]', row.get('classification') or '') if c.strip()}


# ---------------------------------------------------------------- HTTP with retry/backoff

async def http_get(ctx: Ctx, url: str, *, params: dict | None = None, client: httpx.AsyncClient | None = None,
                   tries: int = 4, timeout: float = 60, ok_codes: tuple[int, ...] = (200,)) -> httpx.Response:
    c = client or ctx.client
    last = ''
    for attempt in range(tries):
        if ctx.left() < 5:
            raise SourceError(f'time budget used up before the source answered ({last or "no answer yet"})')
        try:
            r = await c.get(url, params=params, timeout=min(timeout, max(5.0, ctx.left() - 2)))
            ctx.requests += 1
            ctx.bytes += len(r.content)
            if r.status_code in ok_codes:
                return r
            last = f'HTTP {r.status_code}'
            if r.status_code in (400, 401, 404) or (r.status_code == 403 and 'Just a moment' in r.text[:3000]):
                if r.status_code == 403:
                    last = 'HTTP 403 (Cloudflare challenge: the site blocked this datacenter IP)'
                break
        except httpx.HTTPError as e:
            ctx.requests += 1
            last = f'{type(e).__name__}'
        if attempt < tries - 1:
            ctx.retries += 1
            await asyncio.sleep(min([2, 5, 12, 20][attempt], max(0.0, ctx.left() - 6)))
    raise SourceError(f'{urllib.parse.urlparse(url).netloc} failed after retries: {last}')


def _q(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def _likes(col: str, kws: list[str]) -> list[str]:
    out = []
    for k in kws:
        k2 = k.replace("'", "''")
        if k.startswith(' '):
            out += [f"upper({col}) like '%{k2}%'", f"upper({col}) like '{k2.strip()}%'"]
        else:
            out.append(f"upper({col}) like '%{k2}%'")
    return out


async def socrata(ctx: Ctx, base: str, where: list[str], order: str, *, limit: int | None,
                  page: int = 1000) -> AsyncIterator[dict[str, Any]]:
    """Pages a Socrata SODA resource. limit=None scans everything that matches (sets ctx.complete)."""
    offset = 0
    w = ' AND '.join(f'({x})' for x in where if x)
    while True:
        size = page if limit is None else max(1, min(page, limit - offset))
        params = {'$limit': str(size), '$offset': str(offset), '$order': order}
        if w:
            params['$where'] = w
        r = await http_get(ctx, base, params=params)
        try:
            rows = r.json()
        except ValueError as e:
            raise SourceError(f'{urllib.parse.urlparse(base).netloc} returned non-JSON data') from e
        if isinstance(rows, dict):
            raise SourceError(f"{urllib.parse.urlparse(base).netloc} query error: {str(rows.get('message'))[:200]}")
        for x in rows:
            yield x
        offset += len(rows)
        if len(rows) < size:
            ctx.complete = True
            return
        if limit is not None and offset >= limit:
            return


def _set_common(row: dict[str, Any], state: str, num: str) -> None:
    s = SOURCES[state]
    row['state'] = state
    row['licenseNumber'] = num
    row['sourceName'] = s['name']
    row['sourceUrl'] = row.get('sourceUrl') or s['url']
    row['sourceLicense'] = s['license']
    row['detectedAt'] = now_iso()
    row['yearsLicensed'] = years_since(row.get('issueDate'))
    if row.get('zip') and not row.get('county'):
        c = zip_county(state, row['zip'])
        if c:
            row['county'] = c.title()
            row['countySource'] = 'zip (US Census ZCTA-county)'
    elif row.get('county'):
        row['county'] = str(row['county']).strip().title()
        row['countySource'] = 'source'


def _expiry_status(exp: str | None) -> str:
    return 'EXPIRED' if exp and exp < today().isoformat() else 'ACTIVE'


# ---------------------------------------------------------------- WA

WA_STATUS_RAW = {
    'ACTIVE': ['ACTIVE', 'RESTORED FROM ARCHIVED'], 'SUSPENDED': ['SUSPENDED'], 'EXPIRED': ['EXPIRED'],
    'REVOKED': ['REVOKED DUE DEPT ERR'],
    'INACTIVE': ['INACTIVE', 'OUT OF BUSINESS', 'PASSED AWAY', 'SUPERCEDED', 'RE-LICENSED'],
}


def wa_where(f: Filters, status_server: bool) -> list[str]:
    w: list[str] = []
    kws = [k for t in f.trades if t != 'general' for k in TRADES[t]['kw']] + [t.upper() for t in f.terms]
    ors = []
    if kws:
        cols = ['specialtycode1desc', 'specialtycode2desc', 'contractorlicensetypecodedesc']
        ors += [x for c in cols for x in _likes(c, kws)]
    if 'general' in f.trades:
        ors.append("contractorlicensetypecode = 'CC' AND (upper(specialtycode1desc) like '%GENERAL%' OR "
                   "upper(specialtycode2desc) like '%GENERAL%')")
    if ors:
        w.append(' OR '.join(f'({x})' for x in ors))
    if f.cities:
        w.append('upper(city) in (' + ','.join(_q(c) for c in f.cities) + ')')
    zips = list(f.zips)
    if f.counties:
        czips = [z for c in f.counties for z in county_zips('WA', c)]
        if not czips:
            raise SkipState(f'No Washington ZIP codes found for county {", ".join(f.counties)}; check the spelling.')
        zips = [z for z in zips if z in czips] if zips else czips
        if not zips:
            raise SkipState('The ZIP and county filters do not overlap in Washington.')
    if zips:
        w.append(' OR '.join(f"starts_with(zip, {_q(z)})" for z in zips))
    if f.issued_after:
        w.append(f"licenseeffectivedate >= '{f.issued_after}T00:00:00'")
    if f.issued_before:
        w.append(f"licenseeffectivedate <= '{f.issued_before}T23:59:59'")
    if status_server and f.statuses is not None:
        raws = [r for s in f.statuses for r in WA_STATUS_RAW.get(s, [])]
        if raws:
            w.append('contractorlicensestatus in (' + ','.join(_q(r) for r in raws) + ')')
    return w


def wa_row(x: dict[str, Any]) -> dict[str, Any]:
    r = blank_row()
    num = str(x.get('contractorlicensenumber') or '').strip()
    r['businessName'] = (x.get('businessname') or '').strip() or None
    r['licenseType'] = (x.get('contractorlicensetypecodedesc') or '').title() or None
    cls = [s for s in (x.get('specialtycode1desc'), x.get('specialtycode2desc')) if s and s.strip()]
    r['classification'] = ' | '.join(s.strip() for s in cls) or None
    lt = (x.get('contractorlicensetypecodedesc') or '').upper()
    special = {'ELECTRICAL CONTRACTOR': 'electrical', 'PLUMBING CONTRACTOR': 'plumbing', 'ELEVATOR CONTRACTOR': 'elevator'}
    if lt in special:  # their specialty is a sub-scope ("GENERAL", "RESIDENTIAL"), not a construction trade
        r['trades'] = sorted({special[lt]} | {t for t in trades_for(r['classification'] or '') if t not in ('general',)})
    else:
        r['trades'] = trades_for(r['classification'] or '')
    r['statusRaw'] = x.get('contractorlicensestatus')
    r['status'] = norm_status(r['statusRaw'])
    r['issueDate'] = parse_date(x.get('licenseeffectivedate'))
    r['expirationDate'] = parse_date(x.get('licenseexpirationdate'))
    r['businessType'] = x.get('businesstypecodedesc')
    r['isIndividual'] = (x.get('businesstypecode') == 'I') if x.get('businesstypecode') else None
    r['phone'] = phone_e164(x.get('phonenumber'))
    addr = ' '.join(s for s in (x.get('address1'), x.get('address2')) if s).strip() or None
    r['address'] = addr if street_allowed(r['isIndividual'], r['businessName'], addr) else None
    r['city'] = (x.get('city') or '').title() or None
    r['zip'] = zip5(x.get('zip'))
    r['verifyUrl'] = f'https://secure.lni.wa.gov/verify/Detail.aspx?LIC={urllib.parse.quote(num)}'
    if x.get('contractorlicensesuspenddate'):
        r['note'] = f"Suspended on {parse_date(x['contractorlicensesuspenddate'])}"
    _set_common(r, 'WA', num)
    return r


async def fetch_wa(ctx: Ctx, f: Filters, *, limit: int | None, status_server: bool) -> AsyncIterator[dict[str, Any]]:
    base = ctx.base_urls.get('WA', 'https://data.wa.gov/resource/m8qx-ubtq.json')
    async for x in socrata(ctx, base, wa_where(f, status_server), 'licenseeffectivedate DESC, contractorlicensenumber',
                           limit=limit):
        if x.get('contractorlicensenumber'):
            yield wa_row(x)


# ---------------------------------------------------------------- TX

def tx_types(f: Filters) -> list[str]:
    types: list[str] = []
    for t in f.trades:
        types += TRADES[t].get('tx', [])
    for term in f.terms:
        types += [tt for tt in TX_CONTRACTOR_TYPES if term.upper() in tt.upper()]
    if not (f.trades or f.terms):
        types = list(TX_CONTRACTOR_TYPES)
    return sorted(set(types))


def tx_where(f: Filters) -> list[str]:
    types = tx_types(f)
    if not types:
        raise SkipState('Texas TDLR licenses only these contractor trades: A/C (HVAC), electrical, electrical sign, '
                        'appliance installation, elevator and water well drilling. None of the chosen trades is one of them '
                        '(Texas has no statewide general, roofing or painting contractor license; plumbers are licensed by TSBPE).')
    w = ['license_type in (' + ','.join(_q(t) for t in types) + ')']
    if f.cities:
        w.append(' OR '.join(f"upper(business_city_state_zip) like {_q(c + ' TX%')}" for c in f.cities))
    if f.zips:
        w.append(' OR '.join(f"business_city_state_zip like {_q('% ' + z + '%')}" for z in f.zips))
    if f.counties:
        w.append('upper(business_county) in (' + ','.join(_q(c) for c in f.counties) + ')')
    return w


def tx_row(x: dict[str, Any]) -> dict[str, Any]:
    r = blank_row()
    num = str(x.get('license_number') or '').strip()
    bname = (x.get('business_name') or '').strip()
    owner = (x.get('owner_name') or '').strip()
    r['businessName'] = bname or owner or None
    r['licenseType'] = x.get('license_type')
    r['classification'] = x.get('license_type')
    tr = [t for t, s in TRADES.items() if x.get('license_type') in s.get('tx', [])]
    r['trades'] = tr or trades_for(x.get('license_type') or '')
    r['expirationDate'] = parse_date(x.get('license_expiration_date_mmddccyy'))
    r['status'] = _expiry_status(r['expirationDate'])
    r['statusRaw'] = 'Listed in TDLR license file' + (' (past expiration date)' if r['status'] == 'EXPIRED' else '')
    indiv = (not bname) or (bname.upper() == owner.upper() and looks_person(owner)) or (looks_person(bname) and not looks_entity(bname))
    r['isIndividual'] = True if indiv else (False if looks_entity(bname) else None)
    r['phone'] = phone_e164(x.get('business_telephone'))
    addr = ' '.join(s for s in (x.get('business_address_line1'), x.get('business_address_line2')) if s).strip() or None
    r['address'] = addr if street_allowed(r['isIndividual'], r['businessName'], addr) else None
    m = re.match(r'^(.*?)\s+([A-Z]{2})\s+(\d{5})', (x.get('business_city_state_zip') or '').strip().upper())
    if m:
        r['city'] = m.group(1).title()
        r['zip'] = m.group(3)
    r['county'] = x.get('business_county')
    r['verifyUrl'] = 'https://www.tdlr.texas.gov/LicenseSearch/'
    _set_common(r, 'TX', num)
    return r


async def fetch_tx(ctx: Ctx, f: Filters, *, limit: int | None, status_server: bool) -> AsyncIterator[dict[str, Any]]:
    if f.issued_after or f.issued_before:
        raise SkipState('Texas TDLR publishes no license issue date, so the issue-date filter cannot be applied to Texas. '
                        'Remove the date filter for Texas, or use the "New since last run" mode to catch new Texas licensees.')
    if (f.cities or f.zips) and 'A/C Contractor' in tx_types(f):
        ctx.notes.append('TDLR publishes only the county (no city, ZIP or phone) for A/C contractors, so Texas HVAC rows '
                         'match a county filter but not a city or ZIP filter.')
    base = ctx.base_urls.get('TX', 'https://data.texas.gov/resource/7358-krk7.json')
    async for x in socrata(ctx, base, tx_where(f), 'license_type, license_number', limit=limit):
        if x.get('license_number') and x.get('license_type') in TX_CONTRACTOR_TYPES:
            yield tx_row(x)


# ---------------------------------------------------------------- OR

def or_types(f: Filters) -> list[str] | None:
    """None = all license types. [] = none of the requested trades exist in Oregon's data."""
    if not (f.trades or f.terms):
        return None
    types: list[str] = []
    for t in f.trades:
        types += TRADES[t].get('or', [])
    for term in f.terms:
        types += [c for c, n in OR_TYPE_NAMES.items() if term.upper() == c or term.upper() in n.upper()]
    return sorted(set(types))


def or_where(f: Filters) -> list[str]:
    w: list[str] = []
    types = or_types(f)
    if types is not None:
        if not types:
            raise SkipState('Oregon CCB data has no trade or specialty field (only license categories such as Residential '
                            'General or Specialty Contractor), so trade filters other than "general" cannot be applied to Oregon.')
        w.append('license_type in (' + ','.join(_q(t) for t in types) + ')')
    if f.cities:
        w.append('upper(city) in (' + ','.join(_q(c) for c in f.cities) + ')')
    if f.zips:
        w.append(' OR '.join(f'starts_with(zip_code, {_q(z)})' for z in f.zips))
    if f.counties:
        w.append('upper(county_name) in (' + ','.join(_q(c) for c in f.counties) + ')')
    if f.issued_after:  # orig_regis_date is text mm/dd/yyyy: pre-filter by year server-side, exact filter client-side
        y0 = int(f.issued_after[:4])
        y1 = int((f.issued_before or today().isoformat())[:4])
        if y1 - y0 <= 15:
            w.append(' OR '.join(f"orig_regis_date like '%/{y}'" for y in range(y0, y1 + 1)))
    return w


def or_row(x: dict[str, Any]) -> dict[str, Any]:
    r = blank_row()
    num = str(x.get('license_number') or '').strip()
    r['businessName'] = (x.get('full_name') or '').strip() or None
    code = (x.get('license_type') or '').strip()
    r['licenseType'] = OR_TYPE_NAMES.get(code, code) or None
    r['classification'] = (x.get('endorsement_text') or r['licenseType'] or code)
    r['trades'] = ['general'] if code in TRADES['general']['or'] else trades_for(r['classification'])
    r['issueDate'] = parse_date(x.get('orig_regis_date'))
    r['expirationDate'] = parse_date(x.get('lic_exp_date'))
    r['status'] = _expiry_status(r['expirationDate'])
    r['statusRaw'] = 'Listed in CCB active licenses' + (' (past expiration date)' if r['status'] == 'EXPIRED' else '')
    r['isIndividual'] = True if (looks_person(r['businessName']) and not looks_entity(r['businessName'])) else (
        False if looks_entity(r['businessName']) else None)
    r['phone'] = phone_e164(x.get('phone_number'))
    addr = (x.get('address') or '').strip() or None
    r['address'] = addr if street_allowed(r['isIndividual'], r['businessName'], addr) else None
    r['city'] = (x.get('city') or '').title() or None
    r['zip'] = zip5(x.get('zip_code'))
    r['county'] = x.get('county_name')
    r['bondCompany'] = x.get('bond_company')
    r['bondAmount'] = int(x['bond_amount']) if str(x.get('bond_amount') or '').isdigit() else None
    if x.get('ins_company'):
        r['insuranceType'] = 'General liability'
        r['insuranceCompany'] = x.get('ins_company')
        r['insuranceExpirationDate'] = parse_date(x.get('ins_exp_date'))
    r['verifyUrl'] = 'https://search.ccb.state.or.us/search/'
    _set_common(r, 'OR', num)
    return r


async def fetch_or(ctx: Ctx, f: Filters, *, limit: int | None, status_server: bool) -> AsyncIterator[dict[str, Any]]:
    base = ctx.base_urls.get('OR', 'https://data.oregon.gov/resource/g77e-6bhs.json')
    async for x in socrata(ctx, base, or_where(f), 'license_number', limit=limit):
        if x.get('license_number'):
            yield or_row(x)


# ---------------------------------------------------------------- CA (CSLB xlsx)

def ca_codes(f: Filters) -> list[str]:
    codes: list[str] = []
    for t in f.trades:
        codes += TRADES[t].get('ca', [])
    for term in f.terms:
        k = ca_key(term)
        if k in CA_BY_KEY:
            codes.append(CA_BY_KEY[k])
        else:
            codes += [c for t, s in TRADES.items() for c in s.get('ca', []) if any(term.upper() in kw or kw in term.upper()
                                                                                    for kw in s['kw'])]
    return sorted(set(codes), key=CA_CODES.index)


def _form_fields(t: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in re.finditer(r'<input[^>]*>', t):
        tag = m.group(0)
        n = re.search(r'name="([^"]+)"', tag)
        if not n:
            continue
        ty = (re.search(r'type="([^"]+)"', tag) or [None, 'text'])[1]
        if ty in ('submit', 'button', 'reset', 'checkbox'):
            continue
        v = re.search(r'value="([^"]*)"', tag)
        out[n.group(1)] = _html.unescape(v.group(1) if v else '')
    return out


def ca_row(h: dict[str, int], v: tuple) -> dict[str, Any] | None:
    def g(k: str) -> Any:
        i = h.get(k)
        val = v[i] if i is not None and i < len(v) else None
        return val.strip() if isinstance(val, str) else val
    num = g('licensenumber')
    if num in (None, ''):
        return None
    num = str(int(num)) if isinstance(num, (int, float)) else str(num).strip()
    r = blank_row()
    r['businessName'] = g('businessname')
    r['businessType'] = g('businesstype')
    r['isIndividual'] = (str(r['businessType'] or '').lower() == 'sole owner') if r['businessType'] else None
    codes = [c.strip() for c in str(g('classification') or '').split('|') if c.strip()]
    r['classification'] = ' | '.join(CA_BY_KEY.get(ca_key(c), c) for c in codes) or None
    r['licenseType'] = 'Contractor License'
    r['trades'] = sorted({t for c in codes for t in CA_TRADE_BY_KEY.get(ca_key(c), [])})
    r['statusRaw'] = g('status')
    r['status'] = norm_status(r['statusRaw'])
    r['issueDate'] = parse_date(g('issuedate'))
    r['expirationDate'] = parse_date(g('expirationdate'))
    if r['status'] == 'ACTIVE' and r['expirationDate'] and r['expirationDate'] < today().isoformat():
        r['status'] = 'EXPIRED'
    r['phone'] = phone_e164(g('phonenumber'))
    addr = g('address')
    r['address'] = addr if street_allowed(r['isIndividual'], r['businessName'], addr) else None
    r['city'] = (g('city') or '').title() or None
    r['zip'] = zip5(g('zip'))
    r['county'] = g('county')
    r['bondCompany'] = g('suretycompany')
    r['insuranceType'] = g('workerscompcoveragetype')
    r['insuranceCompany'] = g('workerscompinsurancecompany')
    r['insuranceExpirationDate'] = parse_date(g('policyexpirationdate'))
    r['verifyUrl'] = f'https://www.cslb.ca.gov/OnlineServices/CheckLicenseII/LicenseDetail.aspx?LicNum={num}'
    _set_common(r, 'CA', num)
    return r


def iter_xlsx(path: str):
    import openpyxl  # local import keeps start-up light for non-CA runs
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb.worksheets[0]
        it = ws.iter_rows(values_only=True)
        header = next(it, None)
        if not header:
            return
        h = {re.sub(r'[^a-z0-9]', '', str(c or '').lower()): i for i, c in enumerate(header)}
        if 'licensenumber' not in h:
            raise SourceError('CSLB download had an unexpected format (no LicenseNumber column)')
        for v in it:
            yield h, v
    finally:
        wb.close()


async def fetch_ca(ctx: Ctx, f: Filters, *, limit: int | None, status_server: bool) -> AsyncIterator[dict[str, Any]]:
    codes = ca_codes(f)
    if not codes:
        raise SkipState('California needs at least one trade or CSLB classification (e.g. "plumbing", "roofing" or "C-36"): '
                        'CSLB publishes its free contractor lists per classification, and the whole state is too large for one run.')
    url = ctx.base_urls.get('CA', 'https://www.cslb.ca.gov/onlineservices/dataportal/ListByClassification')
    emitted = 0
    for i in range(0, len(codes), 10):
        batch = codes[i:i + 10]
        r = await http_get(ctx, url, tries=3)
        form = _form_fields(r.text)
        if '__VIEWSTATE' not in form:
            raise SourceError('CSLB download page changed (no form found)')
        form['ctl00$MainContent$btnSearch'] = 'Download'
        form['ctl00$MainContent$cbBondInfo'] = 'on'
        body = urllib.parse.urlencode(list(form.items()) + [('ctl00$MainContent$lbClassification', c) for c in batch])
        fd, path = tempfile.mkstemp(suffix='.xlsx')
        os.close(fd)
        try:
            last = ''
            for attempt in range(3):
                if ctx.left() < 10:
                    raise SourceError(f'time budget used up while downloading CSLB classes {", ".join(batch)}')
                try:
                    async with ctx.client.stream('POST', url, content=body, timeout=min(240, ctx.left() - 3), headers={
                            'Referer': url, 'Content-Type': 'application/x-www-form-urlencoded'}) as resp:
                        ctx.requests += 1
                        ctype = resp.headers.get('content-type', '')
                        if resp.status_code == 200 and 'spreadsheet' in ctype:
                            with open(path, 'wb') as o:
                                async for b in resp.aiter_bytes():
                                    o.write(b)
                                    ctx.bytes += len(b)
                            last = ''
                            break
                        last = f'HTTP {resp.status_code} {ctype.split(";")[0]}'
                except httpx.HTTPError as e:
                    last = type(e).__name__
                ctx.retries += 1
                await asyncio.sleep(min(3 + 5 * attempt, max(0.0, ctx.left() - 10)))
            if last:
                raise SourceError(f'CSLB download for {", ".join(batch)} failed after retries: {last}')
            n = 0
            for h, v in iter_xlsx(path):
                n += 1
                if n % 500 == 0:
                    await asyncio.sleep(0)
                    if ctx.left() < 3:
                        raise SourceError('time budget used up while reading the CSLB file')
                row = ca_row(h, v)
                if row:
                    yield row
                    emitted += 1
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
    ctx.complete = True


# ---------------------------------------------------------------- AZ (ROC public contractor search, Salesforce Aura)

AZ_SITE = 'https://azroc.my.site.com/AZRoc/s/contractor-search'
AZ_AURA = 'https://azroc.my.site.com/AZRoc/s/sfsites/aura'
AZ_MAX_DETAILS = 3000


class AzClient:
    """Anonymous guest calls to the Arizona ROC contractor search (the same calls the public search page makes)."""

    def __init__(self, ctx: Ctx) -> None:
        self.ctx = ctx
        self.context: str | None = None
        self.details = 0

    async def init(self) -> None:
        r = await http_get(self.ctx, self.ctx.base_urls.get('AZ', AZ_SITE), tries=3, timeout=40)
        fw = re.search(r'"fwuid":"([^"]+)"', r.text) or re.search(r'fwuid%22%3A%22([^%]+)%22', r.text)
        app = re.search(r'"APPLICATION@markup://siteforce:communityApp":"([^"]+)"', r.text) or \
            re.search(r'APPLICATION%40markup%3A%2F%2Fsiteforce%3AcommunityApp%22%3A%22([^%]+)%22', r.text)
        if not fw:
            raise SourceError('Arizona ROC search page changed (no Aura context found)')
        self.context = json.dumps({'mode': 'PROD', 'fwuid': fw.group(1), 'app': 'siteforce:communityApp',
                                   'loaded': {'APPLICATION@markup://siteforce:communityApp': app.group(1) if app else ''},
                                   'dn': [], 'globals': {}, 'uad': False})

    async def call(self, method: str, params: dict[str, Any], tries: int = 3) -> Any:
        if self.context is None:
            await self.init()
        msg = json.dumps({'actions': [{'id': '1;a', 'descriptor': f'apex://ARCP_ContractorSearch/ACTION${method}',
                                       'callingDescriptor': 'markup://c:ARCP_ContractorSearch', 'params': params}]})
        last = ''
        for attempt in range(tries):
            if self.ctx.left() < 5:
                raise SourceError(f'time budget used up during Arizona ROC search ({last or "no answer yet"})')
            try:
                r = await self.ctx.client.post(self.ctx.base_urls.get('AZ_AURA', AZ_AURA) + f'?r=1&other.ARCP_ContractorSearch.{method}=1',
                                               data={'message': msg, 'aura.context': self.context,
                                                     'aura.pageURI': '/AZRoc/s/contractor-search', 'aura.token': 'null'},
                                               headers={'Referer': AZ_SITE, 'Origin': 'https://azroc.my.site.com'},
                                               timeout=min(90, max(5.0, self.ctx.left() - 2)))
                self.ctx.requests += 1
                self.ctx.bytes += len(r.content)
                if r.status_code == 200 and r.text.lstrip().startswith('{'):
                    a = (r.json().get('actions') or [{}])[0]
                    if a.get('state') == 'SUCCESS':
                        return a.get('returnValue')
                    last = f"Aura {a.get('state')}: {str(a.get('error'))[:150]}"
                    if 'clientOutOfSync' in r.text or 'invalidSession' in r.text:
                        await self.init()
                else:
                    last = f'HTTP {r.status_code}'
                    if 'clientOutOfSync' in r.text:
                        await self.init()
            except (httpx.HTTPError, ValueError) as e:
                last = type(e).__name__
            if attempt < tries - 1:
                self.ctx.retries += 1
                await asyncio.sleep(min([2, 6, 12][attempt], max(0.0, self.ctx.left() - 6)))
        raise SourceError(f'Arizona ROC search failed after retries: {last}')

    async def detail(self, row: dict[str, Any]) -> None:
        """Adds issue date, renewal-through (expiration) date and entity type from the license detail. Never raises."""
        lid = row.get('_azLicenseId')
        if not lid or self.details >= AZ_MAX_DETAILS or self.ctx.left() < 10:
            return
        self.details += 1
        try:
            d = await self.call('getLicenseDetail', {'licenseId': lid}, tries=2) or {}
        except SourceError:
            return
        if not isinstance(d, dict):
            return
        row['issueDate'] = parse_date(d.get('issuedDate')) or row.get('issueDate')
        row['expirationDate'] = parse_date(d.get('renewalThr')) or row.get('expirationDate')
        if d.get('entityType'):
            row['businessType'] = d['entityType']
            row['isIndividual'] = 'sole' in d['entityType'].lower() or 'individual' in d['entityType'].lower()
        if d.get('statusChangedDate') and row.get('status') != 'ACTIVE':
            row['note'] = f"Status changed on {parse_date(d['statusChangedDate'])}"
        row['yearsLicensed'] = years_since(row.get('issueDate'))
        row.pop('_azLicenseId', None)


def az_classes(f: Filters, picklist: list[str]) -> list[str | None]:
    """Picklist values to search. [None] = no classification filter (city search)."""
    if not (f.trades or f.terms):
        return [None]
    out = []
    for v in picklist:
        tr = trades_for(re.sub(r'^\S+\s+', '', v))
        code = v.split(' ')[0].upper()
        if set(tr) & set(f.trades) or any(t.upper() == code or t.upper() in v.upper() for t in f.terms):
            out.append(v)
    return out


def az_rows(acct: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    m = re.match(r'^\s*(.*?),\s*([A-Z]{2}),?\s*(\d{5})?', _html.unescape(re.sub(r'<[^>]+>', '', acct.get('address') or '')))
    for lic in acct.get('licenseData') or []:
        num = re.sub(r'^ROC\s*', '', str(lic.get('licenseNo') or '')).strip()
        if not num:
            continue
        r = blank_row()
        r['businessName'] = (acct.get('accountName') or '').strip() or None
        r['classification'] = lic.get('subType')
        typ = (lic.get('subType') or '').split(' ')[0].upper()
        r['licenseType'] = ('Dual (residential + commercial)' if typ.startswith(('CR', 'K')) else 'Residential' if typ.startswith('R')
                            else 'Commercial' if typ[:1] in ('A', 'B', 'C') else 'Contractor') + ' contractor license'
        r['trades'] = trades_for(re.sub(r'^\S+\s+', '', lic.get('subType') or ''))
        r['statusRaw'] = lic.get('status')
        r['status'] = norm_status(r['statusRaw'])
        r['isIndividual'] = True if (looks_person(r['businessName']) and not looks_entity(r['businessName'])) else (
            False if looks_entity(r['businessName']) else None)
        r['phone'] = phone_e164(acct.get('phone'))
        if m:
            r['city'] = m.group(1).strip().title() or None
            r['zip'] = m.group(3)
        r['verifyUrl'] = f"https://azroc.my.site.com/AZRoc/s/contractor-search?licenseId={lic.get('licenseId')}"
        r['_azLicenseId'] = lic.get('licenseId')
        _set_common(r, 'AZ', num)
        rows.append(r)
    return rows


async def fetch_az(ctx: Ctx, f: Filters, *, limit: int | None, status_server: bool) -> AsyncIterator[dict[str, Any]]:
    az = AzClient(ctx)
    ctx.detail = az.detail  # orchestrator fills issue/expiry dates for delivered rows
    picklist = await az.call('getLicensePickListValues', {}) or []
    classes = az_classes(f, picklist)
    if not classes:
        raise SkipState('None of the chosen trades or codes matches an Arizona ROC classification.')
    cities = [c.title() for c in f.cities] or ['']
    if classes == [None] and cities == ['']:
        raise SkipState('Arizona needs a trade/classification or a city: the ROC search does not list the whole state at once.')
    if len(classes) * len(cities) > 60:
        raise SkipState(f'{len(classes)} Arizona classifications x {len(cities)} cities is too many searches for one run; '
                        'pick fewer trades or cities.')
    need_detail = bool(f.issued_after or f.issued_before)
    for cls in classes:
        for city in cities:
            accts = await az.call('getRecords', {'searchKey': '', 'classification': cls, 'city': city}) or []
            if len(accts) >= 2000:
                ctx.notes.append(f'Arizona search "{cls or city}" returned {len(accts)} businesses and may be capped by the site; '
                                 'add a city to split it.')
            batch: list[dict[str, Any]] = []
            for a in accts:
                for row in az_rows(a):
                    if f.zips and row.get('zip') not in f.zips:
                        continue
                    batch.append(row)
            if need_detail:  # issue date lives in the license detail
                for i in range(0, len(batch), 8):
                    await asyncio.gather(*(az.detail(r) for r in batch[i:i + 8]))
                if az.details >= AZ_MAX_DETAILS:
                    ctx.notes.append(f'Arizona issue-date lookups stopped at {AZ_MAX_DETAILS}; narrow the filters.')
            for row in batch:
                yield row
    ctx.complete = True


FETCHERS = {'WA': fetch_wa, 'TX': fetch_tx, 'CA': fetch_ca, 'AZ': fetch_az, 'OR': fetch_or}
