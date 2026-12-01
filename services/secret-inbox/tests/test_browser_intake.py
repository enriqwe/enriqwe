import json
import os
from pathlib import Path
import subprocess
import unittest

ROOT=Path(__file__).resolve().parents[1]
class BrowserTests(unittest.TestCase):
    def test_structured_login_encrypts_validated_envelope_without_plaintext_or_false_success(self):
        result=subprocess.run(['node',str(ROOT/'tests'/'browser_login_form.cjs'),str(ROOT/'inbox_static'/'intake.js')],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(json.loads(result.stdout), {'cases':21,'noPlaintext':True})

    def test_browser_post_enqueue_failures_preserve_receipt_and_input_until_terminal(self):
        result=subprocess.run(['node',str(ROOT/'tests'/'browser_receipts.cjs'),str(ROOT/'inbox_static'/'intake.js')],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(json.loads(result.stdout),{'cases':19,'receiptRetained':True,'inputRetainedUntilTerminal':True,'noPlaintextSinks':True})

    def test_browser_encrypts_legacy_text_and_waits_for_stored_receipt(self):
        js=ROOT/'inbox_static'/'intake.js'
        self.assertTrue(js.is_file(),'free-text browser client missing')
        result=subprocess.run(['node',str(ROOT/'tests'/'browser_intake.cjs'),str(js)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(json.loads(result.stdout),{'wire':'text','queuedBeforeStored':True,'noSecretOrNameInRequests':True})
