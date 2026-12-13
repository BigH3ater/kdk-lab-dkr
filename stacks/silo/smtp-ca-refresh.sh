#!/bin/sh
# Komodo pre_deploy step for the silo stack (komodo/resources.toml), run as root on
# kdk-dkr-dmz-01 from stacks/silo, AFTER `op inject` has written .env.
#
# Silo verifies the Proton Mail Bridge's STARTTLS cert and has no skip-verify
# setting. The bridge cert is self-signed and is regenerated when the bridge is
# logged in again, so every deploy fetches the cert the bridge presents now and
# writes it to the dir mounted at /etc/kdk/smtp-ca (SSL_CERT_DIR in compose.yaml).
# This trusts whatever the bridge shows at deploy time: the same assurance as
# Authelia's skip_verify, limited to deploy time and to this one cert.
#
# Fail safe: if the fetch fails, the previous cert stays and the deploy goes on
# (mail keeps working unless the bridge cert changed). With no previous cert the
# deploy fails, so a first deploy never starts Silo with mail that cannot work.
#
# Last, SMTP_CA_SHA goes into .env: a changed cert changes silo's config, so
# compose recreates it. Go loads its CA pool once per process; without the
# recreate a running Silo would keep the old cert.
set -u

dir=/opt/kdk-lab/silo/smtp-ca
cert=$dir/proton-bridge.pem

install -d -o root -g root -m 755 "$dir"
# Temp file next to the mounted dir (same filesystem, so mv is atomic), never in
# it: Go reads every file in an SSL_CERT_DIR.
tmp=$(mktemp /opt/kdk-lab/silo/.proton-bridge.pem.XXXXXX) || exit 1

if timeout 15 openssl s_client -starttls smtp -connect 10.1.20.20:25 </dev/null 2>/dev/null \
     | openssl x509 -outform PEM >"$tmp" 2>/dev/null \
   && openssl x509 -noout -in "$tmp" 2>/dev/null; then
  chmod 644 "$tmp"
  mv -f "$tmp" "$cert"
  echo "smtp-ca: bridge cert refreshed: $(openssl x509 -noout -subject -enddate -in "$cert" | tr '\n' ' ')"
else
  rm -f "$tmp"
  if [ -s "$cert" ]; then
    echo "smtp-ca: WARNING: could not read the cert from 10.1.20.20:25; keeping the previous one (docs/services/silo.md, Email)" >&2
  else
    echo "smtp-ca: could not read the cert from 10.1.20.20:25 and there is no previous one; is proton-bridge up? (docs/services/silo.md, Email)" >&2
    exit 1
  fi
fi

echo "SMTP_CA_SHA=$(sha256sum <"$cert" | cut -c1-12)" >>.env
