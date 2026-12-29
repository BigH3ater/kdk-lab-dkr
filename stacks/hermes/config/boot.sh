# Lab boot hook for the hermes container (stacks/hermes, docs/services/hermes.md).
# Called as root by the image's s6 cont-init shims (image/Dockerfile):
#   boot.sh seed   005, before the image's 01-hermes-setup: on the first boot only, write
#                  config.yaml from managed.yaml + first-boot.yaml, so the offline settings
#                  are in place before 01 looks for the catalog's default plugins.
#   boot.sh apply  016, after 01 (ownership) and 015: install the baked Claude plugin
#                  when /opt/data has none or another revision, then put back every
#                  managed.yaml key that differs. Everything that writes /opt/data runs as
#                  the hermes user.
# Never fails the boot: a problem is logged as "[kdk-boot] WARNING" and Hermes starts with
# what it has (the web app fails closed without its settings).
set -u
PATH=/command:/usr/sbin:/usr/bin:/sbin:/bin
export PATH
H="${HERMES_HOME:-/opt/data}"
CFG=/etc/kdk-hermes
PY="/opt/hermes/.venv/bin/python"
PLUGIN=claude-subscription-directsdk-experimental
SEED=/opt/kdk-seed/home/plugins

log() { echo "[kdk-boot] $*"; }
as_hermes() { s6-setuidgid hermes /usr/bin/env HOME="$H" HERMES_HOME="$H" "$@"; }

seed() {
	# -L: never write through a link the agent could have left in its own home.
	if [ -e "$H/config.yaml" ] || [ -L "$H/config.yaml" ]; then
		return 0
	fi
	# 01-hermes-setup chowns config.yaml to the (remapped) hermes user and sets 0640.
	if (umask 027 && cat "$CFG/managed.yaml" "$CFG/first-boot.yaml" > "$H/config.yaml"); then
		log "seeded $H/config.yaml (first boot)"
	else
		log "WARNING: could not seed $H/config.yaml"
	fi
}

install_plugin() {
	# The image's copy wins: this container is offline, so the only way a plugin changes is
	# a new image (DIRECTSDK_REF). Re-copy when the installed revision differs from the
	# seed's or is missing (a first boot, a bump, or an interrupted copy).
	dest="$H/plugins/$PLUGIN"
	if [ -L "$dest" ] || [ -L "$H/plugins" ]; then
		log "WARNING: $dest or its parent is a link; not touching the plugin"
		return 0
	fi
	state=$(as_hermes "$PY" -I -c '
import json, os, sys
seed, home, name = sys.argv[1:4]
def rev(path):
    try:
        return json.load(open(path))[name].get("revision") or ""
    except (OSError, ValueError, KeyError, AttributeError):
        return ""
want = rev(os.path.join(seed, ".install-metadata.json"))
have = rev(os.path.join(home, "plugins", ".install-metadata.json"))
ok = have == want and os.path.isfile(os.path.join(home, "plugins", name, "plugin.yaml"))
print("current" if ok else "install " + want)
' "$SEED" "$H" "$PLUGIN") || { log "WARNING: could not read the plugin revisions"; return 0; }
	[ "$state" = current ] && return 0
	tmp="$H/plugins/.kdk-$PLUGIN.new"
	if as_hermes mkdir -p "$H/plugins" \
		&& as_hermes rm -rf "$tmp" \
		&& as_hermes cp -R "$SEED/$PLUGIN" "$tmp" \
		&& as_hermes rm -rf "$dest" \
		&& as_hermes mv "$tmp" "$dest" \
		&& as_hermes "$PY" -I -c '
import json, os, sys
seed, home, name = sys.argv[1:4]
entry = json.load(open(os.path.join(seed, ".install-metadata.json")))[name]
path = os.path.join(home, "plugins", ".install-metadata.json")
try:
    meta = json.load(open(path))
except (OSError, ValueError):
    meta = {}
meta[name] = entry
tmp = path + ".kdk-tmp"
with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
    json.dump(meta, f, indent=2)
os.replace(tmp, path)
print("[kdk-boot] installed plugin", name, "at", entry.get("revision"))
' "$SEED" "$H" "$PLUGIN"; then
		:
	else
		log "WARNING: could not install the baked $PLUGIN plugin"
	fi
}

apply_settings() {
	# One Python pass lists only the keys whose value differs (tab separated, value as
	# YAML/JSON text); each goes through `hermes config set`, the documented interface.
	diff=$(as_hermes "$PY" -I -c '
import json, sys, yaml
want = yaml.safe_load(open(sys.argv[1])) or {}
try:
    have = yaml.safe_load(open(sys.argv[2])) or {}
except FileNotFoundError:
    have = {}
def leaves(d, prefix=""):
    for k, v in d.items():
        key = prefix + str(k)
        if isinstance(v, dict):
            yield from leaves(v, key + ".")
        else:
            yield key, v
def get(d, key):
    for part in key.split("."):
        if not isinstance(d, dict) or part not in d:
            return object()
        d = d[part]
    return d
for key, value in leaves(want):
    if get(have, key) != value:
        text = json.dumps(value) if isinstance(value, (list, bool)) else str(value)
        print(key + "\t" + text)
' "$CFG/managed.yaml" "$H/config.yaml") || { log "WARNING: could not read the managed settings"; return 0; }
	[ -n "$diff" ] || { log "managed settings already in place"; return 0; }
	tab=$(printf '\t')
	printf '%s\n' "$diff" | while IFS="$tab" read -r key value; do
		if as_hermes /opt/hermes/.venv/bin/hermes config set "$key" "$value" >/dev/null; then
			log "set $key"
		else
			log "WARNING: hermes config set $key failed"
		fi
	done
}

case "${1:-}" in
	seed) seed ;;
	apply) install_plugin; apply_settings ;;
	*) log "WARNING: unknown phase '${1:-}'" ;;
esac
exit 0
