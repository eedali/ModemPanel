"""Brand detection, UPnP and the parsers for system tools."""

import asyncio
import unittest
from unittest import mock

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

from panel import detect, net, upnp, vendors
from panel.config import check_host, check_port
from panel.drivers import DRIVERS
from panel.drivers.base import FEATURES, RateMeter, norm_mac
from panel.errors import PanelError
from panel.presets import PRESETS, presets_for

ROUTES = """
Aktive Routen:
     Netzwerkziel    Netzwerkmaske          Gateway    Schnittstelle Metrik
          0.0.0.0          0.0.0.0      192.0.2.254       192.0.2.20     50
          0.0.0.0          0.0.0.0        192.0.2.1       192.0.2.21     25
          0.0.0.0          0.0.0.0         On-link         10.0.0.2      5
"""

ARP = """
Interface: 192.0.2.21 --- 0x9
  192.0.2.1             02-00-00-00-00-01     dynamic
  192.0.2.255           ff-ff-ff-ff-ff-ff     static
  224.0.0.22            01-00-5e-00-00-16     static
? (192.0.2.7) at 2:0:0:0:0:7 on en0 ifscope [ethernet]
nas (192.0.2.8) at 02:00:00:00:00:08 [ether] on eth0
? (192.0.2.9) at <incomplete> on eth0
"""

DESCRIPTION = b"""<?xml version="1.0"?>
<root xmlns="urn:schemas-upnp-org:device-1-0"><device><friendlyName>Test Router</friendlyName>
<manufacturer>Example</manufacturer><modelName>R1</modelName><modelNumber>2</modelNumber>
<serviceList>
<service><serviceType>urn:schemas-upnp-org:service:WANIPConnection:1</serviceType><controlURL>/wan</controlURL></service>
<service><serviceType>urn:schemas-upnp-org:service:WANCommonInterfaceConfig:1</serviceType>
<controlURL>http://203.0.113.5/elsewhere</controlURL></service>
</serviceList></device></root>"""


class ParserTest(unittest.TestCase):
    def test_gateway_with_the_lowest_metric(self) -> None:
        self.assertEqual(net.parse_windows_routes(ROUTES), "192.0.2.1")
        self.assertIsNone(net.parse_windows_routes(""))

    def test_arp(self) -> None:
        self.assertEqual(net.parse_arp(ARP), {"192.0.2.1": "02:00:00:00:00:01", "192.0.2.7": "02:00:00:00:00:07",
                                              "192.0.2.8": "02:00:00:00:00:08"})

    def test_upnp_description(self) -> None:
        igd = upnp.parse_description(DESCRIPTION, "http://192.0.2.1:1900/desc.xml", "192.0.2.1")
        self.assertEqual((igd.model, igd.manufacturer), ("R1 2", "Example"))
        self.assertEqual(igd.service("WANPPPConnection", "WANIPConnection")[1], "http://192.0.2.1:1900/wan")
        self.assertIsNone(igd.service("WANCommonInterfaceConfig"))  # points outside the router
        with self.assertRaises(ValueError):
            upnp.parse_xml(b'<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>')

    def test_input_checks(self) -> None:
        self.assertEqual(check_host(" 192.168.1.1 "), "192.168.1.1")
        for bad in ("", "a/b", "user@host", "host:80", "a..b", "http://x"):
            with self.assertRaises(PanelError, msg=bad):
                check_host(bad)
        for bad in (-1, 70000, "x"):
            with self.assertRaises(PanelError, msg=bad):
                check_port(bad)
        self.assertEqual(norm_mac("02-00-00-00-00-0a"), "02:00:00:00:00:0A")
        with self.assertRaises(PanelError):
            norm_mac("02:00")

    def test_vendors(self) -> None:
        self.assertTrue(vendors.identify("02:00:00:00:00:0A", "")["random_mac"])
        self.assertIn("Raspberry", vendors.identify("B8:27:EB:00:00:01", "")["vendor"])

    def test_rates(self) -> None:
        meter = RateMeter()
        with mock.patch("time.monotonic", side_effect=[10.0, 12.0, 14.0, 16.0]):
            self.assertEqual(meter.update("a", 0, 0), (0, 0))
            self.assertEqual(meter.update("a", 4000, 2000), (2.0, 1.0))
            self.assertEqual(meter.update("a", 100, 100), (0, 0))  # the counter was reset
            self.assertEqual(meter.update("a", 2100, 100), (1.0, 0.0))

    def test_drivers_and_presets(self) -> None:
        for driver_id, cls in DRIVERS.items():
            self.assertEqual(cls.id, driver_id)
            self.assertIn(cls.block_scope, ("wifi", "internet"))
        needs = {n for p in PRESETS for n in p["needs"]}
        self.assertLessEqual(needs, FEATURES)
        self.assertEqual(len(presets_for(FEATURES)), len(PRESETS))
        self.assertEqual(presets_for(set()), [])


class DetectTest(unittest.IsolatedAsyncioTestCase):
    async def probe_all(self, answers: dict) -> dict:
        patches = [mock.patch.object(cls, "probe", mock.AsyncMock(**(answers.get(i) or {"return_value": None})))
                   for i, cls in DRIVERS.items()]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return await detect.detect("192.0.2.1")

    async def test_brand(self) -> None:
        found = await self.probe_all({"openwrt": {"return_value": {"model": "X", "https": True}},
                                      "huawei": {"side_effect": OSError()}, "generic": {"return_value": {"model": "UPnP"}}})
        self.assertEqual((found["driver"], found["model"], found["https"]), ("openwrt", "X", True))

    async def test_unknown_router(self) -> None:
        found = await self.probe_all({"generic": {"return_value": {"model": "UPnP"}}})
        self.assertEqual((found["driver"], found["model"]), ("generic", "UPnP"))

    async def test_no_gateway(self) -> None:
        with mock.patch.object(net, "default_gateway", return_value=None), self.assertRaises(PanelError):
            await detect.detect()

    async def test_soap(self) -> None:
        async def wan(request: web.Request) -> web.StreamResponse:
            self.assertIn("#GetStatusInfo", request.headers["SOAPAction"])
            response = web.StreamResponse(headers={"Content-Type": "text/xml"})
            await response.prepare(request)
            for piece in (b'<s:Envelope xmlns:s="x"><s:Body><u:GetStatusInfoResponse xmlns:u="y">',
                          b"<NewConnectionStatus>Connected</NewConnectionStatus><NewUptime>42</NewUptime>",
                          b"</u:GetStatusInfoResponse></s:Body></s:Envelope>"):
                await response.write(piece)
                await asyncio.sleep(0.01)
            return response

        app = web.Application()
        app.router.add_post("/wan", wan)
        async with TestServer(app) as server, aiohttp.ClientSession() as http:
            service = ("urn:schemas-upnp-org:service:WANIPConnection:1", str(server.make_url("/wan")))
            igd = upnp.Igd("x", services=dict([service]))
            self.assertEqual(await upnp.call(http, igd, service, "GetStatusInfo"),
                             {"NewConnectionStatus": "Connected", "NewUptime": "42"})
            self.assertEqual(await upnp.call(http, igd, None, "GetStatusInfo"), {})


if __name__ == "__main__":
    unittest.main()
