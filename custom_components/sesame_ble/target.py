"""Resolve deferred lock identities from connectable advertisements only."""

import re

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
from pysesame_os3 import Advertisement, parse_advertisement

ADDRESS = re.compile(r"(?:[A-F0-9]{2}:){5}[A-F0-9]{2}")
PENDING = "pending_uuid"


def advertised(hass: HomeAssistant, address: str) -> Advertisement | None:
    info = bluetooth.async_last_service_info(hass, address, connectable=True)
    if not info or not info.connectable or info.address.upper() != address:
        return None
    return parse_advertisement(info.manufacturer_data.get(0x055A, b""))


def claimed(hass, address, identity, *, exclude=None, secret=None):
    """Check both namespaces, including disabled and unresolved entries."""
    for entry in hass.config_entries.async_entries("sesame_ble", include_ignore=False):
        if entry is exclude:
            continue
        if address and address in (entry.unique_id, entry.data.get("address")):
            return True
        if identity and entry.data.get(PENDING) == identity.uuid.hex():
            return True
        # Verified 0.8.3 entries have no UUID to compare while out of range.
        if secret and entry.data.get("secret") == secret:
            return True
    return False


def conflicts(
    hass: HomeAssistant, address: str, identity: Advertisement | None
) -> bool:
    """Reject contradictory sightings even if a matching route also exists."""
    for info in bluetooth.async_discovered_service_info(hass, connectable=True):
        if not info.connectable:
            continue
        raw = info.manufacturer_data.get(0x055A, b"")
        same_address = address and info.address.upper() == address
        if same_address or (identity and raw[3:19] == identity.uuid):
            adv = parse_advertisement(raw)
            if not adv or not adv.registered or (identity and adv != identity):
                return True
    return False


def matches(hass: HomeAssistant, identity: Advertisement) -> set[str]:
    return {
        info.address.upper()
        for info in bluetooth.async_discovered_service_info(hass, connectable=True)
        if info.connectable
        and ADDRESS.fullmatch(info.address.upper())
        and parse_advertisement(info.manufacturer_data.get(0x055A, b"")) == identity
    }


def stable(hass: HomeAssistant, address: str, identity: Advertisement | None) -> bool:
    return bool(
        identity
        and identity.registered
        and any(identity.uuid)
        and advertised(hass, address) == identity
        and matches(hass, identity) == {address}
        and not conflicts(hass, address, identity)
    )
