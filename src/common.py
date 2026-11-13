"""Shared normalization: trades, statuses, privacy, dates, phones, row schema."""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

STATES = ('WA', 'TX', 'CA', 'AZ', 'OR')

# Stable output field order (dataset view + export).
FIELDS = (
    'rowType', 'alertType', 'state', 'licenseNumber', 'businessName', 'dbaName', 'licenseType', 'classification',
    'trades', 'status', 'statusRaw', 'previousStatus', 'issueDate', 'expirationDate', 'yearsLicensed',
    'businessType', 'isIndividual', 'phone', 'address', 'city', 'zip', 'county', 'countySource',
    'bondCompany', 'bondAmount', 'insuranceType', 'insuranceCompany', 'insuranceExpirationDate',
    'website', 'websiteDomain', 'websiteMatch', 'websiteSource', 'websitePhone',
    'sourceName', 'sourceUrl', 'sourceLicense', 'verifyUrl', 'detectedAt', 'note',
)

# Canonical trades -> keywords (matched in upper-case classification text) + per-state codes.
TRADES: dict[str, dict[str, Any]] = {
    'general': {'kw': ['GENERAL', 'RESIDENTIAL REMODEL'], 'ca': ['B', 'B-2'], 'or': ['RGC', 'CGC1', 'CGC2']},
    'plumbing': {'kw': ['PLUMB'], 'ca': ['C-36']},
    'electrical': {'kw': ['ELECTRIC'], 'ca': ['C-10'], 'tx': ['Electrical Contractor']},
    'hvac': {'kw': ['HVAC', 'HEATING', 'AIR CONDITION', 'AIR-CONDITION', 'REFRIG', 'MECHANICAL', 'A/C'], 'ca': ['C-20', 'C-38'],
             'tx': ['A/C Contractor']},
    'roofing': {'kw': ['ROOF'], 'ca': ['C-39']},
    'solar': {'kw': ['SOLAR'], 'ca': ['C-46']},
    'pool': {'kw': ['POOL', 'SPAS'], 'ca': ['C-53', 'C-61/D-35']},
    'painting': {'kw': ['PAINT'], 'ca': ['C-33']},
    'landscaping': {'kw': ['LANDSCAP', 'IRRIGATION', 'SPRINKLING'], 'ca': ['C-27']},
    'flooring': {'kw': ['FLOOR'], 'ca': ['C-15']},
    'concrete': {'kw': ['CONCRETE'], 'ca': ['C-8']},
    'masonry': {'kw': ['MASONRY'], 'ca': ['C-29']},
    'tile': {'kw': ['TILE'], 'ca': ['C-54']},
    'drywall': {'kw': ['DRY WALL', 'DRYWALL'], 'ca': ['C-9']},
    'insulation': {'kw': ['INSULAT'], 'ca': ['C-2']},
    'carpentry': {'kw': ['CARPENT', 'CABINET', 'FRAMING', 'MILLWORK'], 'ca': ['C-5', 'C-6']},
    'fencing': {'kw': ['FENC'], 'ca': ['C-13']},
    'glass': {'kw': ['GLAZ', 'GLASS'], 'ca': ['C-17']},
    'fire-protection': {'kw': ['FIRE PROT', 'FIRE SPRINK'], 'ca': ['C-16']},
    'low-voltage': {'kw': ['LOW VOLTAGE', 'LIMITED ENERGY'], 'ca': ['C-7']},
    'security': {'kw': ['LOCK', 'SECURITY', 'ALARM'], 'ca': ['C-28']},
    'sign': {'kw': [' SIGN'], 'ca': ['C-45'], 'tx': ['Electrical Sign Contractor']},
    'elevator': {'kw': ['ELEVATOR'], 'ca': ['C-11'], 'tx': ['Elevator Contractor']},
    'well-drilling': {'kw': ['WELL DRILL', 'WATER WELL', 'PUMP'], 'ca': ['C-57'], 'tx': ['Water Well Driller/Pump Installer']},
    'demolition': {'kw': ['DEMOLI'], 'ca': ['C-21']},
    'excavation': {'kw': ['EXCAVAT', 'GRADING', 'PAVING', 'EARTHWORK'], 'ca': ['C-12']},
    'tree': {'kw': ['TREE'], 'ca': ['C-49', 'C-61/D-49']},
    'siding': {'kw': ['SIDING'], 'ca': ['C-61/D-41']},
    'gutters': {'kw': ['GUTTER'], 'ca': []},
    'garage-doors': {'kw': ['GARAGE', 'OVERHEAD', 'DOORS'], 'ca': ['C-61/D-28']},
    'handyman': {'kw': ['HANDYMAN'], 'ca': []},
    'appliance': {'kw': ['APPLIANCE'], 'ca': [], 'tx': ['Appliance Installation Contractor']},
    'sheet-metal': {'kw': ['SHEET METAL'], 'ca': ['C-43']},
    'asbestos': {'kw': ['ASBESTOS'], 'ca': ['C-22']},
}
TRADE_ALIASES = {
    'plumber': 'plumbing', 'plumbers': 'plumbing', 'electrician': 'electrical', 'electricians': 'electrical',
    'ac': 'hvac', 'a/c': 'hvac', 'heating': 'hvac', 'air conditioning': 'hvac', 'roofer': 'roofing', 'roofers': 'roofing',
    'roof': 'roofing', 'painter': 'painting', 'painters': 'painting', 'landscaper': 'landscaping', 'landscape': 'landscaping',
    'general contractor': 'general', 'gc': 'general', 'builder': 'general', 'remodeling': 'general', 'pools': 'pool',
    'swimming pool': 'pool', 'fence': 'fencing', 'locksmith': 'security', 'tree service': 'tree', 'garage door': 'garage-doors',
    'garage doors': 'garage-doors', 'fire': 'fire-protection', 'well': 'well-drilling', 'drywall': 'drywall',
    'low voltage': 'low-voltage', 'fire protection': 'fire-protection', 'well drilling': 'well-drilling',
    'sheet metal': 'sheet-metal',
}
# Texas TDLR business-level contractor license types (individual technician/apprentice licenses are never returned).
TX_CONTRACTOR_TYPES = ['A/C Contractor', 'Electrical Contractor', 'Electrical Sign Contractor',
                       'Appliance Installation Contractor', 'Elevator Contractor', 'Water Well Driller/Pump Installer']
OR_TYPE_NAMES = {'RGC': 'Residential General Contractor', 'RSC': 'Residential Specialty Contractor',
                 'CGC1': 'Commercial General Contractor Level 1', 'CGC2': 'Commercial General Contractor Level 2',
                 'CSC1': 'Commercial Specialty Contractor Level 1', 'CSC2': 'Commercial Specialty Contractor Level 2',
                 'RLC': 'Residential Limited Contractor', 'RD': 'Residential Developer', 'CD': 'Commercial Developer',
                 'LBPR': 'Lead-Based Paint Renovation Contractor', 'OCHI': 'Home Inspector', 'OCLS': 'Locksmith',
                 'RHISC': 'Home Improvement Specialty Contractor', 'RHSC': 'Home Services Contractor',
                 'RLSC': 'Residential Locksmith Services Contractor', 'RRC': 'Residential Restoration Contractor',
                 'RHEPSC': 'Home Energy Performance Score Contractor', 'CF': 'Commercial Facility'}

STATUSES = ('ACTIVE', 'SUSPENDED', 'EXPIRED', 'REVOKED', 'INACTIVE', 'OTHER')

_ENTITY = re.compile(r'\b(INC|INCORPORATED|LLC|L\.L\.C|LLP|LP|LTD|CORP|CORPORATION|CO|COMPANY|ENTERPRISES?|GROUP|SERVICES?|'
                     r'CONSTRUCTION|CONTRACTORS?|BUILDERS?|ELECTRIC|PLUMBING|ROOFING|MECHANICAL|HOMES|SYSTEMS|SOLUTIONS|'
                     r'INDUSTRIES|PARTNERS|ASSOCIATES|PLLC|PC|TRUST|HOLDINGS|& SONS|AND SONS|DBA)\b\.?', re.I)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def today() -> date:
    return datetime.now(timezone.utc).date()


def canon_trade(t: str) -> str:
    k = re.sub(r'\s+', ' ', str(t or '').strip().lower())
    k = TRADE_ALIASES.get(k, k)
    return k.replace(' ', '-') if k.replace(' ', '-') in TRADES else k


def norm_status(raw: str | None) -> str:
    s = str(raw or '').strip().upper()
    if not s:
        return 'OTHER'
    if s in ('ACTIVE', 'CLEAR', 'RESTORED FROM ARCHIVED', 'CURRENT', 'ISSUED', 'RENEWED') or s.startswith('ACTIVE'):
        return 'ACTIVE'
    if 'SUSP' in s:
        return 'SUSPENDED'
    if 'REVOK' in s:
        return 'REVOKED'
    if 'EXPIR' in s:
        return 'EXPIRED'
    if any(x in s for x in ('INACTIVE', 'OUT OF BUSINESS', 'PASSED AWAY', 'SUPERCEDED', 'SUPERSEDED', 'RE-LICENSED',
                            'CANCEL', 'CLOSED', 'SURRENDER', 'RETIRED', 'DECEASED')):
        return 'INACTIVE'
    return 'OTHER'


def parse_date(v: Any) -> str | None:
    """Returns ISO yyyy-mm-dd or None. Accepts mm/dd/yyyy, yyyy-mm-dd, Socrata timestamps, datetime."""
    if v is None or v == '':
        return None
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    s = str(v).strip()
    m = re.match(r'^(\d{4})-(\d{2})-(\d{2})', s)
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = re.match(r'^(\d{1,2})/(\d{1,2})/(\d{4})', s)
        if not m:
            return None
        mo, d, y = map(int, m.groups())
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        if mo == 2 and d in (29, 30):  # CSLB uses 02/29 in non-leap years
            return date(y, 2, 28).isoformat()
        return None


def parse_date_input(v: Any, field: str) -> str | None:
    """User date filter: 'YYYY-MM-DD', 'MM/DD/YYYY' or relative like '30 days' / '6 months'. Raises ValueError."""
    if v is None or str(v).strip() == '':
        return None
    s = str(v).strip().lower()
    m = re.fullmatch(r'(last\s+)?[-+]?\s*(\d+)\s*(day|days|d|week|weeks|w|month|months|m|year|years|y)(\s+ago)?', s)
    if m:
        n, u = int(m.group(2)), m.group(3)[0]
        days = n * {'d': 1, 'w': 7, 'm': 30, 'y': 365}[u]
        return (today() - timedelta(days=days)).isoformat()
    d = parse_date(s)
    if not d:
        raise ValueError(f'{field}: "{v}" is not a date. Use YYYY-MM-DD (e.g. 2026-10-01) or a relative value like "30 days".')
    return d


def phone_e164(p: Any) -> str | None:
    d = re.sub(r'\D', '', str(p or ''))
    if len(d) == 11 and d.startswith('1'):
        d = d[1:]
    if len(d) != 10 or d[0] in '01' or len(set(d)) == 1:
        return None
    return '+1' + d


def zip5(z: Any) -> str | None:
    m = re.match(r'^\s*(\d{5})', str(z or ''))
    return m.group(1) if m else None


def looks_entity(name: str | None) -> bool:
    return bool(name and _ENTITY.search(name))


def looks_person(name: str | None) -> bool:
    """'LAST, FIRST M' style or 2-3 plain words without business terms."""
    if not name:
        return False
    n = name.strip()
    if looks_entity(n):
        return False
    if re.fullmatch(r"[A-Z'\-]+,\s*[A-Z'\-]+(\s+[A-Z'\-.]+)*", n.upper()):
        return True
    return bool(re.fullmatch(r"[A-Za-z'\-]+(\s+[A-Za-z'.\-]+){1,3}", n)) and len(n.split()) <= 4


def street_allowed(is_individual: bool | None, name: str | None, address: str | None) -> bool:
    """Privacy: keep a street address only for business entities (or PO boxes). Never for sole proprietors/individuals."""
    if not address:
        return False
    if re.match(r'^\s*P\.?\s*O\.?\s*BOX\b', address, re.I):
        return True
    if is_individual is True:
        return False
    if is_individual is False:
        return True
    return looks_entity(name) and not looks_person(name)


def years_since(iso: str | None) -> int | None:
    if not iso:
        return None
    try:
        d = date.fromisoformat(iso)
    except ValueError:
        return None
    t = today()
    return max(0, t.year - d.year - ((t.month, t.day) < (d.month, d.day)))


def trades_for(text: str) -> list[str]:
    u = f' {str(text or "").upper()} '
    return [t for t, spec in TRADES.items() if any(k in u for k in spec['kw'])]


def blank_row() -> dict[str, Any]:
    return {f: None for f in FIELDS}


def order_row(row: dict[str, Any]) -> dict[str, Any]:
    out = {f: row.get(f) for f in FIELDS}
    for k, v in row.items():
        if k not in out and not k.startswith('_'):
            out[k] = v
    return out


_ZC: dict[str, dict[str, str]] | None = None


def zip_county(state: str, z: str | None) -> str | None:
    global _ZC
    if _ZC is None:
        try:
            _ZC = json.loads((Path(__file__).parent / 'data' / 'zip_county.json').read_text())
        except Exception:  # noqa: BLE001
            _ZC = {}
    return (_ZC.get(state) or {}).get(z or '')


def county_zips(state: str, county: str) -> list[str]:
    zip_county(state, None)
    c = norm_county(county)
    return sorted(z for z, n in ((_ZC or {}).get(state) or {}).items() if n == c)


def norm_county(c: str | None) -> str:
    return re.sub(r'\s+COUNTY$', '', re.sub(r'\s+', ' ', str(c or '').strip().upper()))


def norm_city(c: str | None) -> str:
    return re.sub(r'\s+', ' ', re.sub(r'[^A-Z0-9 ]', ' ', str(c or '').upper())).strip()


def redact(s: Any) -> str:
    s = str(s or '')
    s = re.sub(r'apify_api_[A-Za-z0-9]+', 'apify_api_[REDACTED]', s)
    s = re.sub(r'apify_proxy_[A-Za-z0-9]+', 'apify_proxy_[REDACTED]', s)
    s = re.sub(r'(token=)[^&\s]+', r'\1[REDACTED]', s)
    return re.sub(r'(https?://[^:\s/@]+):([^@\s/]+)@', r'\1:[REDACTED]@', s)
