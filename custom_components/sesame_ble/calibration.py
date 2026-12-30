"""Manual calibration on the authenticated entry, independent of enrollment."""

import asyncio
from time import monotonic

import voluptuous as vol
from homeassistant.config_entries import ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.data_entry_flow import AbortFlow
from sesame_protocol import Endpoints

from . import READ_ONLY, Sesame
from .ble import TRANSPORT_ERRORS, Failure, Link

CAPTURE_TIMEOUT = 120
SAMPLE_AGE = 20
READBACK_TIMEOUT = 45


async def verify(runtime: Sesame, pair: Endpoints) -> bool:
    """The writing link has been invalidated: only a new login can publish."""
    changed = asyncio.Event()
    runtime.listeners.add(changed.set)
    try:
        async with asyncio.timeout(READBACK_TIMEOUT):
            while not runtime.status or not runtime.link:
                await changed.wait()
                changed.clear()
            return pair.matches(await runtime.link.wait_settings())
    finally:
        runtime.listeners.discard(changed.set)


class CalibrationOptions(OptionsFlow):
    _link: Link | None = None
    _timer: asyncio.TimerHandle | None = None

    @callback
    def async_remove(self) -> None:
        self._release()
        super().async_remove()

    def _release(self) -> None:
        if self._timer:
            self._timer.cancel()
        if self._link and self._link.calibration is self._owner:
            self._link.calibration = None
        self._link = None

    def start_calibration(self, read_only: bool) -> ConfigFlowResult:
        if read_only or self.config_entry.options.get(READ_ONLY):
            raise AbortFlow("calibration_read_only")
        runtime = getattr(self.config_entry, "runtime_data", None)
        link = runtime and runtime.link
        if not link or link.calibration is not None:
            raise AbortFlow("calibration_unavailable")
        try:
            link.check_idle()
        except ConnectionError:
            raise AbortFlow("calibration_unavailable") from None
        self._owner = link.calibration = object()
        self._link = link
        self._settings = link.protocol.settings
        self._baseline = link.protocol.status
        self._timer = self.hass.loop.call_later(CAPTURE_TIMEOUT, self._release)
        return self._capture_form("capture_locked")

    def _capture_form(self, step: str, invalid: bool = False) -> ConfigFlowResult:
        return self.async_show_form(
            step_id=step,
            data_schema=vol.Schema({}),
            errors={"base": "invalid_sample"} if invalid else {},
        )

    def _current(self) -> Link:
        if self.config_entry.options.get(READ_ONLY):
            raise AbortFlow("calibration_read_only")
        runtime = getattr(self.config_entry, "runtime_data", None)
        link = self._link
        if (
            not link
            or not runtime
            or runtime.link is not link
            or link.calibration is not self._owner
            or link.protocol.settings != self._settings
        ):
            raise AbortFlow("calibration_expired")
        try:
            link.check_idle()
        except ConnectionError:
            raise AbortFlow("calibration_expired") from None
        return link

    def _sample(self, link: Link) -> int:
        status = link.protocol.status
        if (
            not status
            or status is self._baseline
            or monotonic() - link.sample_time > SAMPLE_AGE
        ):
            raise ValueError
        return Endpoints.sample(status)

    async def async_step_capture_locked(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        link = self._current()
        if user_input is None:
            return self._capture_form("capture_locked")
        try:
            self._locked = self._sample(link)
        except ValueError:
            return self._capture_form("capture_locked", invalid=True)
        self._baseline = link.protocol.status
        return self._capture_form("capture_unlocked")

    async def async_step_capture_unlocked(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        link = self._current()
        if user_input is None:
            return self._capture_form("capture_unlocked")
        try:
            self._pair = Endpoints(self._locked, self._sample(link))
        except ValueError:
            return self._capture_form("capture_unlocked", invalid=True)
        return self._review()

    def _review(self) -> ConfigFlowResult:
        return self.async_show_form(
            step_id="confirm_calibration",
            description_placeholders={
                "locked": str(self._pair.locked),
                "unlocked": str(self._pair.unlocked),
                "name": self.config_entry.title,
            },
            data_schema=vol.Schema({vol.Required("confirm", default=False): bool}),
        )

    async def async_step_confirm_calibration(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        if user_input is None:
            return self._review()
        if user_input.get("confirm") is not True:
            return self.async_abort(reason="calibration_cancelled")
        link = self._current()
        try:
            if self._sample(link) != self._pair.unlocked:
                raise ValueError
        except ValueError:
            return self.async_abort(reason="calibration_expired")
        runtime = self.config_entry.runtime_data
        try:
            await link.calibrate(self._owner, self._pair)
            if await verify(runtime, self._pair):
                return self.async_abort(reason="calibrated")
        except TRANSPORT_ERRORS:
            if link.failure is Failure.REJECTED:
                return self.async_abort(reason="calibration_rejected")
        return self.async_abort(reason="calibration_unverified")
