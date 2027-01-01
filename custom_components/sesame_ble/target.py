"""Bind deferred verification to a registered model, wire UUID and address."""

import re

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
from pysesame_os3 import Advertisement, parse_advertisement

ADDRESS = re.compile(r"(?:[A-F0-9]{2}:){5}[A-F0-9]{2}")
PENDING = "pending_uuid"


def matches(hass: HomeAssistant, identity: Advertisement) -> set[str]:
    return {
        info.address.upper()
        for info in bluetooth.async_discovered_service_info(hass, connectable=True)
        if info.connectable
        and ADDRESS.fullmatch(info.address.upper())
        and parse_advertisement(info.manufacturer_data.get(0x055A, b"")) == identity
    }


def stable(hass: HomeAssistant, address: str, identity: Advertisement) -> bool:
    info = bluetooth.async_last_service_info(hass, address, connectable=True)
    return bool(
        info
        and info.connectable
        and info.address.upper() == address
        and identity.registered
        and any(identity.uuid)
        and parse_advertisement(info.manufacturer_data.get(0x055A, b"")) == identity
        and matches(hass, identity) == {address}
    )
