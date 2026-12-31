"""NETGEAR routers (Nighthawk, Orbi, R/RAX series), through the pynetgear library."""

from __future__ import annotations

from typing import Any

import aiohttp

from .. import net
from ..errors import PanelError
from ..i18n import t
from .base import LoginError, RateMeter, ThreadedDriver, device, percent


def _yes(value: Any) -> bool:
    return str(value).strip().lower() in ("1", "true", "on", "enable", "enabled")


class NetgearDriver(ThreadedDriver):
    id = "netgear"
    name = "NETGEAR"
    models = "Nighthawk, Orbi, R and RAX series"
    poll_interval = 10

    def __init__(self, conn) -> None:
        super().__init__(conn)
        self.port = conn.port or (443 if conn.https else 80)
        self.api: Any = None
        self._info: dict[str, Any] = {}
        self._meter = RateMeter()

    @classmethod
    async def probe(cls, http: aiohttp.ClientSession, host: str) -> dict[str, Any] | None:
        async with http.get(f"http://{host}/currentsetting.htm") as resp:
            text = (await net.read_limited(resp, 20_000)).decode("latin-1")
            if resp.status != 200 or "Model=" not in text or "SOAPVersion=" not in text:
                return None
        return {"model": text.split("Model=", 1)[1].splitlines()[0].strip()}

    # ---- session -----------------------------------------------------------------
    async def login(self, password: str) -> None:
        await self.run(self._connect, password)
        self.features = {"reboot", "block"}
        guest = await self.run(self._guest_states)
        if guest:
            self.features.add("guest")

    def _connect(self, password: str) -> None:
        from pynetgear import Netgear

        self.api = Netgear(password, self.host, self.username, self.conn.port or None, self.conn.https)
        if not self.api.login_try_port():
            raise LoginError(t("Wrong password, or the router's remote management interface did not answer."))
        self._info = self.api.get_info() or {}

    async def close(self) -> None:
        self.api = None

    # ---- reading --------------------------------------------------------------------
    async def status(self) -> dict[str, Any]:
        def read() -> tuple[dict[str, Any], dict[str, Any]]:
            return self.api.get_system_info() or {}, self.api.get_wan_ip_con_info() or {}

        load, wan = await self.run(read)
        address = wan.get("NewExternalIPAddress")
        connected = bool(address and address != "0.0.0.0")
        model = self._info.get("ModelName")
        return {
            "router": {"name": self._info.get("DeviceName") or f"NETGEAR {model}", "model": model,
                       "software": self._info.get("Firmwareversion"), "hardware": self._info.get("Hardwareversion"),
                       "uptime": None},
            # An empty address can also mean that this model does not answer the question
            "wan": {"connected": connected or None, "address": address if connected else None, "uptime": None,
                    "down": None, "up": None},
            "load": {"cpu": percent(load.get("NewCPUUtilization")), "mem": percent(load.get("NewMemoryUtilization"))},
        }

    async def _attached(self) -> list[Any]:
        def read() -> list[Any]:
            return self.api.get_attached_devices_2() or self.api.get_attached_devices() or []

        return await self.run(read)

    async def devices(self) -> list[dict[str, Any]]:
        result = []
        for d in await self._attached():
            kind = str(d.type or "").lower()
            interface = "LAN" if kind == "wired" else "2.4GHz" if "2.4" in kind else "5GHz" if "5g" in kind \
                else "6GHz" if "6g" in kind else "Wi-Fi" if "wireless" in kind else None
            signal = d.signal if isinstance(d.signal, int) and d.signal else None
            result.append(device(d.mac, d.name if d.name not in ("--", None) else None, ip=d.ip, interface=interface,
                                 rssi=signal, guest="guest" in str(d.ssid or "").lower(),
                                 refused=str(d.allow_or_block or "").lower() == "block"))
        return result

    async def blocked(self) -> dict[str, Any] | None:
        enabled = _yes(await self.run(self.api.get_block_device_enable_status))
        return {"enabled": enabled, "mode": "blacklist", "whitelist_count": 0,
                "blacklist": [{"mac": d["mac"], "name": d["name"]} for d in await self.devices() if d["refused"]]}

    def _guest_states(self) -> dict[str, bool]:
        """{'2g': on, '5g': on} for the guest networks this model has."""
        result = {}
        for band, read in (("2g", self.api.get_2g_guest_access_enabled), ("5g", self.api.get_5g_guest_access_enabled)):
            try:
                value = read()
            except Exception:  # noqa: BLE001
                value = None
            if value is not None:
                result[band] = _yes(value)
        return result

    async def settings(self) -> dict[str, Any]:
        states = await self.run(self._guest_states) if "guest" in self.features else {}
        if not states:
            return {}
        return {"guest": {"enabled": any(states.values()), "ssid": None, "secure": None, "duration": None,
                          "duration_id": None, "remaining": None, "can_enable": True}}

    # ---- writing ------------------------------------------------------------------------
    async def _allow_or_block(self, mac: str, action: str) -> None:
        if not _yes(await self.run(self.api.get_block_device_enable_status)):
            raise PanelError(t("Access control is off on the router. Turn it on in the router's own interface first "
                               "(Advanced > Security > Access Control)."), 409)
        if not await self.run(self.api.allow_block_device, mac, action):
            raise PanelError(t("The router did not apply the change."), 502)

    async def block(self, mac: str, name: str | None) -> str | None:
        await self._allow_or_block(mac, "Block")
        return None

    async def unblock(self, mac: str) -> None:
        await self._allow_or_block(mac, "Allow")

    async def set_guest(self, on, ssid=None, duration=None, secure=None, password=None) -> dict[str, Any]:
        states = await self.run(self._guest_states)
        writers = {"2g": self.api.set_2g_guest_access_enabled, "5g": self.api.set_5g_guest_access_enabled}
        done = [await self.run(writers[band], on) for band in states]
        if not done or not all(done):
            raise PanelError(t("The router did not apply the change."), 502)
        return {}

    async def reboot(self) -> None:
        if not await self.run(self.api.reboot):
            raise PanelError(t("The router did not apply the change."), 502)
