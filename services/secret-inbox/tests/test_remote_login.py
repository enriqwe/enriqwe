"""Synthetic-only remote login ingress; no live profile or vault is opened."""
import base64
import json
import os
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, Mock
from cryptography.hazmat.primitives.asymmetric import rsa, padding
from cryptography.hazmat.primitives import hashes
import secret_inbox_receiver as r


class RemoteLoginTests(unittest.TestCase):
    def message(self, payload, mid='c'*32):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = datetime.now(timezone.utc)
        plain = json.dumps({'text': json.dumps(payload)}).encode()
        chunks = [base64.b64encode(key.public_key().encrypt(plain[i:i+190], padding.OAEP(
            mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))).decode()
            for i in range(0, len(plain), 190)]
        return {'id': mid, 'created_at': now.isoformat(),
                'expires_at': (now+timedelta(minutes=15)).isoformat(), 'chunks': chunks}, key, now

    def payload(self):
        return {'version': 1, 'kind': 'login', 'origin': 'https://enriqwe.es',
                'identifier_type': 'username', 'identifier': 'synthetic-only',
                'password': ' TEST-ONLY-REMOTE-NO-CREDENTIAL á🔒\t '}

    def test_encrypted_login_reaches_native_vault_and_exact_id_receipt(self):
        from agent.vault_store import VaultStore
        from browser_login_inbox import BrowserLoginVault
        from hermes_shared_inbox import dpapi_store
        payload = self.payload()
        message, key, now = self.message(payload)
        delivery = r.decode_message(message, key, now)
        self.assertEqual(delivery.kind, 'login')
        self.assertNotIn(payload['password'], repr(delivery))
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            root = Path(tmp)
            native = VaultStore(root/'native')
            target = BrowserLoginVault(native, root/'receipts')
            with patch('agent.vault_store.configured_key_storage', return_value='file'):
                self.assertEqual(target.commit(message, delivery, now), 'stored')
                receipt = target.receipt(message['id'])
                assert receipt is not None
                self.assertEqual(receipt['status'], 'stored')
                meta = native.get_meta(receipt['handle'])
                self.assertIsNotNone(meta)
                assert meta is not None
                self.assertEqual(meta.origin, 'https://enriqwe.es')
                self.assertEqual(native.resolve_secret(meta.id)['password'], payload['password'])
                self.assertEqual(target.commit(message, delivery, now), 'duplicate')
                self.assertEqual(len(native.list_items()), 1)
            self.assertNotIn(payload['password'].encode(), (root/'native'/'vault.json.enc').read_bytes())
            self.assertNotIn(payload['password'].encode(), (root/'receipts'/(message['id']+'.dpapi')).read_bytes())
            self.assertNotIn(payload['password'], json.dumps(receipt))
            original = dpapi_store.read_store
            accessed = []
            def scoped(path):
                self.assertEqual(Path(path), root/'receipts'/(message['id']+'.dpapi'))
                accessed.append(path)
                return original(path)
            with patch.object(dpapi_store, 'read_store', side_effect=scoped):
                self.assertEqual(target.receipt(message['id']), receipt)
            self.assertEqual(len(accessed), 1)

    def test_wrong_origin_and_ambiguous_payloads_are_rejected_before_storage(self):
        payload = self.payload()
        for origin in ('http://enriqwe.es', 'https://www.enriqwe.es',
                       'https://enriqwe.es.evil.test', 'https://enriqwe.es:444',
                       'https://enriqwe.es/login', 'https://user@enriqwe.es'):
            with self.subTest(origin=origin):
                message, key, now = self.message({**payload, 'origin': origin})
                with self.assertRaises(r.Rejected):
                    r.decode_message(message, key, now)
        for change in ({'version': True}, {'identifier': ' padded '}, {'password': ''},
                       {'extra': 'not permitted'}, {'identifier_type': 'unknown'}):
            with self.subTest(change=tuple(change)):
                message, key, now = self.message({**payload, **change})
                with self.assertRaises(r.Rejected):
                    r.decode_message(message, key, now)
        text = json.dumps(payload)[:-1] + ',"password":"duplicate"}'
        with self.assertRaises(r.Rejected):
            r.extract_text(text, 'c'*32)

    def test_uncertain_native_write_is_not_retried_or_acknowledged_and_logs_are_constant(self):
        from browser_login_inbox import BrowserLoginVault, DeliveryRouter
        from agent.vault_store import VaultStore
        message, key, now = self.message(self.payload())
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            root = Path(tmp)
            native = VaultStore(root/'native')
            target = BrowserLoginVault(native, root/'receipts')
            class Transport:
                def pull(self, **kw): return [message]
                def ack(self, mid): raise AssertionError('must not ACK')
            environment = Mock()
            worker = r.Worker(Transport(), DeliveryRouter(environment, target), key)
            logs = []
            with patch.object(native, 'add_item', side_effect=ValueError(self.payload()['password'])) as add:
                self.assertEqual(r.run(worker, once=True, message_id=message['id'], emit=logs.append), 1)
                self.assertEqual(r.run(worker, once=True, message_id=message['id'], emit=logs.append), 1)
                self.assertEqual(add.call_count, 1)
            self.assertEqual(target.receipt(message['id'])['status'], 'uncertain')
            self.assertEqual(logs, ['write_failed', 'write_failed'])
            environment.commit.assert_not_called()

    def test_status_cli_validates_id_before_any_receipt_directory_access(self):
        import browser_login_inbox as b
        import contextlib
        import io
        with patch.object(b, 'BrowserLoginVault') as vault, patch.object(b, 'reject_reparse') as paths:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(b.main(['--profile-home', 'C:/synthetic/techie', '--message-id', '../bad']), 2)
            vault.assert_not_called()
            paths.assert_not_called()

    def test_status_cli_reads_only_one_receipt_without_loading_native_or_transport(self):
        import browser_login_inbox as b
        import contextlib
        import io
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            home = Path(tmp)/'techie'; home.mkdir()
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = b.main(['--profile-home', str(home), '--message-id', 'a'*32])
            self.assertEqual(result, 1)
            self.assertEqual(json.loads(output.getvalue()), {'id': 'a'*32, 'status': 'not_found'})
            self.assertFalse((home/'vault').exists())

    def test_loader_wires_opt_in_native_vault_under_the_explicit_techie_home(self):
        import argparse
        from browser_login_inbox import DeliveryRouter
        # Only dependencies are mocked here: load_worker must wire the real router
        # without reading any actual transport credentials or any vault.
        from cryptography.hazmat.primitives import serialization
        import hashlib
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
        pin = hashlib.sha256(key.public_key().public_bytes(serialization.Encoding.DER,
                            serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            root = Path(tmp); home = root/'techie'; (home/'transport').mkdir(parents=True)
            (home/'transport'/'credentials.dpapi').touch()
            args = argparse.Namespace(profile_home=str(home), credentials='transport/credentials.dpapi',
                vault=str(root/'environment'/'shared.dpapi'), public_key_sha256=pin,
                receipt_dir=None, enable_browser_logins=True)
            (home/'config.yaml').write_text('vault:\n  key_storage: keychain\n', encoding='utf-8')
            with patch.dict(os.environ, {'HERMES_HOME': str(root/'other-profile')}), patch('hermes_shared_inbox.dpapi_store.read_store', return_value={
                    'SECRET_INBOX_PRIVATE_KEY': pem, 'SECRET_INBOX_RECEIVER_TOKEN': 'synthetic-'+'x'*40}):
                worker = r.load_worker(args)
            self.assertIsInstance(worker.vault, DeliveryRouter)
            self.assertEqual(worker.vault.login_vault.native._base, home/'vault')
            self.assertEqual(worker.vault.login_vault.receipt_dir, home/'browser-login-inbox'/'receipts')
            native = worker.vault.login_vault.native
            from agent import vault_keychain as kc
            keys = {}
            def store(ref, key):
                self.assertEqual(ref['vault_dir'], str((home/'vault').resolve()))
                keys[ref['account']] = key
            with patch('agent.vault_store.configured_key_storage', side_effect=AssertionError('inherited config forbidden')), patch.object(kc, 'store_key', side_effect=store), patch.object(kc, 'load_key', side_effect=lambda ref: keys[ref['account']]):
                handle = native.add_item('login', 'synthetic', {'identifier_type': 'username', 'identifier': 'synthetic', 'password': 'synthetic-only'}, origin='https://enriqwe.es')
                self.assertEqual(native.resolve_secret(handle.id), {'password': 'synthetic-only'})
            self.assertFalse((home/'vault'/'vault.key').exists())
            self.assertFalse((root/'other-profile').exists())
