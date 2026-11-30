"""Names safe for automatic environment injection; never classify secret values."""
import re
NAME = re.compile(r'[A-Z][A-Z0-9_]{0,63}', re.ASCII)
# Reject runtime/loader/shell/trust configuration families, not just known options.
# Ordinary provider credential names are intentionally unaffected.
RESERVED = {'PATH', 'PATHEXT', 'COMSPEC', 'SYSTEMROOT', 'WINDIR',
            'HOME', 'USERPROFILE', 'TEMP', 'TMP', 'TMPDIR', 'ENV', 'BASH_ENV',
            'SHELLOPTS', 'BASHOPTS', 'CDPATH', 'IFS', 'PS4', 'PROMPT_COMMAND',
            'SHELL', 'ZDOTDIR', 'FPATH', 'SSL_CERT_FILE', 'SSL_CERT_DIR',
            'REQUESTS_CA_BUNDLE', 'CURL_CA_BUNDLE', 'HTTP_PROXY', 'HTTPS_PROXY',
            'ALL_PROXY', 'NO_PROXY', 'FTP_PROXY', 'JAVA_TOOL_OPTIONS',
            'JDK_JAVA_OPTIONS', '_JAVA_OPTIONS', 'CLASSPATH', 'PHPRC',
            'SSLKEYLOGFILE', 'CURL_SSL_BACKEND', 'GCONV_PATH', 'LOCPATH',
            'BROWSER', 'PAGER', 'EDITOR', 'VISUAL', 'NETRC', 'WGETRC', 'INPUTRC',
            'APPDATA', 'LOCALAPPDATA', 'PROGRAMDATA', 'PROGRAMFILES',
            'PROGRAMW6432', 'COMMONPROGRAMFILES', 'SYSTEMDRIVE', 'CHROME_DEVEL_SANDBOX'}
PREFIXES = ('HERMES_', 'SECRET_INBOX_', '__HERMES_', 'LD_', 'DYLD_',
            'PYTHON', 'NODE_', 'NPM_CONFIG_', 'BASH_FUNC_', 'GIT_',
            'OPENSSL_', 'SSL_', 'PERL', 'RUBY', 'BUNDLE_', 'GEM_',
            'DOTNET_', 'CORECLR_', 'COR_', 'COMPLUS_', 'MONO_',
            'LUA_', 'TCL', 'TK_', 'JULIA_', 'R_LIBS', 'R_PROFILE',
            'R_ENVIRON', 'AWS_CA_', 'GRPC_DEFAULT_SSL_ROOTS_',
            'JAVA_', 'JDK_', 'PHP_', 'KRB5_', 'SSH_', 'LESS', 'GIO_', 'GI_', 'XDG_')

# Package sources, profile/file selectors, remote endpoints and build hooks are
# configuration, not credentials. Do not blanket-block AWS_/GOOGLE_/AZURE_ or
# token namespaces: their ordinary credential names must remain usable.
RESERVED.update({
    'AWS_CONFIG_FILE', 'AWS_SHARED_CREDENTIALS_FILE', 'AWS_PROFILE',
    'AWS_DEFAULT_PROFILE', 'AWS_WEB_IDENTITY_TOKEN_FILE', 'AWS_ROLE_ARN',
    'AWS_ROLE_SESSION_NAME', 'BOTO_CONFIG', 'BOTO_PATH',
    'GOOGLE_APPLICATION_CREDENTIALS', 'AZURE_CONFIG_DIR', 'REGISTRY_AUTH_FILE',
    'KUBECONFIG', 'KUBERNETES_MASTER', 'RUSTC', 'RUSTDOC', 'RUSTFLAGS',
    'RUSTDOCFLAGS', 'GOENV', 'GOFLAGS', 'GOPROXY', 'GOTOOLCHAIN', 'GOMODCACHE',
    'GOPATH', 'GOROOT', 'GOBIN', 'GOSUMDB', 'GONOSUMDB', 'GONOPROXY', 'GOPRIVATE',
    'CC', 'CXX', 'CPP', 'CFLAGS', 'CXXFLAGS', 'CPPFLAGS', 'LDFLAGS', 'AR', 'AS',
    'LD', 'FC', 'MAKE', 'MAKEFLAGS', 'MFLAGS', 'CONFIG_SITE',
})
PREFIXES += (
    'PIP_', 'UV_', 'POETRY_REPOSITORIES_', 'PDM_', 'YARN_', 'PNPM_',
    'AWS_ENDPOINT_URL', 'AWS_CONTAINER_CREDENTIALS_', 'AWS_EC2_METADATA_',
    'CLOUDSDK_', 'DOCKER_', 'CONTAINER_', 'CONTAINERS_', 'KUBE_', 'HELM_',
    'CARGO_', 'RUSTC_', 'RUSTUP_', 'CMAKE_', 'PKG_CONFIG_', 'MAVEN_', 'GRADLE_',
)

# Configuration semantics take precedence over credential-shaped suffixes.
# Match whole name tokens, not substrings (e.g. USE must not block REUSE).
CONFIGURATION_MARKERS = frozenset({
    'ENABLE', 'ENABLED', 'DISABLE', 'DISABLED', 'USE', 'IMPLICIT',
    'CONFIG', 'CONFIGURATION', 'SELECT', 'SELECTOR', 'FILE', 'PATH',
    'DIR', 'DIRECTORY', 'URL', 'URI', 'ENDPOINT', 'HOST', 'PORT',
    'MODE', 'TYPE', 'FORMAT', 'OPTION', 'OPTIONS', 'FLAG', 'FLAGS',
})

# Only reviewed exact names grant automatic environment-injection permission.
# Never add suffix/pattern wildcards: configuration flags can look like secrets.
APPROVED_ENV_NAMES = frozenset({
    'PASSWORD', 'OPENAI_API_KEY', 'ANTHROPIC_API_KEY',
    'GITHUB_TOKEN', 'TELEGRAM_BOT_TOKEN', 'AWS_ACCESS_KEY_ID',
    'AWS_SECRET_ACCESS_KEY', 'AWS_SESSION_TOKEN', 'AWS_SECURITY_TOKEN',
    'PYPI_TOKEN', 'NPM_TOKEN', 'AZURE_CLIENT_SECRET', 'GOOGLE_API_KEY',
    'HF_TOKEN', 'SSH_PRIVATE_KEY',
})
# Known controls reject explicit assignments rather than using opaque fallback.
# This deny policy is not what authorizes injection; exact membership above is.
RESERVED.update({'GENERATE_DEFAULT_TOKEN', 'GET_MEDIA_TOKEN', 'USERNAME'})
OPAQUE_NAME = re.compile(r'INBOX_[0-9A-F]{32}', re.ASCII)
RESERVED.update({'OPENAI_BASE_URL', 'ANTHROPIC_BASE_URL', 'AZURE_OPENAI_ENDPOINT',
                 'HF_ENDPOINT', 'DATABASE_URL'})

def unsafe_name(name):
    # This single credential is data, unlike the other SSH_ execution controls.
    return (isinstance(name, str)
            and (bool(CONFIGURATION_MARKERS.intersection(name.split('_')))
                 or (name != 'SSH_PRIVATE_KEY'
                     and (name in RESERVED or name.startswith(PREFIXES)))))

def valid_name(name):
    return (isinstance(name, str) and bool(NAME.fullmatch(name))
            and not unsafe_name(name)
            and (name in APPROVED_ENV_NAMES
                 or bool(OPAQUE_NAME.fullmatch(name))))
