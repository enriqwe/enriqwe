from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
DESTINATION = '/home/flow/.openclaw/workspace/enriqwe/'
WEB_FILES = (
    'secret_inbox_web.py',
    'templates/secret_inbox.html',
    'inbox_static/intake.css',
    'inbox_static/intake.js',
)


class ReleaseRecipeTests(unittest.TestCase):
    def test_only_web_module_and_form_assets_are_copied_with_inherited_runtime(self):
        lines = [line for line in (ROOT / 'Dockerfile').read_text().splitlines()
                 if line and not line.startswith('#')]
        self.assertEqual([line.split()[0] for line in lines],
                         ['FROM', 'RUN', 'COPY', 'COPY', 'COPY', 'COPY'])
        self.assertEqual(lines[0], 'FROM registry.fly.io/enriqwe-hub@sha256:'
                         'c0271e426b9284dc774eef406a96ee7f8ba15db66b22aa1f74c0d0fc29992813')
        self.assertIn('c53458df94e556374edb7fbd18543cf4d15b9e24861f3ba6c5d67469ecaab033', lines[1])
        self.assertIn('de246c48a628c274a48f2e0024f2fbaf38b1e00a956e35b2f13416a75b9a738a', lines[1])
        self.assertEqual(lines[2:], [f'COPY {name} {DESTINATION}{name}'
                                     for name in WEB_FILES])

    def test_context_is_deny_all_with_only_exact_web_files_and_parent_directories(self):
        lines = (ROOT / 'Dockerfile.dockerignore').read_text().splitlines()
        self.assertEqual(lines, [
            '**',
            '!secret_inbox_web.py',
            '!templates/',
            'templates/**',
            '!templates/secret_inbox.html',
            '!inbox_static/',
            'inbox_static/**',
            '!inbox_static/intake.css',
            '!inbox_static/intake.js',
            '!Dockerfile',
            '!Dockerfile.dockerignore',
        ])

    def test_allowlisted_web_sources_exist_and_template_references_packaged_assets(self):
        for name in WEB_FILES:
            with self.subTest(source=name):
                source = ROOT / name
                self.assertTrue(source.is_file(), f'Missing build source: {name}')
                self.assertGreater(source.stat().st_size, 0)
        template = (ROOT / 'templates/secret_inbox.html').read_text(encoding='utf-8')
        self.assertIn('href="/secret-inbox-assets/intake.css"', template)
        self.assertIn('src="/secret-inbox-assets/intake.js"', template)
