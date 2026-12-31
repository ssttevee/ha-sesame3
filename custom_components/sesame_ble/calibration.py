"""Manual calibration on the authenticated entry, independent of enrollment."""

import asyncio
from time import monotonic

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.data_entry_flow import AbortFlow
from pysesame_os3 import Endpoints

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
    _write: asyncio.Task[str | None] | None = None
    _verification: asyncio.Task[str | None] | None = None

    def _save_once(self, write, verify, action: str, finish: str) -> ConfigFlowResult:
        """Only approval starts a write. Core owns and cancels each progress task."""
        if self._write is None:
            self._verify = verify
            self._action = action
            self._finish = finish
            self._write = self.hass.async_create_task(write())
        return self._progress_result()

    def _progress_result(self) -> ConfigFlowResult:
        return self.async_show_progress(
            step_id="saving",
            progress_action=self._action if self._verification else "saving",
            progress_task=self._verification or self._write,
        )

    async def async_step_saving(self, user_input=None) -> ConfigFlowResult:
        task = self._verification or self._write
        if not task.done():
            return self._progress_result()
        self._reason = task.result()
        if not self._reason and self._verification is None:
            self._verification = self.hass.async_create_task(self._verify())
            return self._progress_result()
        return self.async_show_progress_done(next_step_id=self._finish)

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

    async def async_step_calibrate(self, user_input=None) -> ConfigFlowResult:
        if self.config_entry.options.get(READ_ONLY):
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
        self._runtime = runtime
        self._data = self.config_entry.data
        self._options = self.config_entry.options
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
            or self.config_entry.state is not ConfigEntryState.LOADED
            or self.config_entry.disabled_by is not None
            or runtime is not self._runtime
            or self.config_entry.data is not self._data
            or self.config_entry.options is not self._options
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
        self._check_position()
        return self._save_once(
            self._write_positions, self._verify_positions, "verify_positions", "positions_saved"
        )

    def _check_position(self) -> Link:
        link = self._current()
        try:
            if self._sample(link) == self._pair.unlocked:
                return link
        except ValueError:
            pass
        raise AbortFlow("calibration_expired")

    async def _write_positions(self) -> str | None:
        try:
            link = self._check_position()
        except AbortFlow as err:
            return err.reason
        try:
            await link.calibrate(self._owner, self._pair)
        except TRANSPORT_ERRORS:
            if link.failure is Failure.REJECTED:
                return "calibration_rejected"
            return "calibration_unverified"
        return None

    async def _verify_positions(self) -> str:
        try:
            if await verify(self._runtime, self._pair):
                return "calibrated"
        except TRANSPORT_ERRORS:
            pass
        return "calibration_unverified"

    async def async_step_positions_saved(self, user_input=None) -> ConfigFlowResult:
        return self.async_abort(reason=self._reason)
