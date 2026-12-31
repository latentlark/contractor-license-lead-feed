"""US Contractor License Lead Feed: multi-state official contractor licenses, new-licensee feed and status-change alerts.

PPE events: 'license' per delivered license / new-license / status-change row, 'website-found' per verified website.
Per-state status rows, info rows and errors are free. A run never ends FAILED for a source problem: every
failure is explained in a free dataset row and the other states continue.
"""
from __future__ import annotations

import asyncio
import math
import os
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from apify import Actor

from .common import (FIELDS, STATES, STATUSES, TRADES, canon_trade, trades_for, looks_entity, looks_person, norm_city, norm_county,
                     now_iso, order_row, parse_date_input, redact, zip5)
from .snapshot import MAX_SNAPSHOT_PER_STATE, SNAPSHOT_STORE, StateDiff, lic_key, snapshot_key
from .sources import (FETCHERS, HEADERS, SOURCES, Ctx, Filters, SkipState, SourceError, row_matches)
from .website import WebsiteFinder

EV_LICENSE = 'license'
EV_WEBSITE = 'website-found'
MODES = ('all', 'newSinceLastRun', 'statusChanges', 'newAndStatusChanges')
CURRENT_ONLY = {'TX', 'CA', 'OR'}     # sources that list only current licenses: a disappearance is an alert
SMALL_RUN = 200                              # Store QA prefill and small runs get a soft deadline well under 5 min
SMALL_RUN_BUDGET = 200                       # seconds
VERIFIED_MATCHES = ('phone', 'nameOnPage')   # website is emitted only when verified on the homepage
BROKEN_URLS = {'WA': 'https://data.wa.gov/resource/zzzz-zzzz.json', 'TX': 'https://data.texas.gov/resource/zzzz-zzzz.json',
               'OR': 'https://data.oregon.gov/resource/zzzz-zzzz.json',
               'CA': 'https://www.cslb.ca.gov/onlineservices/dataportal/NoSuchList',
               'AZ': 'https://azroc.my.site.com/AZRoc/s/no-such-page'}

_pushed = {'n': 0}


class InputError(Exception):
    pass


class DeliveryError(Exception):
    pass


async def push(row: dict[str, Any], charge: str | None = None) -> Any:
    row = order_row(row)
    result = await Actor.push_data(row, charged_event_name=charge) if charge else await Actor.push_data(row)
    if not charge or result.charged_count or not result.event_charge_limit_reached:
        _pushed['n'] += 1
    return result


def info_row(row_type: str, note: str, **kw: Any) -> dict[str, Any]:
    r = {f: None for f in FIELDS}
    r.update({'rowType': row_type, 'note': redact(note)[:1500], 'detectedAt': now_iso()}, **kw)
    return r


def _list(v: Any) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        v = [x for x in v.replace(';', '\n').replace(',', '\n').split('\n')]
    out: list[str] = []
    for x in v:
        x = str(x or '').strip()
        if x and x.upper() not in {o.upper() for o in out}:
            out.append(x)
    return out


def parse_input(inp: dict[str, Any]) -> dict[str, Any]:
    states = [s.upper() for s in _list(inp.get('states') or ['WA'])]
    bad = [s for s in states if s not in STATES]
    if bad:
        raise InputError(f'Unsupported state(s): {", ".join(bad)}. Supported: {", ".join(STATES)}.')
    if not states:
        raise InputError('Pick at least one state (WA, TX, CA, AZ or OR).')
    trades, terms = [], []
    for t in _list(inp.get('trades')):
        c = canon_trade(t)
        (trades if c in TRADES else terms).append(c if c in TRADES else t.strip())
    terms += _list(inp.get('classificationCodes'))
    cities = [norm_city(c.split(',')[0]) for c in _list(inp.get('cities'))]
    zips = []
    for z in _list(inp.get('zipCodes')):
        z5 = zip5(z)
        if not z5:
            raise InputError(f'ZIP code "{z}" is not a 5-digit US ZIP.')
        zips.append(z5)
    counties = [norm_county(c) for c in _list(inp.get('counties'))]
    st_in = inp.get('licenseStatus', ['ACTIVE'])
    st_list = [s.upper() for s in _list(st_in)]
    if any(s in ('ANY', 'ALL') for s in st_list) or not st_list:
        statuses = None
    else:
        badst = [s for s in st_list if s not in STATUSES]
        if badst:
            raise InputError(f'Unknown license status {", ".join(badst)}. Use: {", ".join(STATUSES)} or ANY.')
        statuses = st_list
    try:
        ia = parse_date_input(inp.get('issuedAfter'), 'issuedAfter')
        ib = parse_date_input(inp.get('issuedBefore'), 'issuedBefore')
    except ValueError as e:
        raise InputError(str(e)) from None
    if ia and ib and ia > ib:
        raise InputError(f'issuedAfter ({ia}) is later than issuedBefore ({ib}).')
    mode = inp.get('mode') or 'all'
    if mode not in MODES:
        raise InputError(f'Unknown mode "{mode}". Use one of: {", ".join(MODES)}.')

    def _int(name: str, default: int, lo: int, hi: int) -> int:
        v = inp.get(name)
        if v in (None, ''):
            return default
        try:
            v = int(v)
        except (TypeError, ValueError):
            raise InputError(f'{name} must be a whole number.') from None
        if v < lo or v > hi:
            raise InputError(f'{name} must be between {lo} and {hi}.')
        return v
    max_results = _int('maxResults', 100, 1, 100_000)
    per_state = _int('maxResultsPerState', 0, 0, 100_000)
    f = Filters(states=states, trades=sorted(set(trades)), terms=terms, cities=cities, zips=zips, counties=counties,
                statuses=statuses, issued_after=ia, issued_before=ib)
    return {
        'filters': f, 'mode': mode, 'maxResults': max_results,
        'perState': per_state or math.ceil(max_results / len(states)),
        'enrich': inp.get('enrichWebsites') is True,
        'maxEnrich': _int('maxWebsiteLookups', 50, 0, 2000),
        'emitFirst': inp.get('emitAllOnFirstRun', True) is not False,
        'removedAlerts': inp.get('includeRemovedAlerts', True) is not False,
        'stateRows': inp.get('includeStateSummaryRows') is True,
        'snapshotName': (inp.get('snapshotName') or '').strip() or None,
        # Hidden QA switches (not in the input schema): point a state at a broken official URL to prove the
        # failure path, or shrink the time budget to prove the soft deadline.
        'testSourceUrls': {st_: BROKEN_URLS[st_] for st_ in (x.upper() for x in _list(inp.get('_simulateSourceFailure')))
                           if st_ in BROKEN_URLS},
        'budgetOverride': _int('_timeBudgetSecs', 0, 0, 3600),
    }


async def main() -> None:
    async with Actor:
        try:
            await run()
        except InputError as e:
            msg = str(e)
            Actor.log.warning(f'Input problem: {msg}')
            await push(info_row('error', f'Input problem, nothing was fetched: {msg}'))
            await Actor.set_status_message(f'Input problem: {msg}'[:900], is_terminal=True)
        except Exception as e:  # noqa: BLE001 - safety net: never FAILED with an empty dataset
            msg = redact(f'{type(e).__name__}: {e}')[:400]
            Actor.log.exception(f'Unexpected error: {msg}')
            await push(info_row('error', f'Unexpected error; rows already saved are kept (not charged for this row): {msg}'))
            await Actor.set_status_message(f'Stopped early: {msg}'[:900], is_terminal=True)
        if not _pushed['n']:
            await push(info_row('info', 'No rows were produced. Nothing was charged for this row.'))


async def run() -> None:
    t0 = time.monotonic()
    inp: dict[str, Any] = await Actor.get_input() or {}
    cfg = parse_input(inp)
    f: Filters = cfg['filters']
    mode = cfg['mode']
    monitor = mode != 'all'
    want_new = mode in ('newSinceLastRun', 'newAndStatusChanges')
    want_changes = mode in ('statusChanges', 'newAndStatusChanges')

    # Time budget: small runs (Store QA prefill) finish well under 5 minutes; big runs keep a margin to the timeout.
    timeout_at = os.environ.get('ACTOR_TIMEOUT_AT') or os.environ.get('APIFY_TIMEOUT_AT')
    budget = 3600.0 * 24
    if timeout_at:
        try:
            budget = (datetime.fromisoformat(timeout_at.replace('Z', '+00:00')) - datetime.now(timezone.utc)).total_seconds() - 45
        except ValueError:
            pass
    if cfg['maxResults'] <= SMALL_RUN and not monitor:
        budget = min(budget, SMALL_RUN_BUDGET)
    if cfg['budgetOverride']:
        budget = min(budget, cfg['budgetOverride'])
    budget = max(budget, 5)
    deadline = t0 + budget
    Actor.log.info(f'Mode {mode}; states {f.states}; trades {f.trades + f.terms or "any"}; maxResults {cfg["maxResults"]}; '
                   f'time budget {int(budget)} s')

    cm = Actor.get_charging_manager()
    lock = asyncio.Lock()
    seen: set[str] = set()
    st = {'charged': 0, 'delivered': 0, 'deliveryHalted': False, 'reserved': 0, 'limit': False, 'dupes': 0, 'sites': 0, 'lookups': 0, 'websiteCharged': 0}
    per_state: dict[str, dict[str, Any]] = {}

    # Snapshot (monitor modes)
    store = None
    snap: dict[str, Any] = {}
    skey = snapshot_key(f.key_dict(), cfg['snapshotName'])
    if monitor:
        store = await Actor.open_key_value_store(name=SNAPSHOT_STORE)
        snap = await store.get_value(skey) or {}
        Actor.log.info(f'Snapshot {skey}: ' + (f"found, saved {snap.get('updatedAt')}" if snap else 'none yet (first run = baseline)'))

    finder = WebsiteFinder() if cfg['enrich'] else None
    look_sem = asyncio.Semaphore(4)
    async def enrich(row: dict[str, Any]) -> None:
        if not finder or st['lookups'] >= cfg['maxEnrich']:
            return
        name = row.get('dbaName') or row.get('businessName') or ''
        if row.get('isIndividual') and looks_person(name) and not looks_entity(name) and not trades_for(name):
            row['websiteMatch'] = 'skipped: individual name'
            return
        st['lookups'] += 1
        try:
            async with look_sem:
                left = deadline - time.monotonic()
                if left < 15:
                    row['websiteMatch'] = 'skipped: time budget'
                    return
                res = await asyncio.wait_for(finder.find(name, row.get('phone'), row.get('city')), min(60, left - 5))
        except Exception:  # noqa: BLE001 - lookup never fails the run
            row['websiteMatch'] = 'lookupError'
            return
        if res.get('website') and res.get('websiteMatch') in VERIFIED_MATCHES:
            row['website'] = res['website']
            row['websiteDomain'] = res.get('domain')
            row['websiteMatch'] = res['websiteMatch']
            row['websiteSource'] = res.get('websiteSource')
            if not row.get('phone') and res.get('websitePhone'):
                row['websitePhone'] = res['websitePhone']
        else:
            row['websiteMatch'] = 'notVerified'

    def reserve(state: str) -> bool:
        ps = per_state[state]
        if st['limit'] or st['deliveryHalted'] or st['delivered'] + st['reserved'] >= cfg['maxResults'] or ps['rows'] + ps['reserved'] >= cfg['perState']:
            return False
        allowed = cm.calculate_max_event_charge_count_within_limit(EV_LICENSE)
        if allowed is not None and allowed - st['reserved'] < 1:
            if allowed < 1:
                st['limit'] = True
            return False
        st['reserved'] += 1
        ps['reserved'] += 1
        return True

    async def flush(state: str, buf: list[dict[str, Any]], ctx: Ctx | None = None, diff: StateDiff | None = None) -> None:
        if not buf:
            return
        # Transfer ownership before any non-idempotent I/O: an error handler must
        # never replay a buffer that may already have reached the dataset.
        batch, buf[:] = buf[:], []
        ps = per_state[state]
        confirmed = 0
        attempted = 0
        try:
            if ctx is not None and ctx.detail:
                todo = [r for r in batch if r.get('_azLicenseId')]
                for i in range(0, len(todo), 8):
                    await asyncio.gather(*(ctx.detail(r) for r in todo[i:i + 8]), return_exceptions=True)
            if finder:
                await asyncio.gather(*(enrich(r) for r in batch))
            async with lock:
                for r in batch:
                    if st['deliveryHalted'] or st['limit']:
                        break
                    attempted += 1
                    try:
                        result = await push(r, EV_LICENSE)
                    except Exception as e:
                        st['deliveryHalted'] = True
                        ps['deliveryUncertain'] += 1
                        raise DeliveryError('Dataset delivery could not be confirmed; not retried.') from e
                    if result.event_charge_limit_reached:
                        st['limit'] = True
                        if not result.charged_count:
                            ps['deliveryUncertain'] += 1
                            break
                    confirmed += 1
                    st['reserved'] -= 1
                    ps['reserved'] -= 1
                    st['delivered'] += 1
                    st['charged'] += result.charged_count
                    ps['rows'] += 1
                    count_key = {'newLicense': 'new', 'statusChange': 'removed' if r.get('alertType') == 'removedFromSource' else 'alerts',
                                 'license': 'baselineRows' if diff is not None else None}.get(r.get('rowType'))
                    if count_key:
                        ps[count_key] = ps.get(count_key, 0) + 1
                    if r.get('website'):
                        st['sites'] += 1
                        try:
                            website_charge = await Actor.charge(EV_WEBSITE)
                            st['websiteCharged'] += website_charge.charged_count
                        except Exception as e:  # noqa: BLE001
                            Actor.log.warning(f'website-found charge skipped: {redact(e)}')
        finally:
            # All reservations belong to this detached batch, including rows not attempted.
            st['reserved'] -= len(batch) - confirmed
            ps['reserved'] -= len(batch) - confirmed
            ps['rowsNotAttempted'] += len(batch) - attempted
            if diff is not None:
                for r in batch[confirmed:]:
                    diff.keep_previous(r.get('_deliverySnapshotKey') or lic_key(r))

    def is_full(state: str) -> bool:
        ps = per_state[state]
        return st['limit'] or st['deliveryHalted'] or st['delivered'] + st['reserved'] >= cfg['maxResults'] or ps['rows'] + ps['reserved'] >= cfg['perState']

    async def do_state(state: str, client: httpx.AsyncClient) -> None:
        ps = per_state[state] = {'state': state, 'status': 'ok', 'scanned': 0, 'matched': 0, 'rows': 0, 'reserved': 0,
                                 'new': 0, 'alerts': 0, 'removed': 0, 'deliveryUncertain': 0, 'rowsNotAttempted': 0, 'error': None, 'note': None, 'complete': False,
                                 'source': SOURCES[state]['url']}
        ctx = Ctx(client=client, deadline=deadline, log=Actor.log, base_urls=cfg['testSourceUrls'])
        prev_state = (snap.get('states') or {}).get(state) if monitor else None
        diff = StateDiff(prev_state.get('lic') if prev_state else None) if monitor else None
        baseline_run = monitor and not diff.has_baseline
        buf: list[dict[str, Any]] = []
        gen = FETCHERS[state](ctx, f, limit=None, status_server=not monitor)
        try:
            async for row in gen:
                ps['scanned'] += 1
                if monitor and ps['scanned'] > MAX_SNAPSHOT_PER_STATE:
                    ps['note'] = (f'Scan stopped at {MAX_SNAPSHOT_PER_STATE} licenses; narrow the filters (trade, city, county) '
                                  'for complete new-since and removal tracking.')
                    break
                key = lic_key(row)
                if not monitor:
                    if not row_matches(row, f, check_status=True):
                        continue
                    ps['matched'] += 1
                    if key in seen:
                        st['dupes'] += 1
                        continue
                    if is_full(state):
                        break
                    if not reserve(state):
                        break
                    seen.add(key)
                    row['rowType'] = 'license'
                    buf.append(row)
                    if len(buf) >= (8 if finder else 50):
                        await flush(state, buf, ctx, diff)
                    continue
                # monitor modes: full scan, diff against snapshot
                if not row_matches(row, f, check_status=False) or key in diff.seen:
                    continue
                ps['matched'] += 1
                kind, alert = diff.observe(key, row)
                emit = None
                if kind == 'new':
                    if (baseline_run and cfg['emitFirst'] and want_new) or (not baseline_run and want_new):
                        if f.statuses is None or row.get('status') in f.statuses:
                            emit = 'license' if baseline_run else 'newLicense'
                elif kind == 'change' and want_changes:
                    emit = 'statusChange'
                    row['alertType'] = alert
                    row['previousStatus'] = (diff.prev.get(key) or [None])[0]
                if not emit:
                    continue
                if key in seen or not reserve(state):
                    diff.keep_previous(key)
                    continue
                seen.add(key)
                row['rowType'] = emit
                buf.append(row)
                if len(buf) >= (8 if finder else 50):
                    await flush(state, buf, ctx, diff)
            else:
                ps['complete'] = ctx.complete
            await flush(state, buf, ctx, diff)
            if monitor and ps['complete'] and diff.has_baseline and want_changes and cfg['removedAlerts'] \
                    and state in CURRENT_ONLY:
                for key, prev in diff.removed():
                    if prev[0] != 'ACTIVE':
                        diff.mark_removed(key)
                        continue
                    if not reserve(state):
                        continue  # stays in snapshot, reported next run
                    diff.mark_removed(key)
                    num = key.split('|')[-1]
                    r = info_row('statusChange', 'No longer in the state\'s current-license list (expired, cancelled, '
                                 'suspended or revoked). Verify with the board before acting.', state=state,
                                 licenseNumber=num, businessName=prev[2] if len(prev) > 2 else None, status='REMOVED',
                                 previousStatus=prev[0], alertType='removedFromSource', expirationDate=prev[1],
                                 sourceName=SOURCES[state]['name'], sourceUrl=SOURCES[state]['url'],
                                 sourceLicense=SOURCES[state]['license'])
                    r['_deliverySnapshotKey'] = key
                    buf.append(r)
                    if len(buf) >= 50:
                        await flush(state, buf, ctx, diff)
                await flush(state, buf, ctx, diff)
            if monitor:
                if not ps['complete']:
                    diff.carry_unseen()
                snap.setdefault('states', {})[state] = {'lic': diff.next, 'complete': ps['complete'], 'savedAt': now_iso(),
                                                        'count': len(diff.next)}
                if baseline_run:
                    ps['note'] = (ps['note'] or '') + f' Baseline saved with {len(diff.next)} licenses; the next run with the ' \
                        'same filters returns only new licenses and status changes.'
        except DeliveryError as e:
            ps['status'] = 'error'
            ps['complete'] = False
            ps['error'] = str(e)
            if monitor:
                diff.carry_unseen()
                snap.setdefault('states', {})[state] = {'lic': diff.next, 'complete': False, 'savedAt': now_iso(), 'count': len(diff.next)}
        except SkipState as e:
            ps['status'] = 'skipped'
            ps['note'] = str(e)
        except SourceError as e:
            ps['status'] = 'error'
            ps['error'] = redact(str(e))[:500]
            try:
                await flush(state, buf, ctx, diff)
            except DeliveryError as delivery_error:
                ps['error'] += f'; {delivery_error}'
        except asyncio.CancelledError:
            ps['status'] = 'error'
            ps['error'] = 'Stopped at the time budget; rows already saved are kept.'
            raise
        except Exception as e:  # noqa: BLE001 - one state never kills the run
            ps['status'] = 'error'
            ps['error'] = redact(f'{type(e).__name__}: {e}')[:500]
            Actor.log.exception(f'{state} failed')
            try:
                await flush(state, buf, ctx, diff)
            except Exception:  # noqa: BLE001
                pass
        finally:
            await gen.aclose()
            ps['requests'] = ctx.requests
            ps['retries'] = ctx.retries
            ps['bytes'] = ctx.bytes
            ps['seconds'] = round(time.monotonic() - t0, 1)
            if ctx.source_url:
                ps['source'] = ctx.source_url
            if ctx.notes:
                ps['note'] = ((ps['note'] or '') + ' ' + '; '.join(ctx.notes)).strip()

    async with httpx.AsyncClient(headers=HEADERS, follow_redirects=True, timeout=60) as client:
        tasks = [asyncio.create_task(do_state(s, client)) for s in f.states]
        done, pending = await asyncio.wait(tasks, timeout=max(5.0, deadline - time.monotonic() + 15))
        if pending:
            async with lock:  # never cancel a state mid push+charge
                for t in pending:
                    t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for t in done:
            if t.exception():
                Actor.log.warning(f'state task error: {redact(t.exception())}')
    if finder:
        await finder.close()

    if monitor and store is not None:
        snap['filters'] = f.key_dict()
        snap['updatedAt'] = now_iso()
        snap.setdefault('createdAt', snap['updatedAt'])
        try:
            await store.set_value(skey, snap)
        except Exception as e:  # noqa: BLE001
            Actor.log.warning(f'Could not save snapshot: {redact(e)}')

    # Per-state status rows (free): always for errors/skips/empty states, optionally for all.
    for s in f.states:
        ps = per_state.get(s) or {'status': 'error', 'error': 'not started (time budget)', 'rows': 0}
        produced = ps.get('rows', 0)
        if cfg['stateRows'] or ps['status'] != 'ok' or produced == 0 or ps.get('deliveryUncertain') or ps.get('rowsNotAttempted') or (monitor and (ps.get('note') or not ps.get('complete'))):
            if ps.get('deliveryUncertain') or ps.get('rowsNotAttempted'):
                note = (f"{s}: delivery stopped. {produced} confirmed rows; "
                        f"{ps['deliveryUncertain']} uncertain and {ps['rowsNotAttempted']} buffered rows not attempted. "
                        'Check SUMMARY and the dataset; the next monitor run may repeat an uncertain row.')
            elif ps['status'] == 'error' and produced:
                note = (f"{s}: stopped early ({str(ps.get('error')).rstrip('.')}). {produced} rows were delivered and kept; "
                        f"rerun later or narrow the filters to get the rest of {s}.")
            elif ps['status'] == 'error':
                note = f"{s} failed: {str(ps.get('error')).rstrip('.')}. Check per-state results; rerun later for {s}."
            elif ps['status'] == 'skipped':
                note = f"{s} skipped: {ps.get('note')}"
            elif produced == 0 and not monitor:
                note = (f"{s}: no licenses matched the filters ({ps.get('scanned', 0)} records read). Try a broader trade, "
                        'remove the city/ZIP/county filter, widen the issue-date range or set license status to ANY.')
            elif produced == 0 and monitor and ps.get('note') and 'Baseline saved' in ps['note']:
                note = f"{s}: {ps['note'].strip()}"
            elif produced == 0 and monitor and not ps.get('complete'):
                note = f"{s}: incomplete scan; no new rows delivered. No removals inferred. {ps.get('note') or ''}".strip()
            elif produced == 0 and monitor:
                note = (f"{s}: no new licenses or status changes since the last run with these filters "
                        f"({ps.get('matched', 0)} matching licenses tracked). {ps.get('note') or ''}").strip()
            else:
                note = f"{s}: {produced} rows delivered. {ps.get('note') or ''}".strip()
            await push(info_row('stateStatus', note, state=s, status=ps['status'].upper(),
                                sourceName=SOURCES[s]['name'], sourceUrl=ps.get('source') or SOURCES[s]['url'],
                                sourceLicense=SOURCES[s]['license']))

    summary = {'mode': mode, 'snapshotKey': skey if monitor else None, 'filters': f.key_dict(),
               'statuses': f.statuses, 'rowsCharged': st['charged'], 'rowsDelivered': st['delivered'], 'deliveryHalted': st['deliveryHalted'], 'duplicatesSkipped': st['dupes'],
               'websiteLookups': st['lookups'], 'websitesFound': st['sites'], 'stoppedByChargeLimit': st['limit'],
               'perState': [{k: v for k, v in ps.items() if k != 'reserved'} for ps in per_state.values()],
               'seconds': round(time.monotonic() - t0, 1), 'finishedAt': now_iso()}
    if finder:
        summary['websiteLookupRequests'] = finder.requests
        summary['searchEngineResponses'] = finder.engine_status
    await Actor.set_value('SUMMARY', summary)
    parts = []
    for s in f.states:
        ps = per_state.get(s) or {}
        tag = ps.get('status', 'error')
        if tag == 'error' and ps.get('rows', 0):
            tag = 'partial'
        parts.append(f"{s} {ps.get('rows', 0)}" + ('' if tag == 'ok' else f' ({tag})'))
    msg = f"{st['delivered']} confirmed rows: " + ', '.join(parts) + '.'
    if monitor:
        msg += f" Mode {mode}."
    if cfg['enrich']:
        msg += f" Websites verified for {st['sites']}/{st['lookups']} looked up."
    if st['limit']:
        msg += ' Stopped early: maximum charge for this run reached.'
    if st['deliveryHalted']:
        msg += ' Delivery uncertain; no automatic replay. Check SUMMARY.'
    await Actor.set_status_message(msg[:900], is_terminal=True)
