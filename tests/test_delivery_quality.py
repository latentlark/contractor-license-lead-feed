import asyncio
from copy import deepcopy
from types import SimpleNamespace

from src import main as app
from src.snapshot import snapshot_key

class FakeLog:
    def __getattr__(self, _):
        return lambda *a, **k: None

class FakeStore:
    def __init__(self):
        self.data = {}
    async def get_value(self, key):
        return deepcopy(self.data.get(key))
    async def set_value(self, key, value):
        self.data[key] = deepcopy(value)

class FakeActor:
    log = FakeLog()
    def __init__(self, inp, *, fail_at=None, commit_then_fail=False, zero_at=None, store=None):
        self.inp = inp
        self.fail_at = fail_at
        self.commit_then_fail = commit_then_fail
        self.zero_at = zero_at
        self.attempted = []
        self.delivered = []
        self.free = []
        self.store = store or FakeStore()
        self.values = {}
    async def get_input(self):
        return self.inp
    def get_charging_manager(self):
        return self
    def calculate_max_event_charge_count_within_limit(self, event):
        return None
    async def open_key_value_store(self, name):
        return self.store
    async def set_value(self, key, value):
        self.values[key] = deepcopy(value)
    async def set_status_message(self, *a, **k):
        pass
    async def push_data(self, row, charged_event_name=None):
        if charged_event_name is None:
            self.free.append(row)
            return SimpleNamespace(charged_count=0,event_charge_limit_reached=False)
        n = len(self.attempted) + 1
        self.attempted.append(row['licenseNumber'])
        if n == self.zero_at:
            return SimpleNamespace(charged_count=0,event_charge_limit_reached=True)
        if n == self.fail_at:
            if self.commit_then_fail:
                self.delivered.append(row['licenseNumber'])
            raise RuntimeError('simulated ambiguous delivery')
        self.delivered.append(row['licenseNumber'])
        return SimpleNamespace(charged_count=1,event_charge_limit_reached=False)


def fake_fetch(count, *, state='WA', complete=True):
    async def fetch(ctx, f, **kw):
        for i in range(count):
            yield {'state': state, 'licenseNumber': f'FIXTURE-{i:06}', 'businessName': 'Synthetic Fixture LLC', 'status':'ACTIVE'}
        ctx.complete = complete
    return fetch


def run(monkeypatch, actor, count, *, state='WA', complete=True):
    monkeypatch.setattr(app, 'Actor', actor)
    monkeypatch.setitem(app.FETCHERS, state, fake_fetch(count,state=state,complete=complete))
    asyncio.run(app.run())
    return actor.values['SUMMARY']


def test_5000_rows_no_duplicates(monkeypatch):
    a=FakeActor({'states':['WA'],'maxResults':5000})
    summary=run(monkeypatch,a,5000)
    assert len(set(a.delivered)) == len(a.delivered) == summary['rowsCharged'] == 5000


def test_no_replay_after_ambiguous_second_batch(monkeypatch):
    a=FakeActor({'states':['WA'],'maxResults':5000},fail_at=52,commit_then_fail=True)
    summary=run(monkeypatch,a,5000)
    assert len(a.attempted)==52 # stop, never replay the uncertain batch
    assert len(set(a.delivered))==len(a.delivered)==52
    assert summary['rowsCharged']==51
    assert summary['perState'][0]['status']=='error'


def test_zero_charge_limit_does_not_count_or_advance(monkeypatch):
    a=FakeActor({'states':['WA'],'maxResults':5000,'mode':'newSinceLastRun'},zero_at=52)
    summary=run(monkeypatch,a,5000)
    assert len(a.attempted)==52
    assert len(a.delivered)==summary['rowsCharged']==51
    assert summary['stoppedByChargeLimit']
    snap=a.store.data[summary['snapshotKey']]
    assert len(snap['states']['WA']['lic'])==51


def test_incomplete_scan_cannot_report_removals(monkeypatch):
    inp={'states':['OR'],'mode':'newAndStatusChanges','maxResults':5000}
    store=FakeStore()
    a=FakeActor(inp,store=store)
    first=run(monkeypatch,a,100,state='OR')
    b=FakeActor(inp,store=store)
    second=run(monkeypatch,b,10,state='OR',complete=False)
    assert not b.delivered
    assert second['perState'][0]['complete'] is False
    assert len(store.data[first['snapshotKey']]['states']['OR']['lic'])==100


def test_first_run_cap_releases_undelivered_baseline(monkeypatch):
    inp={'states':['WA'],'mode':'newSinceLastRun','maxResults':500}
    store=FakeStore()
    a=FakeActor(inp,store=store)
    first=run(monkeypatch,a,1000)
    assert len(a.delivered)==500
    b=FakeActor(inp,store=store)
    second=run(monkeypatch,b,1000)
    assert len(b.delivered)==500
    assert not (set(a.delivered)&set(b.delivered))
    assert len(store.data[first['snapshotKey']]['states']['WA']['lic'])==1000


def test_uncertain_row_not_replayed_in_run_and_reappears_next_run(monkeypatch):
    inp={'states':['WA'],'mode':'newSinceLastRun','maxResults':5000}
    store=FakeStore()
    a=FakeActor(inp,fail_at=52,store=store)
    summary=run(monkeypatch,a,5000)
    assert len(a.delivered)==summary['rowsDelivered']==51
    assert summary['deliveryHalted'] is True
    assert summary['perState'][0]['deliveryUncertain']==1
    assert summary['perState'][0]['rowsNotAttempted']==48
    b=FakeActor(inp,store=store)
    second=run(monkeypatch,b,5000)
    assert len(b.delivered)==4949
    assert not (set(a.delivered)&set(b.delivered))
    assert second['rowsCharged']==4949
