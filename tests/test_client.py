import asyncio

from custom_components.jura.core import client as client_module
from custom_components.jura.core.client import HEARTBEAT, Client, UUIDs, encrypt
from custom_components.jura.core.encryption import encdec

KEY = 0x2A


class FakeBleakClient:
    """Records GATT operations, answers reads with encrypted payloads."""

    def __init__(self, reads: dict[str, bytes] | None = None):
        self.ops: list[tuple] = []
        self.reads = reads or {}
        self.is_connected = True
        self.busy = False

    async def _io(self):
        # detect concurrent GATT access
        assert not self.busy, "concurrent GATT operation"
        self.busy = True
        await asyncio.sleep(0)
        self.busy = False

    async def write_gatt_char(self, uuid, data, response=False):
        await self._io()
        self.ops.append(("write", uuid, encdec(data, KEY)))

    async def read_gatt_char(self, uuid):
        await self._io()
        self.ops.append(("read", uuid))
        return encdec(self.reads[uuid], KEY)

    async def disconnect(self):
        self.is_connected = False


def run(coro):
    return asyncio.run(coro)


def make_client(fake: FakeBleakClient, monkeypatch) -> Client:
    async def establish_connection(*args, **kwargs):
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish_connection)
    monkeypatch.setattr(client_module, "TICK", 0.01)

    class Device:
        address = "00:11:22:33:44:55"

    return Client(Device(), key=KEY)


def test_encrypt_sets_key():
    data = encrypt(bytes([0x00, 0x7F, 0x80]), KEY)
    assert encdec(data, KEY) == bytes([KEY, 0x7F, 0x80])


def test_loop_serializes_operations(monkeypatch):
    status = bytes([KEY]) + bytes.fromhex("00040000040008000000000000000000000007")
    fake = FakeBleakClient(reads={UUIDs.MACHINE_STATUS: status})

    async def main():
        client = make_client(fake, monkeypatch)
        command = asyncio.ensure_future(
            client.write(b"\x00\x28\x00", UUIDs.START_PRODUCT)
        )
        data = await client.read_machine_status()
        await command
        await client.write(b"\x00\x47\xff", UUIDs.P_MODE)
        client.ping_cancel()
        await client.ping_task if client.ping_task else None
        return data

    data = run(main())
    assert data == status

    # first heartbeat comes after the queued product command
    assert fake.ops[0] == ("write", UUIDs.START_PRODUCT, bytes([KEY, 0x28, 0x00]))
    assert ("write", UUIDs.P_MODE, bytes([KEY]) + HEARTBEAT[1:]) in fake.ops
    assert ("read", UUIDs.MACHINE_STATUS) in fake.ops
    assert fake.ops[-1] == ("write", UUIDs.P_MODE, bytes([KEY, 0x47, 0xFF]))


def test_write_error_is_raised_to_caller(monkeypatch):
    fake = FakeBleakClient()

    async def failing_write(uuid, data, response=False):
        raise client_module.BleakError("write not permitted")

    fake.write_gatt_char = failing_write

    async def main():
        client = make_client(fake, monkeypatch)
        client.ping = lambda: None
        client.client = fake
        task = asyncio.ensure_future(client.write(b"\x00\x47\x01", UUIDs.P_MODE))
        await asyncio.sleep(0)
        await client._process_queue()
        try:
            await task
        except client_module.BleakError as e:
            return str(e)

    assert run(main()) == "write not permitted"


def test_late_result_after_caller_gave_up(monkeypatch):
    fake = FakeBleakClient()

    async def slow_read(uuid):
        await asyncio.sleep(0.05)
        return encdec(bytes([KEY, 0x01]), KEY)

    fake.read_gatt_char = slow_read

    async def main():
        client = make_client(fake, monkeypatch)
        client.ping = lambda: None
        client.client = fake
        task = asyncio.ensure_future(client.read(UUIDs.MACHINE_STATUS, timeout=0.01))
        await asyncio.sleep(0)
        # the caller times out while the read is still running; the late
        # result must not break the connection loop
        await client._process_queue()
        try:
            await task
        except TimeoutError:
            return "timeout"

    assert run(main()) == "timeout"


def test_no_connectable_path_stops_the_loop(monkeypatch):
    fake = FakeBleakClient()

    async def main():
        client = make_client(fake, monkeypatch)
        monkeypatch.setattr(client_module, "RETRY_DELAY", 0.01)
        client.ble_device_callback = lambda: None
        connected = await client.wait_connected(timeout=0.1)
        # the loop looks for a path until the deadline, then stops
        await asyncio.sleep(0.2)
        return connected, client.last_error, client.ping_task, client.ping_time

    connected, error, task, ping_time = run(main())
    assert connected is False
    assert error == client_module.ERROR_NO_CONNECTABLE_PATH
    assert task is None
    assert ping_time == 0
    assert fake.ops == []


def test_pending_read_fails_without_connectable_path(monkeypatch):
    async def main():
        client = make_client(FakeBleakClient(), monkeypatch)
        monkeypatch.setattr(client_module, "CONNECT_TIMEOUT", 0.05)
        monkeypatch.setattr(client_module, "RETRY_DELAY", 0.01)
        client.ble_device_callback = lambda: None
        try:
            await client.read(UUIDs.MACHINE_STATUS, timeout=5)
        except client_module.NotSent:
            return "failed"

    assert run(main()) == "failed"


def test_connect_uses_current_device(monkeypatch):
    fake = FakeBleakClient()
    used = []

    async def main():
        client = make_client(fake, monkeypatch)

        async def establish_connection(cls, device, name, **kwargs):
            used.append(device.address)
            assert kwargs["ble_device_callback"]() is proxy_device
            return fake

        monkeypatch.setattr(client_module, "establish_connection", establish_connection)

        class ProxyDevice:
            address = "00:11:22:33:44:55"

        proxy_device = ProxyDevice()
        client.ble_device_callback = lambda: proxy_device
        assert await client.wait_connected(timeout=5)
        assert client.is_connected
        assert client.device is proxy_device
        await client.close()
        return client.is_connected, fake.is_connected

    assert run(main()) == (False, False)
    assert used == ["00:11:22:33:44:55"]


def test_failed_connection_backs_off(monkeypatch):
    attempts = []
    sleeps = []

    async def main():
        client = make_client(FakeBleakClient(), monkeypatch)

        async def establish_connection(*args, **kwargs):
            attempts.append(1)
            raise client_module.BleakError("out of slots")

        real_sleep = asyncio.sleep

        async def fake_sleep(delay):
            sleeps.append(delay)
            if len(sleeps) >= 5:
                client.ping_cancel()
            await real_sleep(0)

        monkeypatch.setattr(client_module, "establish_connection", establish_connection)
        monkeypatch.setattr(client_module.asyncio, "sleep", fake_sleep)
        connected = await client.wait_connected(timeout=5)
        return connected, client.last_error

    connected, error = run(main())
    assert connected is False
    assert error == client_module.ERROR_CONNECT_FAILED
    assert sleeps[:5] == [2, 4, 8, 15, 15]


def test_dropped_connection_reconnects(monkeypatch):
    fake = FakeBleakClient()
    connects = []

    async def failing_heartbeat(uuid, data, response=False):
        # the machine drops the connection
        fake.is_connected = False
        raise client_module.BleakError("disconnected")

    fake.write_gatt_char = failing_heartbeat

    async def main():
        client = make_client(fake, monkeypatch)
        monkeypatch.setattr(client_module, "RETRY_DELAY", 0.01)

        async def establish_connection(*args, **kwargs):
            connects.append(1)
            if len(connects) >= 3:
                client.ping_cancel()
            fake.is_connected = len(connects) != 2
            return fake

        monkeypatch.setattr(client_module, "establish_connection", establish_connection)
        client.ping()
        await client.ping_task

    run(main())
    assert len(connects) == 3


def test_statistics_not_ready(monkeypatch):
    not_ready = bytes([KEY, 225])
    fake = FakeBleakClient(reads={UUIDs.STATS_COMMAND: encdec(not_ready, KEY)})

    async def main():
        client = make_client(fake, monkeypatch)
        real_sleep = asyncio.sleep

        async def fast_sleep(delay):
            await real_sleep(0)

        monkeypatch.setattr(client_module.asyncio, "sleep", fast_sleep)
        data = await client.read_statistics_data(retries=2)
        await client.close()
        return data

    assert run(main()) is None


def test_reads_fail_without_connection(monkeypatch):
    async def main():
        client = make_client(FakeBleakClient(), monkeypatch)
        monkeypatch.setattr(client_module, "CONNECT_TIMEOUT", 0.05)
        monkeypatch.setattr(client_module, "RETRY_DELAY", 0.01)
        client.ble_device_callback = lambda: None
        stats = await client.read_statistics_data()
        status = await client.read_machine_status()
        await client.close()
        return stats, status, await client.wait_connected()

    assert run(main()) == (None, None, False)


def test_closed_client_refuses_commands(monkeypatch):
    async def main():
        client = make_client(FakeBleakClient(), monkeypatch)
        await client.close()
        try:
            await client.write(b"\x00\x01", UUIDs.START_PRODUCT)
        except client_module.NotSent:
            pass
        else:
            raise AssertionError("not refused")
        try:
            await client.read(UUIDs.MACHINE_STATUS)
        except ConnectionError:
            return client.ping_task

    assert run(main()) is None


def test_disconnect_allows_reconnect(monkeypatch):
    fake = FakeBleakClient()

    async def main():
        client = make_client(fake, monkeypatch)
        assert await client.wait_connected(timeout=5)
        await client.disconnect()
        first = (client.is_connected, fake.is_connected)
        fake.is_connected = True
        reconnected = await client.wait_connected(timeout=5)
        await client.close()
        return first, reconnected

    assert run(main()) == ((False, False), True)


def test_waits_for_a_connectable_path(monkeypatch):
    """Right after power-on only a passive scanner may report the machine."""
    fake = FakeBleakClient()

    class Device:
        address = "00:11:22:33:44:55"

    lookups = []

    def lookup():
        lookups.append(1)
        return Device() if len(lookups) >= 3 else None

    async def main():
        client = make_client(fake, monkeypatch)
        monkeypatch.setattr(client_module, "RETRY_DELAY", 0.01)
        client.ble_device_callback = lookup
        connected = await client.wait_connected(timeout=5)
        await client.close()
        return connected, client.last_error

    assert run(main()) == (True, None)
    assert len(lookups) >= 3


def test_timeout_before_sending_is_not_sent(monkeypatch):
    """An operation that never reached the machine may be repeated."""

    async def main():
        client = make_client(FakeBleakClient(), monkeypatch)
        client.ping = lambda *args: None
        try:
            await client.write(b"\x00\x01", UUIDs.START_PRODUCT, timeout=0.01)
        except client_module.NotSent:
            return "not sent"

    assert run(main()) == "not sent"


def test_timeout_while_sending_is_uncertain(monkeypatch):
    """A write that timed out while running may have reached the machine."""
    fake = FakeBleakClient()

    async def slow_write(uuid, data, response=False):
        await asyncio.sleep(0.05)

    fake.write_gatt_char = slow_write

    async def main():
        client = make_client(fake, monkeypatch)
        client.ping = lambda *args: None
        client.client = fake
        task = asyncio.ensure_future(
            client.write(b"\x00\x01", UUIDs.START_PRODUCT, timeout=0.01)
        )
        await asyncio.sleep(0)
        await client._process_queue()
        try:
            await task
        except client_module.NotSent:
            return "not sent"
        except TimeoutError:
            return "uncertain"

    assert run(main()) == "uncertain"


def test_read_errors_are_logged_not_raised(monkeypatch):
    fake = FakeBleakClient()

    async def failing_read(uuid):
        raise client_module.BleakError("read not permitted")

    fake.read_gatt_char = failing_read

    async def main():
        client = make_client(fake, monkeypatch)
        status = await client.read_machine_status()
        statistics = await client.read_statistics_data()
        await client.close()
        return status, statistics

    assert run(main()) == (None, None)
