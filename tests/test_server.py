"""The web server: who may call it, and how requests reach the service."""

import unittest
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from mcp.server.mcpserver.exceptions import ToolError

import mcp_server
import server
from panel.errors import PanelError
from tests import fakes


class ServerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        data = fakes.TempData()
        data.__enter__()
        self.addCleanup(data.__exit__)
        patches = [mock.patch.object(server.svc, "conn", None), mock.patch.object(server.svc, "driver", None),
                   mock.patch.object(server.svc.watcher, "poll", mock.AsyncMock(return_value=None))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(TestServer(server.make_app()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        hosts = mock.patch.object(server, "ALLOWED_HOSTS", {f"127.0.0.1:{self.client.port}"})
        hosts.start()
        self.addCleanup(hosts.stop)

    async def call(self, path: str, payload=None, **headers):
        headers = {"X-Panel-Token": server.TOKEN, **headers}
        send = self.client.get(path, headers=headers) if payload is None else self.client.post(path, json=payload, headers=headers)
        async with await send as response:
            return response.status, await response.json()

    async def test_page(self) -> None:
        async with await self.client.get("/") as response:
            page = await response.text()
            self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        self.assertIn(server.TOKEN, page)
        for placeholder in ("__PANEL_TOKEN__", "__CATALOGS__", "__DEFAULT_LANG__"):
            self.assertNotIn(placeholder, page)

    async def test_token_and_host(self) -> None:
        for path in server.ROUTES_GET:
            async with await self.client.get(path) as response:
                self.assertEqual(response.status, 403, path)
        for path in server.ROUTES_POST:
            async with await self.client.post(path, json={}) as response:
                self.assertEqual(response.status, 403, path)
        async with await self.client.get("/", headers={"Host": "evil.example"}) as response:
            self.assertEqual(response.status, 403)

    async def test_session(self) -> None:
        status, answer = await self.call("/api/session")
        self.assertEqual((status, answer["logged_in"], len(answer["brands"])), (200, False, 9))
        status, answer = await self.call("/api/status")
        self.assertEqual((status, answer["relogin"]), (401, True))
        _, turkish = await self.call("/api/status", **{"X-Panel-Lang": "tr"})
        self.assertNotEqual(turkish["error"], answer["error"])

    async def test_unclear_requests_change_nothing(self) -> None:
        for path, payload in (("/api/guest", {}), ("/api/guest", {"enabled": True, "ssid": "x"}), ("/api/dns", {}),
                              ("/api/switch", {"name": "firewall"}), ("/api/wifi-schedule", {}), ("/api/login", [])):
            status, _ = await self.call(path, payload)
            self.assertEqual(status, 400, (path, payload))

    async def test_requests_reach_the_service(self) -> None:
        with mock.patch.object(server.svc, "block", mock.AsyncMock(return_value={"note": None})) as block:
            await self.call("/api/devices/block", {"mac": "x", "name": "Phone"})
        block.assert_awaited_once_with("x", "Phone")
        with mock.patch.object(server.svc, "set_dns", mock.AsyncMock(side_effect=PanelError("no", 502))):
            self.assertEqual(await self.call("/api/dns", {"servers": None}), (502, {"ok": False, "error": "no", "relogin": False}))


class McpTest(unittest.IsolatedAsyncioTestCase):
    async def test_tools(self) -> None:
        tools = {t.name: t for t in await mcp_server.server.list_tools()}
        self.assertEqual(len(tools), 23)
        reading = {name for name, t in tools.items() if t.annotations and t.annotations.read_only_hint}
        self.assertEqual(reading, {"router_status", "list_devices", "show_settings", "router_health", "list_presets", "dns_status",
                                   "change_history"})
        for tool in tools.values():
            self.assertTrue(tool.description, tool.name)

    async def test_needs_a_login(self) -> None:
        with fakes.TempData(), mock.patch.object(mcp_server.svc, "conn", None), \
                mock.patch("panel.service.detect", mock.AsyncMock(side_effect=PanelError("No router"))):
            with self.assertRaises(ToolError) as caught:
                await mcp_server.server.call_tool("router_status", {})
        self.assertIn("No router", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
