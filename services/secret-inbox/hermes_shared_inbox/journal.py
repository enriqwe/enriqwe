"""Canonical snapshot policy for receiver writes/readback and bulk injection.

No I/O, receiver imports, logging, or publication of partially validated values.
"""
from datetime import datetime
import hashlib
import json
import re

from .limits import validate_environment
from .names import valid_name, OPAQUE_NAME

JOURNAL = '__HERMES_SECRET_INBOX_V1'
ID = re.compile(r'[0-9a-f]{32}', re.ASCII)


def strict_json(data):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('invalid_json')
            result[key] = value
        return result
    return json.loads(data, object_pairs_hook=pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('invalid_json')))


def timestamp(value):
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError('invalid_timestamp')
    result = datetime.fromisoformat(value)
    offset = result.utcoffset()
    if result.tzinfo is None or offset is None or offset.total_seconds() != 0:
        raise ValueError('invalid_timestamp')
    return result


def validate_store(values, *, initialize=False):
    """Return a fully validated journal, or a constant, non-sensitive error.

    Only the receiver may request initialization, while holding its store lock
    and after establishing that the destination is genuinely absent.
    """
    try:
        if not values and initialize:
            return {'receipts': {}, 'entries': {}}
        journal = strict_json(values[JOURNAL])
        if type(journal) is not dict or set(journal) != {'receipts', 'entries'}:
            raise ValueError()
        receipts, entries = journal['receipts'], journal['entries']
        if type(receipts) is not dict or type(entries) is not dict or len(receipts) > 10000:
            raise ValueError()
        pending = {name: value for name, value in values.items() if name != JOURNAL}
        if set(pending) != set(entries) or any(not valid_name(name) for name in pending):
            raise ValueError()
        validate_environment(pending)
        for name, value in pending.items():
            meta = entries[name]
            if (type(meta) is not dict or set(meta) != {'revision', 'value_digest'}
                    or not isinstance(meta['revision'], str) or not ID.fullmatch(meta['revision'])
                    or hashlib.sha256(value.encode()).hexdigest() != meta['value_digest']):
                raise ValueError()
            if OPAQUE_NAME.fullmatch(name) and name != 'INBOX_' + meta['revision'].upper():
                raise ValueError()
        for mid, receipt in receipts.items():
            if (not ID.fullmatch(mid) or type(receipt) is not dict
                    or set(receipt) != {'digest', 'names', 'expires_at'}
                    or not isinstance(receipt['digest'], str)
                    or not re.fullmatch('[0-9a-f]{64}', receipt['digest'])
                    or type(receipt['names']) is not list or not receipt['names']
                    or any(not isinstance(name, str) or name not in entries for name in receipt['names'])
                    or any(OPAQUE_NAME.fullmatch(name) and name != 'INBOX_' + mid.upper()
                           for name in receipt['names'])
                    or len(set(receipt['names'])) != len(receipt['names'])):
                raise ValueError()
            timestamp(receipt['expires_at'])
        # Historical receipts may refer to rotated entries, and may be pruned.
        # But a retained receipt for a current revision must include that entry.
        for name, meta in entries.items():
            if meta['revision'] in receipts and name not in receipts[meta['revision']]['names']:
                raise ValueError()
        return journal
    except Exception:
        raise ValueError('store_integrity_failed') from None
