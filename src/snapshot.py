"""'New since last run' and status-change alerts against a KV-store snapshot keyed by the normalized filters."""
from __future__ import annotations

import hashlib
import json
from typing import Any

SNAPSHOT_STORE = 'contractor-license-lead-feed-snapshots'
MAX_SNAPSHOT_PER_STATE = 200_000


def lic_key(row: dict[str, Any]) -> str:
    """Dedupe/snapshot key: state + license number (Texas numbers repeat across license types, so TX adds the type)."""
    st = row.get('state') or ''
    num = str(row.get('licenseNumber') or '').strip().upper()
    if st == 'TX':
        return f"TX|{row.get('licenseType') or ''}|{num}"
    return f'{st}|{num}'


def snapshot_key(filter_key: dict[str, Any], name: str | None = None) -> str:
    if name:
        safe = ''.join(c if c.isalnum() or c in '-_.' else '-' for c in name.strip())[:60]
        return f'snap-custom-{safe}'
    h = hashlib.sha256(json.dumps(filter_key, sort_keys=True, separators=(',', ':')).encode()).hexdigest()[:20]
    return f'snap-{h}'


def classify(prev: str | None, cur: str | None) -> str | None:
    """Alert type for a status change, or None when nothing worth alerting happened."""
    if prev is None or cur is None or prev == cur:
        return None
    if cur == 'SUSPENDED':
        return 'suspended'
    if cur == 'REVOKED':
        return 'revoked'
    if cur == 'EXPIRED':
        return 'expired'
    if cur == 'INACTIVE':
        return 'inactive'
    if cur == 'ACTIVE' and prev in ('SUSPENDED', 'EXPIRED', 'REVOKED', 'INACTIVE', 'REMOVED'):
        return 'reinstated'
    return None


class StateDiff:
    """Diff of one state's full scan against its previous snapshot entries.

    entries: {licKey: [status, expirationDate, businessName]}
    """

    def __init__(self, prev: dict[str, list] | None) -> None:
        self.prev = prev or {}
        self.has_baseline = prev is not None
        self.next: dict[str, list] = {}
        self.seen: set[str] = set()

    def observe(self, key: str, row: dict[str, Any]) -> tuple[str, str | None]:
        """Returns ('new'|'change'|'same', alertType)."""
        self.seen.add(key)
        cur = [row.get('status'), row.get('expirationDate'), (row.get('businessName') or '')[:80]]
        p = self.prev.get(key)
        if p is None:
            self.next[key] = cur  # provisional; the caller drops it again if the row was not delivered
            return 'new', None
        alert = classify(p[0], cur[0])
        self.next[key] = cur
        if alert:
            return 'change', alert
        return 'same', None

    def keep_previous(self, key: str) -> None:
        """Row could not be delivered (cap/charge limit): keep the old entry so it is reported next run."""
        if key in self.prev:
            self.next[key] = self.prev[key]
        else:
            self.next.pop(key, None)

    def removed(self) -> list[tuple[str, list]]:
        """Previously listed licenses missing from a complete scan (only meaningful for current-only lists)."""
        return [(k, v) for k, v in self.prev.items() if k not in self.seen and v and v[0] != 'REMOVED']

    def mark_removed(self, key: str) -> None:
        p = self.prev.get(key) or [None, None, None]
        self.next[key] = ['REMOVED', p[1], p[2] if len(p) > 2 else None]

    def carry_unseen(self) -> None:
        for k, v in self.prev.items():
            if k not in self.seen and k not in self.next:
                self.next[k] = v
