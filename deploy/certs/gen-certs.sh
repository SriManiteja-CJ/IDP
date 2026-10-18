#!/usr/bin/env bash
# Development PKI for TLS / mTLS testing: CA, gateway server certificate, Digital UAQ client certificate.
set -euo pipefail
cd "$(dirname "$0")"
openssl req -x509 -newkey rsa:3072 -sha256 -days 825 -nodes -keyout ca.key -out ca.crt -subj "/C=AE/O=UAQ IDP Dev CA/CN=uaq-idp-dev-ca"
openssl req -newkey rsa:2048 -nodes -keyout gateway.key -out gateway.csr -subj "/C=AE/O=UAQ IDP/CN=localhost"
printf "subjectAltName=DNS:localhost,DNS:gateway,IP:127.0.0.1\nextendedKeyUsage=serverAuth\n" > gateway.ext
openssl x509 -req -in gateway.csr -CA ca.crt -CAkey ca.key -CAcreateserial -out gateway.crt -days 825 -sha256 -extfile gateway.ext
openssl req -newkey rsa:2048 -nodes -keyout digital-uaq-client.key -out client.csr -subj "/C=AE/O=Digital Umm Al Quwain/CN=digital-uaq-portal"
printf "extendedKeyUsage=clientAuth\n" > client.ext
openssl x509 -req -in client.csr -CA ca.crt -CAkey ca.key -CAcreateserial -out digital-uaq-client.crt -days 825 -sha256 -extfile client.ext
rm -f *.csr *.ext
echo "generated: ca.crt gateway.crt/key digital-uaq-client.crt/key"
