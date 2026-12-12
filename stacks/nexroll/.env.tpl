# Rendered by Komodo pre_deploy: op inject -f -i .env.tpl -o .env
# Only kdk-cluster vault refs. Never write an op URI in a comment: op inject
# expands every one it sees, comments included.
#
# HMAC key that signs the /plugin/stream links NeXroll hands the Jellyfin
# plugin (without it NeXroll writes a random one to /data/stream_secret.key).
# The NeXroll API key for the plugin is NOT here: NeXroll only accepts keys it
# generates itself (Settings > API Keys); that key lives in the 1Password item
# nexroll-api-key and in Jellyfin's plugin settings. See docs/services/nexroll.md.
NEXROLL_STREAM_SECRET="{{ op://kdk-cluster/nexroll-stream-secret/password }}"
