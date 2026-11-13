"""Run the Actor on Apify with a given input and print safe facts (run id, status, secs, rows, USD)."""
import json, sys, time, collections
sys.path.insert(0, '/workspace/apify')
from safe_apify import call
ACT = 'fCCOgxhvnzcvlx1Xd'
LOG = '/workspace/apify/contractor-license-leads/platform_runs.jsonl'


def run(label, inp, memory=256, timeout=900, show=3, rid=None):
    if not rid:
        rid = call('POST', f'/acts/{ACT}/runs?memory={memory}&timeout={timeout}&build=latest', inp)['data']['id']
    while True:
        try:
            d = call('GET', f'/actor-runs/{rid}?waitForFinish=30')['data']
        except Exception:  # noqa: BLE001 - transient poll error
            time.sleep(3)
            continue
        if d['status'] not in ('READY', 'RUNNING'):
            break
    items = call('GET', f"/datasets/{d['defaultDatasetId']}/items?clean=0&limit=100000")
    cnt = collections.Counter((i.get('rowType'), i.get('state'), i.get('alertType')) for i in items)
    secs = (d.get('stats') or {}).get('runTimeSecs')
    out = {'label': label, 'runId': rid, 'build': d.get('buildNumber'), 'status': d['status'], 'exitCode': d.get('exitCode'),
           'secs': secs, 'rows': len(items), 'byType': {str(k): v for k, v in cnt.items()}, 'usd': d.get('usageTotalUsd'),
           'chargedEvents': d.get('chargedEventCounts'), 'statusMessage': d.get('statusMessage'),
           'kv': d.get('defaultKeyValueStoreId'), 'startedAt': d.get('startedAt'), 'input': inp}
    print(json.dumps({k: v for k, v in out.items() if k not in ('input',)}, indent=1))
    for i in items:
        if i.get('rowType') in ('stateStatus', 'error', 'info'):
            print('  NOTE', i.get('state'), i.get('status'), (i.get('note') or '')[:400])
    for i in [i for i in items if i.get('rowType') not in ('stateStatus', 'error', 'info')][:show]:
        print('  ROW', json.dumps({k: v for k, v in i.items() if v not in (None, [], '') and k in (
            'rowType', 'alertType', 'state', 'licenseNumber', 'businessName', 'classification', 'status', 'previousStatus',
            'issueDate', 'phone', 'city', 'county', 'website', 'websiteMatch', 'websitePhone')}))
    with open(LOG, 'a') as fh:
        fh.write(json.dumps(out) + '\n')
    return out, items


if __name__ == '__main__':
    label = sys.argv[1]
    inp = json.loads(sys.argv[2])
    mem = int(sys.argv[3]) if len(sys.argv) > 3 else 256
    run(label, inp, memory=mem, rid=sys.argv[4] if len(sys.argv) > 4 else None)
