"""MikroTik RouterOS 7.1 and later, through its REST API (services `www` or `www-ssl`)."""

from __future__ import annotations

import asyncio
import base64
import re
from typing import Any

import aiohttp

from .. import net
from ..errors import PanelError
from ..i18n import t
from .base import LoginError, RouterDriver, device, percent

TAG = "modempanel"  # marks the firewall rules and queues made by the panel
FILTERS = ("ip/firewall/filter", "ipv6/firewall/filter")


class RestError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status


def parse_duration(text: Any) -> int | None:
    """'1w2d3h4m5s' -> seconds."""
    parts = re.findall(r"(\d+)([wdhms])", str(text or ""))
    return sum(int(n) * {"w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}[u] for n, u in parts) if parts else None


def _yes(value: Any) -> bool:
    return str(value).lower() in ("true", "yes")


def _limit(text: Any) -> tuple[float, float]:
    """max-limit '20000000/100000000' (upload/download, bit/s) -> (down, up) in Mbit/s."""
    units = {"": 1, "k": 1000, "M": 1_000_000, "G": 1_000_000_000}
    values = [float(n) * units[u] / 1_000_000 for n, u in re.findall(r"(\d+(?:\.\d+)?)([kMG]?)", str(text or ""))]
    return (round(values[1], 1), round(values[0], 1)) if len(values) == 2 else (0, 0)


class MikrotikDriver(RouterDriver):
    id = "mikrotik"
    name = "MikroTik"
    models = "RouterOS 7.1 and later"
    asks_username = True
    login_hint = ("The www or www-ssl service has to be on (IP > Services). Prefer HTTPS: over HTTP the password "
                  "crosses your network unencrypted.")

    def __init__(self, conn) -> None:
        super().__init__(conn)
        self.port = conn.port or (443 if conn.https else 80)
        self.url = f"{'https' if conn.https else 'http'}://{self.host}:{self.port}/rest"
        self._http: aiohttp.ClientSession | None = None

    @classmethod
    async def probe(cls, http: aiohttp.ClientSession, host: str) -> dict[str, Any] | None:
        for scheme in ("http", "https"):
            try:
                async with http.get(f"{scheme}://{host}/") as resp:
                    page = (await net.read_limited(resp, 200_000)).lower()
                    if b"routeros" in page or b"mikrotik" in page:
                        return {"model": "RouterOS", "https": resp.url.scheme == "https"}
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
                continue
        return None

    # ---- transport ----------------------------------------------------------
    async def _request(self, method: str, path: str, payload: Any = None, **params: str) -> Any:
        if self._http is None:
            raise PanelError(t("Log in to the router first."), 401, relogin=True)
        async with self._http.request(method, f"{self.url}/{path}", json=payload, params=params) as resp:
            if resp.status == 401:
                raise LoginError(t("Wrong user name or password, or the user's group lacks the 'rest-api' permission."))
            if resp.status == 204:
                return None
            try:
                answer = await resp.json(content_type=None)
            except ValueError:
                answer = None
            if resp.status >= 400:
                if answer is None:
                    raise PanelError(t("The router's REST API is not available (RouterOS 7.1 or later is needed)."), 502)
                raise RestError(resp.status, str(answer.get("detail") or answer.get("message") or resp.status))
        return answer

    async def _rows(self, path: str, **params: str) -> list[dict[str, Any]]:
        """The records of a menu; [] if this router does not have it."""
        try:
            data = await self._request("GET", path, **params)
        except RestError:
            return []
        return data if isinstance(data, list) else [data] if isinstance(data, dict) else []

    async def login(self, password: str) -> None:
        credentials = base64.b64encode(f"{self.username}:{password}".encode()).decode()
        self._http = aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=False),
                                           headers={"Authorization": f"Basic {credentials}"},
                                           timeout=aiohttp.ClientTimeout(total=15))
        await self._request("GET", "system/resource")
        self.features = {"block", "speed_limit", "reboot"}
        if await self._rows("ip/upnp/interfaces"):  # without interfaces UPnP does nothing
            self.features.add("upnp")

    async def close(self) -> None:
        if self._http is not None:
            await self._http.close()
        self._http = None

    def to_error(self, ex: BaseException) -> PanelError | None:
        if isinstance(ex, RestError):
            return PanelError(t("The router refused the request ({reason}).", reason=str(ex)), 502)
        return None

    # ---- reading ----------------------------------------------------------------
    async def status(self) -> dict[str, Any]:
        resource, identity, routes, addresses = await asyncio.gather(
            self._request("GET", "system/resource"), self._rows("system/identity"),
            self._rows("ip/route", **{"dst-address": "0.0.0.0/0", "active": "true"}), self._rows("ip/address"))
        gateway = str((routes or [{}])[0].get("immediate-gw") or "")
        interface = gateway.rsplit("%", 1)[-1] if gateway else ""
        address = next((a["address"].split("/")[0] for a in addresses
                        if interface and interface in (a.get("interface"), a.get("actual-interface"))), None)
        down = up = None
        if interface:
            try:
                rate = await self._request("POST", "interface/monitor-traffic", {"interface": interface, "once": ""})
                rate = rate[0] if isinstance(rate, list) else rate
                down, up = (round(int(rate[f"{x}-bits-per-second"]) / 8000, 1) for x in ("rx", "tx"))
            except (RestError, KeyError, IndexError, ValueError, TypeError):
                pass
        total, free = int(resource.get("total-memory") or 0), int(resource.get("free-memory") or 0)
        return {
            "router": {"name": (identity or [{}])[0].get("name") or "MikroTik", "model": resource.get("board-name"),
                       "software": f"RouterOS {resource.get('version', '')}".strip(), "hardware": resource.get("architecture-name"),
                       "uptime": parse_duration(resource.get("uptime"))},
            "wan": {"connected": bool(routes), "address": address, "uptime": None, "down": down, "up": up},
            "load": {"cpu": percent(resource.get("cpu-load")), "mem": percent(100 * (total - free) / total) if total else None},
        }

    async def devices(self) -> list[dict[str, Any]]:
        leases, arp, wifi, wireless, queues = await asyncio.gather(
            self._rows("ip/dhcp-server/lease"), self._rows("ip/arp"), self._rows("interface/wifi/registration-table"),
            self._rows("interface/wireless/registration-table"), self._queues())
        found: dict[str, dict[str, Any]] = {}
        dhcp_interfaces = set()
        for x in leases:
            mac = str(x.get("mac-address") or x.get("active-mac-address") or "").upper()
            if mac:
                found[mac] = {"name": x.get("comment") or x.get("host-name"), "ip": x.get("active-address") or x.get("address"),
                              "active": x.get("status") == "bound"}
        by_ip = {f["ip"]: mac for mac, f in found.items()}
        for x in arp:
            if x.get("address") in by_ip:
                dhcp_interfaces.add(x.get("interface"))
        for x in arp:  # devices with a fixed address, only on networks that have DHCP clients (not the WAN)
            mac = str(x.get("mac-address") or "").upper()
            if mac and x.get("interface") in dhcp_interfaces and mac not in found and _yes(x.get("complete")):
                found[mac] = {"name": x.get("comment"), "ip": x.get("address"), "active": True}
        radio: dict[str, tuple[str, int | None]] = {}
        for x in wifi + wireless:
            band = str(x.get("band") or "")
            signal = re.match(r"-?\d+", str(x.get("signal") or x.get("signal-strength") or ""))
            radio[str(x.get("mac-address")).upper()] = (
                "2.4GHz" if band.startswith("2") else "5GHz" if band.startswith("5") else "6GHz" if band.startswith("6") else "Wi-Fi",
                int(signal.group()) if signal else None)
        result = []
        for mac in found.keys() | radio.keys():
            f = found.get(mac, {"name": None, "ip": None, "active": True})
            active = f["active"] or mac in radio
            interface, rssi = radio.get(mac, ("LAN" if active else None, None))
            down, up = _limit(queues[mac].get("max-limit")) if mac in queues else (0, 0)
            result.append(device(mac, f["name"], ip=f["ip"], active=active, interface=interface, rssi=rssi,
                                 limit={"enabled": bool(down or up), "down_mbit": down, "up_mbit": up}))
        return result

    async def _queues(self) -> dict[str, dict[str, Any]]:
        """{MAC: queue} of the queues made by the panel."""
        return {q["name"].split("-", 1)[1].upper(): q for q in await self._rows("queue/simple")
                if str(q.get("name") or "").startswith(f"{TAG}-")}

    async def _block_rules(self, path: str) -> list[dict[str, Any]]:
        return [r for r in await self._rows(path) if str(r.get("comment") or "").startswith(f"{TAG}:") and r.get("src-mac-address")]

    async def blocked(self) -> dict[str, Any] | None:
        return {"enabled": True, "mode": "blacklist", "whitelist_count": 0,
                "blacklist": [{"mac": r["src-mac-address"].upper(), "name": r["comment"].split(":", 1)[1].strip() or None}
                              for r in await self._block_rules(FILTERS[0]) if not _yes(r.get("disabled"))]}

    async def settings(self) -> dict[str, Any]:
        upnp = await self._rows("ip/upnp") if "upnp" in self.features else []
        return {"network": {"upnp": _yes(upnp[0].get("enabled")) if upnp else None}}

    # ---- writing --------------------------------------------------------------------
    async def block(self, mac: str, name: str | None) -> str | None:
        if any(r["src-mac-address"].upper() == mac for r in await self._block_rules(FILTERS[0])):
            return None
        ipv6 = await self._rows("ipv6/settings")
        paths = FILTERS if ipv6 and not _yes(ipv6[0].get("disable-ipv6")) else FILTERS[:1]
        label = re.sub(r"[^\w .-]", "", name or "", flags=re.ASCII).strip()[:40]
        try:
            for path in paths:
                rule = {"chain": "forward", "action": "drop", "src-mac-address": mac, "comment": f"{TAG}: {label}"}
                first = next((r for r in await self._rows(path) if not _yes(r.get("dynamic")) and r.get("chain") == "forward"), None)
                if first:  # in front of the rules that accept traffic
                    rule["place-before"] = first[".id"]
                await self._request("PUT", path, rule)
        except Exception:
            await self._remove_rules(mac)
            raise
        return t("New connections are blocked. Connections that are already open may continue for a short time.")

    async def _remove_rules(self, mac: str) -> int:
        count = 0
        for path in FILTERS:
            for r in await self._block_rules(path):
                if r["src-mac-address"].upper() == mac:
                    await self._request("DELETE", f"{path}/{r['.id']}")
                    count += 1
        return count

    async def unblock(self, mac: str) -> None:
        if not await self._remove_rules(mac):
            raise PanelError(t("This device is not blocked."), 409)

    async def set_speed_limit(self, mac: str, down_kbit: int, up_kbit: int) -> str:
        target = next((d for d in await self.devices() if d["mac"] == mac), None)
        if target is None:
            raise PanelError(t("The router does not know this device."), 404)
        queue = (await self._queues()).get(mac)
        if not (down_kbit or up_kbit):
            if queue:
                await self._request("DELETE", f"queue/simple/{queue['.id']}")
            return target["name"]
        if not target["ip"]:
            raise PanelError(t("The router does not know this device's address. Connect it once, then try again."), 409)
        fasttrack = [r for r in await self._rows(FILTERS[0]) if r.get("action") == "fasttrack-connection" and not _yes(r.get("disabled"))]
        if fasttrack:
            raise PanelError(t("FastTrack is on in the router's firewall; speed limits have no effect with it. Turn the "
                               "FastTrack rule off first if you want limits."), 409)
        values = {"target": f"{target['ip']}/32", "max-limit": f"{up_kbit * 1000}/{down_kbit * 1000}"}
        if queue:
            await self._request("PATCH", f"queue/simple/{queue['.id']}", values)
        else:
            await self._request("PUT", "queue/simple", {"name": f"{TAG}-{mac}", "comment": "Made by ModemPanel", **values})
        return target["name"]

    async def set_upnp(self, on: bool) -> None:
        await self._request("POST", "ip/upnp/set", {"enabled": "yes" if on else "no"})

    async def reboot(self) -> None:
        await self._request("POST", "system/reboot", {})
