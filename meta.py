"""Store metadata + PPE for contractor-license-lead-feed (while private). Does NOT set isPublic."""
import json, sys
sys.path.insert(0, '/workspace/apify'); import safe_apify as s
AID = 'fCCOgxhvnzcvlx1Xd'
actor = json.load(open('.actor/actor.json'))
ex = {"states": ["WA", "TX"], "trades": ["electrical"], "maxResults": 10}
ev = {
 'apify-actor-start': {'eventTitle': 'Actor Start', 'eventDescription': 'Charged when the Actor starts running. Number of events charged depends on Actor memory (one event per GB, minimum one event).', 'eventPriceUsd': 0.01},
 'license': {'eventTitle': 'License row', 'eventDescription': 'One official contractor license delivered: a license row, a new-license row or a status-change alert. Per-state status, info and error rows and duplicates are free.', 'eventPriceUsd': 0.003, 'isPrimaryEvent': True},
 'website-found': {'eventTitle': 'Verified website found', 'eventDescription': 'Only when website lookup is on: charged when a business website is verified on its homepage (license phone or exact business name). Not found = free.', 'eventPriceUsd': 0.004},
}
body = {
 'title': actor['title'], 'description': actor['description'],
 'seoTitle': 'Contractor License Leads: New Licensees in WA TX CA AZ OR',
 'seoDescription': 'Official contractor license data, 5 states, one schema. Weekly new-licensee leads plus suspended or expired alerts, for agencies, insurance agents, SaaS sales.',
 'categories': ['LEAD_GENERATION', 'BUSINESS', 'MARKETING'],
 'exampleRunInput': {'body': json.dumps(ex, indent=2), 'contentType': 'application/json; charset=utf-8'},
 'defaultRunOptions': {'build': 'latest', 'timeoutSecs': 3600, 'memoryMbytes': 256},
 'pricingInfos': [{'pricingModel': 'PAY_PER_EVENT', 'pricingPerEvent': {'actorChargeEvents': ev}}],
}
assert len(body['seoTitle']) <= 60 and len(body['seoDescription']) <= 160 and len(body['description']) <= 300, (len(body['seoTitle']), len(body['seoDescription']))
for v in [body['title'], body['description'], body['seoTitle'], body['seoDescription']] + [e['eventDescription'] for e in ev.values()]:
    assert '\u2014' not in v
d = s.call('PUT', f'/acts/{AID}', body)['data']
pi = d['pricingInfos'][-1]
print('isPublic', d['isPublic'], '| cats', d['categories'], '| run opts', d['defaultRunOptions'])
print('events', {k: v.get('eventPriceUsd') for k, v in pi['pricingPerEvent']['actorChargeEvents'].items()}, '| startedAt', pi.get('startedAt'))
