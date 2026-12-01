"""Local, non-LLM receiver for the encrypted enriqwe secret inbox."""
from dataclasses import dataclass, field
from contextlib import contextmanager
import base64
import json
import re
from datetime import datetime, timezone
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives import hashes

from hermes_shared_inbox.names import valid_name, unsafe_name, OPAQUE_NAME
from hermes_shared_inbox.journal import (
    JOURNAL, ID, validate_store, strict_json as _strict_json, timestamp as _timestamp,
)
MAX_PLAIN = 48640


class Rejected(Exception):
    def __init__(self):
        super().__init__('rejected')


def strict_json(data):
    try:
        return _strict_json(data)
    except Exception:
        raise Rejected() from None


def timestamp(value):
    try:
        return _timestamp(value)
    except Exception:
        raise Rejected() from None


@dataclass(frozen=True)
class Delivery:
    name: str
    value: str = field(repr=False)
    expected_revision: str | None = None
    additional: dict = field(default_factory=dict, repr=False)
    opaque_mid: str | None = field(default=None, repr=False)

    @property
    def entries(self):
        return {self.name: self.value, **self.additional}





LABELS = {'Telegram Bot Token': 'TELEGRAM_BOT_TOKEN', 'GitHub Token': 'GITHUB_TOKEN',
          'OpenAI API Key': 'OPENAI_API_KEY', 'Anthropic API Key': 'ANTHROPIC_API_KEY',
          'Password': 'PASSWORD'}


def extract_text(text, mid):
    """Deterministic, local-only extraction. No inference and no value normalization.

    JSON string maps decode JSON escapes. Assignment lines retain the entire RHS
    after the delimiter, including spaces. Mixed prose falls back in its entirety
    rather than silently discarding unknown lines. JSON-looking invalid input and
    explicit duplicate/unsafe assignments fail closed.
    """
    if not isinstance(mid, str) or not ID.fullmatch(mid):
        raise Rejected()
    if not isinstance(text, str) or not text or '\x00' in text:
        raise Rejected()
    text.encode('utf-8', errors='strict')
    revision = None
    opaque_mid = None
    if text.lstrip().startswith(('{', '[')):
        entries = strict_json(text)
        if isinstance(entries, dict) and entries.get('kind') == 'login':
            from browser_login_inbox import parse_login
            return parse_login(entries)
        if type(entries) is not dict or not entries:
            raise Rejected()
        # Optional explicit compare-and-swap envelope inside the existing text.
        if set(entries) == {'version', 'name', 'value', 'expected_revision'}:
            if type(entries['version']) is not int or entries['version'] != 1:
                raise Rejected()
            revision = entries['expected_revision']
            if revision is not None and (not isinstance(revision, str) or not ID.fullmatch(revision)):
                raise Rejected()
            entries = {entries['name']: entries['value']}
        if any(isinstance(name, str) and OPAQUE_NAME.fullmatch(name) for name in entries):
            raise Rejected()
    else:
        entries, unrecognized = {}, False
        seen = set()
        for line in re.split(r'\r\n|\r|\n', text):
            if not line.strip():
                continue
            match = re.fullmatch(r'([^=:\r\n]+)([=:])(.*)', line)
            if not match:
                unrecognized = True
                continue
            label, _, value = match.groups()
            name = LABELS.get(label, label)
            if name in seen:
                raise Rejected()
            seen.add(name)
            if OPAQUE_NAME.fullmatch(name):
                raise Rejected()
            if not valid_name(name):
                # Unknown natural-language labels remain opaque; env-like unsafe
                # names are explicit attempts and must not become shared entries.
                if label in LABELS or unsafe_name(label):
                    raise Rejected()
                unrecognized = True
                continue
            if name in entries or not value:
                raise Rejected()
            entries[name] = value
        if unrecognized or not entries:
            entries = {'INBOX_' + mid.upper(): text}
            opaque_mid = mid
    for name, value in entries.items():
        if not valid_name(name) or not isinstance(value, str) or not value or '\x00' in value:
            raise Rejected()
        value.encode('utf-8', errors='strict')
    from hermes_shared_inbox.limits import validate_environment
    try:
        validate_environment(entries)
    except ValueError:
        raise Rejected() from None
    first, *remaining = entries
    return Delivery(first, entries[first], revision, {n: entries[n] for n in remaining}, opaque_mid)


def decode_message(message, key, now):
    try:
        if type(message) is not dict or set(message) != {'id', 'created_at', 'expires_at', 'chunks'}:
            raise Rejected()
        if not isinstance(message['id'], str) or not ID.fullmatch(message['id']):
            raise Rejected()
        created, expires = timestamp(message['created_at']), timestamp(message['expires_at'])
        if not 0 < (expires - created).total_seconds() <= 900:
            raise Rejected()
        if (created - now).total_seconds() > 30 or now >= expires:
            raise Rejected()
        chunks = message['chunks']
        if type(chunks) is not list or not 1 <= len(chunks) <= 256 or key.key_size != 2048:
            raise Rejected()
        blocks = []
        for chunk in chunks:
            if not isinstance(chunk, str) or len(chunk) != 344:
                raise Rejected()
            block = base64.b64decode(chunk, validate=True)
            if len(block) != 256 or base64.b64encode(block).decode() != chunk:
                raise Rejected()
            blocks.append(key.decrypt(block, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),
                                                        algorithm=hashes.SHA256(), label=None)))
        plain = b''.join(blocks)
        if len(plain) > MAX_PLAIN:
            raise Rejected()
        outer = strict_json(plain.decode('utf-8'))
        if type(outer) is not dict or set(outer) != {'text'}:
            raise Rejected()
        return extract_text(outer['text'], message['id'])
    except Exception:
        raise Rejected() from None


# JOURNAL (imported from the canonical policy) is part of the SAME atomic
# ciphertext replacement as the value, avoiding a crash/replay rollback window.


class Conflict(Exception):
    def __init__(self):
        super().__init__('conflict')


class JournalCapacityExhausted(Exception):
    """Retryable local resource exhaustion, never a terminal delivery conflict."""
    def __init__(self):
        super().__init__('journal_capacity_exhausted')


class StoreIntegrityError(Exception):
    def __init__(self):
        super().__init__('store_integrity_failed')


class Vault:
    def __init__(self, path, *, receipt_dir=None):
        from pathlib import Path
        from hermes_shared_inbox import dpapi_store as store
        self.path = Path(path).absolute()
        self.receipt_dir = Path(receipt_dir).absolute() if receipt_dir is not None else None
        if self.receipt_dir is not None:
            from hermes_shared_inbox._vault_lock import reject_reparse
            reject_reparse(self.receipt_dir)
            if (self.receipt_dir == self.path.parent or self.receipt_dir.is_relative_to(self.path.parent)
                    or self.path.is_relative_to(self.receipt_dir)):
                raise Rejected()
            if self.receipt_dir.exists() and any(
                    child.name != '.lock' and not re.fullmatch('[0-9a-f]{32}\\.dpapi(?:\\..+\\.tmp)?', child.name)
                    for child in self.receipt_dir.iterdir()):
                raise Rejected()
        self.store = store
        self.clock = lambda: datetime.now(timezone.utc)

    @contextmanager
    def _edit_store(self):
        try:
            with self.store.edit_store(self.path) as values:
                yield values
        except (self.store.StoreFormatError, self.store.dpapi.DpapiError):
            raise StoreIntegrityError() from None

    def _validated_journal(self, values, *, initialize=False):
        """Validate the entire locked snapshot before any write or receipt reuse."""
        try:
            return validate_store(values, initialize=initialize)
        except ValueError:
            raise StoreIntegrityError() from None

    def commit(self, message, delivery, now):
        import hashlib
        # The supported writer hardens its parent DACL. Never apply that to a
        # mixed-use directory. Ignore only this store, its shared lock and its
        # encrypted crash leftovers; no plaintext files are ever created here.
        if self.path.parent.exists():
            for child in self.path.parent.iterdir():
                if child.name not in {self.path.name, '.lock'} and not (
                        child.name.startswith(self.path.name + '.') and child.name.endswith('.tmp')):
                    raise StoreIntegrityError()
        digest = hashlib.sha256(json.dumps(message, sort_keys=True, separators=(',', ':')).encode()).hexdigest()

        mid = message['id']
        opaque = [name for name in delivery.entries if isinstance(name, str) and OPAQUE_NAME.fullmatch(name)]
        if opaque and (delivery.opaque_mid != mid or list(delivery.entries) != ['INBOX_' + mid.upper()]
                       or delivery.expected_revision is not None):
            raise Rejected()
        with self._edit_store() as values:
            if self.clock() >= timestamp(message['expires_at']):
                raise Rejected()
            # edit_store holds the shared directory lock here: only a genuinely
            # absent file may bootstrap; an encrypted empty map is not a journal.
            journal = self._validated_journal(values, initialize=not self.path.exists())
            receipts, entries = journal['receipts'], journal['entries']
            if mid in receipts:
                if receipts[mid]['digest'] != digest:
                    raise Conflict()
                outcome = 'duplicate'
            else:
                from hermes_shared_inbox.limits import validate_environment
                projected = {name: value for name, value in values.items() if name != JOURNAL}
                projected.update(delivery.entries)
                try:
                    if any(not valid_name(name) for name in projected):
                        raise ValueError('environment_bounds')
                    validate_environment(projected)
                except ValueError:
                    raise Rejected() from None
                for name, value in delivery.entries.items():
                    previous = entries.get(name)
                    if delivery.expected_revision is None:
                        if name in values:
                            raise Conflict()
                    elif (len(delivery.entries) != 1 or not previous or previous['revision'] != delivery.expected_revision
                          or name not in values
                          or hashlib.sha256(values[name].encode()).hexdigest() != previous['value_digest']):
                        raise Conflict()
                # An exact delivery must not prune another ID's durable receipt.
                # At capacity, fail closed without reclaiming historical records.
                if len(receipts) >= 10000:
                    raise JournalCapacityExhausted()
                for name, value in delivery.entries.items():
                    values[name] = value
                    entries[name] = {'revision': mid, 'value_digest': hashlib.sha256(value.encode()).hexdigest()}
                receipts[mid] = {'digest': digest, 'names': list(delivery.entries), 'expires_at': message['expires_at']}
                values[JOURNAL] = json.dumps({'receipts': receipts, 'entries': entries}, sort_keys=True)
                outcome = 'stored'
        # Read-back before acknowledgement: successful API return alone is not a receipt.
        with self._edit_store() as values:
            journal = self._validated_journal(values)
            receipt = journal['receipts'].get(mid)
            if receipt is None or receipt['digest'] != digest:
                raise StoreIntegrityError()
            for name in receipt['names']:
                meta = journal['entries'][name]
                if hashlib.sha256(values[name].encode()).hexdigest() != meta['value_digest']:
                    raise StoreIntegrityError()
            # Always bind durable readback to THIS delivery, including retries.
            # A historical receipt alone cannot attest a concurrently rotated value.
            if receipt['names'] != list(delivery.entries) or any(
                    journal['entries'][name]['revision'] != mid or values[name] != value
                    for name, value in delivery.entries.items()):
                raise StoreIntegrityError()
            if self.receipt_dir is not None:
                # This evidence is emitted ONLY from the actual durable readback.
                # It is historical write evidence, not proof of backend ACK.
                evidence = {'id': mid, 'status': 'stored', 'message_digest': digest,
                            'value_digests': {name: hashlib.sha256(values[name].encode()).hexdigest()
                                              for name in receipt['names']}}
                target = self.receipt_dir / (mid + '.dpapi')
                self.store.write_store(target, {'evidence': json.dumps(evidence, sort_keys=True)})
                if self.store.read_store(target) != {'evidence': json.dumps(evidence, sort_keys=True)}:
                    raise StoreIntegrityError()
        return outcome

    def receipt(self, mid):
        """Historical local-write evidence, NOT delivery/activation confirmation."""
        if not isinstance(mid, str) or not ID.fullmatch(mid):
            raise Rejected()
        with self._edit_store() as values:
            journal = self._validated_journal(values)
            receipt = journal['receipts'].get(mid)
            if receipt is None:
                return None
            return {'id': mid, 'names': receipt['names'], 'status': 'stored',
                    'revision': mid,
                    'expires_at': receipt['expires_at']}


def verify_target_receipt(receipt_dir, mid, marker):
    """Verify ONLY one DPAPI evidence file; never opens the shared vault.

    Historical readback proof for an opaque synthetic marker. Backend status must
    independently be stored; this cannot establish current shared-store integrity.
    """
    import hashlib
    from pathlib import Path
    from hermes_shared_inbox import dpapi_store as store
    from hermes_shared_inbox._vault_lock import reject_reparse
    if not isinstance(mid, str) or not ID.fullmatch(mid) or not isinstance(marker, str) or not marker:
        raise Rejected()
    target = Path(receipt_dir).absolute() / (mid + '.dpapi')
    reject_reparse(target)
    try:
        values = store.read_store(target)
        if set(values) != {'evidence'}:
            raise Rejected()
        evidence = strict_json(values['evidence'])
        if (type(evidence) is not dict or set(evidence) != {'id', 'status', 'message_digest', 'value_digests'}
                or evidence['id'] != mid or evidence['status'] != 'stored'
                or not isinstance(evidence['message_digest'], str)
                or not re.fullmatch('[0-9a-f]{64}', evidence['message_digest'])
                or evidence['value_digests'] != {'INBOX_' + mid.upper(): hashlib.sha256(marker.encode()).hexdigest()}):
            raise Rejected()
    except Exception:
        raise Rejected() from None
    return {'id': mid, 'status': 'stored', 'marker_verified': True}


class Worker:
    def __init__(self, transport, vault, key, clock=None):
        self.transport, self.vault, self.key = transport, vault, key
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def _terminal(self, message, outcome):
        try:
            self.transport.terminal(message['id'], outcome)
        except Exception:
            return outcome + '_terminal_pending'
        return outcome

    def poll(self, *, message_id=None):
        if message_id is not None and (not isinstance(message_id, str) or not ID.fullmatch(message_id)):
            raise Rejected()
        messages = self.transport.pull() if message_id is None else self.transport.pull(message_id=message_id)
        # Validate the ENTIRE response before decrypting, storing, ACK or terminal.
        if message_id is not None and (type(messages) is not list or len(messages) > 1 or
                any(type(m) is not dict or m.get('id') != message_id for m in messages)):
            raise TransportError()
        outcomes = []
        for message in messages:
            try:
                delivery = decode_message(message, self.key, self.clock())
            except Rejected:
                outcomes.append(self._terminal(message, 'rejected'))
                continue
            try:
                outcome = self.vault.commit(message, delivery, self.clock())
            except StoreIntegrityError:
                outcomes.append('store_integrity_failed')
                continue
            except JournalCapacityExhausted:
                outcomes.append('journal_capacity_exhausted')
                continue
            except Conflict:
                outcomes.append(self._terminal(message, 'conflict'))
                continue
            except Rejected:
                if self.clock() >= timestamp(message['expires_at']):
                    # Admission rejected before write; no durable success claimed.
                    outcomes.append('write_failed')
                else:
                    outcomes.append(self._terminal(message, 'rejected'))
                continue
            except Exception:
                outcomes.append('write_failed')
                continue
            # commit returns only after durable write, validated readback and any
            # requested per-ID receipt. Expiry gates delivery start, not its ACK.
            try:
                self.transport.ack(message['id'])
            except Exception:
                outcomes.append(outcome + '_ack_pending')
            else:
                outcomes.append(outcome + '_acknowledged')
        return outcomes


class TransportError(Exception):
    def __init__(self, authorization=False):
        super().__init__('authorization_failed' if authorization else 'transport_failed')
        self.authorization = authorization


class HTTPSInbox:
    """Fixed HTTPS origin, no redirects/proxies, verified TLS, bounded responses."""
    def __init__(self, token):
        import ssl
        if not isinstance(token, str) or not 32 <= len(token) <= 4096 or not all(33 <= ord(c) <= 126 for c in token):
            raise Rejected()
        self._token = token
        self._context = ssl.create_default_context()
        self._context.minimum_version = ssl.TLSVersion.TLSv1_2

    def _request(self, method, path, expected):
        import http.client
        connection = None
        try:
            connection = http.client.HTTPSConnection('enriqwe.es', timeout=15, context=self._context)
            connection.request(method, path, headers={
                'Authorization': 'Bearer ' + self._token,
                'Accept': 'application/json', 'Cache-Control': 'no-store',
            })
            response = connection.getresponse()
            if response.status in (401, 403):
                raise TransportError(authorization=True)
            if response.status != expected:
                raise TransportError()
            if expected == 204:
                return None
            if response.getheader('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
                raise TransportError()
            if response.getheader('Content-Encoding', 'identity') != 'identity':
                raise TransportError()
            body = response.read(1000001)
            if len(body) > 1000000:
                raise TransportError()
            return strict_json(body.decode('utf-8'))
        except TransportError:
            raise
        except Exception:
            raise TransportError() from None
        finally:
            if connection is not None:
                connection.close()

    def pull(self, *, message_id=None):
        if message_id is not None and (not isinstance(message_id, str) or not ID.fullmatch(message_id)):
            raise Rejected()
        path = '/api/secret-inbox/pull' + (('?id=' + message_id) if message_id is not None else '')
        body = self._request('GET', path, 200)
        if (type(body) is not dict or set(body) != {'messages'}
                or type(body['messages']) is not list or len(body['messages']) > 10):
            raise TransportError()
        if message_id is not None and (len(body['messages']) > 1 or
                any(type(m) is not dict or m.get('id') != message_id for m in body['messages'])):
            raise TransportError()
        return body['messages']

    def terminal(self, mid, outcome):
        if not isinstance(mid, str) or not ID.fullmatch(mid) or outcome not in {'rejected', 'conflict'}:
            raise Rejected()
        self._request('POST', '/api/secret-inbox/terminal/' + mid + '/' + outcome, 204)

    def ack(self, mid):
        if not isinstance(mid, str) or not ID.fullmatch(mid):
            raise Rejected()
        self._request('POST', '/api/secret-inbox/ack/' + mid, 204)


def load_worker(args):
    """Explicit paths only; never discover, read or modify another profile."""
    import hashlib
    from pathlib import Path
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from hermes_shared_inbox import dpapi_store as store
    from hermes_shared_inbox._vault_lock import reject_reparse
    home = Path(args.profile_home).absolute()
    reject_reparse(home)
    if home.name != 'techie':
        raise Rejected()
    home = home.resolve()
    relative = Path(args.credentials)
    if relative.is_absolute() or '..' in relative.parts or relative.suffix != '.dpapi':
        raise Rejected()
    credentials_path = home / relative
    reject_reparse(credentials_path)
    credentials_path = credentials_path.resolve()
    if not credentials_path.is_relative_to(home) or credentials_path.parent == home:
        raise Rejected()
    vault_path = Path(args.vault)
    if not vault_path.is_absolute() or '..' in vault_path.parts or vault_path.suffix != '.dpapi':
        raise Rejected()
    reject_reparse(vault_path)
    vault_path = vault_path.resolve()
    if vault_path.is_relative_to(home):
        raise Rejected()
    if vault_path == credentials_path or not credentials_path.is_file():
        raise Rejected()
    reserved = {'SECRET_INBOX_PRIVATE_KEY', 'SECRET_INBOX_RECEIVER_TOKEN'}

    if not re.fullmatch('[0-9a-f]{64}', args.public_key_sha256):
        raise Rejected()
    credentials = store.read_store(credentials_path)
    if set(credentials) != reserved:
        raise Rejected()
    key = serialization.load_pem_private_key(credentials['SECRET_INBOX_PRIVATE_KEY'].encode('utf-8'), password=None)
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size != 2048 or key.public_key().public_numbers().e != 65537:
        raise Rejected()
    public_der = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if hashlib.sha256(public_der).hexdigest() != args.public_key_sha256:
        raise Rejected()
    transport = HTTPSInbox(credentials['SECRET_INBOX_RECEIVER_TOKEN'])
    environment_vault = Vault(vault_path, receipt_dir=getattr(args, 'receipt_dir', None))
    if getattr(args, 'enable_browser_logins', False):
        from profile_login_vault import ProfileLoginVault
        from browser_login_inbox import BrowserLoginVault, DeliveryRouter
        # Explicit profile path, not inherited process HERMES_HOME or a shared env store.
        native_path = home / 'vault'
        reject_reparse(native_path)
        login_vault = BrowserLoginVault(ProfileLoginVault(home), home / 'browser-login-inbox' / 'receipts')
        return Worker(transport, DeliveryRouter(environment_vault, login_vault), key)
    return Worker(transport, environment_vault, key)


def run(worker, *, once, message_id=None, sleep=None, jitter=None, emit=print):
    import random
    import time
    sleep = sleep or time.sleep
    jitter = jitter or random.random
    failures = 0
    try:
        while True:
            try:
                outcomes = worker.poll() if message_id is None else worker.poll(message_id=message_id)
            except TransportError as exc:
                emit(str(exc))  # Constant messages only, never underlying exceptions.
                if exc.authorization:
                    return 2
                outcomes = ['transport_failed']
            else:
                for outcome in outcomes:
                    emit(outcome)
            successful = all(o.endswith('_acknowledged') for o in outcomes) and (message_id is None or bool(outcomes))
            if once:
                return 0 if successful else 1
            failures = 0 if successful else min(failures + 1, 6)
            delay = 5 if successful else min(60, 2 ** failures + jitter())
            sleep(delay)
    except KeyboardInterrupt:
        return 0


def main(argv=None):
    import argparse
    import sys
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile-home', required=True, help='explicit techie profile directory')
    parser.add_argument('--vault', required=True, help='absolute dedicated shared DPAPI store outside Techie')
    parser.add_argument('--credentials', required=True, help='relative, separately provisioned DPAPI credential store')
    parser.add_argument('--public-key-sha256', required=True, help='expected SHA256 of RSA public SPKI DER')

    parser.add_argument('--once', action='store_true')
    parser.add_argument('--enable-browser-logins', action='store_true',
                        help='route explicit enriqwe.es logins to this techie profile native browser vault')
    parser.add_argument('--message-id', help='strict one-message selection; requires --once and --receipt-dir')
    parser.add_argument('--receipt-dir', help='dedicated directory for target-only DPAPI readback evidence')
    args = parser.parse_args(argv)
    try:
        if args.message_id is not None:
            from pathlib import Path
            if (not ID.fullmatch(args.message_id) or not args.once or not args.receipt_dir
                    or not Path(args.receipt_dir).is_absolute()):
                raise Rejected()
        worker = load_worker(args)
        return run(worker, once=args.once, message_id=args.message_id)
    except Exception:
        print('receiver_failed', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
