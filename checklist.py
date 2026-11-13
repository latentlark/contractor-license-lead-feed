"""Pre-publish checklist asserts for contractor-license-lead-feed (safe output only)."""
import sys, json, re
sys.path.insert(0, '/workspace/apify')
from safe_apify import call
A = 'fCCOgxhvnzcvlx1Xd'
d = call('GET', f'/acts/{A}')['data']
code = open('src/main.py').read()
schema = json.load(open('.actor/input_schema.json'))
prefill = {k: v['prefill'] for k, v in schema['properties'].items() if 'prefill' in v}
ex = json.loads((d.get('exampleRunInput') or {}).get('body') or '{}')
pi = (d.get('pricingInfos') or [{}])[-1]
ev = ((pi.get('pricingPerEvent') or {}).get('actorChargeEvents') or {})
bt = (d.get('taggedBuilds') or {}).get('latest') or {}
b = call('GET', f"/actor-builds/{bt.get('buildId')}")['data'] if bt.get('buildId') else {}
readme = b.get('readme') or ''
cost = ev['apify-actor-start']['eventPriceUsd'] + ex.get('maxResults', 100) * ev['license']['eventPriceUsd']
public_txt = ' '.join([readme, d.get('title', ''), d.get('description', ''), d.get('seoTitle', ''), d.get('seoDescription', ''), json.dumps(schema), json.dumps(ev)])
checks = {
  'logo (pictureUrl)': bool(d.get('pictureUrl')),
  'description <=300': bool(d.get('description')) and len(d['description']) <= 300,
  'seoTitle<=60': 0 < len(d.get('seoTitle') or '') <= 60,
  'seoDescription<=160': 0 < len(d.get('seoDescription') or '') <= 160,
  'categories 1-3': 1 <= len(d.get('categories') or []) <= 3,
  'PPE present': pi.get('pricingModel') == 'PAY_PER_EVENT',
  'PPE prices as approved': (ev['apify-actor-start']['eventPriceUsd'], ev['license']['eventPriceUsd'], ev['website-found']['eventPriceUsd']) == (0.01, 0.003, 0.004),
  'PPE keys match code': all(k in ev for k in ('apify-actor-start', 'license', 'website-found')) and "'license'" in code and "'website-found'" in code,
  'exampleRunInput == schema prefill': ex == prefill,
  f'example cost <= $0.05 (${cost:.3f})': cost <= 0.05,
  'memory <=512': (d.get('defaultRunOptions') or {}).get('memoryMbytes', 9999) <= 512,
  'README >1k in latest build': len(readme) > 1000,
  'README sections': all(s in readme for s in ('Quick start', 'Who uses it', '## Pricing', 'Privacy', 'Limitations', 'FAQ', '0 results', 'More from LatentLark', 'google-local-services-ads', 'local-lead-audit')),
  'no em dash in public copy': '\u2014' not in public_txt,
  'no personal identity': not re.search(r'mohamed|tahoon|m-tahoon|[\w.+-]+@(gmail|yahoo|outlook|hotmail)\.', public_txt, re.I),
  'notice not UNDER_MAINTENANCE': d.get('notice') != 'UNDER_MAINTENANCE',
}
for k, v in checks.items(): print(('PASS' if v else 'FAIL'), k)
print('isPublic', d.get('isPublic'), '| latest build', bt.get('buildNumber'), '| notice', d.get('notice'))
sys.exit(0 if all(checks.values()) else 1)
