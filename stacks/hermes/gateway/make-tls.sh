#!/bin/sh
# TLS for the hermes stack's internal hop (stacks/hermes, run by the Komodo pre_deploy as
# root on kdk-dkr-01). Hermes -> gateway is TLS because the Claude plugin accepts only an
# https upstream for a non-loopback host and the OIDC issuer is https://sso.kmkdp.com.
#
# Writes, outside the repo:
#   $DIR/ca/ca.pem            the stack's CA certificate (hermes trusts only this one)
#   $DIR/gateway/gw.pem       leaf for DNS:gateway and DNS:sso.kmkdp.com, signed by the CA
#   $DIR/gateway/gw.key       its key, 0400 uid 1000 (the gateway's user)
# The CA key is deleted as soon as the leaf is signed, so nothing can ever sign another
# certificate that hermes trusts. Re-run is a no-op while the leaf is valid for 30 more days
# and names both hosts; otherwise CA and leaf are made again (the hermes and gateway
# containers then recreate: the pre_deploy hashes both certificates into HERMES_TLS_SHA).
# Python 3.13+ verifies strictly (VERIFY_X509_STRICT): the CA needs critical basicConstraints
# and keyUsage, the leaf SAN, EKU serverAuth, SKI and AKI.
set -eu
DIR="${1:-/opt/kdk-lab/hermes/tls}"
SANS="DNS:gateway,DNS:sso.kmkdp.com"

if [ -s "$DIR/gateway/gw.pem" ] && [ -s "$DIR/gateway/gw.key" ] && [ -s "$DIR/ca/ca.pem" ] \
	&& openssl x509 -in "$DIR/gateway/gw.pem" -noout -checkend 2592000 >/dev/null 2>&1 \
	&& openssl x509 -in "$DIR/gateway/gw.pem" -noout -ext subjectAltName 2>/dev/null | grep -q 'DNS:sso.kmkdp.com' \
	&& openssl verify -CAfile "$DIR/ca/ca.pem" "$DIR/gateway/gw.pem" >/dev/null 2>&1; then
	exit 0
fi

umask 077
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 1825 \
	-keyout "$work/ca.key" -out "$work/ca.pem" -subj "/CN=kdk hermes gateway CA" \
	-addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
	-addext "keyUsage=critical,keyCertSign,cRLSign" \
	-addext "subjectKeyIdentifier=hash" 2>/dev/null
openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes \
	-keyout "$work/gw.key" -out "$work/gw.csr" -subj "/CN=gateway" 2>/dev/null
printf '%s\n' \
	"basicConstraints=critical,CA:FALSE" \
	"keyUsage=critical,digitalSignature" \
	"extendedKeyUsage=serverAuth" \
	"subjectAltName=$SANS" \
	"subjectKeyIdentifier=hash" \
	"authorityKeyIdentifier=keyid:always" > "$work/leaf.ext"
openssl x509 -req -in "$work/gw.csr" -CA "$work/ca.pem" -CAkey "$work/ca.key" \
	-set_serial "0x$(openssl rand -hex 16)" -days 1825 -extfile "$work/leaf.ext" \
	-out "$work/gw.pem" 2>/dev/null
rm -f "$work/ca.key"
openssl verify -CAfile "$work/ca.pem" "$work/gw.pem" >/dev/null

install -d -m 755 "$DIR" "$DIR/ca" "$DIR/gateway"
install -m 444 "$work/ca.pem" "$DIR/ca/ca.pem.new"
install -m 444 "$work/gw.pem" "$DIR/gateway/gw.pem.new"
install -m 400 -o 1000 -g 1000 "$work/gw.key" "$DIR/gateway/gw.key.new"
mv -f "$DIR/ca/ca.pem.new" "$DIR/ca/ca.pem"
mv -f "$DIR/gateway/gw.pem.new" "$DIR/gateway/gw.pem"
mv -f "$DIR/gateway/gw.key.new" "$DIR/gateway/gw.key"
echo "hermes TLS: new CA and gateway certificate in $DIR"
