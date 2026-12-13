#!/bin/sh
# Komodo pre_deploy step for the silo stack (komodo/resources.toml), run as root on
# kdk-dkr-dmz-01 from stacks/silo, AFTER `op inject` has written .env.
#
# Silo verifies the Proton Mail Bridge's STARTTLS cert and has no skip-verify
# setting, so the bridge's self-signed cert goes into the dir mounted at
# /etc/kdk/smtp-ca (SSL_CERT_DIR in compose.yaml). That cert is CA:TRUE with no
# name constraints: in Silo's trust store it can vouch for ANY host Silo talks to
# over TLS. So only a cert whose SHA-256 matches the pin in smtp-ca.sha256 (in
# the repo, changed by PR) is installed, and it must look like the bridge cert
# (self-signed, CN=127.0.0.1, SAN exactly IP:127.0.0.1).
#
#   fetched cert matches the pin   -> install it (log "unchanged" or "CHANGED")
#   no match / fetch failed, and the installed cert matches the pin
#                                  -> keep it, warn loudly, deploy goes on
#   no match / fetch failed, and no pinned cert installed -> fail the deploy
#
# Last, SMTP_CA_SHA goes into .env: a different cert changes silo's config, so
# compose recreates it. Go loads its CA pool once per process; without the
# recreate a running Silo would keep the old cert.
set -u

[ -f .env ] || { echo "smtp-ca: .env missing; run after op inject, from stacks/silo" >&2; exit 1; }
[ -r smtp-ca.sha256 ] || { echo "smtp-ca: smtp-ca.sha256 missing; run from stacks/silo" >&2; exit 1; }
pin=$(grep -v '^#' smtp-ca.sha256 | tr -d ' \t\r' | grep -E '^[0-9a-f]{64}$' | head -n1)
[ -n "$pin" ] || { echo "smtp-ca: no 64-hex fingerprint in smtp-ca.sha256" >&2; exit 1; }

state=/opt/kdk-lab/silo
dir=$state/smtp-ca
cert=$dir/proton-bridge.pem

fp() { openssl x509 -in "$1" -outform DER 2>/dev/null | sha256sum | cut -d' ' -f1; }

# Prints nothing if the PEM looks like the bridge cert, else the reason.
shape() {
  subj=$(openssl x509 -in "$1" -noout -subject 2>/dev/null | sed 's/^subject=//')
  iss=$(openssl x509 -in "$1" -noout -issuer 2>/dev/null | sed 's/^issuer=//')
  san=$(openssl x509 -in "$1" -noout -ext subjectAltName 2>/dev/null | sed -n '2p' | tr -d ' ')
  case "$subj" in *"CN=127.0.0.1") ;; *) echo "subject is '$subj', not CN=127.0.0.1"; return ;; esac
  [ "$subj" = "$iss" ] || { echo "not self-signed (issuer '$iss')"; return; }
  [ "$san" = "IPAddress:127.0.0.1" ] || echo "SAN is '$san', not IP Address:127.0.0.1"
}

install -d -o root -g root -m 755 "$dir"
# Temp files next to the mounted dir (same filesystem, so mv is atomic), never in
# it: Go reads every file in an SSL_CERT_DIR.
tmp=$(mktemp "$state/.proton-bridge.pem.XXXXXX") || exit 1
err=$(mktemp "$state/.proton-bridge.err.XXXXXX") || { rm -f "$tmp"; exit 1; }
trap 'rm -f "$tmp" "$err"' EXIT

old_fp=""
[ -s "$cert" ] && old_fp=$(fp "$cert")

problem=""
if ! timeout 15 openssl s_client -starttls smtp -connect 10.1.20.20:25 </dev/null 2>"$err" \
     | openssl x509 -outform PEM >"$tmp" 2>/dev/null \
   || ! openssl x509 -noout -in "$tmp" 2>/dev/null; then
  problem="could not read the cert from 10.1.20.20:25 ($(tail -n1 "$err"))"
else
  new_fp=$(fp "$tmp")
  if [ "$new_fp" != "$pin" ]; then
    problem="the bridge presents sha256 $new_fp but the pin (smtp-ca.sha256) is $pin; if the bridge was logged in again, check the new cert and update the pin by PR"
  else
    bad=$(shape "$tmp")
    [ -z "$bad" ] || problem="the pinned cert has an unexpected shape: $bad"
  fi
fi

if [ -z "$problem" ]; then
  chmod 644 "$tmp"
  mv -f "$tmp" "$cert"
  if [ "$old_fp" = "$pin" ]; then
    echo "smtp-ca: bridge cert unchanged (sha256 $pin)"
  else
    echo "smtp-ca: bridge cert CHANGED ${old_fp:-none} -> $pin"
  fi
elif [ "$old_fp" = "$pin" ]; then
  echo "smtp-ca: WARNING: $problem. Keeping the installed pinned cert; Silo mail fails while the bridge presents another one (docs/services/silo.md, Email)" >&2
else
  echo "smtp-ca: ERROR: $problem; no pinned cert is installed (installed: ${old_fp:-none}). Deploy refused (docs/services/silo.md, Email)" >&2
  exit 1
fi

sed -i '/^SMTP_CA_SHA=/d' .env
echo "SMTP_CA_SHA=$(printf %s "$pin" | cut -c1-12)" >>.env
