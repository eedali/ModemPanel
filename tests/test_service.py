"""What is the same for every brand: checks, the change log, the DNS backup, feature gating."""

import json
import unittest
from unittest import mock

from panel import audit, config, net
from panel.config import Connection
from panel.drivers.base import FEATURES, LoginError, RouterDriver, device
from panel.errors import PanelError
from panel.service import RouterService
from tests import fakes

PHONE, PC = "02:00:00:00:00:0A", "02:00:00:00:00:0B"


class StubDriver(RouterDriver):
    id = "openwrt"
    name = "Stub"

    def __init__(self, conn: Connection) -> None:
        super().__init__(conn)
        self.features = set(FEATURES)
        self.calls: list[tuple] = []
        self.servers: list[str] | None = None

    async def login(self, password: str) -> None:
        if password != "secret":
            raise LoginError("Wrong password.")

    async def status(self):
        return {"router": {"uptime": 10}, "wan": {"connected": None}, "load": {}}

    async def devices(self):
        return [device(PHONE, "Phone", ip="192.0.2.10"), device(PC, "PC", ip="192.0.2.11"),
                device("02:00:00:00:00:0C", "Phone old", ip="192.0.2.12", active=False)]

    async def blocked(self):
        return {"enabled": True, "mode": "blacklist", "blacklist": [{"mac": PHONE, "name": None}], "whitelist_count": 0}

    async def block(self, mac, name):
        self.calls.append(("block", mac, name))

    async def dns(self):
        return {"manual": self.servers is not None, "servers": self.servers or [], "active_servers": [], "editable": True}

    async def set_dns(self, servers, before_change):
        if servers == self.servers:
            return False
        before_change(await self.dns())
        self.servers = servers
        return True

    async def set_guest(self, on, ssid=None, duration=None, secure=None, password=None):
        self.calls.append(("guest", on, ssid, password))
        return {"ssid": ssid, "secure": secure}


class ServiceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.data = fakes.TempData()
        self.data.__enter__()
        self.addCleanup(self.data.__exit__)
        self.keyring: dict = {}
        for patch in (mock.patch.object(net, "local_address", return_value="192.0.2.11"),
                      mock.patch.object(net, "tcp_latency", mock.AsyncMock(return_value=2.0)),
                      mock.patch("panel.service.create", StubDriver),
                      mock.patch.object(config, "saved_password", lambda c: self.keyring.get(c)),
                      mock.patch.object(config, "save_password", lambda c, p: self.keyring.update({c: p}) or True)):
            patch.start()
            self.addCleanup(patch.stop)
        self.conn = Connection("openwrt", "192.0.2.1", username="root")
        self.svc = RouterService()

    async def login(self) -> StubDriver:
        await self.svc.login("secret", connection=self.conn)
        return self.svc.driver

    async def refused(self, status: int, call) -> None:
        with self.assertRaises(PanelError) as caught:
            await call
        self.assertEqual(caught.exception.status, status, caught.exception.message)

    # ---- session ----
    async def test_login(self) -> None:
        await self.refused(401, self.svc.status())
        with self.assertRaises(PanelError) as caught:
            await self.svc.login("wrong", connection=self.conn, remember=True)
        self.assertTrue(caught.exception.relogin)
        self.assertEqual((self.svc.driver, self.keyring), (None, {}))
        self.assertFalse(config.CONFIG_FILE.exists())
        result = await self.svc.login("secret", connection=self.conn, remember=True)
        self.assertTrue(result["saved"])
        self.assertEqual(config.load_connection(), self.conn)
        self.assertNotIn("secret", config.CONFIG_FILE.read_text())
        again = RouterService()
        await again.ensure_login()  # with the saved password
        self.assertTrue(again.logged_in)

    def test_environment_overrides(self) -> None:
        config.save_connection(self.conn)
        with mock.patch.dict("os.environ", {"MODEMPANEL_PORT": "8080", "MODEMPANEL_HTTPS": "1"}):
            conn = config.load_connection()
            self.assertEqual((conn.port, conn.https, conn.driver), (8080, True, "openwrt"))
        with mock.patch.dict("os.environ", {"MODEMPANEL_HOST": "192.0.2.99"}):
            self.assertEqual(config.load_connection(), Connection("", "192.0.2.99"))
            config.save_connection(Connection("keenetic", "192.0.2.99"))
        self.assertEqual(config.load_connection(), self.conn)  # the temporary address was not saved

    # ---- devices ----
    async def test_devices(self) -> None:
        await self.login()
        rows = {d["name"]: d for d in (await self.svc.devices())["devices"]}
        self.assertTrue(rows["Phone"]["blocked"])
        self.assertTrue(rows["PC"]["this_pc"])
        self.assertEqual((await self.svc.find_device("phone"))["mac"], PHONE)
        self.assertEqual((await self.svc.find_device("192.0.2.12"))["name"], "Phone old")
        await self.refused(400, self.svc.find_device("nothing"))
        self.assertTrue((await self.svc.status())["wan"]["connected"])

    async def test_never_blocks_this_computer(self) -> None:
        driver = await self.login()
        await self.svc.devices()
        await self.refused(400, self.svc.block(PC))
        self.assertEqual(driver.calls, [])
        await self.svc.block(PHONE)
        self.assertEqual(driver.calls, [("block", PHONE, None)])

    async def test_unsupported_features_are_refused(self) -> None:
        driver = await self.login()
        driver.features = {"block"}
        for call in (self.svc.set_dns(None), self.svc.reboot(), self.svc.set_guest_network(True), self.svc.set_upnp(True),
                     self.svc.set_filter_mode("whitelist"), self.svc.apply_preset("harden")):
            await self.refused(501, call)
        settings = await self.svc.settings()
        self.assertEqual((settings["presets"], settings["network"]["dns"]), ([], None))

    # ---- change log ----
    async def test_log_never_contains_passwords(self) -> None:
        await self.login()
        await self.svc.set_guest_network(True, ssid="Visitors", duration=1, secure=True, password="very-secret-1")
        record = audit.read_changes()[0]
        self.assertEqual((record["action"], record["result"], record["values"]["ssid"]), ("Guest Wi-Fi", "ok", "Visitors"))
        self.assertNotIn("very-secret", audit.CHANGE_LOG.read_text(encoding="utf-8"))

    async def test_log_records_errors_and_only_the_outer_action(self) -> None:
        await self.login()
        await self.refused(400, self.svc.set_guest_network(True, ssid="x", secure=True, password="short"))
        self.assertEqual(audit.read_changes()[0]["result"], "error")
        await self.svc.apply_preset("block_ads")
        rows = audit.read_changes()
        self.assertEqual((len(rows), rows[0]["action"], rows[0]["previous_dns"]), (2, "Preset", "automatic"))

    def test_restarts(self) -> None:
        watcher = audit.RebootWatcher(mock.AsyncMock())
        for uptime in (1000, 995, 1010, None, True, 30, 40):
            watcher.note(uptime)
        self.assertEqual([r["previous_uptime_min"] for r in audit.read_reboots()], [16.8])

    # ---- DNS ----
    async def test_dns_backup_keeps_the_users_own_setting(self) -> None:
        driver = await self.login()
        await self.svc.set_dns(["9.9.9.10"])
        await self.svc.set_dns_profile("ads")
        await self.svc.set_dns_profile("family")  # the backup must not become the ad blocking profile
        self.assertEqual(json.loads((self.data.path / "dns_backup.json").read_text())["servers"], ["9.9.9.10"])
        self.assertEqual((await self.svc.dns_status())["profile"], "family")
        await self.svc.restore_dns()
        self.assertEqual(driver.servers, ["9.9.9.10"])
        self.svc.conn = Connection("openwrt", "192.0.2.77")  # a backup belongs to one router
        await self.refused(404, self.svc.restore_dns())

    async def test_input(self) -> None:
        await self.login()
        for bad in (["192.168.1.1"], ["x"], [], ["1.1.1.1", "8.8.8.8", "9.9.9.9"], ["127.0.0.1"]):
            await self.refused(400, self.svc.set_dns(bad))
        await self.refused(400, self.svc.block("zz"))
        await self.refused(400, self.svc.add_wifi_schedule("08:00", "08:00"))
        await self.refused(400, self.svc.add_wifi_schedule("08:00", "09:00", [8]))
        await self.refused(400, self.svc.set_guest_network(True, ssid="n" * 40))
        await self.refused(400, self.svc.apply_preset("download_guard", {"mac": PHONE}))


if __name__ == "__main__":
    unittest.main()
