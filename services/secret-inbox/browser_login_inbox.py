"""Remote login delivery into Hermes' supported native vault, never an env source.

Only synthetic fixtures may be used for diagnostics. No model-facing secret reader.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

from hermes_shared_inbox import dpapi_store as store
from hermes_shared_inbox.journal import ID
from hermes_shared_inbox._vault_lock import reject_reparse

ORIGIN = 'https://enriqwe.es'


class LoginRejected(ValueError):
    def __init__(self):
        super().__init__('login_rejected')


@dataclass(frozen=True)
class LoginDelivery:
    identifier: str = field(repr=False)
    password: str = field(repr=False)
    identifier_type: str
    kind: str = 'login'


def parse_login(payload):
    if (type(payload) is not dict or set(payload) != {
            'version', 'kind', 'origin', 'identifier_type', 'identifier', 'password'}
            or type(payload['version']) is not int or payload['version'] != 1
            or payload['kind'] != 'login' or payload['origin'] != ORIGIN
            or payload['identifier_type'] not in ('username', 'email', 'phone')):
        raise LoginRejected()
    for key in ('identifier', 'password'):
        value = payload[key]
        if not isinstance(value, str) or not value or '\x00' in value or len(value.encode('utf-8')) > 4096:
            raise LoginRejected()
    # Native add_item strips identifiers; reject rather than silently alter input.
    if payload['identifier'] != payload['identifier'].strip():
        raise LoginRejected()
    return LoginDelivery(payload['identifier'], payload['password'], payload['identifier_type'])


class BrowserLoginVault:
    """One DPAPI receipt per ID; native values never leave this trusted process.

    Intent is durable BEFORE add_item. An interruption between native add and
    receipt leaves an explicit uncertain state, never a duplicate or false ACK.
    No existing login is replaced and no list_items operation is needed.
    """
    def __init__(self, native, receipt_dir):
        self.native = native
        self.receipt_dir = Path(receipt_dir).absolute()
        reject_reparse(self.receipt_dir)
        if self.receipt_dir.exists() and any(
                child.name != '.lock' and not re.fullmatch(r'[0-9a-f]{32}\.dpapi(?:\..+\.tmp)?', child.name)
                for child in self.receipt_dir.iterdir()):
            raise LoginRejected()

    def _target(self, mid):
        if not isinstance(mid, str) or not ID.fullmatch(mid):
            raise LoginRejected()
        path = self.receipt_dir / (mid + '.dpapi')
        reject_reparse(path)
        return path

    def receipt(self, mid):
        path = self._target(mid)
        if not path.exists():
            return None
        values = store.read_store(path)
        if values.get('state') != 'stored':
            return {'id': mid, 'status': 'uncertain'}
        if (set(values) != {'state', 'digest', 'handle', 'origin'} or values['origin'] != ORIGIN
                or not re.fullmatch(r'vault_[0-9a-f]{12}', values['handle'])
                or not re.fullmatch(r'[0-9a-f]{64}', values['digest'])):
            raise LoginRejected()
        return {'id': mid, 'status': 'stored', 'handle': values['handle'], 'origin': ORIGIN}

    def _verify(self, handle, delivery):
        meta = self.native.get_meta(handle)
        if (meta is None or meta.kind != 'login' or meta.origin != ORIGIN
                or meta.identifier != delivery.identifier or meta.identifier_type != delivery.identifier_type
                or self.native.resolve_secret(handle) != {'password': delivery.password}):
            raise LoginRejected()

    def commit(self, message, delivery, now):
        if not isinstance(delivery, LoginDelivery):
            raise LoginRejected()
        target = self._target(message['id'])
        digest = hashlib.sha256(json.dumps(message, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        with store.edit_store(target) as evidence:
            if evidence:
                if evidence.get('digest') != digest or evidence.get('state') != 'stored':
                    raise LoginRejected()
                receipt = self.receipt(message['id'])
                if receipt is None or receipt['status'] != 'stored':
                    raise LoginRejected()
                self._verify(receipt['handle'], delivery)
                return 'duplicate'
            if datetime.now(timezone.utc) >= datetime.fromisoformat(message['expires_at'].replace('Z', '+00:00')):
                raise LoginRejected()
            evidence.update(state='intent', digest=digest)
        # Never retry add_item when this intent already exists (crash uncertainty).
        meta = self.native.add_item('login', 'Remote login ' + message['id'], {
            'identifier_type': delivery.identifier_type, 'identifier': delivery.identifier,
            'password': delivery.password}, origin=ORIGIN)
        self._verify(meta.id, delivery)
        with store.edit_store(target) as evidence:
            if evidence != {'state': 'intent', 'digest': digest}:
                raise LoginRejected()
            evidence.update(state='stored', handle=meta.id, origin=ORIGIN)
        if self.receipt(message['id']) != {
                'id': message['id'], 'status': 'stored', 'handle': meta.id, 'origin': ORIGIN}:
            raise LoginRejected()
        return 'stored'


class DeliveryRouter:
    def __init__(self, environment_vault, login_vault=None):
        self.environment_vault, self.login_vault = environment_vault, login_vault

    def commit(self, message, delivery, now):
        if isinstance(delivery, LoginDelivery):
            if self.login_vault is None:
                raise LoginRejected()
            return self.login_vault.commit(message, delivery, now)
        return self.environment_vault.commit(message, delivery, now)


def main(argv=None):
    """Metadata-only status by exact ID; no native vault or transport is opened."""
    import argparse
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument('--profile-home', required=True)
    parser.add_argument('--message-id', required=True)
    args = parser.parse_args(argv)
    try:
        home = Path(args.profile_home)
        if (not ID.fullmatch(args.message_id) or not home.is_absolute()
                or '..' in home.parts or home.name != 'techie'):
            raise LoginRejected()
        reject_reparse(home)
        receipt = BrowserLoginVault(None, home/'browser-login-inbox'/'receipts').receipt(args.message_id)
        print(json.dumps(receipt or {'id': args.message_id, 'status': 'not_found'}, sort_keys=True))
        return 0 if receipt and receipt['status'] == 'stored' else 1
    except Exception:
        print(json.dumps({'status': 'receipt_unavailable'}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
