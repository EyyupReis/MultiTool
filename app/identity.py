"""Fixed identities shared by the server, the native host and the browser extension."""

HOST_NAME = 'com.multitool.bridge'
# The extension manifest carries a fixed `key`, so its ID never changes between installs.
EXTENSION_ID = 'lebhcafakliahpambbkdkdeocmjiehlk'
EXTENSION_ORIGIN = f'chrome-extension://{EXTENSION_ID}'
