# Rendered to .env by the Komodo pre_deploy (op inject, kdk-cluster). The image claims
# the server with these on its first start (run.sh claimserver), so it never runs
# unclaimed behind the WAN forward. Once claimed, the server ignores them: change the
# passwords in-game AND in the two 1Password items (satisfactory-admin, satisfactory-join).
SERVERADMINPASSWORD="{{ op://kdk-cluster/satisfactory-admin/password }}"
SERVERPASSWORD="{{ op://kdk-cluster/satisfactory-join/password }}"
