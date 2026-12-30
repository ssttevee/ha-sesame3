"""Parse existing local keys. Never follow links or keep names or share URLs."""

import re
from base64 import b64decode
from urllib.parse import unquote

from sesame_protocol import Advertisement

MODELS = {5: "Sesame 5", 7: "Sesame 5 Pro", 16: "Sesame 5 US"}


class CredentialError(ValueError):
    """Safe form error with a fixed translation key, never a backend message."""


def parse_secret(value: str, advertisement: Advertisement | None) -> str:
    """Return only the local secret; exceptions contain fixed form error keys."""
    if len(value) > 2048:
        raise CredentialError("invalid_secret")
    value = value.strip()
    if re.fullmatch("[0-9a-fA-F]{32}", value):
        return value.lower()

    if value.startswith("ssm://UI?"):
        if "#" in value or re.search(r"[\x00-\x1f]|%(?![0-9A-Fa-f]{2})", value):
            raise CredentialError("invalid_share")
        fields = {}
        for part in value.removeprefix("ssm://UI?").split("&"):
            key, sep, data = part.partition("=")
            if not sep or key not in ("sk", "t", "l", "n") or key in fields:
                raise CredentialError("invalid_share")
            # Literal '+' is part of standard base64, not a form space.
            fields[key] = unquote(data)
        if fields.get("t") != "sk" or fields.get("l") not in ("0", "1"):
            raise CredentialError("invalid_share")
        value = fields.get("sk", "")

    # OS3 app share (Android KeyQrCodeFG / iOS URL+Sesame2):
    # model[1], secret[16], public field[4], index[2], UUID[16].
    if not re.fullmatch("[A-Za-z0-9+/]{52}", value):
        raise CredentialError("invalid_secret")
    payload = b64decode(value, validate=True)
    if payload[0] not in MODELS:
        raise CredentialError("invalid_share")
    if advertisement is None:
        raise CredentialError("missing_advertisement")
    if payload[0] != advertisement.model or payload[-16:] != advertisement.uuid:
        raise CredentialError("wrong_lock")
    return payload[1:17].hex()
