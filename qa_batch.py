"""Store-QA style batch: default memory/timeout/build (no run options), prefill x5, failure paths, real examples."""
import json, sys, time, concurrent.futures as cf
sys.path.insert(0, '/workspace/apify')
from safe_apify import call
ACT = 'fCCOgxhvnzcvlx1Xd'
PREFILL = {"states": ["WA", "TX"], "trades": ["electrical"], "maxResults": 10}
CASES = [(f'prefill-{i}', 'prefill', PREFILL) for i in range(1, 6)]
OTHER = [
 ('fail-timeout', 'forced state-source timeout (CA+OR, 10 s budget)', {"states": ["CA", "OR"], "trades": ["general"], "maxResults": 5000, "_timeBudgetSecs": 10}),
 ('fail-wa-down', 'WA endpoint down + OR ok', {"states": ["WA", "OR"], "trades": ["general"], "maxResults": 6, "_simulateSourceFailure": ["WA"]}),
 ('fail-az-down', 'AZ endpoint down + TX ok', {"states": ["AZ", "TX"], "trades": ["electrical"], "maxResults": 6, "_simulateSourceFailure": ["AZ"]}),
 ('fail-no-match', 'filter matches nothing (city Zzyzxville)', {"states": ["WA"], "trades": ["roofing"], "cities": ["Zzyzxville"], "maxResults": 10}),
 ('fail-invalid', 'invalid input (zipCodes "12")', {"states": ["WA"], "zipCodes": ["12"], "maxResults": 10}),
 ('empty-input', 'empty input {} (defaults)', {}),
 ('real-ca-hvac', 'real: CA HVAC, Los Angeles', {"states": ["CA"], "trades": ["hvac"], "cities": ["Los Angeles"], "maxResults": 15}),
 ('real-az-roofing', 'real: AZ roofing, Phoenix', {"states": ["AZ"], "trades": ["roofing"], "cities": ["Phoenix"], "maxResults": 15}),
 ('real-or-tx', 'real: OR general + TX HVAC, Multnomah/Harris', {"states": ["OR", "TX"], "trades": ["general", "hvac"], "counties": ["Multnomah", "Harris"], "maxResults": 20}),
]
def go(label, kind, inp):
    rid = call('POST', f'/acts/{ACT}/runs', inp)['data']['id']
    while True:
        try:
            d = call('GET', f'/actor-runs/{rid}?waitForFinish=60')['data']
        except Exception:
            time.sleep(3); continue
        if d['status'] not in ('READY', 'RUNNING'):
            break
    items = call('GET', f"/datasets/{d['defaultDatasetId']}/items?clean=0&limit=1000")
    time.sleep(8)
    d = call('GET', f'/actor-runs/{rid}')['data']
    types = {}
    for i in items:
        types[i.get('rowType')] = types.get(i.get('rowType'), 0) + 1
    notes = [f"{i.get('state')}: {(i.get('note') or '')[:160]}" for i in items if i.get('rowType') in ('stateStatus', 'error', 'info')]
    out = {'label': label, 'kind': kind, 'runId': rid, 'build': d.get('buildNumber'), 'status': d['status'], 'rows': len(items), 'types': types,
           'secs': (d.get('stats') or {}).get('runTimeSecs'), 'usd': d.get('usageTotalUsd'), 'memory': d['options']['memoryMbytes'],
           'timeout': d['options']['timeoutSecs'], 'charged': d.get('chargedEventCounts'), 'msg': d.get('statusMessage'), 'notes': notes, 'input': inp}
    with open('qa_runs_final.jsonl', 'a') as fh: fh.write(json.dumps(out) + '\n')
    print(json.dumps({k: v for k, v in out.items() if k != 'input'}), flush=True)
    return out
if __name__ == '__main__':
    which = sys.argv[1]
    if which == 'prefill':
        for c in CASES:
            go(*c); time.sleep(5)
    else:
        with cf.ThreadPoolExecutor(3) as ex:
            list(ex.map(lambda c: go(*c), OTHER))
