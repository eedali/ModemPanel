"""ASUS routers with ASUSWRT or Asuswrt-Merlin firmware, through the asusrouter library."""

from __future__ import annotations

from typing import Any

import aiohttp

from .. import net
from ..errors import PanelError
from ..i18n import t
from .base import LoginError, RouterDriver, device, percent

BANDS = {"2.4": "2g1", "5": "5g1", "5-2": "5g2", "6": "6g1", "6-2": "6g2"}
FREQUENCY = {"2g": "2.4GHz", "5g": "5GHz", "6g": "6GHz"}
MARKERS = (b"asuswrt", b"asus wireless router", b"asusrouter.com", b"router.asus.com", b"main_login.asp")


def _kbytes_from_bits(value: Any) -> float | None:
    return None if value is None else round(max(0.0, float(value)) / 8000, 1)


class AsusDriver(RouterDriver):
    id = "asus"
    name = "ASUS"
    models = "ASUSWRT and Asuswrt-Merlin (RT, GT, TUF, ZenWiFi)"
    asks_username = True
    poll_interval = 8

    def __init__(self, conn) -> None:
        super().__init__(conn)
        self.port = conn.port or (8443 if conn.https else 80)
        self.router: Any = None

    @classmethod
    async def probe(cls, http: aiohttp.ClientSession, host: str) -> dict[str, Any] | None:
        for base, https in ((f"http://{host}", False), (f"https://{host}:8443", True)):
            try:
                async with http.get(f"{base}/Main_Login.asp") as resp:
                    page = (await net.read_limited(resp, 200_000)).lower()
                    if resp.status == 200 and any(m in page for m in MARKERS):
                        return {"https": https}
            except (aiohttp.ClientError, TimeoutError, OSError):
                continue
        return None

    async def login(self, password: str) -> None:
        from asusrouter import AsusRouter

        self.router = AsusRouter(self.host, self.username, password, port=self.port, use_ssl=self.conn.https)
        if not await self.router.async_connect():
            raise PanelError(t("Could not log in to the router."), 502, relogin=True)
        self.features = {"block", "reboot", "guest", "wifi_band", "firewall"}

    async def close(self) -> None:
        if self.router is not None:
            for step in (self.router.async_disconnect, self.router.async_close):
                try:
                    await step()
                except Exception:  # noqa: BLE001
                    pass
        self.router = None

    def to_error(self, ex: BaseException) -> PanelError | None:
        from asusrouter.error import AsusRouterAccessError, AsusRouterConnectionError, AsusRouterError

        if isinstance(ex, AsusRouterAccessError):
            reason = getattr(ex.error, "name", "")
            if reason == "CREDENTIALS":
                return LoginError(t("Wrong user name or password."))
            if reason == "TRY_AGAIN":
                return LoginError(t("Too many wrong passwords; the router blocks logins for {seconds} seconds.",
                                    seconds=ex.timeout or 60))
            if reason == "CAPTCHA":
                return LoginError(t("The router asks for a CAPTCHA. Log in once in its own interface, then try again."))
            return LoginError(t("Could not log in to the router."))
        if isinstance(ex, AsusRouterConnectionError):
            return PanelError(t("The router cannot be reached (check the network connection)."), 502)
        if isinstance(ex, AsusRouterError):
            return PanelError(t("The router refused the request ({reason}).", reason=type(ex).__name__), 502)
        return None

    # ---- helpers -----------------------------------------------------------
    async def _read(self, source: Any, *, fresh: bool = False) -> Any:
        """The content of a data source, or None."""
        data = await self.router.async_fetch_data(source, force=fresh)
        return data.get(source) if isinstance(data, dict) else None

    async def _run(self, action: Any) -> None:
        result = await self.router.async_run_action(action)
        if not getattr(result, "success", False):
            raise PanelError(t("The router did not apply the change."), 502)

    # ---- reading ---------------------------------------------------------------
    async def status(self) -> dict[str, Any]:
        from asusrouter.modules.common.metrics import ARMetricType
        from asusrouter.modules.system_status import ARSystemStatusSourceUniversal, ARSystemType
        from asusrouter.modules.traffic import ARTrafficSource, ARTrafficType
        from asusrouter.modules.wan import ARWanSourceUniversal

        info = self.router.description
        wan = await self._read(ARWanSourceUniversal)
        traffic = (await self._read(ARTrafficSource(link=ARTrafficType.WAN)) or {}).get(ARTrafficType.WAN) or {}
        nodes = await self._read(ARSystemStatusSourceUniversal) or {}
        load = nodes.get(info.mac) or next(iter(nodes.values()), {})
        address = getattr(getattr(getattr(wan, "active", None), "main", None), "ip", None)
        return {
            "router": {"name": f"ASUS {info.model}" if info.model else "ASUS", "model": info.model,
                       "software": str(info.firmware or "") or None, "hardware": None, "uptime": info.uptime},
            "wan": {"connected": getattr(wan, "internet", None), "address": str(address) if address else None,
                    "uptime": None, "down": _kbytes_from_bits(traffic.get(ARMetricType.DOWNLOAD_SPEED)),
                    "up": _kbytes_from_bits(traffic.get(ARMetricType.UPLOAD_SPEED))},
            "load": {"cpu": percent((load.get(ARSystemType.CPU) or {}).get(ARMetricType.USAGE)),
                     "mem": percent((load.get(ARSystemType.RAM) or {}).get(ARMetricType.USAGE))},
        }

    async def devices(self) -> list[dict[str, Any]]:
        from asusrouter.modules.clients import ARClientsSourceUniversal

        result = []
        for client in (await self._read(ARClientsSourceUniversal) or {}).values():
            link, interface, rssi = client.connection, None, None
            if link is not None and link.type == "wired":
                interface = "LAN"
            elif link is not None and link.type == "wireless":
                radio = link.links[0] if link.links else None
                interface = FREQUENCY.get(str(getattr(radio, "frequency", None)), "Wi-Fi")
                rssi = getattr(radio, "rssi", None)
            result.append(device(str(client.mac), client.name, ip=str(link.ip) if link and link.ip else None,
                                 active=client.online, interface=interface, rssi=rssi, guest=bool(link and link.guest)))
        return result

    async def _rules(self, *, fresh: bool = False) -> tuple[bool, list[dict[Any, Any]]]:
        from asusrouter.modules.parental_control import ARParentalControlField as F
        from asusrouter.modules.parental_control import ARParentalControlSourceUniversal

        data = await self._read(ARParentalControlSourceUniversal, fresh=fresh) or {}
        return bool(data.get(F.STATE)), list((data.get(F.RULES) or {}).values())

    async def blocked(self) -> dict[str, Any] | None:
        from asusrouter.modules.parental_control import ARParentalControlField as F
        from asusrouter.modules.parental_control import ARParentalControlType as T

        on, rules = await self._rules()
        return {"enabled": on, "mode": "blacklist", "whitelist_count": 0,
                "blacklist": [{"mac": str(r[F.MAC]).upper(), "name": r.get(F.NAME) or None}
                              for r in rules if r.get(F.TYPE) == T.BLOCK]}

    async def settings(self) -> dict[str, Any]:
        from asusrouter.modules.firewall import ARFirewallField, ARFirewallSourceUniversal
        from asusrouter.modules.wifi import ARWiFiField, ARWiFiSourceUniversal

        errors: dict[str, str] = {}

        async def safe(key: str, coro):
            try:
                return await coro
            except Exception as ex:  # noqa: BLE001
                error = self.to_error(ex)
                errors[key] = error.message if error else str(ex)
                return None

        radios = await safe("wifi_radio", self._read(ARWiFiSourceUniversal)) or {}
        firewall = await safe("firewall", self._read(ARFirewallSourceUniversal)) or {}
        names = {v: k for k, v in BANDS.items()}
        bands = {names[str(b)]: r.get(ARWiFiField.STATE) for b, r in radios.items()
                 if str(b) in names and r.get(ARWiFiField.STATE) is not None}
        guests = await safe("guest", self._guests()) or []
        guest = None
        if guests:
            shown = next((g for g in guests if g["enabled"]), guests[0])
            guest = {**{k: shown[k] for k in ("enabled", "ssid")}, "secure": None, "duration": None, "duration_id": None,
                     "remaining": None, "can_enable": True}
        return {"guest": guest, "wifi": {"bands": bands}, "network": {"firewall": firewall.get(ARFirewallField.STATE)},
                "errors": errors}

    async def _guests(self) -> list[dict[str, Any]]:
        from asusrouter.modules.network import ARNetworkField as F
        from asusrouter.modules.network import ARNetworkSourceUniversal, ARNetworkType

        networks = (await self._read(ARNetworkSourceUniversal) or {}).get(ARNetworkType.GUEST) or {}
        result = []
        for n in networks.values():
            if n.get(F.HANDLE) is None:
                continue
            ssid = n.get(F.SSID)
            if isinstance(ssid, dict):  # one name per band
                ssid = next(iter(ssid.values()), None)
            result.append({"enabled": bool(n.get(F.ENABLED)), "ssid": str(ssid) if ssid else None, "handle": n[F.HANDLE]})
        return result

    # ---- writing ------------------------------------------------------------------
    async def _set_rule(self, mac: str, block: bool, name: str | None) -> None:
        from asusrouter.modules.parental_control import (
            ARParentalControlAction,
            ARParentalControlCommand,
            ARParentalControlField as F,
            ARParentalControlType as T,
        )

        rule = {F.MAC: mac, F.TYPE: T.BLOCK if block else T.DISABLE}
        if name:
            rule[F.NAME] = name[:32]
        await self._run(ARParentalControlAction(command=ARParentalControlCommand.MODE, rules=[rule]))

    async def block(self, mac: str, name: str | None) -> str | None:
        from asusrouter.modules.parental_control import (
            ARParentalControlAction,
            ARParentalControlCommand,
            ARParentalControlField as F,
            ARParentalControlType as T,
        )

        on, rules = await self._rules(fresh=True)
        mine = next((r for r in rules if str(r[F.MAC]).upper() == mac), None)
        if mine and mine.get(F.TYPE) == T.TIME:
            raise PanelError(t("This device has an internet time rule on the router. Remove that rule first."), 409)
        await self._set_rule(mac, True, name)
        if on:
            return None
        # The rules only count while the router's parental control is on
        await self._run(ARParentalControlAction(command=ARParentalControlCommand.STATE, state=True))
        others = [r for r in rules if r is not mine and r.get(F.TYPE) in (T.BLOCK, T.TIME)]
        if others:
            return t("Parental control was turned on. Other rules on the router that apply again, too: {count}.", count=len(others))
        return t("Parental control was turned on on the router.")

    async def unblock(self, mac: str) -> None:
        from asusrouter.modules.parental_control import ARParentalControlField as F
        from asusrouter.modules.parental_control import ARParentalControlType as T

        _, rules = await self._rules(fresh=True)
        if not any(str(r[F.MAC]).upper() == mac and r.get(F.TYPE) == T.BLOCK for r in rules):
            raise PanelError(t("This device is not blocked."), 409)
        await self._set_rule(mac, False, None)

    async def set_firewall(self, on: bool) -> None:
        from asusrouter.modules.firewall import ARFirewallAction

        await self._run(ARFirewallAction(state=on))

    async def set_wifi_band(self, band: str, on: bool) -> None:
        from asusrouter.modules.wifi import ARWiFiAction, ARWiFiBand

        if band not in BANDS:
            raise self.unsupported()
        await self._run(ARWiFiAction(ARWiFiBand(BANDS[band]), on))

    async def set_guest(self, on, ssid=None, duration=None, secure=None, password=None) -> dict[str, Any]:
        from asusrouter.modules.network import ARNetworkAction

        guests = await self._guests()
        # On: only the first one. Off: every guest network that is on.
        targets = [g for g in guests if g["enabled"]] if not on else guests[:1]
        if on and not targets:
            raise PanelError(t("There is no guest network on the router yet. Create it once in the router's own interface."), 409)
        for g in targets:
            await self._run(ARNetworkAction(handle=g["handle"], state=on))
        return {"ssid": targets[0]["ssid"]} if targets else {}

    async def reboot(self) -> None:
        from asusrouter.modules.common.command import ARService
        from asusrouter.modules.service.action import ARServiceAction

        await self._run(ARServiceAction(ARService.REBOOT))
