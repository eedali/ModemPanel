"""Any other router: read only, without a password.

Speed, public address and uptime come from UPnP; the device list comes from this computer's
ARP table, so it works even when the router offers nothing.
"""

from __future__ import annotations

import asyncio
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import aiohttp

from .. import net, upnp
from .base import RateMeter, RouterDriver, device

RESCAN_SECONDS = 60  # how often the whole network is asked who is there
NAME_RETRY_SECONDS = 600


def _int(value: Any) -> int | None:
    return int(value) if str(value or "").isdigit() else None


class GenericDriver(RouterDriver):
    id = "generic"
    name = "Other router (read only)"
    models = "Shows devices and speed; changes nothing"
    needs_password = False
    poll_interval = 10

    def __init__(self, conn) -> None:
        super().__init__(conn)
        self._http: aiohttp.ClientSession | None = None
        self._igd: upnp.Igd | None = None
        self._meter = RateMeter()
        self._names: dict[str, tuple[float, str | None]] = {}
        self._lookups = ThreadPoolExecutor(max_workers=8, thread_name_prefix="names")
        self._last_scan = 0.0

    @classmethod
    async def probe(cls, http: aiohttp.ClientSession, host: str) -> dict[str, Any] | None:
        igd = await upnp.discover(http, host)
        return {"model": " ".join(x for x in (igd.manufacturer, igd.model or igd.name) if x)} if igd else {}

    async def login(self, password: str) -> None:
        self._http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5))
        self._igd = await upnp.discover(self._http, self.host)

    async def close(self) -> None:
        self._lookups.shutdown(wait=False, cancel_futures=True)
        if self._http is not None:
            await self._http.close()

    async def _call(self, service: tuple[str, ...], action: str) -> dict[str, str]:
        if self._http is None or self._igd is None:
            return {}
        return await upnp.call(self._http, self._igd, self._igd.service(*service), action)

    async def status(self) -> dict[str, Any]:
        wan_ip = ("WANIPConnection", "WANPPPConnection")
        common = ("WANCommonInterfaceConfig",)
        info, address, received, sent = await asyncio.gather(
            self._call(wan_ip, "GetStatusInfo"), self._call(wan_ip, "GetExternalIPAddress"),
            self._call(common, "GetTotalBytesReceived"), self._call(common, "GetTotalBytesSent"))
        down, up = self._meter.update("wan", received.get("NewTotalBytesReceived"), sent.get("NewTotalBytesSent"))
        state = info.get("NewConnectionStatus")
        igd = self._igd
        return {
            "router": {"name": igd.name if igd else None, "model": igd.model if igd else None, "software": None,
                       "hardware": None, "uptime": None},
            "wan": {"connected": state == "Connected" if state else None, "address": address.get("NewExternalIPAddress"),
                    "uptime": _int(info.get("NewUptime")),
                    "down": down if received else None, "up": up if sent else None},
            "load": {"cpu": None, "mem": None},
        }

    async def devices(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        rescan = not self._last_scan or now - self._last_scan > RESCAN_SECONDS
        if rescan:
            self._last_scan = now
        table = await asyncio.to_thread(net.neighbours, self.host, refresh=rescan)
        own = await asyncio.to_thread(net.local_address, self.host)
        result = [device(mac, self._name(ip), ip=ip, is_router=ip == self.host) for ip, mac in table.items() if ip != own]
        if own:
            result.append(device(None, socket.gethostname(), ip=own))
        return result

    def _name(self, ip: str) -> str | None:
        """The device's name if it is known by now; looked up in the background because it can take seconds."""
        known = self._names.get(ip)
        if known is None or (known[1] is None and time.monotonic() - known[0] > NAME_RETRY_SECONDS):
            self._names[ip] = (time.monotonic(), None)
            future = self._lookups.submit(net.host_name, ip)
            future.add_done_callback(lambda f: None if f.cancelled() or f.exception()
                                     else self._names.__setitem__(ip, (time.monotonic(), f.result())))
        return self._names[ip][1]
