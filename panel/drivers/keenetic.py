"""Keenetic and Netcraze routers, through the RCI interface of their web page.

RCI answers unknown field names with silence, so every change is read back.
"""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any, Iterator

import aiohttp

from ..errors import PanelError
from ..i18n import t
from .base import LoginError, RateMeter, RouterDriver, device, percent

RADIOS = {"WifiMaster0": "2.4", "WifiMaster1": "5", "WifiMaster2": "6"}


class RciError(Exception):
    pass


def _errors(answer: Any) -> Iterator[str]:
    """Error messages anywhere in an answer; RCI reports them with HTTP 200, too."""
    if isinstance(answer, dict):
        if answer.get("status") == "error" and "message" in answer:
            yield str(answer["message"])
        for value in answer.values():
            yield from _errors(value)
    elif isinstance(answer, list):
        for value in answer:
            yield from _errors(value)


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class KeeneticDriver(RouterDriver):
    id = "keenetic"
    name = "Keenetic / Netcraze"
    models = "KeeneticOS 3 and later"
    device_rates = True

    def __init__(self, conn) -> None:
        super().__init__(conn)
        self.port = conn.port or (443 if conn.https else 80)
        self.url = f"{'https' if conn.https else 'http'}://{self.host}:{self.port}"
        self._http: aiohttp.ClientSession | None = None
        self._password = ""
        self._meter = RateMeter()
        self._login_lock = asyncio.Lock()

    @classmethod
    async def probe(cls, http: aiohttp.ClientSession, host: str) -> dict[str, Any] | None:
        async with http.get(f"http://{host}/auth") as resp:
            if resp.status == 401 and "X-NDM-Challenge" in resp.headers:
                return {"model": resp.headers.get("X-NDM-Realm")}
        return None

    # ---- transport ------------------------------------------------------------
    async def _authenticate(self) -> None:
        async with self._http.get(f"{self.url}/auth") as resp:
            if resp.status == 200:
                return
            challenge, realm = resp.headers.get("X-NDM-Challenge"), resp.headers.get("X-NDM-Realm")
        if not challenge or realm is None:
            raise PanelError(t("This firmware uses a login method the panel does not know yet."), 502)
        inner = hashlib.md5(f"{self.username}:{realm}:{self._password}".encode()).hexdigest()  # noqa: S324
        answer = hashlib.sha256((challenge + inner).encode()).hexdigest()
        async with self._http.post(f"{self.url}/auth", json={"login": self.username, "password": answer}) as resp:
            if resp.status != 200:
                raise LoginError(t("Wrong user name or password."))

    async def _request(self, method: str, path: str, payload: Any = None) -> Any:
        if self._http is None:
            raise PanelError(t("Log in to the router first."), 401, relogin=True)
        for attempt in (1, 2):
            async with self._http.request(method, f"{self.url}/rci/{path}", json=payload) as resp:
                if resp.status == 401 and attempt == 1:  # the session ends after five quiet minutes
                    pass
                elif resp.status == 404:
                    raise RciError("not found")
                elif resp.status >= 400:
                    raise RciError(f"HTTP {resp.status}")
                else:
                    answer = await resp.json(content_type=None)
                    break
            async with self._login_lock:
                await self._authenticate()
        else:
            raise LoginError(t("The router session has expired, please log in again."))
        error = next(_errors(answer), None) if method == "POST" else None
        if error:
            raise RciError(error)
        return answer

    async def _get(self, path: str) -> Any:
        return await self._request("GET", path)

    async def _write(self, command: dict[str, Any]) -> None:
        await self._request("POST", "", command)

    async def _save(self) -> None:
        """Without this the router forgets the change at the next restart."""
        await self._write({"system": {"configuration": {"save": {}}}})

    async def login(self, password: str) -> None:
        # unsafe=True: the session cookie of a plain IP address is accepted
        self._http = aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=False),
                                           cookie_jar=aiohttp.CookieJar(unsafe=True),
                                           timeout=aiohttp.ClientTimeout(total=15))
        self._password = password
        await self._authenticate()
        await self._get("show/version")
        self.features = {"block", "rename", "wifi_band", "reboot"}

    async def close(self) -> None:
        if self._http is not None:
            try:
                async with self._http.delete(f"{self.url}/auth"):
                    pass
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
                pass
            await self._http.close()
        self._http, self._password = None, ""

    def to_error(self, ex: BaseException) -> PanelError | None:
        if isinstance(ex, RciError):
            return PanelError(t("The router refused the request ({reason}).", reason=str(ex)), 502)
        return None

    # ---- reading ------------------------------------------------------------------
    async def _interfaces(self) -> dict[str, dict[str, Any]]:
        data = await self._get("show/interface")
        return {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}

    async def status(self) -> dict[str, Any]:
        version, system, interfaces = await asyncio.gather(
            self._get("show/version"), self._get("show/system"), self._interfaces())
        wan = next((i for i in interfaces.values() if i.get("defaultgw") is True), {})
        down = up = None
        if wan.get("id"):
            try:
                stat = await self._get(f"show/interface/stat?name={wan['id']}")
                down, up = self._meter.update(wan["id"], stat.get("rxbytes"), stat.get("txbytes"))
            except (RciError, AttributeError):
                pass
        total, free = _int(system.get("memtotal")), _int(system.get("memfree")) or 0
        cache = (_int(system.get("membuffers")) or 0) + (_int(system.get("memcache")) or 0)
        return {
            "router": {"name": f"{version.get('vendor') or 'Keenetic'} {version.get('model') or ''}".strip(),
                       "model": version.get("model"), "software": version.get("title"), "hardware": version.get("hw_id"),
                       "uptime": _int(system.get("uptime"))},
            "wan": {"connected": bool(wan) and wan.get("connected") in ("yes", True), "address": wan.get("address"),
                    "uptime": _int(wan.get("uptime")), "down": down, "up": up},
            "load": {"cpu": percent(system.get("cpuload")),
                     "mem": percent(100 * (total - free - cache) / total) if total else None},
        }

    async def _hosts(self) -> list[dict[str, Any]]:
        data = await self._get("show/ip/hotspot")
        hosts = data.get("host") if isinstance(data, dict) else data
        return [h for h in (hosts if isinstance(hosts, list) else [hosts]) if isinstance(h, dict) and h.get("mac")]

    async def devices(self) -> list[dict[str, Any]]:
        result = []
        for h in await self._hosts():
            radio = str(h.get("ap") or "").split("/", 1)[0]
            active = h.get("active") in (True, "yes")
            interface = f"{RADIOS[radio]}GHz" if radio in RADIOS else ("Wi-Fi" if h.get("ssid") else "LAN" if active else None)
            # Counted from the router's side: what it sends (tx) is the device's download
            down, up = self._meter.update(h["mac"], h.get("txbytes"), h.get("rxbytes")) if active else (0, 0)
            ip = h.get("ip") if h.get("ip") not in ("", "0.0.0.0") else None
            result.append(device(h["mac"], h.get("name"), host_name=h.get("hostname"), ip=ip, active=active,
                                 interface=interface, rssi=_int(h.get("rssi")), down=down, up=up,
                                 denied=h.get("access") == "deny"))
        return result

    async def blocked(self) -> dict[str, Any] | None:
        return {"enabled": True, "mode": "blacklist", "whitelist_count": 0,
                "blacklist": [{"mac": h["mac"].upper(), "name": h.get("name") or h.get("hostname") or None}
                              for h in await self._hosts() if h.get("access") == "deny"]}

    async def _radio_states(self) -> dict[str, tuple[str, bool]]:
        """{'2.4': ('WifiMaster0', True), ...}"""
        interfaces = await self._interfaces()
        return {band: (radio, interfaces[radio].get("state") == "up") for radio, band in RADIOS.items() if radio in interfaces}

    async def settings(self) -> dict[str, Any]:
        return {"wifi": {"bands": {band: on for band, (_, on) in (await self._radio_states()).items()}}}

    # ---- writing ----------------------------------------------------------------------
    @staticmethod
    def _not_applied() -> PanelError:
        return PanelError(t("The router did not apply the change."), 502)

    async def _set_access(self, mac: str, name: str | None, deny: bool) -> None:
        mac = mac.lower()
        host = next((h for h in await self._hosts() if h["mac"].lower() == mac), None)
        if host is not None and host.get("registered") is False and deny:  # rules need a registered device
            await self._write({"known": {"host": {"mac": mac, "name": name or host.get("hostname") or mac}}})
        await self._write({"ip": {"hotspot": {"host": {"mac": mac, "deny" if deny else "permit": True}}}})
        if not any(h["mac"].lower() == mac and (h.get("access") == "deny") is deny for h in await self._hosts()):
            raise self._not_applied()
        await self._save()

    async def block(self, mac: str, name: str | None) -> str | None:
        await self._set_access(mac, name, True)
        return None

    async def unblock(self, mac: str) -> None:
        await self._set_access(mac, None, False)

    async def rename(self, mac: str, name: str) -> None:
        await self._write({"known": {"host": {"mac": mac.lower(), "name": name}}})
        if not any(h["mac"].upper() == mac and h.get("name") == name for h in await self._hosts()):
            raise self._not_applied()
        await self._save()

    async def set_wifi_band(self, band: str, on: bool) -> None:
        states = await self._radio_states()
        if band not in states:
            raise self.unsupported()
        radio = states[band][0]
        await self._write({"interface": {radio: {"up": True if on else {"no": True}}}})
        for _ in range(8):  # the radio needs a moment
            await asyncio.sleep(1)
            if (await self._radio_states()).get(band, (radio, not on))[1] is on:
                await self._save()
                return
        raise self._not_applied()

    async def reboot(self) -> None:
        await self._write({"system": {"reboot": {}}})
