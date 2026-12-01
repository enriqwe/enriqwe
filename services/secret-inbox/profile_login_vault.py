"""Receiver-local binding of native key policy to an explicit profile.

The pinned native API accepts a vault path, but its key-policy lookup is global.
Keep its encryption/locking/item API; override only key acquisition. Never mutate
process configuration, consult inherited HERMES_HOME, or fall back from keychain.
"""
from agent.vault_store import VaultStore, VaultError
from agent import vault_keychain as kc
from cryptography.fernet import Fernet
from ruamel.yaml import YAML
from hermes_shared_inbox._vault_lock import reject_reparse


class ProfileLoginVault(VaultStore):
    def __init__(self, home):
        config_path = home / 'config.yaml'
        reject_reparse(config_path)
        try:
            config = YAML(typ='safe').load(config_path.read_text(encoding='utf-8-sig'))
            mode = config['vault']['key_storage']
            if mode not in ('file', 'keychain'):
                raise ValueError()
        except Exception:
            raise VaultError('explicit_profile_key_policy_required') from None
        self._profile_key_storage = mode
        super().__init__(home / 'vault')

    def _key(self):
        for path in (self._key_path, self._keyref_path):
            reject_reparse(path)
        ref = kc.read_ref(self._keyref_path)
        if ref is not None and not kc.owns(ref, self._base):
            raise VaultError('foreign_profile_key_reference')
        if (self._profile_key_storage == 'keychain' and self._key_path.exists()
                or self._profile_key_storage == 'file' and ref is not None):
            raise VaultError('profile_key_policy_conflict')
        if ref is not None:
            key = kc.load_key(ref)
            if not key:
                raise VaultError('profile_keychain_key_missing')
            return key
        return super()._key()

    def _create_key(self):
        key = Fernet.generate_key()
        if self._profile_key_storage == 'keychain':
            ref = kc.new_ref(self._base)
            # Native store_key verifies readback; failure propagates, no file fallback.
            kc.store_key(ref, key)
            kc.save_new_ref(self._keyref_path, ref)
        else:
            self._write_key_file(key)
        return key
