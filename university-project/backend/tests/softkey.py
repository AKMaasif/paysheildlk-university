"""A software passkey for tests: does what a phone's secure hardware does in WebAuthn (make a P-256 key pair, sign the
server's challenge with the "user verified" flag), so the server's real verification code is exercised."""
import base64
import hashlib
import json
import os
import struct

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class SoftKey:
    def __init__(self, origin="http://localhost:3000", rp_id="localhost", user_verified=True):
        self.origin, self.rp_id, self.uv = origin, rp_id, user_verified
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = os.urandom(16)
        self.count = 0

    def _auth_data(self, attested: bool) -> bytes:
        flags = 0x01 | (0x04 if self.uv else 0) | (0x40 if attested else 0)
        self.count += 1
        out = hashlib.sha256(self.rp_id.encode()).digest() + bytes([flags]) + struct.pack(">I", self.count)
        if attested:
            nums = self.key.public_key().public_numbers()
            cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: nums.x.to_bytes(32, "big"), -3: nums.y.to_bytes(32, "big")})
            out += b"\x00" * 16 + struct.pack(">H", len(self.cred_id)) + self.cred_id + cose
        return out

    def _client(self, kind: str, challenge: str) -> bytes:
        return json.dumps({"type": kind, "challenge": challenge, "origin": self.origin, "crossOrigin": False}).encode()

    def create(self, options: dict) -> dict:
        client = self._client("webauthn.create", options["challenge"])
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": self._auth_data(True)})
        return {
            "id": b64(self.cred_id), "rawId": b64(self.cred_id), "type": "public-key",
            "response": {"clientDataJSON": b64(client), "attestationObject": b64(attestation), "transports": ["internal"]},
            "authenticatorAttachment": "platform", "clientExtensionResults": {},
        }

    def get(self, options: dict) -> dict:
        client = self._client("webauthn.get", options["challenge"])
        auth = self._auth_data(False)
        sig = self.key.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return {
            "id": b64(self.cred_id), "rawId": b64(self.cred_id), "type": "public-key",
            "response": {"clientDataJSON": b64(client), "authenticatorData": b64(auth), "signature": b64(sig), "userHandle": None},
            "authenticatorAttachment": "platform", "clientExtensionResults": {},
        }
