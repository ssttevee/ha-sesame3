"""Parse existing local keys. Never follow links or keep names or share URLs."""

import re
from base64 import b64decode
from dataclasses import dataclass, field
from urllib.parse import unquote

from pysesame_os3 import Advertisement

MODELS = {5: "Sesame 5", 7: "Sesame 5 Pro", 16: "Sesame 5 US"}


class CredentialError(ValueError):
    """Safe form error with a fixed translation key, never a backend message."""


@dataclass(frozen=True)
class Credential:
    secret: str = field(repr=False)
    identity: Advertisement | None = None


def parse_credential(value: str) -> Credential:
    """Extract the key and required registered identity, discarding share text."""
    if len(value) > 2048:
        raise CredentialError("invalid_secret")
    value = value.strip()
    if re.fullmatch("[0-9a-fA-F]{32}", value):
        return Credential(value.lower())

    if value.startswith("ssm://UI?"):
        if "#" in value or re.search(r"[\x00-\x1f]|%(?![0-9A-Fa-f]{2})", value):
            raise CredentialError("invalid_share")
        fields = {}
        for part in value.removeprefix("ssm://UI?").split("&"):
            key, sep, data = part.partition("=")
            if not sep or key not in ("sk", "t", "l", "n") or key in fields:
                raise CredentialError("invalid_share")
            fields[key] = data
        # Observed URL shape only. Never unpack or redeem an opaque token.
        if fields.keys() == {"t", "sk"} and fields["t"] == "sk":
            token = fields["sk"]
            if re.fullmatch(r"[A-Za-z0-9._~%+/=-]+", token) and not re.search(
                r"%(?:[01][0-9a-fA-F]|20|7[fF])", token
            ):
                raise CredentialError("short_share")
        role = unquote(fields.get("l", ""))
        if unquote(fields.get("t", "")) != "sk" or role not in ("0", "1"):
            raise CredentialError("invalid_share")
        # Literal '+' is part of standard base64, not a form space.
        value = unquote(fields.get("sk", ""))

    # OS3 app share (Android KeyQrCodeFG / iOS URL+Sesame2):
    # model[1], secret[16], public field[4], index[2], UUID[16].
    if not re.fullmatch("[A-Za-z0-9+/]{52}", value):
        raise CredentialError("invalid_secret")
    payload = b64decode(value, validate=True)
    if payload[0] not in MODELS:
        raise CredentialError("invalid_share")
    return Credential(
        payload[1:17].hex(), Advertisement(payload[0], True, payload[-16:])
    )
