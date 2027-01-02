import asyncio
import os
from base64 import b64decode, b64encode
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import FastAPI
from httpx import AsyncClient

from iboot.core.login_key import LoginKey
from tests.conftest import PASSWORD


def create_key(path: Path) -> LoginKey:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    path.write_bytes(
        private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return LoginKey(path)


async def test_login_key(app: FastAPI, admin: AsyncClient, tmp_path: Path) -> None:
    assert (await admin.get("/api/auth/key")).json()["data"] is None
    app.state.login_key = await asyncio.to_thread(create_key, tmp_path / "login.pem")
    encoded = (await admin.get("/api/auth/key")).json()["data"]
    key = serialization.load_der_public_key(b64decode(encoded))
    assert isinstance(key, rsa.RSAPublicKey)
    secret = AESGCM.generate_key(256)
    iv = os.urandom(12)
    wrapped = key.encrypt(
        secret,
        padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
    )
    ciphertext = AESGCM(secret).encrypt(iv, PASSWORD.encode(), None)
    data = {"username": "test_admin", "password": PASSWORD}
    assert (await admin.post("/api/auth/login", json=data)).status_code == 401
    data["password"] = ".".join(b64encode(part).decode() for part in [wrapped, iv, ciphertext])
    assert (await admin.post("/api/auth/login", json=data)).is_success
