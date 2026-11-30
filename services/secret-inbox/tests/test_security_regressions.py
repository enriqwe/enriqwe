"""Synthetic regression cases for reviewed shared-inbox defects."""
import unittest
import secret_inbox_receiver as r
from hermes_shared_inbox.names import valid_name

class BoundsTests(unittest.TestCase):
    def test_bulk_fetch_rejects_entire_oversized_store_before_startup_injection(self):
        import hashlib, json, os, tempfile
        from pathlib import Path
        from hermes_shared_inbox import SharedInboxSource, JOURNAL, dpapi_store as store
        from agent.secret_sources import registry
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            path=Path(tmp)/'shared'/'inbox.dpapi'
            cases=[{'OPENAI_API_KEY':'ok','GITHUB_TOKEN':'x'*4097},
                   {name:'x'*4096 for name in ['OPENAI_API_KEY', 'GITHUB_TOKEN', 'HF_TOKEN', 'NPM_TOKEN']},
                   {'OPENAI_API_KEY':'ok','NODE_OPTIONS':'synthetic'},
                   *({'OPENAI_API_KEY':'ok', name:'synthetic'} for name in
                     ['OPENAI_BASE_URL', 'ANTHROPIC_BASE_URL', 'AZURE_OPENAI_ENDPOINT',
                      'HF_ENDPOINT', 'DATABASE_URL', 'KEY', 'ARBITRARY_SETTING',
                      'PIP_INDEX_URL', 'AWS_CONFIG_FILE', 'DOCKER_HOST',
                      'KUBECONFIG', 'CARGO_TARGET_TEST_RUNNER',
                      'HF_HUB_DISABLE_IMPLICIT_TOKEN', 'CUSTOM_ENABLE_AUTH_TOKEN',
                      'CUSTOM_USE_PROVIDER_API_KEY'])]
            registry.register_source(SharedInboxSource(), scope=str(Path(tmp)/'techie'))
            try:
                for values in cases:
                    journal={'receipts':{},'entries':{n:{'value_digest':hashlib.sha256(v.encode()).hexdigest()} for n,v in values.items()}}
                    store.write_store(path,{**values,JOURNAL:json.dumps(journal)})
                    result=SharedInboxSource().fetch({'file':str(path)},Path(tmp)/'techie')
                    self.assertEqual(result.secrets,{})
                    env={'EXISTING_TOKEN':'private'}
                    registry.apply_all({'sources':['shared_inbox'],'shared_inbox':{'enabled':True,'file':str(path)}},Path(tmp)/'techie',environ=env)
                    self.assertEqual(env,{'EXISTING_TOKEN':'private'})
            finally:
                registry._SCOPED_SOURCES.pop(registry.normalize_scope(str(Path(tmp)/'techie')), None)

    def test_projected_vault_limit_rejects_accumulation_before_write(self):
        import os, tempfile
        from pathlib import Path
        from datetime import datetime, timedelta, timezone
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            path=Path(tmp)/'shared'/'inbox.dpapi'
            vault=r.Vault(path)
            now=datetime.now(timezone.utc)
            for i in range(3):
                msg={'id':str(i)*32,'expires_at':(now+timedelta(minutes=15)).isoformat()}
                vault.commit(msg,r.Delivery(['OPENAI_API_KEY', 'GITHUB_TOKEN', 'HF_TOKEN'][i],'x'*4096),now)
            before=path.read_bytes()
            msg={'id':'f'*32,'expires_at':(now+timedelta(minutes=15)).isoformat()}
            with self.assertRaises(r.Rejected):
                vault.commit(msg,r.Delivery('NPM_TOKEN','x'*4096),now)
            self.assertEqual(path.read_bytes(),before)
            with self.assertRaises(r.Rejected):
                vault.commit(msg,r.Delivery('NPM_TOKEN','x'*4097),now)
            self.assertEqual(path.read_bytes(),before)

    def test_individual_values_use_utf16_units_before_delivery(self):
        for value in ['x'*4097, '\U0001f512'*2049]:
            with self.subTest(units=len(value.encode('utf-16-le'))//2):
                with self.assertRaises(r.Rejected):
                    r.extract_text('OPENAI_API_KEY='+value, 'a'*32)
        self.assertEqual(r.extract_text('OPENAI_API_KEY='+'x'*4096,'a'*32).value,'x'*4096)

class NameSecurityTests(unittest.TestCase):
    def test_configuration_markers_override_credential_suffixes_in_both_formats(self):
        import json
        names = ['HF_HUB_DISABLE_IMPLICIT_TOKEN', 'CUSTOM_ENABLE_AUTH_TOKEN',
                 'CUSTOM_ENABLED_TOKEN', 'CUSTOM_DISABLED_SECRET',
                 'CUSTOM_USE_PROVIDER_API_KEY', 'CUSTOM_CONFIG_CLIENT_SECRET',
                 'CUSTOM_CONFIGURATION_TOKEN', 'CUSTOM_SELECT_TOKEN',
                 'CUSTOM_SELECTOR_API_KEY', 'CUSTOM_TOKEN_FILE_SECRET',
                 'CUSTOM_PATH_API_KEY', 'CUSTOM_DIR_TOKEN', 'CUSTOM_DIRECTORY_SECRET',
                 'CUSTOM_URL_TOKEN', 'CUSTOM_URI_SECRET', 'CUSTOM_ENDPOINT_API_KEY',
                 'CUSTOM_HOST_TOKEN', 'CUSTOM_PORT_SECRET', 'CUSTOM_MODE_TOKEN',
                 'CUSTOM_TYPE_SECRET', 'CUSTOM_FORMAT_API_KEY', 'CUSTOM_OPTION_TOKEN',
                 'CUSTOM_OPTIONS_SECRET', 'CUSTOM_FLAG_API_KEY', 'CUSTOM_FLAGS_TOKEN',
                 'CUSTOM_IMPLICIT_TOKEN', 'ENABLE_API_KEY', 'USE_CLIENT_SECRET']
        for name in names:
            for text in [name + '=synthetic', json.dumps({name: 'synthetic'})]:
                with self.subTest(name=name, format='json' if text.startswith('{') else 'assignment'):
                    self.assertFalse(valid_name(name))
                    with self.assertRaises(r.Rejected):
                        r.extract_text(text, 'a'*32)
        # Reviewed exact credentials remain supported.
        for name in ['HF_TOKEN', 'OPENAI_API_KEY', 'GITHUB_TOKEN']:
            with self.subTest(credential=name):
                self.assertTrue(valid_name(name))
                self.assertEqual(r.extract_text(name+'=synthetic', 'a'*32).entries,
                                 {name: 'synthetic'})

    def test_provider_endpoints_and_configuration_reject_both_extraction_formats(self):
        names = ['OPENAI_BASE_URL', 'ANTHROPIC_BASE_URL', 'AZURE_OPENAI_ENDPOINT',
                 'HF_ENDPOINT', 'DATABASE_URL', 'PIP_INDEX_URL', 'AWS_CONFIG_FILE',
                 'DOCKER_HOST', 'KUBECONFIG', 'GOOGLE_APPLICATION_CREDENTIALS',
                 'AWS_ENDPOINT_URL_SERVICE_TOKEN', 'NPM_CONFIG_API_KEY']
        import json
        for name in names:
            for text in [name + '=synthetic', json.dumps({name: 'synthetic'})]:
                with self.subTest(name=name, format='json' if text.startswith('{') else 'assignment'):
                    self.assertFalse(valid_name(name))
                    with self.assertRaises(r.Rejected):
                        r.extract_text(text, 'a'*32)

    def test_only_approved_names_and_opaque_references_are_supported(self):
        import json
        supported = ['OPENAI_API_KEY', 'GITHUB_TOKEN', 'ANTHROPIC_API_KEY',
                     'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_SESSION_TOKEN',
                     'PYPI_TOKEN', 'NPM_TOKEN', 'AZURE_CLIENT_SECRET', 'GOOGLE_API_KEY',
                     'TELEGRAM_BOT_TOKEN', 'AWS_SECURITY_TOKEN', 'HF_TOKEN',
                     'SSH_PRIVATE_KEY', 'PASSWORD']
        for name in supported:
            for text in [name + '=synthetic', json.dumps({name: 'synthetic'})]:
                with self.subTest(credential=name, format='json' if text.startswith('{') else 'assignment'):
                    self.assertTrue(valid_name(name))
                    self.assertEqual(r.extract_text(text, 'a'*32).entries, {name: 'synthetic'})
        for name in ['KEY', 'API_KEY', 'TOKEN', 'ARBITRARY_SETTING', 'CUSTOM_KEY',
                     'INBOX_'+'A'*31, 'INBOX_'+'a'*32, 'INBOX_'+'G'*32,
                     'INBOX_'+'A'*33]:
            with self.subTest(noncredential=name):
                self.assertFalse(valid_name(name))
                with self.assertRaises(r.Rejected):
                    r.extract_text(json.dumps({name: 'synthetic'}), 'a'*32)
                self.assertEqual(r.extract_text(name+'=synthetic', 'a'*32).entries,
                                 {'INBOX_'+'A'*32: name+'=synthetic'})

    def test_package_cloud_container_and_toolchain_configuration_is_rejected(self):
        dangerous = [
            'PIP_INDEX_URL', 'PIP_EXTRA_INDEX_URL', 'PIP_CONFIG_FILE', 'PIP_TRUSTED_HOST',
            'UV_INDEX_URL', 'UV_CONFIG_FILE', 'UV_PYTHON', 'POETRY_REPOSITORIES_TEST_URL',
            'PDM_CONFIG_FILE', 'YARN_RC_FILENAME', 'PNPM_HOME', 'NPM_CONFIG_REGISTRY',
            'AWS_CONFIG_FILE', 'AWS_SHARED_CREDENTIALS_FILE', 'AWS_PROFILE',
            'AWS_DEFAULT_PROFILE', 'AWS_WEB_IDENTITY_TOKEN_FILE', 'AWS_ROLE_ARN',
            'AWS_ROLE_SESSION_NAME', 'AWS_ENDPOINT_URL', 'AWS_ENDPOINT_URL_S3',
            'AWS_CONTAINER_CREDENTIALS_FULL_URI', 'AWS_EC2_METADATA_SERVICE_ENDPOINT',
            'BOTO_CONFIG', 'BOTO_PATH', 'CLOUDSDK_CONFIG', 'CLOUDSDK_CORE_PROJECT',
            'GOOGLE_APPLICATION_CREDENTIALS', 'AZURE_CONFIG_DIR',
            'DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_CONFIG', 'CONTAINER_HOST',
            'CONTAINER_CONNECTION', 'CONTAINERS_CONF', 'REGISTRY_AUTH_FILE',
            'KUBECONFIG', 'KUBERNETES_MASTER', 'KUBE_EDITOR', 'HELM_PLUGINS',
            'CARGO_HOME', 'CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUNNER',
            'RUSTC', 'RUSTC_WRAPPER', 'RUSTFLAGS', 'RUSTUP_HOME',
            'GOENV', 'GOFLAGS', 'GOPROXY', 'GOTOOLCHAIN', 'GOMODCACHE',
            'CC', 'CXX', 'CPPFLAGS', 'LDFLAGS', 'CMAKE_TOOLCHAIN_FILE',
            'PKG_CONFIG_PATH', 'MAKEFLAGS', 'MAVEN_OPTS', 'GRADLE_USER_HOME',
        ]
        for name in dangerous:
            with self.subTest(name=name):
                self.assertFalse(valid_name(name))
                for text in [name + '=synthetic', '{"' + name + '":"synthetic"}']:
                    with self.assertRaises(r.Rejected):
                        r.extract_text(text, 'a'*32)
        for name in ['OPENAI_API_KEY', 'GITHUB_TOKEN', 'AWS_ACCESS_KEY_ID',
                     'AWS_SECRET_ACCESS_KEY', 'AWS_SESSION_TOKEN', 'PYPI_TOKEN',
                     'NPM_TOKEN', 'AZURE_CLIENT_SECRET', 'GOOGLE_API_KEY']:
            with self.subTest(credential=name):
                self.assertTrue(valid_name(name))
                self.assertEqual(r.extract_text(name+'=synthetic', 'a'*32).entries,
                                 {name: 'synthetic'})

    def test_execution_and_trust_environment_controls_are_never_credentials(self):
        dangerous = ['NODE_OPTIONS', 'NODE_PATH', 'BASH_ENV', 'ENV', 'SHELLOPTS',
                     'BASHOPTS', 'CDPATH', 'IFS', 'SSL_CERT_FILE', 'SSL_CERT_DIR',
                     'REQUESTS_CA_BUNDLE', 'CURL_CA_BUNDLE', 'GIT_CONFIG_COUNT',
                     'GIT_SSH_COMMAND', 'PYTHONSTARTUP', 'PERL5OPT', 'RUBYOPT',
                     'JAVA_TOOL_OPTIONS', 'JDK_JAVA_OPTIONS', '_JAVA_OPTIONS',
                     'DOTNET_STARTUP_HOOKS', 'CORECLR_ENABLE_PROFILING',
                     'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
                     'OPENSSL_CONF', 'OPENSSL_MODULES', 'NPM_CONFIG_USERCONFIG',
                     'JAVA_HOME', 'PHP_INI_SCAN_DIR', 'PHPRC', 'SSLKEYLOGFILE',
                     'CURL_SSL_BACKEND', 'KRB5_CONFIG', 'GCONV_PATH', 'LOCPATH',
                     'BROWSER', 'PAGER', 'EDITOR', 'VISUAL', 'SSH_ASKPASS',
                     'NETRC', 'WGETRC', 'INPUTRC', 'LESSOPEN', 'GIO_EXTRA_MODULES',
                     'APPDATA', 'LOCALAPPDATA', 'PROGRAMDATA', 'PROGRAMFILES',
                     'PROGRAMW6432', 'COMMONPROGRAMFILES', 'SYSTEMDRIVE',
                     'XDG_CONFIG_HOME', 'XDG_DATA_DIRS', 'CHROME_DEVEL_SANDBOX']
        for name in dangerous:
            with self.subTest(name=name):
                self.assertFalse(valid_name(name))
                with self.assertRaises(r.Rejected):
                    r.extract_text(name + '=synthetic', 'a'*32)
        for name in ['OPENAI_API_KEY', 'GITHUB_TOKEN', 'ANTHROPIC_API_KEY', 'TELEGRAM_BOT_TOKEN']:
            self.assertTrue(valid_name(name))
            self.assertEqual(r.extract_text(name+'=synthetic','a'*32).entries,{name:'synthetic'})
