"""OpenWrt, Keenetic and MikroTik drivers against small web servers that behave like the routers."""

import base64
import hashlib
import unittest
from unittest import mock

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

from panel import net
from panel.config import Connection
from panel.drivers import create
from panel.drivers.base import LoginError
from panel.drivers.keenetic import KeeneticDriver
from panel.drivers.mikrotik import MikrotikDriver, _limit, parse_duration
from panel.drivers.openwrt import OpenwrtDriver
from panel.errors import PanelError
from tests import fakes

PHONE, PC = "02:00:00:00:00:0A", "02:00:00:00:00:0B"


class DriverCase(unittest.IsolatedAsyncioTestCase):
    driver_id = ""

    async def asyncSetUp(self) -> None:
        for patch in (mock.patch("asyncio.sleep", fakes.no_sleep), mock.patch.object(net, "wait_for_internet", self.internet)):
            patch.start()
            self.addCleanup(patch.stop)
        self.online = True
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", self.handle)
        self.server = TestServer(app)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.driver = create(Connection(self.driver_id, "127.0.0.1", self.server.port, username="user"))
        self.addAsyncCleanup(self.driver.close)

    async def internet(self, *_, **__) -> bool:
        return self.online

    async def handle(self, request: web.Request) -> web.Response:
        raise NotImplementedError

    async def by_mac(self) -> dict:
        return {d["mac"]: d for d in await self.driver.devices()}


# ---------------------------------------------------------------------------
class OpenwrtTest(DriverCase):
    driver_id = "openwrt"

    def setUp(self) -> None:
        self.uci = {
            "network": {"wan": {".type": "interface", "proto": "dhcp"}, "wan6": {".type": "interface", "proto": "dhcpv6"}},
            "wireless": {"radio0": {".type": "wifi-device", "band": "2g"},
                         "radio1": {".type": "wifi-device", "hwmode": "11a", "disabled": "1"}},
            "firewall": {"z1": {".type": "zone", "name": "lan"}, "z2": {".type": "zone", "name": "wan"},
                         "own": {".type": "rule", "name": "Not the panel's", "src_mac": "02:00:00:00:00:99"}},
        }
        self.saved, self.sid, self.logins, self.confirmed = None, None, 0, 0
        self.rebooted = False

    async def handle(self, request: web.Request) -> web.Response:
        q = await request.json()
        sid, obj, method, args = q["params"]
        result = self.call(sid, obj, method, args)
        if isinstance(result, web.Response):
            return result
        return web.json_response({"jsonrpc": "2.0", "id": q["id"], "result": result})

    def call(self, sid, obj, method, a):
        if (obj, method) == ("session", "login"):
            if a["password"] != "secret":
                return [6]
            self.logins += 1
            self.sid = f"{self.logins:032d}"
            return [0, {"ubus_rpc_session": self.sid}]
        if sid != self.sid:
            return web.json_response({"jsonrpc": "2.0", "id": 1, "error": {"code": -32002, "message": "Access denied"}})
        if obj == "uci":
            return self.call_uci(method, a)
        if (obj, method) == ("system", "reboot"):
            self.rebooted = True
        return {
            ("system", "board"): [0, {"model": "Test Router", "release": {"description": "OpenWrt 24.10"}}],
            ("system", "info"): [0, {"uptime": 100, "memory": {"total": 1000, "available": 250}}],
            ("network.interface", "dump"): [0, {"interface": [
                {"interface": "lan", "up": True},
                {"interface": "wan", "up": True, "uptime": 90, "l3_device": "eth1", "dns-server": ["198.51.100.1", "2001:db8::1"],
                 "ipv4-address": [{"address": "198.51.100.7"}], "route": [{"target": "0.0.0.0", "mask": 0}]}]}],
            ("network.device", "status"): [0, {"statistics": {"rx_bytes": 1, "tx_bytes": 1}}],
            ("luci-rpc", "getHostHints"): [0, {PHONE: {"name": "phone", "ipaddrs": ["192.0.2.10"]}, PC: {"ipaddrs": ["192.0.2.11"]}}],
            ("luci-rpc", "getDHCPLeases"): [0, {"dhcp_leases": [{"macaddr": PC, "hostname": "pc", "ipaddr": "192.0.2.11"}]}],
            ("luci-rpc", "getWirelessDevices"): [0, {"radio1": {"interfaces": [{"ifname": "wlan1", "iwinfo": {"frequency": 5180}}]}}],
            ("iwinfo", "assoclist"): [0, {"results": [{"mac": PHONE, "signal": -50}]}],
            ("file", "exec"): [0, {"code": 0, "stdout": f"192.0.2.11 dev br-lan lladdr {PC.lower()} ref 1 used 0/0/0 REACHABLE\n"}],
        }.get((obj, method), [0])

    def call_uci(self, method, a):
        if method == "confirm":
            self.confirmed += 1
            self.saved = None
            return [0]
        if method == "apply":
            assert a["rollback"] is True
            return [0]
        config = self.uci[a["config"]]
        if method == "get":
            values = config.get(a["section"]) if "section" in a else config
            return [0, {"values": values}] if values is not None else [4]
        if method == "add":
            config[a["name"]] = {".type": a["type"], **a["values"]}
        elif method == "set":
            config[a["section"]].update(a["values"])
        elif method == "delete" and "options" in a:
            for option in a["options"]:
                config[a["section"]].pop(option)
        elif method == "delete":
            del config[a["section"]]
        return [0]

    async def test_all(self) -> None:
        with self.assertRaises(LoginError):
            await self.driver.login("wrong")
        await self.driver.close()
        await self.driver.login("secret")
        self.assertEqual(self.driver.features, {"reboot", "block", "wifi_band", "dns"})
        status = await self.driver.status()
        self.assertEqual((status["wan"]["address"], status["load"]["mem"]), ("198.51.100.7", 75))
        devices = await self.by_mac()
        self.assertEqual((devices[PHONE]["interface"], devices[PHONE]["rssi"]), ("5GHz", -50))
        self.assertEqual((devices[PC]["name"], devices[PC]["interface"], devices[PC]["active"]), ("pc", "LAN", True))

        self.sid = "expired"  # the session has ended on the router: the driver logs in again by itself
        self.assertEqual((await self.driver.settings())["wifi"]["bands"], {"2.4": True, "5": False})

        await self.driver.block(PHONE, "Phone; 1")
        rule = self.uci["firewall"]["modempanel_02000000000a"]
        self.assertEqual((rule["src_mac"], rule["target"], rule["name"]), ([PHONE], "REJECT", "ModemPanel Phone 1"))
        self.assertEqual((await self.driver.blocked())["blacklist"], [{"mac": PHONE, "name": "Phone 1"}])
        await self.driver.unblock(PHONE)
        self.assertEqual((await self.driver.blocked())["blacklist"], [])
        self.assertIn("own", self.uci["firewall"])

        await self.driver.set_wifi_band("5", True)
        self.assertEqual(self.uci["wireless"]["radio1"]["disabled"], "0")
        await self.driver.reboot()
        self.assertTrue(self.rebooted)

    async def test_dns(self) -> None:
        await self.driver.login("secret")
        before = mock.Mock()
        self.assertFalse(await self.driver.set_dns(None, before))
        self.assertTrue(await self.driver.set_dns(["1.1.1.1"], before))
        self.assertEqual((before.call_count, self.confirmed), (1, 1))
        self.assertEqual(self.uci["network"]["wan"]["dns"], ["1.1.1.1"])
        self.assertEqual(self.uci["network"]["wan6"], {".type": "interface", "proto": "dhcpv6", "peerdns": "0"})
        self.assertTrue(await self.driver.set_dns(None, before))
        self.assertEqual(self.uci["network"]["wan"], {".type": "interface", "proto": "dhcp"})

    async def test_dns_is_not_confirmed_without_internet(self) -> None:
        await self.driver.login("secret")
        self.online = False
        with self.assertRaises(PanelError):
            await self.driver.set_dns(["1.1.1.1"], mock.Mock())
        self.assertEqual(self.confirmed, 0)  # so the router restores the old setting


# ---------------------------------------------------------------------------
class KeeneticTest(DriverCase):
    driver_id = "keenetic"

    def setUp(self) -> None:
        self.hosts = [{"mac": PHONE.lower(), "ip": "192.0.2.10", "hostname": "phone", "name": "", "registered": False,
                       "access": "permit", "active": True, "ap": "WifiMaster1/AccessPoint0", "ssid": "x", "rssi": -46,
                       "rxbytes": 10, "txbytes": 20}]
        self.radio, self.authorized, self.saves, self.ignore, self.commands = "up", False, 0, False, []

    async def handle(self, request: web.Request) -> web.Response:
        if request.path == "/auth":
            if request.method == "POST":
                given = await request.json()
                inner = hashlib.md5(b"user:Test:secret").hexdigest()
                self.authorized = given == {"login": "user", "password": hashlib.sha256(("abc" + inner).encode()).hexdigest()}
                return web.Response(status=200 if self.authorized else 401)
            return web.Response(status=200 if self.authorized else 401,
                                headers={"X-NDM-Challenge": "abc", "X-NDM-Realm": "Test"})
        if not self.authorized:
            return web.Response(status=401)
        if request.method == "POST":
            command = await request.json()
            self.commands.append(command)
            return web.json_response(self.write(command))
        data = {
            "/rci/show/version": {"model": "KN-0000", "title": "5.0", "hw_id": "KN-0000"},
            "/rci/show/system": {"cpuload": 2, "memtotal": 1000, "memfree": 500, "membuffers": 50, "memcache": 50, "uptime": "77"},
            "/rci/show/interface": {
                "WifiMaster1": {"id": "WifiMaster1", "state": self.radio},
                "GigabitEthernet1": {"id": "GigabitEthernet1", "defaultgw": True, "connected": "yes", "address": "198.51.100.7"}},
            "/rci/show/interface/stat": {"rxbytes": 5, "txbytes": 6},
            "/rci/show/ip/hotspot": {"host": self.hosts},
        }.get(request.path)
        return web.json_response(data) if data is not None else web.Response(status=404)

    def write(self, c: dict):
        host = self.hosts[0]
        if "system" in c:
            self.saves += 1
        elif self.ignore:  # RCI says nothing when it does not know a field
            return {}
        elif "known" in c:
            host.update(name=c["known"]["host"]["name"], registered=True)
        elif "ip" in c:
            if not host["registered"]:
                return {"ip": {"hotspot": {"host": {"status": [{"status": "error", "message": "not registered"}]}}}}
            host["access"] = "deny" if "deny" in c["ip"]["hotspot"]["host"] else "permit"
        elif "interface" in c:
            self.radio = "up" if c["interface"]["WifiMaster1"]["up"] is True else "down"
        return {}

    async def test_all(self) -> None:
        with self.assertRaises(LoginError):
            await self.driver.login("wrong")
        await self.driver.close()
        await self.driver.login("secret")
        status = await self.driver.status()
        self.assertEqual((status["router"]["uptime"], status["load"], status["wan"]["address"]),
                         (77, {"cpu": 2, "mem": 40}, "198.51.100.7"))
        phone = (await self.by_mac())[PHONE]
        self.assertEqual((phone["name"], phone["interface"], phone["rssi"]), ("phone", "5GHz", -46))

        self.authorized = False  # the session has timed out: the driver logs in again by itself
        await self.driver.block(PHONE, "Phone")
        self.assertEqual((await self.driver.blocked())["blacklist"], [{"mac": PHONE, "name": "Phone"}])
        self.assertEqual(self.saves, 1)
        await self.driver.unblock(PHONE)
        self.assertEqual((await self.driver.blocked())["blacklist"], [])
        await self.driver.rename(PHONE, "New")
        await self.driver.set_wifi_band("5", False)
        self.assertEqual((await self.driver.settings())["wifi"]["bands"], {"5": False})

    async def test_silently_ignored_change_is_an_error(self) -> None:
        await self.driver.login("secret")
        self.ignore = True
        for call in (self.driver.block(PHONE, None), self.driver.rename(PHONE, "x"), self.driver.set_wifi_band("5", False)):
            with self.assertRaises(PanelError):
                await call
        self.assertEqual(self.saves, 0)


# ---------------------------------------------------------------------------
class MikrotikTest(DriverCase):
    driver_id = "mikrotik"

    def setUp(self) -> None:
        self.next_id = 100
        self.menus = {
            "ip/firewall/filter": [
                {".id": "*D", "chain": "forward", "action": "passthrough", "dynamic": "true"},
                {".id": "*1", "chain": "input", "action": "accept"}, {".id": "*2", "chain": "forward", "action": "accept"}],
            "ipv6/firewall/filter": [], "ipv6/settings": [{"disable-ipv6": "false"}], "queue/simple": [],
            "ip/dhcp-server/lease": [{"mac-address": PHONE, "host-name": "phone", "address": "192.0.2.10", "status": "bound"}],
            "ip/arp": [{"mac-address": PHONE, "address": "192.0.2.10", "interface": "bridge", "complete": "true"},
                       {"mac-address": PC, "address": "192.0.2.11", "interface": "bridge", "complete": "true"},
                       {"mac-address": "02:00:00:00:00:99", "address": "198.51.100.1", "interface": "ether1", "complete": "true"}],
            "interface/wifi/registration-table": [{"mac-address": PHONE, "band": "5ghz-ax", "signal": "-52"}],
            "system/identity": [{"name": "Test"}], "ip/address": [{"address": "198.51.100.7/24", "interface": "ether1"}],
            "ip/route": [{"immediate-gw": "198.51.100.1%ether1"}], "ip/upnp": [{"enabled": "no"}],
            "ip/upnp/interfaces": [{"interface": "ether1"}],
        }

    async def handle(self, request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != "Basic " + base64.b64encode(b"user:secret").decode():
            return web.json_response({"error": 401, "message": "Unauthorized"}, status=401)
        path = request.path.removeprefix("/rest/")
        if path == "system/resource":
            return web.json_response({"uptime": "1h1m1s", "total-memory": "1000", "free-memory": "400", "cpu-load": "7",
                                      "version": "7.16", "board-name": "hAP"})
        if path == "interface/monitor-traffic":
            return web.json_response([{"rx-bits-per-second": "8000000", "tx-bits-per-second": "80000"}])
        if path == "ip/upnp/set":
            self.menus["ip/upnp"][0].update(await request.json())
            return web.json_response([])
        menu = path if path in self.menus else path.rsplit("/", 1)[0]
        rows = self.menus.get(menu)
        if rows is None:
            return web.json_response({"error": 400, "message": "Bad Request", "detail": "no such command prefix"}, status=400)
        if request.method == "GET":
            return web.json_response(rows)
        if request.method == "DELETE":
            rows[:] = [r for r in rows if r[".id"] != path.rsplit("/", 1)[1]]
            return web.Response(status=204)
        values = await request.json()
        if request.method == "PATCH":
            next(r for r in rows if r[".id"] == path.rsplit("/", 1)[1]).update(values)
            return web.json_response({})
        self.next_id += 1
        before = values.pop("place-before", None)
        index = next((i for i, r in enumerate(rows) if r[".id"] == before), len(rows))
        rows.insert(index, {".id": f"*{self.next_id}", **values})
        return web.json_response(rows[index], status=201)

    async def test_all(self) -> None:
        with self.assertRaises(LoginError):
            await self.driver.login("wrong")
        await self.driver.close()
        await self.driver.login("secret")
        self.assertEqual(self.driver.features, {"block", "speed_limit", "reboot", "upnp"})
        status = await self.driver.status()
        self.assertEqual((status["router"]["uptime"], status["wan"]["address"], status["wan"]["down"]), (3661, "198.51.100.7", 1000.0))
        devices = await self.by_mac()
        self.assertEqual(devices.keys(), {PHONE, PC})  # not the provider's gateway on the WAN side
        self.assertEqual((devices[PHONE]["interface"], devices[PHONE]["rssi"]), ("5GHz", -52))

        await self.driver.block(PHONE, "Phone")
        rules = self.menus["ip/firewall/filter"]
        self.assertEqual([r["action"] for r in rules], ["passthrough", "accept", "drop", "accept"])
        self.assertEqual(self.menus["ipv6/firewall/filter"][0]["src-mac-address"], PHONE)
        self.assertEqual((await self.driver.blocked())["blacklist"], [{"mac": PHONE, "name": "Phone"}])
        await self.driver.unblock(PHONE)
        self.assertEqual((len(rules), self.menus["ipv6/firewall/filter"]), (3, []))

        await self.driver.set_speed_limit(PHONE, 20000, 5000)
        self.assertEqual(self.menus["queue/simple"][0]["max-limit"], "5000000/20000000")
        self.assertEqual((await self.by_mac())[PHONE]["limit"], {"enabled": True, "down_mbit": 20, "up_mbit": 5})
        await self.driver.set_speed_limit(PHONE, 10000, 0)
        self.assertEqual(len(self.menus["queue/simple"]), 1)
        await self.driver.set_speed_limit(PHONE, 0, 0)
        self.assertEqual(self.menus["queue/simple"], [])
        await self.driver.set_upnp(True)
        self.assertTrue((await self.driver.settings())["network"]["upnp"])

    async def test_fasttrack_prevents_limits(self) -> None:
        await self.driver.login("secret")
        self.menus["ip/firewall/filter"].append({".id": "*3", "chain": "forward", "action": "fasttrack-connection"})
        with self.assertRaises(PanelError):
            await self.driver.set_speed_limit(PHONE, 1000, 0)
        self.assertEqual(self.menus["queue/simple"], [])

    def test_values(self) -> None:
        self.assertEqual(parse_duration("1w2d3h4m5s"), 788645)
        self.assertEqual(_limit("5M/20M"), (20, 5))
        self.assertEqual(_limit("0/0"), (0, 0))


# ---------------------------------------------------------------------------
class ProbeTest(unittest.IsolatedAsyncioTestCase):
    async def test_pages_that_arrive_in_pieces(self) -> None:
        async def page(request: web.Request) -> web.StreamResponse:
            response = web.StreamResponse()
            await response.prepare(request)
            for piece in (b"<html>" + b" " * 3000, b" " * 3000, b"<title>RouterOS</title>"):
                await response.write(piece)
                await fakes.no_sleep()
            return response

        app = web.Application()
        app.router.add_get("/", page)
        async with TestServer(app) as server, aiohttp.ClientSession() as http:
            self.assertEqual(await MikrotikDriver.probe(http, f"127.0.0.1:{server.port}"), {"model": "RouterOS", "https": False})

    async def test_openwrt(self) -> None:
        async def ubus(_: web.Request) -> web.Response:
            return web.json_response({"jsonrpc": "2.0", "id": 1, "error": {"code": -32002, "message": "Access denied"}})

        app = web.Application()
        app.router.add_post("/ubus", ubus)
        async with TestServer(app) as server, aiohttp.ClientSession() as http:
            self.assertEqual(await OpenwrtDriver.probe(http, f"127.0.0.1:{server.port}"), {"model": "OpenWrt", "https": False})
            self.assertIsNone(await KeeneticDriver.probe(http, f"127.0.0.1:{server.port}"))

    async def test_keenetic(self) -> None:
        async def auth(_: web.Request) -> web.Response:
            return web.Response(status=401, headers={"X-NDM-Challenge": "abc", "X-NDM-Realm": "Test"})

        app = web.Application()
        app.router.add_get("/auth", auth)
        async with TestServer(app) as server, aiohttp.ClientSession() as http:
            self.assertEqual(await KeeneticDriver.probe(http, f"127.0.0.1:{server.port}"), {"model": "Test"})


if __name__ == "__main__":
    unittest.main()
