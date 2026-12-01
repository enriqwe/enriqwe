"""Synthetic profile policy tests; the OS keychain is never accessed."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from profile_login_vault import ProfileLoginVault
from agent import vault_keychain as kc
from agent.vault_store import VaultError


class ProfilePolicyTests(unittest.TestCase):
    def test_missing_owned_keychain_reference_fails_closed_without_replacement(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            home = Path(tmp)/'techie'; home.mkdir()
            (home/'config.yaml').write_text('vault: {key_storage: keychain}', encoding='utf-8')
            native = ProfileLoginVault(home)
            native._base.mkdir()
            kc.write_ref(native._keyref_path, kc.new_ref(native._base))
            with patch.object(kc, 'load_key', return_value=None), patch.object(kc, 'store_key') as store:
                with self.assertRaises(VaultError):
                    native._key()
                store.assert_not_called()
            self.assertFalse(native._key_path.exists())

    def test_explicit_config_rejects_missing_invalid_and_duplicate_policy(self):
        cases = [None, '', 'vault: {}', 'vault: {key_storage: auto}',
                 'vault: {key_storage: file, key_storage: keychain}',
                 'vault: {key_storage: "${OTHER_POLICY}"}']
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            home = Path(tmp)/'techie'; home.mkdir()
            for text in cases:
                if text is not None:
                    (home/'config.yaml').write_text(text, encoding='utf-8')
                with self.assertRaises(VaultError): ProfileLoginVault(home)
                self.assertFalse((home/'vault').exists())

    def test_keychain_unavailable_never_falls_back_to_file(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            home = Path(tmp)/'techie'; home.mkdir()
            (home/'config.yaml').write_text('vault: {key_storage: keychain}', encoding='utf-8')
            native = ProfileLoginVault(home)
            with patch.object(kc, 'store_key', side_effect=kc.KeychainUnavailable('synthetic')):
                with self.assertRaises(kc.KeychainUnavailable): native._key()
            self.assertFalse(native._key_path.exists())

    def test_foreign_reference_and_conflicting_file_are_refused_before_keychain_access(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            home = Path(tmp)/'techie'; home.mkdir()
            (home/'config.yaml').write_text('vault: {key_storage: keychain}', encoding='utf-8')
            native = ProfileLoginVault(home); native._base.mkdir()
            kc.write_ref(native._keyref_path, kc.new_ref(Path(tmp)/'other'/'vault'))
            with patch.object(kc, 'load_key') as load, patch.object(kc, 'store_key') as store:
                with self.assertRaises(VaultError): native._key()
                native._keyref_path.unlink()
                native._key_path.write_bytes(b'synthetic-not-a-key')
                with self.assertRaises(VaultError): native._key()
                load.assert_not_called(); store.assert_not_called()
