"""All payloads here are generated synthetic data, never real credentials."""
import base64
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from cryptography.hazmat.primitives.asymmetric import rsa, padding
from cryptography.hazmat.primitives import hashes
import secret_inbox_receiver as r
from hermes_shared_inbox import dpapi_store as store, SharedInboxSource

class FreeTextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']); self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'shared'/'inbox.dpapi'
        self.now=datetime.now(timezone.utc)
    def message(self,text,mid='a'*32):
        raw=json.dumps({'text':text},ensure_ascii=False).encode()
        chunks=[base64.b64encode(self.key.public_key().encrypt(raw[i:i+190],padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=None))).decode() for i in range(0,len(raw),190)]
        return dict(id=mid,created_at=self.now.isoformat(),expires_at=(self.now+timedelta(minutes=15)).isoformat(),chunks=chunks)
    def test_bare_text_fallback_preserves_every_byte_and_local_receipt_name(self):
        text='  synthetic opaque café\r\n雪\n '
        msg=self.message(text)
        delivery=r.decode_message(msg,self.key,now=self.now)
        self.assertEqual(delivery.entries,{'INBOX_'+msg['id'].upper():text})
        vault=r.Vault(self.path)
        self.assertEqual(vault.commit(msg,delivery,self.now),'stored')
        self.assertEqual(vault.receipt(msg['id'])['names'],list(delivery.entries))
        self.assertNotIn(text,json.dumps(vault.receipt(msg['id'])))
    def test_json_env_and_known_labels_extract_locally_without_trimming_values(self):
        cases=[('{"OPENAI_API_KEY":"  synthetic\\r\\n雪 "}',{'OPENAI_API_KEY':'  synthetic\r\n雪 '}),
               ('GITHUB_TOKEN= synthetic  \r\nTELEGRAM_BOT_TOKEN:other\n',{'GITHUB_TOKEN':' synthetic  ','TELEGRAM_BOT_TOKEN':'other'}),
               ('Telegram Bot Token:synthetic-token',{'TELEGRAM_BOT_TOKEN':'synthetic-token'})]
        for text,expected in cases:
            self.assertEqual(r.decode_message(self.message(text),self.key,now=self.now).entries,expected)
    def test_multiple_entries_commit_atomically_and_reject_duplicate_or_invalid_names(self):
        msg=self.message('GITHUB_TOKEN=one\nTELEGRAM_BOT_TOKEN=two')
        vault=r.Vault(self.path)
        delivery=r.decode_message(msg,self.key,now=self.now)
        self.assertEqual(vault.commit(msg,delivery,self.now),'stored')
        before=self.path.read_bytes()
        conflict=self.message('ANTHROPIC_API_KEY=new\nTELEGRAM_BOT_TOKEN=conflict',mid='b'*32)
        with self.assertRaises(r.Conflict): vault.commit(conflict,r.decode_message(conflict,self.key,now=self.now),self.now)
        self.assertEqual(self.path.read_bytes(),before)
        for text in ['GITHUB_TOKEN=one\nGITHUB_TOKEN=two','{"GITHUB_TOKEN":"one","GITHUB_TOKEN":"two"}',
                     'PATH=unsafe','{"SECRET_INBOX_PRIVATE_KEY":"synthetic"}','{"OPENAI_API_KEY":42}',
                     '{"OPENAI_API_KEY":', 'OPENAI_API_KEY=']:
            with self.subTest(length=len(text)),self.assertRaises(r.Rejected): r.decode_message(self.message(text),self.key,now=self.now)
    def test_invalid_extracted_unicode_is_rejected_before_vault(self):
        text='{"OPENAI_API_KEY":"\\ud800"}'
        with self.assertRaises(r.Rejected):
            r.decode_message(self.message(text),self.key,now=self.now)

    def test_ambiguous_urls_fall_back_and_unicode_separators_are_not_normalized(self):
        for text in ['https://synthetic.example/token', 'some arbitrary prose: synthetic', 'GITHUB_TOKEN=one\u2028TELEGRAM_BOT_TOKEN=two']:
            delivery=r.decode_message(self.message(text),self.key,now=self.now)
            if text.startswith('GITHUB_TOKEN='):
                self.assertEqual(delivery.entries,{'GITHUB_TOKEN':'one\u2028TELEGRAM_BOT_TOKEN=two'})
            else:
                self.assertEqual(delivery.entries,{'INBOX_'+'A'*32:text})

    def test_readback_checks_actual_values_before_any_ack(self):
        from unittest.mock import patch
        msg=self.message('GITHUB_TOKEN=one\nTELEGRAM_BOT_TOKEN=two')
        vault=r.Vault(self.path)
        real=store.read_store
        def corrupt_read(path):
            values=real(path)
            values['TELEGRAM_BOT_TOKEN']='synthetic-corrupt-readback'
            return values
        class Transport:
            acks=[]
            def pull(self): return [msg]
            def ack(self,mid): self.acks.append(mid)
        transport=Transport()
        with patch.object(store,'read_store',side_effect=corrupt_read):
            outcomes=r.Worker(transport,vault,self.key,clock=lambda:self.now).poll()
        self.assertEqual(outcomes,['store_integrity_failed'])
        self.assertEqual(transport.acks,[])

    def test_all_six_bulk_profiles_preserve_existing_private_stores(self):
        msg=self.message('HF_TOKEN=synthetic-shared')
        r.Vault(self.path).commit(msg,r.decode_message(msg,self.key,now=self.now),self.now)
        for profile in ['default','alexia','centinela','cultureto','eurix','techie']:
            home=Path(self.tmp.name)/profile
            private=home/'private'/'existing.dpapi'; store.write_store(private,{'EXISTING_PROVIDER':'synthetic-private'})
            before=private.read_bytes()
            cfg={'dpapi':{'enabled':True,'file':str(private)},'shared_inbox':{'enabled':True,'file':str(self.path)}}
            result=SharedInboxSource().fetch(cfg['shared_inbox'],home)
            self.assertEqual(result.secrets,{'HF_TOKEN':'synthetic-shared'})
            self.assertEqual(private.read_bytes(),before)
            self.assertEqual(cfg['dpapi']['file'],str(private))
