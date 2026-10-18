"""Password hashing (scrypt), secret hashing, RSA signing keys encrypted at rest (AES-256-GCM)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import jwt

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1


def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${base64.b64encode(salt).decode()}${base64.b64encode(h).decode()}"


def verify_password(pw: str, stored: str | None) -> bool:
    if not stored or not stored.startswith("scrypt$"):
        return False
    _, n, r, p, salt, h = stored.split("$")
    calc = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=32)
    return hmac.compare_digest(calc, base64.b64decode(h))


def sha256(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def random_token(n: int = 32) -> str:
    return secrets.token_urlsafe(n)


def pkce_ok(verifier: str, challenge: str, method: str | None) -> bool:
    if not challenge:
        return False
    if (method or "plain").upper() == "S256":
        calc = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        return hmac.compare_digest(calc, challenge)
    return hmac.compare_digest(verifier, challenge)


def _kek(secret: str) -> AESGCM:
    return AESGCM(hashlib.sha256(secret.encode()).digest())


def encrypt(secret: str, data: bytes) -> str:
    nonce = os.urandom(12)
    return base64.b64encode(nonce + _kek(secret).encrypt(nonce, data, b"idp-signing-key")).decode()


def decrypt(secret: str, token: str) -> bytes:
    raw = base64.b64decode(token)
    return _kek(secret).decrypt(raw[:12], raw[12:], b"idp-signing-key")


def new_rsa_key() -> tuple[str, bytes, dict]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    kid = secrets.token_hex(8)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return kid, pem, jwk
