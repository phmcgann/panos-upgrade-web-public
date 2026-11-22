"""Encryption of stored device passwords.

A Fernet key is derived from APP_SECRET_KEY, so the database alone is not
enough to recover device passwords.
"""

import base64

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


def derive_key(secret: str, purpose: str) -> bytes:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=f"panos-upgrade-web:{purpose}".encode(),
    )
    return hkdf.derive(secret.encode())


class CredentialCipher:
    def __init__(self, secret: str):
        key = base64.urlsafe_b64encode(derive_key(secret, "credentials"))
        self._fernet = Fernet(key)

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, token: str) -> str:
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except InvalidToken as exc:
            raise ValueError(
                "Stored password could not be decrypted. Was APP_SECRET_KEY changed?"
            ) from exc
