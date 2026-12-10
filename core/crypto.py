"""Utilidades de cifrado para secretos almacenados en BD (p. ej. SMTP)."""

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings

# Prefijo para distinguir valores cifrados de plaintext legacy
ENC_PREFIX = 'enc:'


def _fernet() -> Fernet:
    # Deriva una clave Fernet estable a partir de SECRET_KEY (32 bytes → urlsafe b64)
    digest = hashlib.sha256(settings.SECRET_KEY.encode('utf-8')).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(plaintext: str) -> str:
    if plaintext is None:
        return ''
    text = str(plaintext)
    if not text:
        return ''
    if text.startswith(ENC_PREFIX):
        return text
    token = _fernet().encrypt(text.encode('utf-8')).decode('ascii')
    return f'{ENC_PREFIX}{token}'


def decrypt_secret(stored: str) -> str:
    """Descifra; si el valor es legacy en claro, lo devuelve tal cual."""
    if not stored:
        return ''
    value = str(stored)
    if not value.startswith(ENC_PREFIX):
        return value
    token = value[len(ENC_PREFIX):]
    try:
        return _fernet().decrypt(token.encode('ascii')).decode('utf-8')
    except (InvalidToken, ValueError, TypeError):
        # Clave rotada o dato corrupto: no exponer basura
        return ''
