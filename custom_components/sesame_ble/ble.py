"""One single-use link per connection. All callbacks run on the HA loop."""

import asyncio
import logging
from collections.abc import Callable
from contextlib import suppress
from enum import StrEnum
from time import monotonic

import bleak
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
from bleak_retry_connector import establish_connection
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
from pysesame_os3 import (
    Client,
    ContactReply,
    Endpoints,
    LoginAuthenticationError,
    ProtocolError,
    Reply,
    Settings,
    Status,
    TouchClient,
    TouchStatus,
)

SERVICE = "0000fd81-0000-1000-8000-00805f9b34fb"
WRITE = "16860002-a5ae-9856-b6d3-dbb4c676993e"
NOTIFY = "16860003-a5ae-9856-b6d3-dbb4c676993e"
LOGIN_TIMEOUT = 30
COMMAND_TIMEOUT = 15
FRAGMENT_TIMEOUT = 5
LINK_CHECK_INTERVAL = 10
# A closed D-Bus socket can surface as EOFError outside establish_connection.
TRANSPORT_ERRORS = (BleakError, OSError, EOFError)


class Failure(StrEnum):
    """Only fixed categories may cross into diagnostics."""

    NO_ROUTE = "no_connectable_device"
    CONNECT = "connection_transport"
    TIMEOUT = "connection_timeout"
    AUTH = "login_authentication"
    PROTOCOL = "protocol"
    FRAGMENT = "fragment_timeout"
    DISCONNECTED = "disconnected"
    REJECTED = "command_rejected"
    COMMAND_TIMEOUT = "command_timeout"
    COMMAND_TRANSPORT = "command_transport"
    MOTOR = "motor_fault"
    CLUTCH = "clutch_flag"


class MechanicalError(ConnectionError):
    """An authenticated mechanical indication prevented confirmation."""

    def __init__(self, reason: Failure):
        self.reason = reason
        super().__init__(
            "Sesame reported a motor fault"
            if reason is Failure.MOTOR
            else "Sesame command unconfirmed: clutch flag set"
        )


class Link:
    def __init__(
        self,
        protocol: Client | TouchClient,
        publish: Callable[[Status | TouchStatus | Settings | None], None],
        settings_changed: Callable[[], None] | None = None,
    ):
        self.protocol = protocol
        self.publish = publish
        self._settings_changed = settings_changed
        self.device: bleak.BleakClient | None = None
        self.tx: BleakGATTCharacteristic
        self.closed = asyncio.Event()
        self._challenge = asyncio.Event()
        self._fresh = asyncio.Event()
        self._settings_received = asyncio.Event()
        self._released = asyncio.Event()
        self._login: tuple[bytes, ...] = ()
        self._partial: asyncio.TimerHandle | None = None
        self._pending: asyncio.Event | None = None
        self._intent: bool | None = None
        self.moving_to_locked: bool | None = None
        self._accepted = False
        self._position: bool | None = None
        self.failure: Failure | None = None
        self._mechanical_error: Failure | None = None
        self._writing: asyncio.Timeout | None = None
        self._online = False
        self.phase: Callable[[str], None] | None = None
        self.response: Callable[[int], None] | None = None
        self._sent: float | None = None
        self.sample_time = 0.0
        self.calibration: object | None = None

    async def open(
        self,
        hass: HomeAssistant,
        address: str,
        *,
        check_target: Callable[[], bool] | None = None,
    ) -> None:
        def guard() -> None:
            if check_target and not check_target():
                self.invalidate(Failure.NO_ROUTE)
                raise ConnectionError

        def resolve() -> BLEDevice:
            guard()
            current = bluetooth.async_ble_device_from_address(
                hass, address, connectable=True
            )
            if current is None:
                self.invalidate(Failure.NO_ROUTE)
                raise ConnectionError
            return current

        device = resolve()
        if self.phase:
            self.phase("connecting")
        async with asyncio.timeout(LOGIN_TIMEOUT):
            self.device = await establish_connection(
                # HA installs its proxy-aware wrapper at Bluetooth setup.
                bleak.BleakClient,
                device,
                address,
                disconnected_callback=self._disconnected,
                max_attempts=1,
                use_services_cache=False,
                ble_device_callback=resolve,
            )
            self._check()
            service = self.device.services.get_service(SERVICE)
            if service is None:
                raise ConnectionError
            # BlueZ enumeration is unordered. The first write handle can be dead.
            ordered = sorted(service.characteristics, key=lambda char: char.handle)
            chars = {char.uuid: char for char in ordered}
            if WRITE not in chars or NOTIFY not in chars:
                raise ConnectionError
            self.tx = chars[WRITE]
            if self.phase:
                self.phase("authenticating")
            await self.device.start_notify(chars[NOTIFY], self._receive)
            await self._challenge.wait()
            guard()
            await self._write(self._login)
            await self._fresh.wait()
            self._check()
            guard()
            self._online = True
            self.publish(self.protocol.status)

    async def wait_closed(self) -> None:
        """Catch missed callbacks using local Bleak state, never notification age."""
        assert self.device is not None  # Only after open() succeeds.
        while not self.closed.is_set():
            try:
                await asyncio.wait_for(self.closed.wait(), LINK_CHECK_INTERVAL)
            except TimeoutError:
                if not self.closed.is_set() and not self.device.is_connected:
                    self.invalidate(Failure.DISCONNECTED)

    @property
    def command_pending(self) -> bool:
        return self._pending is not None

    def check_idle(self) -> None:
        self._check()
        self._check_slot()

    def _check_slot(self) -> None:
        if (
            isinstance(self.protocol, TouchClient)
            or not self._online
            or self._pending
            or not self.protocol.ready
        ):
            raise ConnectionError

    async def wait_settings(self) -> Settings:
        await self._settings_received.wait()
        self.check_idle()
        if self.protocol.settings is None:
            raise ConnectionError
        return self.protocol.settings

    async def calibrate(self, owner: object, pair: Endpoints) -> None:
        """One shot. End this session even on acceptance to force real readback."""
        self.check_idle()
        if self.calibration is not owner or owner is None:
            raise ConnectionError
        self._pending = asyncio.Event()
        self._accepted = False
        try:
            async with asyncio.timeout(COMMAND_TIMEOUT):
                await self._write(self.protocol.calibrate(pair))
                while not self._accepted:
                    self._check()
                    self._pending.clear()
                    await self._pending.wait()
                self._check()
        finally:
            self.invalidate()
            self._pending = None

    async def set_post_close(self) -> None:
        await self._execute(lambda: self.protocol.set_ops_delay(5))
        # Some firmware only publishes the setting during login.
        self.invalidate()

    async def wait_slot(self) -> None:
        while self._pending:
            self._check()
            self._released.clear()
            await self._released.wait()

    async def report_contact(self, opened: bool) -> None:
        """Reserve through GATT write, not through a hypothetical reply."""
        self.check_idle()
        if self.calibration is not None or not isinstance(self.protocol, Client):
            raise ConnectionError
        self._pending = asyncio.Event()
        try:
            async with asyncio.timeout(2):
                await self._write(self.protocol.report_contact(opened))
                self._check()
        except BaseException:
            self.invalidate(Failure.COMMAND_TRANSPORT)
            raise
        finally:
            self._pending = None
            self._released.set()

    async def command(self, locked: bool) -> None:
        await self._execute(
            lambda: self.protocol.lock() if locked else self.protocol.unlock(),
            locked=locked,
        )

    async def set_auto_lock(self, seconds: int) -> None:
        await self._execute(lambda: self.protocol.set_auto_lock(seconds), delay=seconds)

    async def set_time(self, epoch: int) -> None:
        await self._execute(lambda: self.protocol.set_time(epoch))

    async def _execute(
        self,
        build: Callable[[], tuple[bytes, ...]],
        *,
        locked: bool | None = None,
        delay: int | None = None,
    ) -> None:
        # Reject overlap rather than queueing intent across a disconnect.
        # Check transport inside the try so silent disconnects invalidate the link.
        self._check_slot()
        if self.calibration is not None:
            raise ConnectionError
        self._pending = asyncio.Event()
        self._intent = locked
        before = self.protocol.settings
        self._accepted = False
        self._position = None
        self._mechanical_error = None
        try:
            async with asyncio.timeout(COMMAND_TIMEOUT):
                self._check()
                packets = build()
                self._sent = monotonic()
                await self._write(packets)
                while True:
                    if self._mechanical_error:
                        raise MechanicalError(self._mechanical_error)
                    self._check()
                    # Every settings publish creates a new immutable snapshot,
                    # even when the value is unchanged. Never confirm from cache.
                    current = self.protocol.settings
                    confirmed = delay is None or (
                        current is not None
                        and current is not before
                        and current.auto_lock_seconds == delay
                    )
                    if (
                        self._accepted
                        and confirmed
                        and (locked is None or self._position is locked)
                    ):
                        return
                    self._pending.clear()
                    await self._pending.wait()
        except MechanicalError:
            # Keep the reported position online only if the reply slot cleared.
            if not self._accepted:
                self.invalidate()
            raise
        except TRANSPORT_ERRORS as err:
            self.invalidate(
                Failure.COMMAND_TIMEOUT
                if isinstance(err, TimeoutError)
                else Failure.COMMAND_TRANSPORT
            )
            if self._mechanical_error:
                raise MechanicalError(self._mechanical_error) from None
            raise
        except BaseException:
            self.invalidate()
            raise
        finally:
            self._sent = None
            self._pending = None
            self._released.set()
            self._intent = None
            self.moving_to_locked = None

    def _motion(self, previous: Status | None, current: Status) -> bool | None:
        """Require observed progress, not just a command or retained target."""
        settings = self.protocol.settings
        if (
            self._intent is None
            or self._mechanical_error
            or not settings
            or not previous
            or current.stopped
            or current.motor_critical
            or current.clutch_failed
            or current.in_lock_range
            or current.in_unlock_range
        ):
            return None
        start, end = settings.unlock_position, settings.lock_position
        if not self._intent:
            start, end = end, start
        if current.target == end and (
            start <= previous.position < current.position < end
            or start >= previous.position > current.position > end
        ):
            return self._intent
        return None

    def _check(self) -> None:
        if self.closed.is_set() or not self.device or not self.device.is_connected:
            raise ConnectionError

    async def _write(self, packets: tuple[bytes, ...]) -> None:
        for packet in packets:
            self._check()
            assert self.device is not None
            # The enclosing login/command deadline bounds the write. Also
            # interrupt a stuck backend on loss, without cancelling HA's caller.
            try:
                async with asyncio.timeout(None) as writing:
                    self._writing = writing
                    await self.device.write_gatt_char(self.tx, packet, response=False)
            except TimeoutError:
                if self.closed.is_set():
                    raise ConnectionError from None
                raise
            finally:
                self._writing = None

    def _receive(self, char: BleakGATTCharacteristic, data: bytearray) -> None:
        if self.closed.is_set():
            return
        try:
            previous = self.protocol.status
            result = self.protocol.feed(bytes(data))
        except LoginAuthenticationError:
            self.invalidate(Failure.AUTH)
            return
        except ProtocolError:
            self.invalidate(Failure.PROTOCOL)
            return
        if data[0] >> 1:
            self._cancel_partial()
        elif self._partial is None:
            self._partial = asyncio.get_running_loop().call_later(
                FRAGMENT_TIMEOUT, self.invalidate, Failure.FRAGMENT
            )
        if result.writes:
            self._login = result.writes
            self._challenge.set()
        if isinstance(result.event, TouchStatus):
            self._fresh.set()
            if self._online:
                self.publish(result.event)
        elif isinstance(result.event, Status):
            self.sample_time = monotonic()
            self._fresh.set()
            if self._online:
                self.moving_to_locked = self._motion(previous, result.event)
                self.publish(result.event)
            if self._pending and self._intent is not None:
                # Multiple notifications may arrive before command() resumes.
                if result.event.motor_critical:
                    self._mechanical_error = Failure.MOTOR
                elif result.event.clutch_failed and not self._mechanical_error:
                    self._mechanical_error = Failure.CLUTCH
                self._position = result.event.locked
                self._pending.set()
        elif isinstance(result.event, ContactReply):
            if result.event.result:
                logging.getLogger(__name__).warning(
                    "Contact report rejected; verify door and lock manually"
                )
        elif isinstance(result.event, Settings):
            self._settings_received.set()
            if not self._online:
                return
            # Do not evaluate an old position against a new calibration.
            if self.moving_to_locked is not None:
                self.moving_to_locked = None
                self.publish(result.event)
            elif self._settings_changed:
                self._settings_changed()
            if self._pending:
                self._pending.set()
        elif isinstance(result.event, Reply) and self._pending:
            # The protocol matches the pending opcode; ContactReply is separate.
            if self.response and self._sent is not None:
                self.response(round((monotonic() - self._sent) * 1000))
                self._sent = None
            if result.event.result:
                self.invalidate(Failure.REJECTED)
                return
            self._accepted = True
            self._pending.set()

    def _cancel_partial(self) -> None:
        if self._partial:
            self._partial.cancel()
            self._partial = None

    def _disconnected(self, device: bleak.BleakClient) -> None:
        if self.device is None or self.device is device:
            self.invalidate(Failure.DISCONNECTED)

    def invalidate(self, failure: Failure | None = None) -> None:
        if self.closed.is_set():
            return
        self.failure = failure
        self.closed.set()
        self._released.set()
        self._settings_received.set()
        self.calibration = None
        if self._writing and not self._writing.expired():
            self._writing.reschedule(0)
        self._online = False
        if self._pending:
            self.moving_to_locked = None
            self._pending.set()
        self._challenge.set()
        self._fresh.set()
        self._cancel_partial()
        self.protocol.disconnect()
        self.publish(None)

    async def close(self) -> None:
        self.invalidate()
        if self.device:
            with suppress(*TRANSPORT_ERRORS):
                async with asyncio.timeout(5):
                    await self.device.disconnect()
