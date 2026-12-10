"""BLE client for JURA coffee machines."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
import contextlib
from dataclasses import dataclass, field
import logging
import time
from typing import Any

from bleak import BleakClient
from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
from bleak_retry_connector import establish_connection

from . import encryption

_LOGGER = logging.getLogger(__name__)

# keep the connection open this long after the last activity
ACTIVE_TIME = 120
# drop a queued fire-and-forget command if it was not sent within this time
COMMAND_TIME = 15
# the official app sends the heartbeat every 6 seconds (10 is too late)
HEARTBEAT_INTERVAL = 6
# main loop resolution
TICK = 1
# max time to wait for a queued read/write when the caller awaits it
OP_TIMEOUT = 30
# max time to wait for the connection when a read is requested
CONNECT_TIMEOUT = 20
# pause between connection attempts, doubled after every failure
RETRY_DELAY = 1
MAX_RETRY_DELAY = 15

HEARTBEAT = bytes([0x00, 0x7F, 0x80])

# reasons for the last failed connection, see Client.last_error
ERROR_NO_CONNECTABLE_PATH = "no_connectable_path"
ERROR_CONNECT_FAILED = "connect_failed"

type BLEDeviceCallback = Callable[[], BLEDevice | None]


class UUIDs:
    """BLE characteristic UUIDs."""

    # https://github.com/Jutta-Proto/protocol-bt-cpp?tab=readme-ov-file#bluetooth-characteristics
    # Start product
    START_PRODUCT = "5a401525-ab2e-2548-c435-08c300000710"
    # Heartbeat
    P_MODE = "5a401529-ab2e-2548-c435-08c300000710"
    # Statistics
    STATS_COMMAND = "5a401533-ab2e-2548-c435-08c300000710"
    STATS_DATA = "5A401534-ab2e-2548-c435-08c300000710"
    # Status
    MACHINE_STATUS = "5a401524-ab2e-2548-c435-08c300000710"


@dataclass
class Operation:
    """One GATT operation, executed by the connection loop."""

    uuid: str
    data: bytes | None = None  # None means read
    decrypt: bool = False
    # fire-and-forget commands are replaced by a newer one for the same uuid
    replaceable: bool = False
    expires: float = 0
    future: asyncio.Future[bytes | None] | None = field(default=None, repr=False)


class CommandExpired(TimeoutError):
    """A queued command was not sent in time."""


class Client:
    """BLE client.

    A single loop owns the GATT connection. Every read and write goes through
    a queue executed by this loop, so heartbeats, commands and polling never
    run concurrently on the connection.

    The BLE device is looked up through ``ble_device_callback`` right before
    every connection attempt. In Home Assistant this returns the device of a
    connectable scanner (adapter or active proxy), even when the machine was
    discovered through a passive one, or None when no connectable scanner
    hears the machine.
    """

    def __init__(
        self,
        device: BLEDevice,
        callback: Callable[[bool], None] | None = None,
        key: int = 0,
        ble_device_callback: BLEDeviceCallback | None = None,
    ) -> None:
        """Initialize the client."""
        self.device = device
        self.callback = callback
        self.client: BleakClient | None = None
        self.key = key
        self.ble_device_callback = ble_device_callback

        self.ping_task: asyncio.Task[None] | None = None
        self.ping_time = 0.0
        self.last_error: str | None = None
        # set by close(), no new connections after that
        self.closed = False

        self.queue: deque[Operation] = deque()
        self.wake = asyncio.Event()
        self.connected = asyncio.Event()

    @property
    def is_connected(self) -> bool:
        """Return True while a GATT connection is open."""
        return self.connected.is_set()

    def ping(self, active_time: float = ACTIVE_TIME) -> None:
        """Keep (or open) the connection for ``active_time`` seconds."""
        if self.closed:
            return
        self.ping_time = max(self.ping_time, time.time() + active_time)

        if not self.ping_task:
            self.ping_task = asyncio.get_running_loop().create_task(
                self._ping_loop(), name=f"jura {self.device.address}"
            )

    def ping_cancel(self) -> None:
        """Close the connection as soon as possible."""
        self.ping_time = 0
        self.wake.set()

    async def disconnect(self) -> None:
        """Close the connection now and wait until the loop has stopped.

        A later ping() connects again.
        """
        self.ping_cancel()
        if task := self.ping_task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._fail_pending()

    async def close(self) -> None:
        """Close the connection for good, used on unload."""
        self.closed = True
        await self.disconnect()

    def send(
        self, data: bytes, uuid: str = UUIDs.START_PRODUCT
    ) -> asyncio.Future[bytes | None]:
        """Queue a fire-and-forget command.

        A newer command for the same characteristic replaces a pending one,
        and a command not sent within COMMAND_TIME seconds is dropped.

        The returned future may be awaited for feedback: it resolves when the
        command was written or replaced by a newer one, and raises when the
        write failed or the command expired.
        """
        future: asyncio.Future[bytes | None] = (
            asyncio.get_running_loop().create_future()
        )
        if self.closed:
            future.set_exception(ConnectionError("client closed"))
            return future

        for op in list(self.queue):
            if op.replaceable and op.uuid == uuid:
                self.queue.remove(op)
                if op.future and not op.future.done():
                    op.future.set_result(None)

        self.queue.append(
            Operation(
                uuid=uuid,
                data=bytes(data),
                replaceable=True,
                expires=time.time() + COMMAND_TIME,
                future=future,
            )
        )
        self.ping()
        self.wake.set()
        return future

    async def write(self, data: bytes, uuid: str, timeout: float = OP_TIMEOUT) -> None:
        """Queue a write and wait for its result. Raises on GATT error."""
        await self._run(Operation(uuid=uuid, data=bytes(data)), timeout)

    async def read(
        self, uuid: str, decrypt: bool = False, timeout: float = OP_TIMEOUT
    ) -> bytes | None:
        """Queue a read and wait for its (optionally decrypted) value."""
        return await self._run(Operation(uuid=uuid, decrypt=decrypt), timeout)

    async def wait_connected(self, timeout: float | None = None) -> bool:
        """Open the connection if needed and wait until it is ready.

        Returns early with False when the connection loop gave up, for
        example because no connectable scanner hears the machine.
        """
        self.ping()
        if self.connected.is_set():
            return True
        if self.closed:
            return False

        waiter = asyncio.ensure_future(self.connected.wait())
        waits: set[asyncio.Future[Any]] = {waiter}
        if self.ping_task:
            waits.add(self.ping_task)
        try:
            await asyncio.wait(
                waits,
                timeout=CONNECT_TIMEOUT if timeout is None else timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            waiter.cancel()
        return self.connected.is_set()

    def _resolve_device(self) -> BLEDevice | None:
        if self.ble_device_callback is None:
            return self.device
        if device := self.ble_device_callback():
            self.device = device
        return device

    async def _run(self, op: Operation, timeout: float) -> bytes | None:
        if self.closed:
            raise ConnectionError("client closed")
        future: asyncio.Future[bytes | None] = (
            asyncio.get_running_loop().create_future()
        )
        op.future = future
        self.queue.append(op)
        self.ping()
        self.wake.set()
        return await asyncio.wait_for(future, timeout)

    async def _execute(self, op: Operation) -> bytes | None:
        assert self.client is not None
        if op.data is None:
            data = bytes(await self.client.read_gatt_char(op.uuid))
            if op.decrypt:
                return encryption.encdec(list(data), self.key)
            return data

        await self.client.write_gatt_char(
            op.uuid, data=encrypt(op.data, self.key), response=True
        )
        return None

    async def _process_queue(self) -> None:
        while self.queue:
            op = self.queue.popleft()

            if op.future and op.future.done():
                continue  # caller gave up (timeout)

            if op.replaceable and time.time() > op.expires:
                _LOGGER.debug("command expired: %s", op)
                if op.future:
                    op.future.set_exception(CommandExpired())
                continue

            try:
                result = await self._execute(op)
            except Exception as e:
                if op.future is None:
                    _LOGGER.warning("command error: %s", op, exc_info=e)
                elif not op.future.done():
                    # the caller may have given up while it was running
                    op.future.set_exception(e)
                if not self.client or not self.client.is_connected:
                    raise
                continue

            if op.future and not op.future.done():
                op.future.set_result(result)

    async def _heartbeat(self) -> None:
        assert self.client is not None
        # important dummy write to keep the connection
        # https://github.com/Jutta-Proto/protocol-bt-cpp?tab=readme-ov-file#heartbeat
        try:
            await self.client.write_gatt_char(
                UUIDs.P_MODE, data=encrypt(HEARTBEAT, self.key), response=True
            )
            _LOGGER.debug("heartbeat sent")
        except Exception as e:
            # we log as info as this is expected if the device is off
            _LOGGER.info("heartbeat error", exc_info=e)
            if not self.client.is_connected:
                raise

    async def _wait_tick(self) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.wake.wait(), TICK)
        self.wake.clear()

    async def _ping_loop(self) -> None:
        delay: float = RETRY_DELAY
        try:
            while time.time() < self.ping_time:
                device = self._resolve_device()
                if device is None:
                    # no adapter or active proxy hears the machine right now,
                    # retrying is pointless until it shows up again
                    _LOGGER.debug(
                        "%s: no connectable Bluetooth path", self.device.address
                    )
                    self.last_error = ERROR_NO_CONNECTABLE_PATH
                    self.ping_time = 0
                    break

                if await self._connection(device):
                    delay = RETRY_DELAY
                else:
                    delay = min(delay * 2, MAX_RETRY_DELAY)

                if time.time() < self.ping_time:
                    await asyncio.sleep(delay)
        finally:
            self._fail_pending()
            self.ping_task = None

    async def _connection(self, device: BLEDevice) -> bool:
        """Connect once and run the queue until the connection ends.

        Returns True when a connection was established.
        """
        established = False
        try:
            self.client = await establish_connection(
                BleakClient,
                device,
                device.address,
                ble_device_callback=lambda: self._resolve_device() or device,
            )
            established = True
            self.last_error = None
            self.connected.set()
            if self.callback:
                self.callback(True)

            last_heartbeat = 0.0
            while time.time() < self.ping_time:
                if not self.client.is_connected:
                    # the machine dropped the connection: connect again
                    # instead of using a dead client until ping_time ends
                    _LOGGER.debug("connection lost, reconnecting")
                    break

                await self._process_queue()

                if time.time() - last_heartbeat >= HEARTBEAT_INTERVAL:
                    await self._heartbeat()
                    last_heartbeat = time.time()

                await self._wait_tick()
        except (TimeoutError, BleakError):
            _LOGGER.debug("connection error", exc_info=True)
        except Exception:
            _LOGGER.warning("connection error", exc_info=True)
        finally:
            if not established:
                self.last_error = ERROR_CONNECT_FAILED
            self.connected.clear()

            if self.client:
                try:
                    await self.client.disconnect()
                except Exception as e:
                    _LOGGER.debug("disconnect error", exc_info=e)
                self.client = None

            if self.callback:
                self.callback(False)

        return established

    def _fail_pending(self) -> None:
        while self.queue:
            op = self.queue.popleft()
            if op.future and not op.future.done():
                op.future.set_exception(ConnectionError("connection closed"))

    async def read_statistics_data(
        self, timeout: float | None = None, retries: int = 30
    ) -> bytes | None:
        """Read statistics data from the device."""
        _LOGGER.debug("Reading Jura statistics...")

        if not await self.wait_connected(timeout):
            _LOGGER.debug("Failed to establish connection")
            return None

        try:
            # Send statistics request command
            # https://github.com/Jutta-Proto/protocol-bt-cpp?tab=readme-ov-file#writing-1
            await self.write(bytes([0x2A, 0x00, 0x01, 0xFF, 0xFF]), UUIDs.STATS_COMMAND)

            # Wait for statistics to be ready
            # https://github.com/Jutta-Proto/protocol-bt-cpp?tab=readme-ov-file#reading
            for _ in range(retries):
                status = await self.read(UUIDs.STATS_COMMAND)
                if status and status[1] != 225:  # 225 means not ready
                    break
                await asyncio.sleep(0.8)
            else:
                _LOGGER.info("Device not ready for statistics reading")
                return None

            # Read statistics data
            # https://github.com/Jutta-Proto/protocol-bt-cpp?tab=readme-ov-file#statistics-data
            return await self.read(UUIDs.STATS_DATA, decrypt=True)
        except Exception as e:
            _LOGGER.info("Error reading statistics", exc_info=e)
            return None

    async def read_machine_status(self) -> bytes | None:
        """Read machine status from the device."""
        _LOGGER.debug("Reading Jura machine status...")

        if not await self.wait_connected():
            _LOGGER.debug("Failed to establish connection")
            return None

        try:
            data = await self.read(UUIDs.MACHINE_STATUS, decrypt=True)
            _LOGGER.debug("Machine status data: %s", data)
            return data
        except Exception as e:
            _LOGGER.info("Error reading machine status", exc_info=e)
            return None


def encrypt(data: bytes | bytearray | list[int], key: int) -> bytes:
    """Encrypt data, the first byte is replaced by the key."""
    buf = bytearray(data)
    buf[0] = key
    return encryption.encdec(buf, key)
