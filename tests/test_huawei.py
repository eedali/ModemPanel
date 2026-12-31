"""The requests sent to a HUAWEI router, checked against its own web interface's format."""

import unittest
from unittest import mock

from huawei_client.huaweiapi import HuaweiApi
from panel import net
from panel.config import Connection
from panel.drivers import huawei
from panel.errors import PanelError
from panel.service import RouterService
from tests import fakes

GUEST = "ntwk/guest_network?type=notshowpassall"


class HuaweiTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.data = fakes.TempData()
        self.data.__enter__()
        self.addCleanup(self.data.__exit__)
        self.internet = mock.AsyncMock(return_value=True)
        for patch in (mock.patch("asyncio.sleep", fakes.no_sleep), mock.patch.object(net, "internet_works", self.internet),
                      mock.patch.object(net, "tcp_latency", mock.AsyncMock(return_value=1.0)),
                      mock.patch.object(net, "local_address", return_value=None),
                      mock.patch.object(net, "pc_disconnects", return_value=[]),
                      mock.patch.object(huawei, "rsa_encode", lambda text, _key: f"rsa({text})")):
            patch.start()
            self.addCleanup(patch.stop)
        self.core = fakes.FakeHuaweiCore()
        conn = Connection("huawei", "192.0.2.1")
        self.svc = RouterService()
        self.svc.conn, self.svc.driver = conn, huawei.HuaweiDriver(conn)
        self.svc.driver.api = fakes.attach_huawei_core(HuaweiApi("192.0.2.1", 80, False, "admin", "x", False), self.core)

    def sent(self) -> list[tuple]:
        return [(path, payload) for path, payload, _ in self.core.posts]

    async def refused(self, status: int, call) -> str:
        with self.assertRaises(PanelError) as caught:
            await call
        self.assertEqual(caught.exception.status, status, caught.exception.message)
        return caught.exception.message

    async def test_reading(self) -> None:
        status = await self.svc.status()
        self.assertEqual(status["router"]["name"], "HUAWEI Test")
        self.assertEqual((status["wan"]["down"], status["load"]), (700, {"cpu": 12, "mem": 40}))
        devices = {d["name"]: d for d in (await self.svc.devices())["devices"]}
        self.assertEqual(devices["Phone"]["interface"], "5GHz")
        self.assertTrue(devices["Phone"]["random_mac"])
        self.assertFalse(devices["Old"]["active"])
        settings = await self.svc.settings()
        self.assertEqual(settings["wifi"]["bands"], {"2.4": True, "5": True})
        self.assertTrue(settings["network"]["dmz"])
        self.assertTrue(settings["preset_states"]["full_power"])
        self.assertFalse(settings["preset_states"]["harden"])
        self.assertEqual((await self.svc.health())["cpu"], 12)

    async def test_block_turns_the_filter_on_and_keeps_the_list(self) -> None:
        result = await self.svc.block(fakes.MAC_PHONE.lower().replace(":", "-"), "Phone")
        self.assertIn("1", result["note"])
        for band in ("config2g", "config5g"):
            final = self.sent()[-1][1][band]
            self.assertEqual({x["MACAddress"] for x in final["BMacFilters"]}, {fakes.MAC_OLD, fakes.MAC_PHONE})
            self.assertTrue(final["MACAddressControlEnabled"])
        await self.svc.unblock(fakes.MAC_PHONE)
        self.assertEqual([x["MACAddress"] for x in self.sent()[-1][1]["config5g"]["BMacFilters"]], [fakes.MAC_OLD])

    async def test_no_block_in_allow_list_mode(self) -> None:
        for item in self.core.state["ntwk/wlanfilterenhance"]:
            item["MacFilterPolicy"] = 1
        await self.refused(400, self.svc.block(fakes.MAC_PHONE))
        await self.refused(400, self.svc.set_switch("wlan_filter", True))
        self.assertEqual(self.core.posts, [])

    async def test_speed_limit(self) -> None:
        await self.svc.set_speed_limit(fakes.MAC_TV, 20, 5)
        path, payload = self.sent()[0]
        self.assertEqual(path, "app/qosclass_host")
        self.assertEqual((payload["DeviceDownRateEnable"], payload["DeviceMaxDownLoadRate"], payload["DeviceMaxUpLoadRate"]),
                         (True, 20000, 5000))
        await self.refused(400, self.svc.set_speed_limit(fakes.MAC_TV, 5000))
        await self.refused(404, self.svc.set_speed_limit("02:00:00:00:00:FF", 5))

    async def test_dns(self) -> None:
        await self.svc.set_dns_profile("ads")
        path, payload, options = self.core.posts[0]
        self.assertEqual((path, payload["DNSOverrideAllowed"], payload["IPv4DnsServers"]),
                         ("ntwk/wan", True, "94.140.14.14,94.140.15.15"))
        self.assertEqual(payload["Extra"], [1, 2])  # fields the panel does not know are sent back unchanged
        self.assertEqual(options["extra_data"], {"action": "update"})
        self.assertFalse(self.svc._read_dns_backup()["manual"])  # noqa: SLF001

    async def test_dns_rolls_back_without_internet(self) -> None:
        self.internet.side_effect = [False, True]
        self.core.state["ntwk/wan?type=active"].update(DNSOverrideAllowed=True, IPv4DnsServers="9.9.9.9")
        with mock.patch.object(huawei.HuaweiDriver, "_wait_wan", mock.AsyncMock(side_effect=[False, True])):
            await self.refused(502, self.svc.set_dns(["1.1.1.1"]))
        self.assertEqual([p["IPv4DnsServers"] for _, p in self.sent()], ["1.1.1.1", "9.9.9.9"])

    async def test_dns_refuses_other_connection_types(self) -> None:
        self.core.state["ntwk/wan?type=active"]["IPv4AddrType"] = "Static"
        await self.refused(400, self.svc.set_dns(["1.1.1.1"]))
        await self.refused(400, self.svc.set_dns(["192.168.1.1"]))
        self.assertEqual(self.core.posts, [])

    async def test_guest_network(self) -> None:
        await self.svc.set_guest_network(True, ssid="Visitors", duration=1, secure=True, password="long enough")
        config = self.sent()[0][1]["config5g"]
        self.assertEqual((config["Enable"], config["WifiSsid"], config["ValidTime"], config["WpaPreSharedKey"]),
                         (True, "Visitors", 1, "rsa(long enough)"))
        await self.svc.set_guest_network(False)
        self.assertEqual(self.sent()[1][1]["config2g"]["WpaPreSharedKey"], "rsa(********)")  # keeps the password

    async def test_guest_refusal_with_http_200(self) -> None:
        self.core.answers[GUEST] = {"errcode": 9003, "WifiSsid": "same_as_main"}
        message = await self.refused(502, self.svc.set_guest_network(True, ssid="Main", duration=1, secure=True, password="12345678"))
        self.assertIn("same name", message)

    async def test_guest_needs_a_password(self) -> None:
        for item in self.core.state[GUEST]:
            item.update(SecOpt="none", WpaPreSharedKey="")
        await self.refused(400, self.svc.set_guest_network(True, ssid="A", duration=1, secure=True, password=""))
        self.assertEqual(self.core.posts, [])

    async def test_wifi(self) -> None:
        await self.svc.set_switch("band:5", False)
        self.assertEqual((self.sent()[0][1]["Enable5G"], self.sent()[0][1]["Enable2G"]), (False, True))
        await self.svc.apply_preset("cool_mode")
        self.assertEqual(self.sent()[1][1]["PowerMode"], 1)
        await self.svc.add_wifi_schedule("23:00", "06:30", [7, 1])
        self.assertEqual(self.sent()[2][1]["datelist"],
                         {"ID": 2, "Enable": True, "StartTime": "23:00", "EndTime": "06:30", "RepeatDay": "7,1"})
        await self.refused(400, self.svc.set_wifi_power(7))
        await self.refused(501, self.svc.set_wifi_band("6", False))

    async def test_harden(self) -> None:
        await self.svc.apply_preset("harden")
        self.assertEqual({path for path, _ in self.sent()}, {"ntwk/firewall", "ntwk/lan_upnp", "ntwk/dmz"})


if __name__ == "__main__":
    unittest.main()
