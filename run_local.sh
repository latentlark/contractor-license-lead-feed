#!/bin/bash
# usage: ./run_local.sh '<json input>'  -> runs Actor locally with fresh default storages (named stores persist)
set -e
cd "$(dirname "$0")"
rm -rf storage/datasets/default storage/key_value_stores/default
mkdir -p storage/key_value_stores/default
echo "$1" > storage/key_value_stores/default/INPUT.json
env -u APIFY_TOKEN APIFY_LOCAL_STORAGE_DIR=./storage CRAWLEE_STORAGE_DIR=./storage timeout ${TO:-400} .venv/bin/python -m src 2>&1 | grep -v "^$" | tail -${TAIL:-25}
.venv/bin/python - <<'P'
import json,glob,collections
rows=[json.load(open(p)) for p in sorted(glob.glob('storage/datasets/default/*.json')) if not p.endswith('__metadata__.json')]
print('ROWS',len(rows),collections.Counter((r.get('rowType'),r.get('state')) for r in rows))
for r in rows[:int(__import__('os').environ.get('SHOW','3'))]:
    print(json.dumps({k:v for k,v in r.items() if v not in (None,[],'')})[:900])
P
