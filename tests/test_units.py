import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import common, sources, snapshot, website  # noqa: E402
from src.common import FIELDS, norm_status, parse_date, parse_date_input, phone_e164, street_allowed  # noqa: E402
from src.main import InputError, parse_input  # noqa: E402
from src.sources import Ctx, Filters, SkipState, SourceError, row_matches  # noqa: E402


# ------------------------------------------------------------- normalization
def test_status_normalization():
    assert norm_status('ACTIVE') == 'ACTIVE'
    assert norm_status(' CLEAR') == 'ACTIVE'
    assert norm_status('Work Comp Susp') == 'SUSPENDED'
    assert norm_status('SUSPENDED') == 'SUSPENDED'
    assert norm_status('EXPIRED') == 'EXPIRED'
    assert norm_status('Revoked') == 'REVOKED'
    assert norm_status('RE-LICENSED') == 'INACTIVE'
    assert norm_status('Voluntary Cancellation') == 'INACTIVE'
    assert norm_status('OUT OF BUSINESS') == 'INACTIVE'
    assert norm_status('') == 'OTHER'


def test_dates_and_phones():
    assert parse_date('2025-08-15T00:00:00.000') == '2025-08-15'
    assert parse_date('01/03/2026') == '2026-01-03'
    assert parse_date('02/29/2027') == '2027-02-28'  # CSLB writes 02/29 in non-leap years
    assert parse_date('garbage') is None
    assert parse_date_input('30 days', 'x') < common.today().isoformat()
    assert parse_date_input('-6 months', 'x') < common.today().isoformat()
    assert parse_date_input('2026-10-01', 'x') == '2026-10-01'
    with pytest.raises(ValueError):
        parse_date_input('next tuesday', 'issuedAfter')
    assert phone_e164('(916) 205 3530') == '+19162053530'
    assert phone_e164('5039573452') == '+15039573452'
    assert phone_e164('0000000000') is None
    assert phone_e164('123') is None


def test_privacy_street_rules():
    assert street_allowed(True, 'JOHN SMITH', '12 Home St') is False          # sole proprietor: never
    assert street_allowed(False, 'ACME ROOFING LLC', '12 Main St') is True
    assert street_allowed(None, 'MILLER, MICHAEL S', '12 Home St') is False   # person-looking name, unknown type
    assert street_allowed(None, 'THOMAS ELECTRIC & A/C INC', '1 Main') is True
    assert street_allowed(True, 'JOHN SMITH', 'PO BOX 12') is True            # PO boxes are not homes


# ------------------------------------------------------------- state parsers
WA_RAW = {"businessname": "# JUAN HANDYMAN", "contractorlicensenumber": "JUANHH*839MG", "contractorlicensetypecode": "CC",
          "contractorlicensetypecodedesc": "CONSTRUCTION CONTRACTOR", "address1": "2324 E BOONE AVE", "city": "SPOKANE",
          "state": "WA", "zip": "99202", "phonenumber": "5098479082", "licenseeffectivedate": "2017-07-07T00:00:00.000",
          "licenseexpirationdate": "2021-07-07T00:00:00.000", "businesstypecode": "I", "businesstypecodedesc": "Individual",
          "specialtycode1": "01", "specialtycode1desc": "HANDYMAN", "ubi": "604144929",
          "primaryprincipalname": "ROMERO-ORTEGA, JUAN", "statuscode": "R", "contractorlicensestatus": "RE-LICENSED"}


def test_wa_row_privacy_and_fields():
    r = sources.wa_row(WA_RAW)
    assert r['state'] == 'WA' and r['licenseNumber'] == 'JUANHH*839MG'
    assert r['address'] is None and r['isIndividual'] is True            # individual: street dropped
    assert 'ROMERO' not in json.dumps(r)                                  # principal name never output
    assert r['trades'] == ['handyman'] and r['status'] == 'INACTIVE'
    assert r['county'] == 'Spokane' and r['countySource'].startswith('zip')
    assert r['phone'] == '+15098479082' and r['issueDate'] == '2017-07-07'
    assert list(common.order_row(r).keys())[:len(FIELDS)] == list(FIELDS)


def test_wa_electrical_general_is_not_general_contractor():
    r = sources.wa_row({**WA_RAW, 'contractorlicensetypecodedesc': 'ELECTRICAL CONTRACTOR', 'specialtycode1desc': 'GENERAL',
                        'businesstypecode': 'L', 'businessname': 'SPARKY LLC'})
    assert r['trades'] == ['electrical']
    assert r['address'] == '2324 E BOONE AVE'


def test_tx_row():
    r = sources.tx_row({"license_type": "Electrical Contractor", "license_number": "25230", "business_county": "TARRANT",
                        "business_name": "URIBE ELECTRIC", "business_address_line1": "2804 YORKHILL DR",
                        "business_city_state_zip": "ARLINGTON TX 76001", "business_telephone": "8177818958",
                        "license_expiration_date_mmddccyy": "02/25/2099", "owner_name": "URIBE, JOSE",
                        "owner_telephone": "8170000000", "mailing_address_line1": "PRIVATE 1"})
    assert r['city'] == 'Arlington' and r['zip'] == '76001' and r['county'] == 'Tarrant'
    assert r['status'] == 'ACTIVE' and r['trades'] == ['electrical']
    dump = json.dumps(r)
    assert 'URIBE, JOSE' not in dump and 'PRIVATE 1' not in dump and '8170000000' not in dump


def test_tx_individual_drops_street():
    r = sources.tx_row({"license_type": "A/C Contractor", "license_number": "520", "business_name": "RICHARD KENT MCDONALD",
                        "owner_name": "MCDONALD, RICHARD KENT", "business_address_line1": "1 Home Rd",
                        "license_expiration_date_mmddccyy": "01/01/2000"})
    assert r['address'] is None and r['status'] == 'EXPIRED' and r['trades'] == ['hvac']


def test_or_row():
    r = sources.or_row({"license_number": "100260", "license_type": "RSC", "county_name": "Multnomah", "lic_exp_date": "05/14/2099",
                        "orig_regis_date": "06/30/1994", "bond_company": "WESTERN SURETY", "bond_amount": "20000",
                        "ins_company": "TWIN CITY FIRE", "ins_exp_date": "06/10/2099",
                        "full_name": "THE FOXGLOVED PAINTERS & DESIGNERS INC", "address": "8737 NE THOMPSON ST",
                        "city": "PORTLAND", "zip_code": "97220", "phone_number": "5032552327", "rmi_name": "CICELY W KEIRNAN",
                        "endorsement_text": "Residential Specialty Contractor"})
    assert r['licenseType'] == 'Residential Specialty Contractor' and r['issueDate'] == '1994-06-30'
    assert r['bondAmount'] == 20000 and r['insuranceCompany'] == 'TWIN CITY FIRE'
    assert 'KEIRNAN' not in json.dumps(r) and r['address'] == '8737 NE THOMPSON ST'


CA_HEADER = ('LicenseNumber', 'LastUpdated', 'BusinessType', 'BusinessName', 'Address', 'City', 'State', 'Zip', 'County',
             'PhoneNumber', 'IssueDate', 'ExpirationDate', 'Classification', 'Status', 'SuretyCompany', 'ContractorBondNumber',
             'BondEffectiveDate', 'BondCancellationDate', 'WorkersCompCoverageType', 'WorkersCompInsuranceCompany',
             'WorkersCompPolicyNumber', 'PolicyEffectiveDate', 'PolicyExpirationDate', 'PolicyCancellationDate',
             'WorkersCompSuspendDate')
CA_H = {''.join(ch for ch in c.lower() if ch.isalnum()): i for i, c in enumerate(CA_HEADER)}


def test_ca_row_sole_owner():
    v = (845884, '03/16/2026', 'Sole Owner', 'DOUG SCHMIDT POOL REPAIR', '58160 UTE TRAIL', 'YUCCA VALLEY', 'CA', '92284',
         'San Bernardino', '(714) 401 9025', '09/04/2004', '02/28/2099', ' C53', ' CLEAR', 'MERCHANTS BONDING', '1',
         '03/12/2025', None, 'Exempt', None, None, None, None, None, None)
    r = sources.ca_row(CA_H, v)
    assert r['licenseNumber'] == '845884' and r['address'] is None and r['isIndividual'] is True
    assert r['classification'] == 'C-53' and r['trades'] == ['pool'] and r['status'] == 'ACTIVE'


def test_ca_row_suspended_corporation():
    v = (1000003, '09/03/2026', 'Corporation', 'JR MAYORGA WOODWORKING INC', '2761 SATURN ST', 'BREA', 'CA', '92821', 'Orange',
         '(714) 931 3630', '01/10/2015', '01/31/2099', ' C-6 | B', ' Work Comp Susp', None, None, None, None,
         'License does not have current W/C', 'HARTFORD', None, None, '11/11/2025', None, '11/11/2025')
    r = sources.ca_row(CA_H, v)
    assert r['status'] == 'SUSPENDED' and r['address'] == '2761 SATURN ST'
    assert set(r['trades']) == {'carpentry', 'general'}


def test_az_rows_drop_people():
    acct = {"accountContactData": [{"contactName": "Francisco Manuel Herrera (Qualifying Party) "}],
            "accountName": "HERRERA ROOFING LLC", "address": "Flagstaff, AZ, 86004",
            "licenseData": [{"licenseId": "a0o", "licenseNo": "ROC 342306", "qpName": "Francisco Manuel Herrera",
                             "status": "Suspended", "subType": "CR-42 Roofing"}], "phone": "928-606-1446"}
    rows = sources.az_rows(acct)
    assert len(rows) == 1
    r = rows[0]
    assert r['licenseNumber'] == '342306' and r['status'] == 'SUSPENDED' and r['trades'] == ['roofing']
    assert r['city'] == 'Flagstaff' and r['zip'] == '86004' and r['county'] == 'Coconino'
    assert 'Francisco' not in json.dumps(common.order_row(r))


# ------------------------------------------------------------- filters / query building
def F(**kw):
    return Filters(states=kw.pop('states', ['WA']), **kw)


def test_row_matches_filters():
    r = sources.wa_row({**WA_RAW, 'contractorlicensestatus': 'ACTIVE', 'specialtycode1desc': 'ROOFING'})
    assert row_matches(r, F(trades=['roofing']), True)
    assert not row_matches(r, F(trades=['plumbing']), True)
    assert row_matches(r, F(cities=['SPOKANE']), True)
    assert not row_matches(r, F(cities=['SEATTLE']), True)
    assert row_matches(r, F(zips=['99202']), True)
    assert row_matches(r, F(counties=['SPOKANE']), True)
    assert row_matches(r, F(issued_after='2017-01-01', issued_before='2017-12-31'), True)
    assert not row_matches(r, F(issued_after='2018-01-01'), True)
    assert row_matches(r, F(statuses=['ACTIVE']), True)
    assert not row_matches(r, F(statuses=['SUSPENDED']), True)
    assert row_matches(r, F(statuses=['SUSPENDED']), False)       # monitor scans ignore status
    assert row_matches(r, F(terms=['roof']), True)


def test_wa_where_and_counties():
    w = sources.wa_where(F(trades=['plumbing', 'general'], cities=['SEATTLE'], counties=['KING'], issued_after='2026-01-01',
                           statuses=['ACTIVE']), True)
    q = ' AND '.join(w)
    assert "upper(specialtycode1desc) like '%PLUMB%'" in q and "contractorlicensetypecode = 'CC'" in q
    assert "upper(city) in ('SEATTLE')" in q and "starts_with(zip, '98101')" in q
    assert "licenseeffectivedate >= '2026-01-01T00:00:00'" in q and "'RESTORED FROM ARCHIVED'" in q
    with pytest.raises(SkipState):
        sources.wa_where(F(counties=['NOWHERE']), True)


def test_tx_or_ca_az_scope_rules():
    assert sources.tx_types(F()) == sorted(common.TX_CONTRACTOR_TYPES)
    assert sources.tx_types(F(trades=['hvac'])) == ['A/C Contractor']
    with pytest.raises(SkipState):
        sources.tx_where(F(trades=['roofing']))
    with pytest.raises(SkipState):
        sources.or_where(F(trades=['plumbing']))
    assert "license_type in ('CGC1','CGC2','RGC')" in ' '.join(sources.or_where(F(trades=['general'])))
    assert sources.ca_codes(F(trades=['plumbing', 'roofing'])) == ['C-36', 'C-39']
    assert sources.ca_codes(F(terms=['C36', 'c-61/d-35'])) == ['C-36', 'C-61/D-35']
    pick = ['C-42 Roofing', 'CR-42 Roofing', 'C-37 Plumbing', 'B General Residential Contractor']
    assert sources.az_classes(F(trades=['roofing']), pick) == ['C-42 Roofing', 'CR-42 Roofing']
    assert sources.az_classes(F(terms=['CR-42']), pick) == ['CR-42 Roofing']
    assert sources.az_classes(F(), pick) == [None]


def test_parse_input_validation():
    cfg = parse_input({'states': ['wa', 'TX'], 'trades': ['Plumber', 'C-36'], 'cities': ['Seattle, WA'], 'maxResults': 9})
    f = cfg['filters']
    assert f.states == ['WA', 'TX'] and f.trades == ['plumbing'] and f.terms == ['C-36'] and f.cities == ['SEATTLE']
    assert cfg['perState'] == 5 and f.statuses == ['ACTIVE']
    assert parse_input({'licenseStatus': ['ANY']})['filters'].statuses is None
    for bad in ({'states': ['NY']}, {'zipCodes': ['123']}, {'issuedAfter': 'soon'}, {'mode': 'x'},
                {'maxResults': 0}, {'issuedAfter': '2026-05-01', 'issuedBefore': '2026-01-01'}, {'licenseStatus': ['GOOD']}):
        with pytest.raises(InputError):
            parse_input(bad)
    assert parse_input({'_simulateSourceFailure': ['wa']})['testSourceUrls']['WA'].endswith('zzzz-zzzz.json')


# ------------------------------------------------------------- dedupe + snapshot diff + alerts
def test_lic_key_dedupe():
    assert snapshot.lic_key({'state': 'WA', 'licenseNumber': 'abc'}) == 'WA|ABC'
    a = snapshot.lic_key({'state': 'TX', 'licenseNumber': '123', 'licenseType': 'A/C Contractor'})
    b = snapshot.lic_key({'state': 'TX', 'licenseNumber': '123', 'licenseType': 'Electrical Contractor'})
    assert a != b


def test_snapshot_key_is_stable():
    f1 = F(states=['WA', 'TX'], trades=['roofing', 'hvac'], cities=['A', 'B'])
    f2 = F(states=['TX', 'WA'], trades=['hvac', 'roofing'], cities=['B', 'A'])
    assert snapshot.snapshot_key(f1.key_dict()) == snapshot.snapshot_key(f2.key_dict())
    assert snapshot.snapshot_key(F(states=['WA']).key_dict()) != snapshot.snapshot_key(f1.key_dict())
    assert snapshot.snapshot_key({}, 'My feed!') == 'snap-custom-My-feed-'


def test_alert_classification():
    c = snapshot.classify
    assert c('ACTIVE', 'SUSPENDED') == 'suspended'
    assert c('ACTIVE', 'EXPIRED') == 'expired'
    assert c('ACTIVE', 'REVOKED') == 'revoked'
    assert c('SUSPENDED', 'ACTIVE') == 'reinstated'
    assert c('EXPIRED', 'ACTIVE') == 'reinstated'
    assert c('REMOVED', 'ACTIVE') == 'reinstated'
    assert c('ACTIVE', 'ACTIVE') is None and c(None, 'ACTIVE') is None


def test_state_diff_new_change_removed_and_carry_over():
    prev = {'WA|A': ['ACTIVE', '2027-01-01', 'A CO'], 'WA|B': ['ACTIVE', '2027-01-01', 'B CO'],
            'WA|C': ['SUSPENDED', '2027-01-01', 'C CO'], 'WA|GONE': ['ACTIVE', '2027-01-01', 'GONE CO']}
    d = snapshot.StateDiff(prev)
    assert d.observe('WA|A', {'status': 'ACTIVE'}) == ('same', None)
    assert d.observe('WA|B', {'status': 'SUSPENDED'}) == ('change', 'suspended')
    assert d.observe('WA|C', {'status': 'ACTIVE'}) == ('change', 'reinstated')
    assert d.observe('WA|NEW', {'status': 'ACTIVE'}) == ('new', None)
    assert d.observe('WA|NEW2', {'status': 'ACTIVE'}) == ('new', None)
    d.keep_previous('WA|NEW2')       # not delivered (cap): forgotten, so reported next run
    d.keep_previous('WA|C')          # alert not delivered: old status kept, so it fires again next run
    assert [k for k, _ in d.removed()] == ['WA|GONE']
    d.mark_removed('WA|GONE')
    assert d.next['WA|GONE'][0] == 'REMOVED' and 'WA|NEW2' not in d.next and d.next['WA|C'][0] == 'SUSPENDED'
    assert d.next['WA|NEW'][0] == 'ACTIVE' and d.next['WA|B'][0] == 'SUSPENDED'


# ------------------------------------------------------------- enrichment matching (reused LSA logic)
def test_website_matching_rules():
    assert website.name_in_domain('Radiant Plumbing', 'radiantplumbing.com')
    assert not website.name_in_domain('Radiant Plumbing', 'plumbing.com')
    assert website.page_has_phone('Call (916) 205-3530 today', '9162053530')
    assert website.first_tel('<a href="tel:+1-916-205-3530">x</a>') == '+19162053530'
    assert website.is_directory('yelp.com') and website.is_directory('cslb.ca.gov')
    assert website.candidates(['https://www.yelp.com/x', 'https://luxpools.com/', 'https://luxpools.com/a']) == ['luxpools.com']


def test_enrichment_only_emits_verified():
    from src import main as m
    assert m.VERIFIED_MATCHES == ('phone', 'nameOnPage')
    assert 'name' not in m.VERIFIED_MATCHES          # domain-only guess is never emitted


# ------------------------------------------------------------- sources against mocked HTTP (retry + failure path)
def _ctx(handler, budget=30):
    import time
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return Ctx(client=client, deadline=time.monotonic() + budget)


def test_socrata_retries_then_succeeds(monkeypatch):
    calls = {'n': 0}

    async def nosleep(_):
        return None
    monkeypatch.setattr(sources.asyncio, 'sleep', nosleep)

    def handler(req):
        calls['n'] += 1
        if calls['n'] == 1:
            return httpx.Response(503, text='busy')
        return httpx.Response(200, json=[WA_RAW])

    async def go():
        ctx = _ctx(handler)
        rows = [r async for r in sources.fetch_wa(ctx, F(statuses=None), limit=None, status_server=True)]
        return rows, ctx
    rows, ctx = asyncio.run(go())
    assert len(rows) == 1 and ctx.retries == 1 and ctx.complete


def test_socrata_failure_raises_source_error(monkeypatch):
    async def nosleep(_):
        return None
    monkeypatch.setattr(sources.asyncio, 'sleep', nosleep)

    async def go():
        ctx = _ctx(lambda req: httpx.Response(500, text='down'))
        return [r async for r in sources.fetch_or(ctx, F(states=['OR']), limit=None, status_server=True)]
    with pytest.raises(SourceError):
        asyncio.run(go())


def test_time_budget_stops_retries():
    async def go():
        ctx = _ctx(lambda req: httpx.Response(200, json=[]), budget=1)
        return [r async for r in sources.fetch_wa(ctx, F(), limit=None, status_server=True)]
    with pytest.raises(SourceError, match='time budget'):
        asyncio.run(go())
