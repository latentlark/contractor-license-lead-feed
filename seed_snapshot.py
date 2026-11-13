"""Controlled snapshot seed for testing new-since and alerts. Works on a snapshot dict (local file or platform KV)."""
import json, sys

def seed(d):
    log = []
    for st, v in d['states'].items():
        lic = v['lic']
        actives = [k for k, x in lic.items() if x[0] == 'ACTIVE']
        others = [k for k, x in lic.items() if x[0] in ('EXPIRED', 'SUSPENDED', 'INACTIVE', 'REVOKED')]
        for k in actives[:2]:                      # -> reported as newLicense
            lic.pop(k); log.append((st, k, 'removed -> expect newLicense'))
        for k in actives[2:3]:                     # was SUSPENDED, now ACTIVE -> reinstated
            lic[k][0] = 'SUSPENDED'; log.append((st, k, 'set SUSPENDED -> expect reinstated'))
        for k in others[:1]:                       # was ACTIVE, now expired/suspended -> alert
            cur = lic[k][0]; lic[k][0] = 'ACTIVE'; log.append((st, k, f'set ACTIVE (now {cur}) -> expect {cur.lower()}'))
        fake = f'{st}|SEED{st}0001'                # listed before, gone now -> removedFromSource (current-only states)
        lic[fake] = ['ACTIVE', '2027-01-01', 'SEEDED TEST CO']; log.append((st, fake, 'fake ACTIVE -> expect removedFromSource (TX/CA/OR only)'))
    return d, log

if __name__ == '__main__':
    p = sys.argv[1]
    d, log = seed(json.load(open(p)))
    json.dump(d, open(p, 'w'))
    for l in log: print(*l)
