"""ASUS, TP-Link, FRITZ!Box and NETGEAR drivers: the library is replaced, its data types are the real ones."""

import unittest
from ipaddress import IPv4Address
from types import SimpleNamespace
from unittest import mock

import asusrouter  # noqa: F401  # slow to import; not inside a test

from panel.config import Connection
from panel.drivers import create
from panel.drivers.base import LoginError
from panel.errors import PanelError

PHONE, TV = "02:00:00:00:00:0A", "02:00:00:00:00:0B"


async def by_mac(driver) -> dict:
    return {d["mac"]: d for d in await driver.devices()}


# ---------------------------------------------------------------------------
class AsusTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from asusrouter.modules.clients.models import ARClient, ARClientConnection, ARClientLink
        from asusrouter.modules.clients import ARClientsSourceUniversal
        from asusrouter.modules.common.connection import ARConnectionType
        from asusrouter.modules.firewall import ARFirewallField, ARFirewallSourceUniversal
        from asusrouter.modules.network import ARNetworkField as N
        from asusrouter.modules.network import ARNetworkSourceUniversal, ARNetworkType
        from asusrouter.modules.parental_control import ARParentalControlField as F
        from asusrouter.modules.parental_control import ARParentalControlSourceUniversal, ARParentalControlType as T
        from asusrouter.modules.wifi import ARWiFiBand, ARWiFiField, ARWiFiFrequency, ARWiFiSourceUniversal

        self.F, self.T = F, T
        wireless = ARClientConnection(type=ARConnectionType.WIRELESS, ip="192.0.2.10",
                                      links=[ARClientLink(frequency=ARWiFiFrequency.FREQ_5G, rssi=-50)])
        self.rules = {F.STATE: False, F.RULES: {TV: {F.MAC: TV, F.TYPE: T.TIME, F.NAME: "TV"}}}
        self.data = {
            ARClientsSourceUniversal: {PHONE: ARClient(mac=PHONE, online=True, name="Phone", connection=wireless),
                                       TV: ARClient(mac=TV, name="TV")},
            ARParentalControlSourceUniversal: self.rules,
            ARWiFiSourceUniversal: {ARWiFiBand.BAND_2G1: {ARWiFiField.STATE: True}, ARWiFiBand.BAND_5G1: {ARWiFiField.STATE: False}},
            ARFirewallSourceUniversal: {ARFirewallField.STATE: True},
            ARNetworkSourceUniversal: {ARNetworkType.GUEST: {
                1: {N.HANDLE: "h1", N.ENABLED: False, N.SSID: "Guests"}, 2: {N.HANDLE: "h2", N.ENABLED: True, N.SSID: "Second"}}},
        }
        self.actions: list = []

        async def fetch(source, force=False):
            return {source: self.data.get(source)}

        async def run(action):
            self.actions.append(action)
            return SimpleNamespace(success=True)

        self.driver = create(Connection("asus", "192.0.2.1"))
        self.driver.router = SimpleNamespace(
            async_fetch_data=fetch, async_run_action=run,
            description=SimpleNamespace(mac="x", model="RT-TEST", firmware="1.0", uptime=50))

    async def test_reading(self) -> None:
        devices = await by_mac(self.driver)
        self.assertEqual((devices[PHONE]["interface"], devices[PHONE]["rssi"], devices[PHONE]["ip"]), ("5GHz", -50, "192.0.2.10"))
        self.assertFalse(devices[TV]["active"])
        settings = await self.driver.settings()
        self.assertEqual(settings["errors"], {})
        self.assertEqual(settings["wifi"]["bands"], {"2.4": True, "5": False})
        self.assertEqual(settings["guest"]["ssid"], "Second")
        self.assertTrue(settings["network"]["firewall"])
        status = await self.driver.status()
        self.assertEqual((status["router"]["name"], status["router"]["uptime"]), ("ASUS RT-TEST", 50))
        self.assertEqual(await self.driver.blocked(), {"enabled": False, "mode": "blacklist", "blacklist": [], "whitelist_count": 0})

    async def test_block(self) -> None:
        note = await self.driver.block(PHONE, "Phone")
        self.assertIn("1", note)  # the TV's time rule applies again, too
        self.assertEqual([str(a.command) for a in self.actions], ["mode", "state"])
        self.assertEqual(self.actions[0].rules, [{self.F.MAC: PHONE, self.F.TYPE: self.T.BLOCK, self.F.NAME: "Phone"}])
        with self.assertRaises(PanelError):  # must not overwrite the user's time rule
            await self.driver.block(TV, None)
        with self.assertRaises(PanelError):
            await self.driver.unblock(PHONE)
        self.rules[self.F.RULES][PHONE] = {self.F.MAC: PHONE, self.F.TYPE: self.T.BLOCK}
        await self.driver.unblock(PHONE)
        self.assertEqual(self.actions[-1].rules, [{self.F.MAC: PHONE, self.F.TYPE: self.T.DISABLE}])

    async def test_switches(self) -> None:
        await self.driver.set_wifi_band("5", True)
        await self.driver.set_firewall(False)
        await self.driver.set_guest(False)
        self.assertEqual(self.actions[-1].handle, "h2")  # only the one that is on
        await self.driver.reboot()
        self.assertEqual(len(self.actions), 4)
        with self.assertRaises(PanelError):
            await self.driver.set_wifi_band("7", True)

    async def test_login_errors(self) -> None:
        from asusrouter.error import AsusRouterAccessError, AsusRouterConnectionError

        self.assertIsInstance(self.driver.to_error(AsusRouterAccessError("x")), LoginError)
        self.assertEqual(self.driver.to_error(AsusRouterConnectionError("x")).status, 502)
        self.assertIsNone(self.driver.to_error(ValueError()))


# ---------------------------------------------------------------------------
class TplinkTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        from macaddress import EUI48
        from tplinkrouterc6u import Connection as Link
        from tplinkrouterc6u.common.dataclass import Device, Firmware, Status

        self.link = Link
        phone = Device(Link.HOST_5G, EUI48(PHONE.replace(":", "-")), IPv4Address("192.0.2.10"), "Phone", down_speed=2000)
        guest = Device(Link.GUEST_2G, EUI48(TV.replace(":", "-")), IPv4Address("192.0.2.11"), "TV")
        status = Status(_wan_ipv4_addr=IPv4Address("198.51.100.7"), wifi_2g_enable=True, wifi_5g_enable=False, guest_2g_enable=False,
                        cpu_usage=0.25, devices=[phone, guest])
        self.client = mock.Mock()
        self.client.get_status.return_value = status
        self.client.get_firmware.return_value = Firmware("v1", "Archer Test", "1.0")
        self.client.get_blocked_devices.return_value = [SimpleNamespace(macaddr=TV.replace(":", "-"), hostname="TV")]
        self.control = self.client.get_access_control.return_value = SimpleNamespace(enable=False, mode="blacklist")
        self.driver = create(Connection("tplink", "192.0.2.1"))

    async def login(self) -> None:
        with mock.patch("tplinkrouterc6u.TplinkRouterProvider.get_client_safe", return_value=self.client):
            await self.driver.login("secret")

    async def test_reading(self) -> None:
        await self.login()
        self.assertIn("block", self.driver.features)
        devices = await by_mac(self.driver)
        self.assertEqual((devices[PHONE]["interface"], devices[PHONE]["down"]), ("5GHz", 2.0))
        self.assertEqual((devices[TV]["interface"], devices[TV]["guest"]), ("2.4GHz", True))
        status = await self.driver.status()
        self.assertEqual((status["load"], status["wan"]["connected"]), ({"cpu": 25, "mem": None}, True))
        settings = await self.driver.settings()
        self.assertEqual((settings["wifi"]["bands"], settings["guest"]["enabled"]), ({"2.4": True, "5": False}, False))
        self.assertEqual(self.client.get_status.call_count, 1)  # one login serves all pages
        self.assertEqual(self.client.authorize.call_count, self.client.logout.call_count - 1)  # plus the one after detection

    async def test_block(self) -> None:
        await self.login()
        self.assertIn("1", await self.driver.block(PHONE, "Phone"))
        self.client.block_device.assert_called_once_with(PHONE.replace(":", "-"), "Phone")
        self.client.set_access_control.assert_called_once_with(enable=True)
        self.control.mode = "whitelist"
        with self.assertRaises(PanelError):
            await self.driver.block(PHONE, None)
        self.assertEqual(self.client.block_device.call_count, 1)

    async def test_wifi(self) -> None:
        await self.login()
        await self.driver.set_wifi_band("5", True)
        await self.driver.set_guest(True)
        self.assertEqual(self.client.set_wifi.call_args_list,
                         [mock.call(self.link.HOST_5G, True), mock.call(self.link.GUEST_2G, True)])

    async def test_wrong_password(self) -> None:
        from tplinkrouterc6u.common.exception import AuthorizeError, ClientException

        self.client.authorize.side_effect = AuthorizeError("x")
        with self.assertRaises(AuthorizeError) as caught:
            await self.login()
        self.assertIsInstance(self.driver.to_error(caught.exception), LoginError)
        self.client.authorize.side_effect = ClientException("x")
        with self.assertRaises(LoginError):
            await self.login()


# ---------------------------------------------------------------------------
class FritzboxTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.calls: list[tuple] = []
        self.disallowed = 0
        self.driver = create(Connection("fritzbox", "192.0.2.1"))
        fc = mock.Mock(services=["WLANConfiguration1", "WLANConfiguration2", "WLANConfiguration3", "X_AVM-DE_HostFilter1"],
                       modelname="FRITZ!Box Test", system_version="8.0")
        fc.call_action.side_effect = self.call
        hosts = mock.Mock()
        hosts.get_hosts_attributes.return_value = [
            {"MACAddress": PHONE, "IPAddress": "192.0.2.10", "HostName": "Phone", "Active": "1", "InterfaceType": "802.11",
             "X_AVM-DE_Disallow": "0"},
            {"MACAddress": TV, "IPAddress": "192.0.2.11", "HostName": "TV", "Active": "0", "InterfaceType": "Ethernet",
             "X_AVM-DE_Disallow": "1"}]
        self.driver.fc, self.driver._hosts, self.fc = fc, hosts, fc  # noqa: SLF001

    def call(self, service, action, **arguments):
        self.calls.append((service, action, arguments))
        if action == "X_AVM-DE_GetWLANExtInfo":
            return {"NewX_AVM-DE_APType": "guest" if service.endswith("3") else "normal"}
        if action == "GetInfo":
            return {"NewEnable": True, "NewSSID": "Guests", "NewBeaconType": "11i"}
        if action == "DisallowWANAccessByIP":
            self.disallowed = arguments["NewDisallow"]
        return {"NewDisallow": bool(self.disallowed)}

    async def test_radios_and_guest(self) -> None:
        self.driver._find_radios()  # noqa: SLF001
        settings = await self.driver.settings()
        self.assertEqual((settings["wifi"]["bands"], settings["guest"]["ssid"]), ({"2.4": True, "5": True}, "Guests"))
        await self.driver.set_wifi_band("5", False)
        self.assertEqual(self.calls[-1], ("WLANConfiguration2", "SetEnable", {"NewEnable": False}))
        await self.driver.set_guest(True)
        self.assertEqual(self.calls[-1][0], "WLANConfiguration3")

    async def test_block(self) -> None:
        devices = await by_mac(self.driver)
        self.assertEqual((devices[PHONE]["interface"], devices[TV]["active"]), ("Wi-Fi", False))
        self.assertEqual((await self.driver.blocked())["blacklist"], [{"mac": TV, "name": "TV"}])
        await self.driver.block(PHONE, None)
        self.assertIn(("X_AVM-DE_HostFilter1", "DisallowWANAccessByIP", {"NewIPv4Address": "192.0.2.10", "NewDisallow": 1}), self.calls)
        await self.driver.unblock(PHONE)
        self.assertEqual(self.disallowed, 0)

    def test_errors(self) -> None:
        from fritzconnection.core.exceptions import FritzActionError, FritzAuthorizationError

        self.assertIsInstance(self.driver.to_error(FritzAuthorizationError("x")), LoginError)
        self.assertEqual(self.driver.to_error(FritzActionError("x")).status, 501)


# ---------------------------------------------------------------------------
class NetgearTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        from pynetgear import Device

        def attached(name, ip, mac, kind, state):
            return Device(name, ip, mac, kind, 80, 100, state, None, None, "ssid", None)

        self.api = mock.Mock()
        self.api.login_try_port.return_value = True
        self.api.get_info.return_value = {"ModelName": "R-TEST", "Firmwareversion": "1.0"}
        self.api.get_system_info.return_value = {"NewCPUUtilization": "12", "NewMemoryUtilization": "40"}
        self.api.get_wan_ip_con_info.return_value = {"NewExternalIPAddress": "198.51.100.7"}
        self.api.get_attached_devices_2.return_value = [attached("Phone", "192.0.2.10", PHONE, "5G Wireless", "Allow"),
                                                        attached("--", "192.0.2.11", TV, "wired", "Block")]
        self.api.get_block_device_enable_status.return_value = "1"
        self.api.get_2g_guest_access_enabled.return_value = "0"
        self.api.get_5g_guest_access_enabled.return_value = None
        self.driver = create(Connection("netgear", "192.0.2.1"))

    async def login(self) -> None:
        with mock.patch("pynetgear.Netgear", return_value=self.api):
            await self.driver.login("secret")

    async def test_all(self) -> None:
        await self.login()
        self.assertEqual(self.driver.features, {"reboot", "block", "guest"})
        devices = await by_mac(self.driver)
        self.assertEqual((devices[PHONE]["interface"], devices[TV]["interface"], devices[TV]["name"]), ("5GHz", "LAN", "192.0.2.11"))
        self.assertEqual((await self.driver.status())["load"], {"cpu": 12, "mem": 40})
        self.assertEqual([b["mac"] for b in (await self.driver.blocked())["blacklist"]], [TV])
        await self.driver.block(PHONE, None)
        self.api.allow_block_device.assert_called_with(PHONE, "Block")
        await self.driver.set_guest(True)
        self.api.set_2g_guest_access_enabled.assert_called_once_with(True)
        self.api.set_5g_guest_access_enabled.assert_not_called()

    async def test_access_control_off(self) -> None:
        await self.login()
        self.api.get_block_device_enable_status.return_value = "0"
        with self.assertRaises(PanelError):
            await self.driver.block(PHONE, None)
        self.api.allow_block_device.assert_not_called()

    async def test_wrong_password(self) -> None:
        self.api.login_try_port.return_value = False
        with self.assertRaises(LoginError):
            await self.login()


if __name__ == "__main__":
    unittest.main()
