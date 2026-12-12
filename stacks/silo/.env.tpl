# Rendered to .env by the Komodo pre_deploy (op inject, kdk-cluster vault). Silo's master
# key for at-rest encryption of server-owned secrets (integration API keys, plugin and
# OIDC client secrets, S3 keys). Silo refuses to start without it, and losing it makes
# every encrypted setting unrecoverable, so it lives only in the 1Password item
# silo-secret-key (field password; created by the owner before the first deploy).
# Never rotate it casually: a new key cannot read what the old one encrypted.
# The bundled PostgreSQL and Redis need no password (Unix socket / loopback only).
SECRET_KEY="{{ op://kdk-cluster/silo-secret-key/password }}"
