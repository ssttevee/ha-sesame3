"""Forward live edges only. Neither snapshots nor timers actuate the lock."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CoreState, HomeAssistant, State, callback
from homeassistant.helpers.event import async_track_state_change_event
from pysesame_os3 import Client, OpsDelay

from . import READ_ONLY, SesameEntry
from .ble import TRANSPORT_ERRORS, Link

CONTACT = "contact_sensor"
MAX_AGE = 1.0
_LOGGER = logging.getLogger(__name__)


def live(state: State | None) -> bool:
    return bool(
        state and state.state in ("on", "off") and not state.attributes.get("restored")
    )


def setup(hass: HomeAssistant, entry: SesameEntry) -> None:
    runtime = entry.runtime_data
    if not isinstance(runtime.protocol, Client):
        return
    unsubscribe: Callable[[], None] | None = None
    latest: State | None = None

    @callback
    def clear() -> None:
        nonlocal unsubscribe, latest
        latest = None
        if unsubscribe:
            unsubscribe()
            unsubscribe = None

    def bind() -> None:
        nonlocal unsubscribe
        clear()
        options = entry.options
        entity = options.get(CONTACT)
        if not entity or options.get(READ_ONLY):
            return
        since = datetime.now(UTC)

        def eligible(link: Link, edge: State) -> bool:
            current = hass.states.get(entity)
            age = (datetime.now(UTC) - edge.last_changed).total_seconds()
            return bool(
                latest is edge
                and hass.state is CoreState.running
                and entry.state is ConfigEntryState.LOADED
                and entry.disabled_by is None
                and entry.options is options
                and entry.runtime_data is runtime
                and runtime.link is link
                and runtime.session_start
                and edge.last_changed >= max(since, runtime.session_start)
                and 0 <= age < MAX_AGE
                and live(current)
                # Forced repeats change last_changed; only the original edge ages.
                and current.state == edge.state
                and runtime.protocol.ops_delay == OpsDelay(5)
                and link.calibration is None
            )

        async def forward(link: Link, edge: State) -> None:
            try:
                async with asyncio.timeout(MAX_AGE):
                    await link.wait_slot()
                if eligible(link, edge):
                    await link.report_contact(edge.state == "on")
            except TRANSPORT_ERRORS:
                _LOGGER.warning(
                    "Contact report missed or uncertain; check lock manually"
                )

        @callback
        def changed(event) -> None:
            nonlocal latest
            old, new = event.data["old_state"], event.data["new_state"]
            if not live(old) or not live(new):
                latest = None
                return
            if old.state == new.state:
                return
            latest = new
            link = runtime.link
            if link and eligible(link, new):
                # Recheck after yielding: a reversal can supersede this edge,
                # but cannot cancel or retry a write already in progress.
                entry.async_create_task(
                    hass, forward(link, new), "Sesame contact", eager_start=False
                )

        unsubscribe = async_track_state_change_event(hass, [entity], changed)

    async def updated(hass: HomeAssistant, changed_entry: SesameEntry) -> None:
        if (
            changed_entry.state is ConfigEntryState.LOADED
            and changed_entry.runtime_data is runtime
        ):
            bind()

    entry.async_on_unload(clear)
    entry.async_on_unload(entry.add_update_listener(updated))
    bind()
