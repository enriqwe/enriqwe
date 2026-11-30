from pathlib import Path
import unittest
ROOT=Path(__file__).resolve().parents[1]
class ReleaseRecipeTests(unittest.TestCase):
    def test_only_web_module_is_copied_and_runtime_configuration_is_inherited(self):
        source=(ROOT/'Dockerfile').read_text()
        lines=[line for line in source.splitlines() if line and not line.startswith('#')]
        self.assertEqual([line.split()[0] for line in lines],['FROM','RUN','COPY'])
        self.assertIn('@sha256:c0271e426b9284dc774eef406a96ee7f8ba15db66b22aa1f74c0d0fc29992813',lines[0])
        self.assertIn('c53458df94e556374edb7fbd18543cf4d15b9e24861f3ba6c5d67469ecaab033',lines[1])
        self.assertIn('de246c48a628c274a48f2e0024f2fbaf38b1e00a956e35b2f13416a75b9a738a',lines[1])
        self.assertEqual(lines[2],'COPY secret_inbox_web.py /home/flow/.openclaw/workspace/enriqwe/secret_inbox_web.py')
    def test_context_is_deny_all_and_excludes_keys_credentials_and_receiver(self):
        lines=(ROOT/'Dockerfile.dockerignore').read_text().splitlines()
        self.assertEqual(lines,['**','!secret_inbox_web.py','!Dockerfile','!Dockerfile.dockerignore'])
