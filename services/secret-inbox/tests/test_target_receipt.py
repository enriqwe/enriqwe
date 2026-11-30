import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from cryptography.hazmat.primitives.asymmetric import rsa,padding
from cryptography.hazmat.primitives import hashes
import secret_inbox_receiver as r
from hermes_shared_inbox import dpapi_store as store

class TargetReceiptTests(unittest.TestCase):
    def test_isolated_receipt_proves_actual_readback_without_opening_vault(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            root=Path(tmp); mid='a'*32; marker='TEST-NOSECRET-EXACT'
            key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
            now=datetime.now(timezone.utc)
            plain=json.dumps({'text':marker}).encode()
            message={'id':mid,'created_at':now.isoformat(),'expires_at':(now+timedelta(minutes=15)).isoformat(),'chunks':[base64.b64encode(key.public_key().encrypt(plain,padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=None))).decode()]}
            receipt_dir=root/'receipts'
            vault=r.Vault(root/'vault'/'shared.dpapi',receipt_dir=receipt_dir)
            delivery=r.decode_message(message,key,now)
            self.assertEqual(vault.commit(message,delivery,now),'stored')
            self.assertNotIn(marker.encode(),(receipt_dir/(mid+'.dpapi')).read_bytes())
            original=store.read_store
            accessed=[]
            def only_receipt(path):
                self.assertEqual(Path(path),receipt_dir/(mid+'.dpapi'))
                accessed.append(path); return original(path)
            with patch.object(store,'read_store',side_effect=only_receipt):
                receipt=r.verify_target_receipt(receipt_dir,mid,marker)
                self.assertEqual(receipt,{'id':mid,'status':'stored','marker_verified':True})
                with self.assertRaises(r.Rejected): r.verify_target_receipt(receipt_dir,mid,'wrong')
            self.assertEqual(len(accessed),2)
            self.assertNotIn(marker,json.dumps(receipt))

    def test_receipt_directory_refuses_mixed_use_before_any_vault_write(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            root=Path(tmp); receipts=root/'receipts'; receipts.mkdir()
            (receipts/'unrelated.txt').write_text('synthetic')
            with self.assertRaises(r.Rejected):
                r.Vault(root/'vault'/'shared.dpapi',receipt_dir=receipts)
            self.assertFalse((root/'vault').exists())

    def test_receipt_write_failure_prevents_ack_and_replay_recovers(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            root=Path(tmp); mid='b'*32; now=datetime.now(timezone.utc)
            key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
            plain=json.dumps({'text':'TEST-RECEIPT-RECOVERY'}).encode()
            message={'id':mid,'created_at':now.isoformat(),'expires_at':(now+timedelta(minutes=15)).isoformat(),'chunks':[base64.b64encode(key.public_key().encrypt(plain,padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=None))).decode()]}
            class Transport:
                acks=[]
                def pull(self,**kwargs): return [message]
                def ack(self,id): self.acks.append(id)
            transport=Transport()
            vault=r.Vault(root/'vault'/'shared.dpapi',receipt_dir=root/'receipts')
            original=store.write_store
            with patch.object(store,'write_store',side_effect=OSError('synthetic')):
                self.assertEqual(r.Worker(transport,vault,key).poll(message_id=mid),['write_failed'])
            self.assertEqual(transport.acks,[])
            self.assertEqual(r.Worker(transport,vault,key).poll(message_id=mid),['duplicate_acknowledged'])
            self.assertEqual(r.verify_target_receipt(root/'receipts',mid,'TEST-RECEIPT-RECOVERY')['marker_verified'],True)
