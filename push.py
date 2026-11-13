"""Create/update the Actor (SOURCE_FILES) and build it. Prints only safe fields."""
import json, pathlib, sys
sys.path.insert(0, '/workspace/apify')
from safe_apify import call
NAME = 'contractor-license-lead-feed'
root = pathlib.Path(__file__).parent
skip_top = {'.ruff_cache', '.venv', 'storage', '.git', 'tests', '.pytest_cache', 'assets', 'examples'}
files = []
for p in sorted(root.rglob('*')):
    rel = p.relative_to(root).as_posix()
    if p.is_dir() or rel.split('/')[0] in skip_top or '__pycache__' in rel or rel in ('push.py', 'run_local.sh', 'platform_tests.py'):
        continue
    files.append({'name': rel, 'format': 'TEXT', 'content': p.read_text()})
print('files', [f['name'] for f in files])
acts = call('GET', '/acts?my=1&limit=200')['data']['items']
act = next((a for a in acts if a['name'] == NAME), None)
version = {'versionNumber': '0.1', 'sourceType': 'SOURCE_FILES', 'buildTag': 'latest', 'sourceFiles': files}
if not act:
    act = call('POST', '/acts', {'name': NAME, 'title': 'US Contractor License Lead Feed (New Licensees + Alerts)',
                                 'isPublic': False, 'versions': [version],
                                 'defaultRunOptions': {'build': 'latest', 'timeoutSecs': 3600, 'memoryMbytes': 256}})['data']
    print('created', act['id'])
else:
    call('PUT', f"/acts/{act['id']}/versions/0.1", version)
    print('updated', act['id'])
b = call('POST', f"/acts/{act['id']}/builds?version=0.1&tag=latest&waitForFinish=300")['data']
print('actor', act['id'], 'build', b['id'], b['status'], b.get('buildNumber'))
