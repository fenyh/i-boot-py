from base64 import b64decode, b64encode
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class LoginKey:
    def __init__(self, path: Path):
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
            raise ValueError("Expected RSA private key of at least 2048 bits")
        self.key = key
        self.public = b64encode(
            key.public_key().public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
            )
        ).decode()

    def open(self, envelope: str) -> str:
        wrapped, iv, data = (b64decode(item, validate=True) for item in envelope.split("."))
        secret = self.key.decrypt(
            wrapped,
            padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
        )
        return AESGCM(secret).decrypt(iv, data, None).decode()
