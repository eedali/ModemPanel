"""TP-Link and Mercusys routers (Archer, Deco, TL-WR...), through the tplinkrouterc6u library.

These routers allow only one administrator at a time, so the panel logs in for every refresh
and logs out right after it. That is why the page refreshes more slowly.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable

import aiohttp

from .. import net
from ..errors import PanelError
from ..i18n import t
from .base import LoginError, ThreadedDriver, device, kbytes, percent

CACHE_SECONDS = 10
BANDS = {"2.4": ("HOST_2G", "wifi_2g_enable"), "5": ("HOST_5G", "wifi_5g_enable"),
         "5-2": ("HOST_5G_2", "wifi_5g_2_enable"), "6": ("HOST_6G", "wifi_6g_enable")}
GUEST_BANDS = {"GUEST_2G": "guest_2g_enable", "GUEST_5G": "guest_5g_enable", "GUEST_5G_2": "guest_5g_2_enable",
               "GUEST_6G": "guest_6g_enable"}
INTERFACES = {"2g": "2.4GHz", "5g": "5GHz", "6g": "6GHz"}


def _interface(connection: Any) -> tuple[str | None, bool]:
    """('5GHz', is guest) from the library's Connection value, for example 'host_5g'."""
    value = str(getattr(connection, "value", connection) or "").lower()
    if "wired" in value:
        return "LAN", False
    band = next((name for key, name in INTERFACES.items() if key in value), None)
    return band or ("Wi-Fi" if value and value != "unknown" else None), "guest" in value


class TplinkDriver(ThreadedDriver):
    id = "tplink"
    name = "TP-Link / Mercusys"
    models = "Archer, Deco, TL-WR, Mercusys Halo and more"
    poll_interval = 15
    device_rates = True
    login_hint = ("Use the router's local administrator password. While the panel is open, the router may "
                  "sign you out of its own interface.")

    def __init__(self, conn) -> None:
        super().__init__(conn)
        self.port = conn.port or (443 if conn.https else 80)
        self.client: Any = None
        self._firmware: Any = None
        self._cache: tuple[float, Any] | None = None

    @classmethod
    async def probe(cls, http: aiohttp.ClientSession, host: str) -> dict[str, Any] | None:
        async with http.get(f"http://{host}/") as resp:
            page = (await net.read_limited(resp, 300_000)).lower()
            https = resp.url.scheme == "https"
        if any(m in page for m in (b"tp-link", b"tplink", b"mercusys")):
            return {"https": https}
        return None

    # ---- session ---------------------------------------------------------------
    async def login(self, password: str) -> None:
        await self.run(self._connect, password)
        self.features = {"reboot", "wifi_band", "guest"}
        if all(hasattr(self.client, m) for m in ("block_device", "unblock_device", "get_blocked_devices",
                                                 "get_access_control")):
            self.features.add("block")

    def _connect(self, password: str) -> None:
        from tplinkrouterc6u import DetectionError, TplinkRouterProvider
        from tplinkrouterc6u.common.exception import AuthorizeError, ClientException

        scheme = "https" if self.conn.https else "http"
        url = f"{scheme}://{self.host}" + (f":{self.conn.port}" if self.conn.port else "")
        options = {"verify_ssl": False, "timeout": 15}
        try:
            try:  # recognises the model without a password and logs in only once
                self.client = TplinkRouterProvider.get_client_safe(url, password, self.username, **options)
                self.client.logout()
            except DetectionError:
                self.client = TplinkRouterProvider.get_client(url, password, self.username, **options)
            self._firmware = self._session(self.client.get_firmware)
        except AuthorizeError:
            raise
        except ClientException as ex:
            raise LoginError(t("Could not log in. The password is wrong, or this model is not supported yet.")) from ex

    def _session(self, work: Callable[[], Any]) -> Any:
        self.client.authorize()
        try:
            return work()
        finally:
            try:
                self.client.logout()
            except Exception:  # noqa: BLE001
                pass

    async def close(self) -> None:
        self.client = None  # every call has logged out already

    def to_error(self, ex: BaseException) -> PanelError | None:
        import requests
        from tplinkrouterc6u.common import exception as errors

        if isinstance(ex, getattr(errors, "AuthorizeError", ())):
            return LoginError(t("Wrong password, or another administrator is logged in to the router."))
        if isinstance(ex, requests.RequestException):
            return PanelError(t("The router cannot be reached (check the network connection)."), 502)
        if isinstance(ex, errors.ClientException):
            return PanelError(t("The router did not answer as expected. This model may not be supported."), 502)
        return None

    # ---- reading ---------------------------------------------------------------------
    async def _snapshot(self) -> tuple[Any, dict[str, Any] | None]:
        """(status, block list), read with a single login and shared by all pages for a few seconds."""
        async with self._thread_lock:
            if self._cache is None or time.monotonic() - self._cache[0] > CACHE_SECONDS:
                self._cache = (time.monotonic(), await asyncio.to_thread(self._session, self._read_all))
            return self._cache[1]

    def _read_all(self) -> tuple[Any, dict[str, Any] | None]:
        status, blocked = self.client.get_status(), None
        if "block" in self.features:
            try:
                control = self.client.get_access_control()
                blocked = {"enabled": bool(control.enable), "mode": control.mode, "whitelist_count": 0,
                           "blacklist": [{"mac": d.macaddr.upper().replace("-", ":"), "name": d.hostname or None}
                                         for d in self.client.get_blocked_devices()]}
            except Exception:  # noqa: BLE001  # not every firmware of the family has it
                blocked = None
        return status, blocked

    async def _status(self) -> Any:
        return (await self._snapshot())[0]

    @staticmethod
    def _load(value: Any) -> int | None:
        """The library reports the load as 0-1."""
        return None if value is None else percent(float(value) * 100)

    async def status(self) -> dict[str, Any]:
        s, fw = await self._status(), self._firmware
        address = str(getattr(s, "wan_ipv4_addr", None) or "")
        connected = bool(address and address != "0.0.0.0")
        down, up = getattr(s, "clients_down_speed", None), getattr(s, "clients_up_speed", None)
        return {
            "router": {"name": f"TP-Link {fw.model}", "model": fw.model, "software": fw.firmware_version,
                       "hardware": fw.hardware_version, "uptime": None},
            "wan": {"connected": connected or None, "address": address if connected else None,
                    "uptime": getattr(s, "wan_ipv4_uptime", None),
                    "down": None if down is None else kbytes(down), "up": None if up is None else kbytes(up)},
            "load": {"cpu": self._load(getattr(s, "cpu_usage", None)), "mem": self._load(getattr(s, "mem_usage", None))},
        }

    async def devices(self) -> list[dict[str, Any]]:
        result = []
        for d in (await self._status()).devices:
            interface, guest = _interface(d.type)
            signal = getattr(d, "signal", None)
            result.append(device(str(d.macaddr), d.hostname, ip=str(d.ipaddr), active=getattr(d, "active", True) is not False,
                                 interface=interface, rssi=signal if isinstance(signal, int) else None, guest=guest,
                                 down=kbytes(getattr(d, "down_speed", 0)), up=kbytes(getattr(d, "up_speed", 0))))
        return result

    async def blocked(self) -> dict[str, Any] | None:
        return (await self._snapshot())[1]

    async def settings(self) -> dict[str, Any]:
        s = await self._status()
        bands = {name: getattr(s, attr, None) for name, (_, attr) in BANDS.items()}
        guests = [getattr(s, attr, None) for attr in GUEST_BANDS.values()]
        guest = None
        if any(g is not None for g in guests):
            guest = {"enabled": any(guests), "ssid": None, "secure": None, "duration": None, "duration_id": None,
                     "remaining": None, "can_enable": True}
        return {"wifi": {"bands": {k: v for k, v in bands.items() if v is not None}}, "guest": guest}

    # ---- writing ------------------------------------------------------------------------
    async def _write(self, work: Callable[[], Any]) -> Any:
        try:
            return await self.run(self._session, work)
        finally:
            self._cache = None

    async def block(self, mac: str, name: str | None) -> str | None:
        def work() -> str | None:
            control = self.client.get_access_control()
            if control.mode == "whitelist":
                raise PanelError(t("Access control is in 'allow list' mode. Switch it to 'block list' before blocking."), 409)
            others = len(self.client.get_blocked_devices())
            self.client.block_device(mac.replace(":", "-"), name or mac)
            if control.enable:
                return None
            self.client.set_access_control(enable=True)
            return (t("Access control was turned on. Other devices from the block list that are blocked now, too: {count}.",
                      count=others) if others else t("Access control (block list) was turned on."))

        return await self._write(work)

    async def unblock(self, mac: str) -> None:
        await self._write(lambda: self.client.unblock_device(mac.replace(":", "-")))

    async def set_wifi_band(self, band: str, on: bool) -> None:
        from tplinkrouterc6u import Connection

        if band not in BANDS:
            raise self.unsupported()
        await self._write(lambda: self.client.set_wifi(getattr(Connection, BANDS[band][0]), on))

    async def set_guest(self, on, ssid=None, duration=None, secure=None, password=None) -> dict[str, Any]:
        from tplinkrouterc6u import Connection

        s = await self._status()
        bands = [getattr(Connection, name) for name, attr in GUEST_BANDS.items() if getattr(s, attr, None) is not None]
        if not bands:
            raise self.unsupported()
        await self._write(lambda: [self.client.set_wifi(b, on) for b in bands])
        return {}

    async def reboot(self) -> None:
        await self._write(self.client.reboot)
