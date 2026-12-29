# op-injected by pre_deploy (op inject -i .env.tpl -o .env). Two secrets:
#   LLDAP admin password  -> GraphQL (add invited LDAP users to jellyfin-users)
#   Jellyfin API key      -> set the LDAP auth provider on those Jellyfin accounts
# Seerr's API key is NOT here: it is read at runtime from the mounted (ro)
# /mnt/appdata/jellyseerr/settings.json (main.apiKey). Pushover creds come from
# the mounted /etc/kdk/pushover.env. See docs/services/wizarr.md.
#
# The Jellyfin key is a DEDICATED per-consumer key (Jellyfin App=wizarr-sync): the
# 1Password item jellyfin-api-wizarr-sync (vault kdk-cluster, field api-key). It is
# not jellyfin-api-wizarr, which is Wizarr's own media-server key (kept in Wizarr's
# sqlite). Rotation steps: docs/services/wizarr.md, section Secret Rotation.
LLDAP_ADMIN_PASSWORD="{{ op://kdk-cluster/lldap-admin/password }}"
JELLYFIN_API_KEY="{{ op://kdk-cluster/jellyfin-api-wizarr-sync/api-key }}"
