"""Synthetic-only tests. No live service or profile vault is accessed."""
import base64
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from cryptography.hazmat.primitives.asymmetric import rsa, padding
from cryptography.hazmat.primitives import hashes

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PLUGIN = os.environ.get('SECRET_INBOX_TEST_PLUGIN')
if PLUGIN:
    sys.path.insert(0, PLUGIN)


class ReceiverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='inbox-synthetic-', dir=os.environ['TMPDIR'])
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault' / 'synthetic.dpapi'
        self.now = datetime.now(timezone.utc)

    def module(self):
        try:
            return importlib.import_module('secret_inbox_receiver')
        except ModuleNotFoundError:
            self.fail('receiver implementation is missing')

    def message(self, name='OPENAI_API_KEY', value=' synthetic\nvalue\n', expected=None, mid='a'*32):
        envelope = {'version': 1, 'name': name, 'value': value, 'expected_revision': expected}
        plain = json.dumps({'text': json.dumps(envelope, ensure_ascii=False)}, ensure_ascii=False).encode()
        chunks = [base64.b64encode(self.key.public_key().encrypt(
            plain[i:i+190], padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),
                                       algorithm=hashes.SHA256(), label=None))).decode()
                  for i in range(0, len(plain), 190)]
        return {'id': mid, 'created_at': self.now.isoformat(),
                'expires_at': (self.now + timedelta(minutes=15)).isoformat(), 'chunks': chunks}

    def test_decrypts_named_envelope_without_normalizing_value(self):
        m = self.module()
        result = m.decode_message(self.message(), self.key, self.now)
        self.assertEqual(result.name, 'OPENAI_API_KEY')
        self.assertEqual(result.value, ' synthetic\nvalue\n')
        self.assertNotIn('synthetic', repr(result))

    def test_rejects_invalid_untrusted_payloads_with_constant_diagnostic(self):
        m = self.module()
        cases = []
        for name, value in [('PATH', 'x'), ('bad-name', 'x'), ('__HERMES_SECRET_INBOX_V1', 'x'),
                            ('OPENAI_API_KEY', ''), ('OPENAI_API_KEY', '\x00'),
                            ('OPENAI_API_KEY', 42)]:
            cases.append(self.message(name=name, value=value))
        for patch in [{'id': '../bad'}, {'unexpected': True}, {'chunks': []},
                      {'chunks': ['!!!!']}, {'chunks': ['YQ==']},
                      {'created_at': 'nonsense'}, {'created_at': self.now.replace(tzinfo=None).isoformat()},
                      {'expires_at': (self.now - timedelta(seconds=1)).isoformat()},
                      {'expires_at': (self.now + timedelta(hours=1)).isoformat()},
                      {'created_at': (self.now + timedelta(minutes=1)).isoformat()}]:
            cases.append(dict(self.message(), **patch))
        cases.append(self.message(expected=True))
        for case in cases:
            with self.subTest(case=len(str(case))):
                with self.assertRaisesRegex(Exception, '^rejected$'):
                    m.decode_message(case, self.key, self.now)

    def test_dpapi_transaction_create_replay_and_compare_swap_rotation(self):
        m = self.module()
        self.assertTrue(hasattr(m, 'Vault'), 'atomic DPAPI adapter is missing')
        from hermes_shared_inbox import dpapi_store as store
        vault = m.Vault(self.vault)
        first = self.message()
        result = vault.commit(first, m.decode_message(first, self.key, self.now), self.now)
        self.assertEqual(result, 'stored')
        self.assertEqual(store.read_store(self.vault)['OPENAI_API_KEY'], ' synthetic\nvalue\n')
        self.assertNotIn(b'synthetic', self.vault.read_bytes())
        self.assertEqual(vault.commit(first, m.decode_message(first, self.key, self.now), self.now), 'duplicate')
        rotated = self.message(value='second\n', expected='a'*32, mid='b'*32)
        self.assertEqual(vault.commit(rotated, m.decode_message(rotated, self.key, self.now), self.now), 'stored')
        # Restart/replay cannot undo a later rotation or attest its replaced value.
        restarted = m.Vault(self.vault)
        with self.assertRaises(m.StoreIntegrityError):
            restarted.commit(first, m.decode_message(first, self.key, self.now), self.now)
        self.assertEqual(store.read_store(self.vault)['OPENAI_API_KEY'], 'second\n')
        for conflict in [self.message(mid='c'*32), self.message(expected='a'*32, mid='d'*32),
                         self.message(value='changed-ciphertext', mid='a'*32)]:
            with self.assertRaisesRegex(Exception, '^conflict$'):
                restarted.commit(conflict, m.decode_message(conflict, self.key, self.now), self.now)
        # Out-of-band edits must not be overwritten even with a previously valid revision.
        with store.edit_store(self.vault) as entries:
            entries['OPENAI_API_KEY'] = 'manual-synthetic'
        conflict = self.message(expected='b'*32, mid='e'*32)
        with self.assertRaises(m.StoreIntegrityError):
            restarted.commit(conflict, m.decode_message(conflict, self.key, self.now), self.now)

    def test_worker_acks_only_durable_writes_and_retries_without_rollback(self):
        m = self.module()
        self.assertTrue(hasattr(m, 'Worker'), 'worker is missing')
        from unittest.mock import patch
        from hermes_shared_inbox import dpapi_store as store
        class Transport:
            def __init__(self, message):
                self.message, self.acks, self.fail_ack = message, [], True
            def terminal(self, mid, outcome):
                pass  # Synthetic authenticated terminal transport.
            def pull(self):
                return [self.message]
            def ack(self, mid):
                if self.fail_ack:
                    raise RuntimeError('synthetic diagnostic must never escape')
                self.acks.append(mid)
        transport = Transport(self.message())
        worker = m.Worker(transport, m.Vault(self.vault), self.key, clock=lambda: self.now)
        with patch.object(store, '_write_store_unlocked', side_effect=OSError('synthetic secret diagnostic')):
            self.assertEqual(worker.poll(), ['write_failed'])
        self.assertEqual(transport.acks, [])
        self.assertFalse(self.vault.exists())
        self.assertEqual(worker.poll(), ['stored_ack_pending'])
        self.assertEqual(transport.acks, [])
        transport.fail_ack = False
        self.assertEqual(worker.poll(), ['duplicate_acknowledged'])
        self.assertEqual(transport.acks, ['a'*32])
        transport.message = self.message(mid='b'*32)
        self.assertEqual(worker.poll(), ['conflict'])
        transport.message = dict(self.message(), chunks=['!!!!'])
        self.assertEqual(worker.poll(), ['rejected'])
        transport.message = dict(self.message(), expires_at=(self.now - timedelta(seconds=1)).isoformat())
        self.assertEqual(worker.poll(), ['rejected'])
        self.assertEqual(transport.acks, ['a'*32])

    def test_https_transport_enforces_tls_auth_limits_and_never_follows_redirects(self):
        m = self.module()
        self.assertTrue(hasattr(m, 'HTTPSInbox'), 'HTTPS transport is missing')
        import ssl
        from unittest.mock import patch
        token = 'synthetic-test-token-' + 'x'*32
        class Response:
            status = 200
            body = b'{"messages":[]}'
            def getheader(self, name, default=None):
                return 'application/json' if name == 'Content-Type' else default
            def read(self, size):
                return self.body[:size]
        class Connection:
            records = []
            def __init__(self, host, **kwargs):
                self.records.append((host, kwargs))
            def request(self, method, path, body=None, headers=None):
                self.records.append((method, path, headers))
            def getresponse(self):
                return Response()
            def close(self):
                pass
        with patch('http.client.HTTPSConnection', Connection):
            client = m.HTTPSInbox(token)
            self.assertEqual(client.pull(), [])
            host, kwargs = Connection.records[0]
            self.assertEqual(host, 'enriqwe.es')
            self.assertEqual(kwargs['context'].verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(kwargs['context'].check_hostname)
            self.assertGreaterEqual(kwargs['context'].minimum_version, ssl.TLSVersion.TLSv1_2)
            self.assertEqual(Connection.records[1][2]['Authorization'], 'Bearer ' + token)
            for status in [301, 302, 307, 401, 403, 429, 500]:
                Response.status = status
                before = len(Connection.records)
                with self.assertRaisesRegex(Exception, '^(transport_failed|authorization_failed)$'):
                    client.pull()
                self.assertEqual(len(Connection.records) - before, 2)
            Response.status = 200
            for body in [b'{"messages":[],"messages":[]}', b'{"messages":[null,null,null,null,null,null,null,null,null,null,null]}',
                         b'{"messages":[],"extra":0}', b'x'*1000001, b'not-json']:
                Response.body = body
                with self.assertRaisesRegex(Exception, '^transport_failed$'):
                    client.pull()
            Response.status, Response.body = 204, b''
            client.ack('a'*32)
            self.assertEqual(Connection.records[-1][0:2], ('POST', '/api/secret-inbox/ack/' + 'a'*32))
            with self.assertRaisesRegex(Exception, '^rejected$'):
                client.ack('../unsafe')
        for invalid in ['', 'short', token+'\r\nInjected: yes', '\u2603'*32]:
            with self.assertRaisesRegex(Exception, '^rejected$'):
                m.HTTPSInbox(invalid)

    def test_cli_loads_only_explicit_isolated_dpapi_credentials_and_never_prints_values(self):
        m = self.module()
        self.assertTrue(hasattr(m, 'main'), 'CLI is missing')
        import hashlib
        import contextlib
        import io
        from unittest.mock import patch
        from cryptography.hazmat.primitives import serialization
        from hermes_shared_inbox import dpapi_store as store
        home = Path(self.tmp.name) / 'techie'
        credentials = home / 'secrets-local' / 'receiver.dpapi'
        private_pem = self.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()).decode()
        public_der = self.key.public_key().public_bytes(serialization.Encoding.DER,
                                                       serialization.PublicFormat.SubjectPublicKeyInfo)
        pin = hashlib.sha256(public_der).hexdigest()
        store.write_store(credentials, {'SECRET_INBOX_PRIVATE_KEY': private_pem,
                                        'SECRET_INBOX_RECEIVER_TOKEN': 'synthetic-' + 'x'*40})
        shared = Path(self.tmp.name) / 'shared-secrets' / 'inbox.dpapi'
        args = ['--profile-home', str(home), '--vault', str(shared),
                '--credentials', 'secrets-local/receiver.dpapi', '--public-key-sha256', pin,
                '--once']
        message = self.message()
        class Transport:
            def __init__(self, token):
                pass
            def pull(self):
                return [message]
            def ack(self, mid):
                pass
        output = io.StringIO()
        with patch.object(m, 'HTTPSInbox', Transport), contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            self.assertEqual(m.main(args), 0)
        self.assertIn('stored_acknowledged', output.getvalue())
        self.assertNotIn(' synthetic', output.getvalue())
        self.assertNotIn('PRIVATE KEY', output.getvalue())
        self.assertEqual(store.read_store(shared)['OPENAI_API_KEY'], ' synthetic\nvalue\n')
        self.assertFalse((home / 'config.yaml').exists())
        # A wrong key pin, relative target or reuse of Techie's vault fails before networking.
        for changed in [(args.index(pin), '0'*64), (args.index(str(shared)), '../outside.dpapi'),
                        (args.index(str(shared)), str(home / 'secrets-local' / 'secrets.dpapi'))]:
            bad = args.copy()
            bad[changed[0]] = changed[1]
            with patch.object(m, 'HTTPSInbox', side_effect=AssertionError('must not connect')), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(m.main(bad), 2)
        # Bootstrap must be a dedicated transport store, not Techie's provider file.
        bootstrap = store.read_store(credentials)
        bootstrap['UNRELATED_PROVIDER'] = 'synthetic-private'
        store.write_store(credentials, bootstrap)
        with patch.object(m, 'HTTPSInbox') as network, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(m.main(args), 2)
            network.assert_not_called()

    def test_poll_loop_retries_with_bounded_backoff_and_stops_on_auth_failure(self):
        m = self.module()
        self.assertTrue(hasattr(m, 'run'), 'bounded polling loop is missing')
        events, delays = [], []
        class Worker:
            calls = 0
            def poll(self):
                self.calls += 1
                if self.calls < 9:
                    raise m.TransportError()
                if self.calls == 9:
                    return ['stored_ack_pending']
                if self.calls == 10:
                    return []
                raise m.TransportError(authorization=True)
        self.assertEqual(m.run(Worker(), once=False, sleep=delays.append, jitter=lambda: 0, emit=events.append), 2)
        self.assertEqual(delays[:6], [2, 4, 8, 16, 32, 60])
        self.assertTrue(all(0 < delay <= 60 for delay in delays))
        self.assertEqual(delays[-1], 5)
        self.assertEqual(events[-1], 'authorization_failed')
        class Stopped:
            def poll(self):
                raise KeyboardInterrupt()
        self.assertEqual(m.run(Stopped(), once=False, emit=events.append), 0)

    def test_hermes_source_requires_mapping_and_refetch_after_rotation(self):
        # Characterization of the existing plugin, not a new implementation.
        m = self.module()
        try:
            from hermes_dpapi_secrets.source import DpapiSecretsSource
        except ImportError:
            self.skipTest('optional installed private-source adapter; core shared source is tested independently')
        source = DpapiSecretsSource()
        vault = m.Vault(self.vault)
        first = self.message()
        vault.commit(first, m.decode_message(first, self.key, self.now), self.now)
        cfg = {'enabled': True, 'file': str(self.vault), 'map': {}}
        self.assertEqual(source.fetch(cfg, Path(self.tmp.name)).secrets, {})
        cfg['map'] = {'SYNTHETIC_ENV': 'OPENAI_API_KEY'}
        startup = source.fetch(cfg, Path(self.tmp.name))
        self.assertEqual(startup.secrets, {'SYNTHETIC_ENV': ' synthetic\nvalue\n'})
        rotated = self.message(expected='a'*32, value='rotated\n', mid='b'*32)
        vault.commit(rotated, m.decode_message(rotated, self.key, self.now), self.now)
        self.assertEqual(startup.secrets, {'SYNTHETIC_ENV': ' synthetic\nvalue\n'})
        refreshed = source.fetch(cfg, Path(self.tmp.name))
        self.assertEqual(refreshed.secrets, {'SYNTHETIC_ENV': 'rotated\n'})
        self.assertNotIn(m.JOURNAL, refreshed.secrets)

    def test_expiry_during_lock_wait_cannot_write_or_ack(self):
        m = self.module()
        message = self.message()
        delivery = m.decode_message(message, self.key, self.now)
        vault = m.Vault(self.vault)
        vault.clock = lambda: self.now + timedelta(minutes=16)
        with self.assertRaisesRegex(Exception, '^rejected$'):
            vault.commit(message, delivery, self.now)
        self.assertFalse(self.vault.exists())

    def test_shared_source_maps_least_privilege_for_alexia_without_changing_techie_source(self):
        try:
            source_module = importlib.import_module('hermes_shared_inbox')
        except ModuleNotFoundError:
            self.fail('separate shared-inbox secret source is missing')
        m = self.module()
        from hermes_shared_inbox import dpapi_store as store
        source = source_module.SharedInboxSource()
        self.assertEqual(source.name, 'shared_inbox')
        self.assertNotEqual(source.scheme, 'dpapi')
        self.assertFalse(source.is_enabled({}))
        msg = self.message()
        m.Vault(self.vault).commit(msg, m.decode_message(msg, self.key, self.now), self.now)
        alexia = Path(self.tmp.name) / 'profiles' / 'alexia'
        techie = Path(self.tmp.name) / 'profiles' / 'techie'
        cfg = {'enabled': True, 'file': str(self.vault)}
        self.assertEqual(source.fetch(cfg, alexia).secrets, {'OPENAI_API_KEY': ' synthetic\nvalue\n'})
        # Default Flow home is the Hermes root containing the shared directory.
        self.assertEqual(source.fetch(cfg, Path(self.tmp.name)).secrets,
                         {'OPENAI_API_KEY': ' synthetic\nvalue\n'})
        self.assertEqual(source.fetch(dict(cfg, map={}), techie).secrets, {'OPENAI_API_KEY': ' synthetic\nvalue\n'})
        for profile in ['default-flow', 'alexia', 'centinela', 'cultureto', 'eurix', 'techie']:
            profile_home = Path(self.tmp.name) / 'profiles' / profile
            self.assertEqual(source.fetch(cfg, profile_home).secrets,
                             {'OPENAI_API_KEY': ' synthetic\nvalue\n'})
        # A provider-key file is NEVER accepted as the dedicated shared inbox.
        private = techie / 'private' / 'providers.dpapi'
        store.write_store(private, {'PROVIDER_KEY': 'synthetic-private'})
        self.assertEqual(source.fetch(dict(cfg, file=str(private)), alexia).secrets, {})
        for malformed in [None, {}, [], {'file': 'relative.dpapi'}]:
            result = source.fetch(malformed, alexia)
            self.assertEqual(result.secrets, {})
            self.assertTrue(result.error)
        class Context:
            def register_secret_source(self, registered):
                self.registered = registered
        ctx = Context()
        source_module.register(ctx)
        self.assertIsInstance(ctx.registered, source_module.SharedInboxSource)

    def test_refuses_existing_non_inbox_vault_and_exposes_only_receipt_metadata(self):
        m = self.module()
        from hermes_shared_inbox import dpapi_store as store
        store.write_store(self.vault, {'PRIVATE_PROVIDER': 'synthetic-private'})
        message = self.message()
        delivery = m.decode_message(message, self.key, self.now)
        before = self.vault.read_bytes()
        with self.assertRaises(m.StoreIntegrityError):
            m.Vault(self.vault).commit(message, delivery, self.now)
        self.assertEqual(before, self.vault.read_bytes())
        self.vault.unlink()
        vault = m.Vault(self.vault)
        vault.commit(message, delivery, self.now)
        self.assertTrue(hasattr(vault, 'receipt'), 'metadata receipt API is missing')
        receipt = vault.receipt('a'*32)
        self.assertEqual(receipt, {'id': 'a'*32, 'names': ['OPENAI_API_KEY'], 'status': 'stored',
                                   'revision': 'a'*32, 'expires_at': message['expires_at']})
        self.assertNotIn('value', json.dumps(receipt))
        self.assertIsNone(vault.receipt('b'*32))

    def test_worker_acknowledges_completed_write_even_when_expiry_crosses(self):
        m = self.module()
        message = self.message()
        current = [self.now]
        class Transport:
            acks = []
            def pull(self):
                return [message]
            def ack(self, mid):
                self.acks.append(mid)
        class SlowVault:
            def commit(self, message, delivery, now):
                current[0] = now + timedelta(minutes=16)
                return 'stored'
        transport = Transport()
        worker = m.Worker(transport, SlowVault(), self.key, clock=lambda: current[0])
        self.assertEqual(worker.poll(), ['stored_acknowledged'])
        self.assertEqual(transport.acks, [message['id']])

    def test_refuses_nondedicated_directory_before_acl_or_vault_write(self):
        m = self.module()
        from unittest.mock import patch
        from hermes_shared_inbox import dpapi_store as store
        self.vault.parent.mkdir()
        marker = self.vault.parent / 'unrelated.txt'
        marker.write_bytes(b'synthetic-nonsecret-metadata')
        message = self.message()
        delivery = m.decode_message(message, self.key, self.now)
        with patch.object(store, 'edit_store', side_effect=AssertionError('must not change directory ACL')):
            with self.assertRaises(m.StoreIntegrityError):
                m.Vault(self.vault).commit(message, delivery, self.now)
        self.assertFalse(self.vault.exists())

    def test_actual_hermes_orchestrator_composes_existing_private_and_new_shared_source(self):
        # Integration characterization: real current registry, isolated cfg/env/paths.
        m = self.module()
        from hermes_shared_inbox import SharedInboxSource
        from hermes_shared_inbox import dpapi_store as store
        try:
            from hermes_dpapi_secrets.source import DpapiSecretsSource
        except ImportError:
            self.skipTest('optional installed private-source adapter; core shared source is tested independently')
        from agent.secret_sources import registry
        from hermes_constants import hermes_home_key
        home = Path(self.tmp.name) / 'profiles' / 'alexia'
        private = home / 'private' / 'providers.dpapi'
        store.write_store(private, {'LOCAL_ONLY': 'synthetic-private'})
        message = self.message()
        m.Vault(self.vault).commit(message, m.decode_message(message, self.key, self.now), self.now)
        scope = hermes_home_key(home)
        private_source, shared_source = DpapiSecretsSource(), SharedInboxSource()
        self.assertTrue(registry.register_source(private_source, scope=scope))
        self.assertTrue(registry.register_source(shared_source, scope=scope))
        self.addCleanup(lambda: registry.restore_registration('dpapi', private_source, None, scope=scope))
        self.addCleanup(lambda: registry.restore_registration('shared_inbox', shared_source, None, scope=scope))
        cfg = {'profile_alias': False, 'sources': ['dpapi', 'shared_inbox'],
               'dpapi': {'enabled': True, 'file': str(private), 'map': {'SYNTHETIC_PRIVATE_TOKEN': 'LOCAL_ONLY'}},
               'shared_inbox': {'enabled': True, 'file': str(self.vault)}}
        env = {}
        result = registry.apply_all(cfg, home, environ=env)
        self.assertEqual(env, {'SYNTHETIC_PRIVATE_TOKEN': 'synthetic-private', 'OPENAI_API_KEY': ' synthetic\nvalue\n'})
        self.assertEqual(result.provenance['SYNTHETIC_PRIVATE_TOKEN'].source, 'dpapi')
        self.assertEqual(result.provenance['OPENAI_API_KEY'].source, 'shared_inbox')
        self.assertEqual(cfg['dpapi']['file'], str(private))
        self.assertEqual(store.read_store(private), {'LOCAL_ONLY': 'synthetic-private'})
        self.assertNotIn('SYNTHETIC_SHARED_TOKEN', os.environ)


if __name__ == '__main__':
    unittest.main()
