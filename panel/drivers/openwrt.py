"""OpenWrt 21.02 and later (also GL.iNet, Turris...), through the same ubus calls LuCI uses.

Changes are applied like LuCI does it: with `rollback`. If the router cannot be reached
afterwards, nobody confirms the change and the router restores the old settings by itself.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Callable

import aiohttp

from .. import net
from ..errors import PanelError
from ..i18n import t
from .base import LoginError, RateMeter, RouterDriver, device

NO_SESSION = "0" * 32
ACCESS_DENIED = -32002
NOT_FOUND = -32000
RULE_PREFIX = "modempanel_"
BAND_NAMES = {"2g": "2.4", "5g": "5", "6g": "6"}
SEEN = {"REACHABLE", "DELAY", "PROBE", "PERMANENT"}  # STALE may be a device that has left


class UbusError(Exception):
    def __init__(self, code: int, what: str) -> None:
        super().__init__(f"{what}: {code}")
        self.code, self.what = code, what


def frequency_band(mhz: Any) -> str:
    try:
        mhz = int(mhz)
    except (TypeError, ValueError):
        return "Wi-Fi"
    return "2.4GHz" if mhz < 3000 else "5GHz" if mhz < 5925 else "6GHz"


class OpenwrtDriver(RouterDriver):
    id = "openwrt"
    name = "OpenWrt"
    models = "21.02 and later with LuCI, also GL.iNet"
    default_user = "root"
    login_hint = "The user name is usually root."

    def __init__(self, conn) -> None:
        super().__init__(conn)
        self.port = conn.port or (443 if conn.https else 80)
        self.url = f"{'https' if conn.https else 'http'}://{self.host}:{self.port}/ubus"
        self._http: aiohttp.ClientSession | None = None
        self._password = ""
        self._sid = NO_SESSION
        self._meter = RateMeter()
        self._login_lock = asyncio.Lock()

    @classmethod
    async def probe(cls, http: aiohttp.ClientSession, host: str) -> dict[str, Any] | None:
        request = {"jsonrpc": "2.0", "id": 1, "method": "list", "params": []}
        for base, https in ((f"http://{host}", False), (f"https://{host}", True)):
            try:
                async with http.post(f"{base}/ubus", json=request) as resp:
                    answer = await resp.json(content_type=None)
                    if resp.status == 200 and isinstance(answer, dict) and "jsonrpc" in answer:
                        return {"model": "OpenWrt", "https": https or resp.url.scheme == "https"}
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError):
                continue
        return None

    # ---- transport -------------------------------------------------------------
    async def _rpc(self, sid: str, obj: str, method: str, args: dict[str, Any]) -> Any:
        if self._http is None:
            raise PanelError(t("Log in to the router first."), 401, relogin=True)
        request = {"jsonrpc": "2.0", "id": 1, "method": "call", "params": [sid, obj, method, args]}
        async with self._http.post(self.url, json=request) as resp:
            if resp.status == 404:
                raise PanelError(t("This OpenWrt has no web API. Install LuCI (package uhttpd-mod-ubus)."), 502)
            answer = await resp.json(content_type=None)
        error = answer.get("error")
        if error:
            raise UbusError(int(error.get("code", 0)), f"{obj} {method}")
        result = answer.get("result") or [0]
        if result[0] != 0:
            raise UbusError(int(result[0]), f"{obj} {method}")
        return result[1] if len(result) > 1 else {}

    async def _call(self, obj: str, method: str, **args: Any) -> Any:
        sid = self._sid
        try:
            return await self._rpc(sid, obj, method, args)
        except UbusError as ex:
            if ex.code != ACCESS_DENIED:
                raise
        # The session has expired (or this user may not do it): log in again once
        async with self._login_lock:
            if self._sid == sid:
                await self._open_session()
        return await self._rpc(self._sid, obj, method, args)

    async def _try(self, obj: str, method: str, **args: Any) -> dict[str, Any]:
        try:
            result = await self._call(obj, method, **args)
        except UbusError:
            return {}
        return result if isinstance(result, dict) else {}

    async def _open_session(self) -> None:
        try:
            answer = await self._rpc(NO_SESSION, "session", "login",
                                     {"username": self.username, "password": self._password, "timeout": 900})
        except UbusError as ex:
            if ex.code == 6:
                raise LoginError(t("Wrong user name or password.")) from ex
            raise
        self._sid = answer["ubus_rpc_session"]

    async def login(self, password: str) -> None:
        self._http = aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=False),
                                           timeout=aiohttp.ClientTimeout(total=15))
        self._password = password
        await self._open_session()
        self.features = {"reboot"}
        if await self._zones() >= {"lan", "wan"}:
            self.features.add("block")
        if await self._radios():
            self.features.add("wifi_band")
        if await self._uci("network", "wan"):
            self.features.add("dns")

    async def close(self) -> None:
        if self._http is not None:
            if self._sid != NO_SESSION:
                try:
                    await self._rpc(self._sid, "session", "destroy", {})
                except Exception:  # noqa: BLE001
                    pass
            await self._http.close()
        self._http, self._sid, self._password = None, NO_SESSION, ""

    def to_error(self, ex: BaseException) -> PanelError | None:
        if isinstance(ex, UbusError):
            if ex.code in (ACCESS_DENIED, 6):
                return PanelError(t("This user may not do that on the router ({what}).", what=ex.what), 403)
            return PanelError(t("The router refused the request (code {code}).", code=f"{ex.what}: {ex.code}"), 502)
        return None

    # ---- configuration (uci) -------------------------------------------------------
    async def _uci(self, config: str, section: str | None = None) -> dict[str, Any]:
        args = {"config": config, **({"section": section} if section else {})}
        return (await self._try("uci", "get", **args)).get("values") or {}

    async def _zones(self) -> set[str]:
        return {s.get("name") for s in (await self._uci("firewall")).values() if s.get(".type") == "zone"}

    async def _radios(self) -> dict[str, dict[str, Any]]:
        """{'2.4': {'section': 'radio0', 'on': True}, ...}"""
        result: dict[str, dict[str, Any]] = {}
        for name, s in (await self._uci("wireless")).items():
            if s.get(".type") != "wifi-device":
                continue
            band = BAND_NAMES.get(s.get("band") or ("2g" if "g" in str(s.get("hwmode") or "a") else "5g"))
            if band:
                key = f"{band}-2" if band in result else band
                result[key] = {"section": name, "on": s.get("disabled") != "1"}
        return result

    async def _apply(self, check: Callable[[], Any] | None = None, *, timeout: int = 45) -> bool:
        """Applies staged changes and confirms them once the router (and `check`) answers.

        False: not confirmed, the router goes back to the old settings by itself.
        """
        await self._call("uci", "apply", rollback=True, timeout=timeout)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout - 10
        await asyncio.sleep(3)
        if check is not None and not await check():
            return False
        while loop.time() < deadline:
            try:
                await self._rpc(self._sid, "uci", "confirm", {})
                return True
            except (UbusError, aiohttp.ClientError, asyncio.TimeoutError, OSError):
                await asyncio.sleep(2)
        return False

    async def _change(self, *steps: tuple[str, dict[str, Any]], config: str) -> None:
        """Runs uci steps and applies them; leaves nothing half done when a step fails."""
        try:
            for method, args in steps:
                await self._call("uci", method, config=config, **args)
        except Exception:
            await self._try("uci", "revert", config=config)
            raise
        if not await self._apply():
            raise PanelError(t("The router did not confirm the change and restores the old setting by itself."), 502)

    # ---- reading ------------------------------------------------------------------------
    async def _wan(self) -> dict[str, Any]:
        interfaces = (await self._try("network.interface", "dump")).get("interface") or []
        up = [i for i in interfaces if i.get("up")]
        by_route = next((i for i in up for r in i.get("route") or [] if r.get("target") == "0.0.0.0" and r.get("mask") == 0), None)
        return by_route or next((i for i in interfaces if i.get("interface") == "wan"), {})

    async def status(self) -> dict[str, Any]:
        board, info, wan = await asyncio.gather(self._call("system", "board"), self._call("system", "info"), self._wan())
        down = up = None
        if wan.get("l3_device"):
            stats = (await self._try("network.device", "status", name=wan["l3_device"])).get("statistics") or {}
            down, up = self._meter.update(wan["l3_device"], stats.get("rx_bytes"), stats.get("tx_bytes"))
        memory = info.get("memory") or {}
        total, free = memory.get("total"), memory.get("available") or memory.get("free") or 0
        address = next((a.get("address") for a in wan.get("ipv4-address") or []), None)
        return {
            "router": {"name": board.get("model") or board.get("hostname"), "model": board.get("model"),
                       "software": (board.get("release") or {}).get("description"), "hardware": board.get("board_name"),
                       "uptime": info.get("uptime")},
            "wan": {"connected": bool(wan.get("up")), "address": address, "uptime": wan.get("uptime"), "down": down, "up": up},
            "load": {"cpu": None, "mem": round(100 * (total - free) / total) if total else None},
        }

    async def devices(self) -> list[dict[str, Any]]:
        hints, leases, wireless, neighbours = await asyncio.gather(
            self._try("luci-rpc", "getHostHints"), self._try("luci-rpc", "getDHCPLeases", family=4),
            self._try("luci-rpc", "getWirelessDevices"),
            self._try("file", "exec", command="/sbin/ip", params=["-4", "neigh", "show"]))

        found: dict[str, dict[str, Any]] = {}
        for mac, h in hints.items():
            if isinstance(h, dict):
                found[mac.upper()] = {"name": h.get("name"), "ip": next(iter(h.get("ipaddrs") or []), None)}
        for lease in leases.get("dhcp_leases") or []:
            entry = found.setdefault(str(lease.get("macaddr")).upper(), {})
            entry["name"] = lease.get("hostname") or entry.get("name")
            entry["ip"] = lease.get("ipaddr") or entry.get("ip")

        online = set()
        for m in re.finditer(r"^(\S+) dev (\S+) lladdr (\S+).* (\w+)\s*$", str(neighbours.get("stdout") or ""), re.MULTILINE):
            if m.group(3).upper() in found and m.group(4) in SEEN:
                online.add(m.group(3).upper())

        radio: dict[str, tuple[str, int | None]] = {}
        for r in wireless.values():
            for i in (r.get("interfaces") or []) if isinstance(r, dict) else []:
                if not i.get("ifname"):
                    continue
                band = frequency_band((i.get("iwinfo") or {}).get("frequency"))
                for s in (await self._try("iwinfo", "assoclist", device=i["ifname"])).get("results") or []:
                    radio[str(s.get("mac")).upper()] = (band, s.get("signal"))

        result = []
        for mac in found.keys() | radio.keys():
            entry, (band, rssi) = found.get(mac, {}), radio.get(mac, ("LAN" if mac in online else None, None))
            if not re.fullmatch(r"([0-9A-F]{2}:){5}[0-9A-F]{2}", mac):
                continue
            result.append(device(mac, entry.get("name"), ip=entry.get("ip"), active=mac in online or mac in radio,
                                 interface=band, rssi=rssi))
        return result

    async def _block_rules(self) -> dict[str, dict[str, Any]]:
        """Only the rules this panel has made: {section: rule}."""
        return {name: s for name, s in (await self._uci("firewall")).items() if name.startswith(RULE_PREFIX)}

    async def blocked(self) -> dict[str, Any] | None:
        rules = [r for r in (await self._block_rules()).values() if r.get("enabled") != "0"]
        return {"enabled": True, "mode": "blacklist", "whitelist_count": 0,
                "blacklist": [{"mac": (r["src_mac"][0] if isinstance(r["src_mac"], list) else r["src_mac"]).upper(),
                               "name": str(r.get("name") or "").removeprefix("ModemPanel ") or None}
                              for r in rules if r.get("src_mac")]}

    async def settings(self) -> dict[str, Any]:
        return {"wifi": {"bands": {band: r["on"] for band, r in (await self._radios()).items()}}}

    async def dns(self) -> dict[str, Any]:
        wan, live = await asyncio.gather(self._uci("network", "wan"), self._wan())
        servers = wan.get("dns") or []
        servers = servers.split() if isinstance(servers, str) else list(servers)
        return {"manual": wan.get("peerdns") == "0" and bool(servers), "servers": servers,
                "active_servers": [s for s in live.get("dns-server") or [] if ":" not in s],
                "editable": wan.get("proto") in ("dhcp", "pppoe")}

    # ---- writing ---------------------------------------------------------------------------
    async def block(self, mac: str, name: str | None) -> str | None:
        section = RULE_PREFIX + mac.replace(":", "").lower()
        if section in await self._block_rules():
            return None
        label = re.sub(r"[^\w .-]", "", name or "", flags=re.ASCII).strip()[:32] or mac
        values = {"name": f"ModemPanel {label}", "src": "lan", "dest": "wan", "src_mac": [mac], "proto": "all",
                  "target": "REJECT"}
        await self._change(("add", {"type": "rule", "name": section, "values": values}), config="firewall")
        return t("New connections are blocked. Connections that are already open may continue for a short time.")

    async def unblock(self, mac: str) -> None:
        section = RULE_PREFIX + mac.replace(":", "").lower()
        if section not in await self._block_rules():
            raise PanelError(t("This device is not blocked."), 409)
        await self._change(("delete", {"section": section}), config="firewall")

    async def set_wifi_band(self, band: str, on: bool) -> None:
        radio = (await self._radios()).get(band)
        if radio is None:
            raise self.unsupported()
        if radio["on"] is on:
            return
        await self._change(("set", {"section": radio["section"], "values": {"disabled": "0" if on else "1"}}),
                           config="wireless")

    async def set_dns(self, servers: list[str] | None, before_change: Callable[[dict[str, Any]], None]) -> bool:
        current = await self.dns()
        if not current["editable"]:
            raise PanelError(t("The panel does not change DNS on this connection type (PPPoE, static IP, MAC cloning); "
                               "use the router's own interface."))
        if current["manual"] is (servers is not None) and (servers is None or servers == current["servers"]):
            return False
        before_change(current)
        # The provider's IPv6 DNS servers would bypass a filtering DNS profile
        wan6 = await self._uci("network", "wan6")
        sections = [("wan", servers)] + ([("wan6", None)] if wan6 and not wan6.get("dns") else [])
        try:
            for section, dns in sections:
                if servers is None:
                    old = await self._uci("network", section)
                    options = [o for o in ("peerdns", "dns") if o in old]
                    if options:
                        await self._call("uci", "delete", config="network", section=section, options=options)
                else:
                    await self._call("uci", "set", config="network", section=section,
                                     values={"peerdns": "0", **({"dns": dns} if dns else {})})
        except Exception:
            await self._try("uci", "revert", config="network")
            raise
        if await self._apply(lambda: net.wait_for_internet(50), timeout=75):
            return True
        # Not confirmed: the router restores the old setting when the 75 seconds are over
        if await net.wait_for_internet(75, first_delay=25):
            raise PanelError(t("The internet did not come back with the new DNS; the old setting was restored."), 502)
        raise PanelError(t("The internet did not come back and the old setting could not be confirmed. Check the DNS "
                           "setting in the router's own interface (http://{host}).", host=self.host), 502)

    async def reboot(self) -> None:
        await self._call("system", "reboot")
