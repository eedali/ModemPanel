"""Everything the panel (server.py), the MCP server (mcp_server.py) and the command line tools do.

RouterService checks the input, records changes, serialises writes and hands the work to the
driver of the router's brand.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
from datetime import datetime
from typing import Any

import aiohttp

from . import audit, config, net
from .audit import audited
from .config import Connection
from .detect import detect
from .drivers import DRIVERS, create
from .drivers.base import RouterDriver, norm_mac
from .errors import PanelError
from .i18n import t
from .presets import DNS_FILTERS, DNS_PROFILES, dns_profiles_list, match_profile, presets_for, profile_title

log = logging.getLogger("modempanel")

DNS_BACKUP = config.DATA_DIR / "dns_backup.json"
POWER_MODES = {0: "Low", 1: "Medium", 2: "Maximum"}


# ---------------------------------------------------------------------------
# Input checks
# ---------------------------------------------------------------------------
def _check_dns(value: str) -> str:
    try:
        ip = ipaddress.IPv4Address(value.strip())
    except ValueError:
        raise PanelError(t("Invalid DNS address: {value}", value=value))
    if ip.is_private or ip.is_loopback or ip.is_unspecified or ip.is_multicast:
        raise PanelError(t("The DNS address has to be a server on the internet: {value}", value=value))
    return str(ip)


def _check_time(value: str) -> str:
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value or ""):
        raise PanelError(t("Times must look like HH:MM (for example 23:30)."))
    return value


def _check_guest_ssid(value: str) -> str:
    value = (value or "").strip()
    if not value:
        raise PanelError(t("Give the guest network a name."))
    if len(value.encode("utf-8")) > 32:
        raise PanelError(t("The network name is too long (at most 32 characters; accented letters count as 2)."))
    if not value.isprintable():
        raise PanelError(t("The network name contains an invalid character."))
    return value


def _check_guest_password(value: str) -> str:
    if not 8 <= len(value) <= 63:
        raise PanelError(t("The password must have 8-63 characters (Wi-Fi rule)."))
    if not re.fullmatch(r"[\x20-\x7e]+", value):
        raise PanelError(t("The password cannot contain accented letters or special symbols."))
    if set(value) == {"*"}:
        raise PanelError(t("The password cannot consist of asterisks only."))
    return value


def _speed(value: float | None) -> int:
    """Mbit/s -> kbit/s, 0 = unlimited."""
    kbit = int(round((value or 0) * 1000))
    if kbit and not 100 <= kbit <= 1_000_000:
        raise PanelError(t("The speed must be between 0.1 and 1000 Mbit/s (0 = unlimited)."))
    return kbit


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------
class RouterService:
    def __init__(self, source: str = "panel") -> None:
        self.source = source  # shown in the change log: panel | mcp | scheduled task
        self.conn: Connection | None = config.load_connection()
        self.driver: RouterDriver | None = None
        self.write_lock = asyncio.Lock()
        self.watcher: audit.RebootWatcher | None = None
        self._login_lock = asyncio.Lock()
        self._own_macs: set[str] = set()  # this computer, as far as the router's device list tells

    # ---- connection --------------------------------------------------------
    async def resolve(self) -> Connection:
        """The saved connection; if there is none, the router of this network is looked up."""
        if self.conn is None or not self.conn.driver:
            found = await detect(self.conn.host if self.conn else None)
            base = self.conn or Connection(driver="", host=found["host"])
            self.conn = Connection(driver=found["driver"], host=base.host, port=base.port, https=base.https,
                                   username=base.username)
        if self.conn.driver not in DRIVERS:
            raise PanelError(t("Unknown router brand: {driver}. Options: {options}", driver=self.conn.driver,
                               options=", ".join(DRIVERS)))
        return self.conn

    @staticmethod
    def parse_connection(d: dict[str, Any]) -> Connection:
        driver = str(d.get("driver") or "")
        if driver not in DRIVERS:
            raise PanelError(t("Choose your router's brand."))
        return Connection(driver=driver, host=config.check_host(d.get("host")), port=config.check_port(d.get("port")),
                          https=bool(d.get("https")), username=str(d.get("username") or "").strip()[:64])

    def about(self) -> dict[str, Any] | None:
        """What the interface has to know about the logged in router."""
        d = self.driver
        if d is None:
            return None
        return {"driver": d.id, "driver_name": d.name, "features": sorted(d.features), "block_scope": d.block_scope,
                "tested": d.tested, "poll_interval": d.poll_interval, "device_rates": d.device_rates}

    async def session(self) -> dict[str, Any]:
        conn = self.conn
        return {
            "logged_in": self.driver is not None,
            "connection": conn.as_dict() if conn else None,
            "saved": self._can_reconnect(),
            "keyring": config.keyring_available(),
            "about": self.about(),
            "brands": [{"id": c.id, "name": t(c.name), "models": t(c.models) if c.models else "", "tested": c.tested,
                        "asks_username": c.asks_username, "needs_password": c.needs_password,
                        "default_user": c.default_user, "login_hint": t(c.login_hint) if c.login_hint else ""}
                       for c in DRIVERS.values()],
        }

    def _can_reconnect(self) -> bool:
        """Can a session be opened without asking the user?"""
        conn = self.conn
        if conn is None or conn.driver not in DRIVERS:
            return False
        if DRIVERS[conn.driver].needs_password:
            return config.saved_password(conn) is not None
        return config.load_connection() == conn

    async def public_info(self) -> dict[str, Any]:
        """Is the router there, and what does it tell without a login?"""
        try:
            conn = await self.resolve()
        except PanelError as ex:
            return {"reachable": False, "host": self.conn.host if self.conn else None, "error": ex.message}
        result = {"host": conn.host, "driver": conn.driver, "driver_name": t(DRIVERS[conn.driver].name)}
        try:
            info = await (self.driver or create(conn)).public_info()
        except Exception as ex:  # noqa: BLE001
            return {"reachable": False, **result, "error": self.to_error(ex).message}
        return {"reachable": True, **result, "name": info.get("name"), "model": info.get("model"),
                "uptime": info.get("uptime")}

    async def public_uptime(self) -> int | None:
        if self.conn is None or not self.conn.driver:
            return None
        return (await self.public_info()).get("uptime")

    # ---- session -------------------------------------------------------------
    @property
    def logged_in(self) -> bool:
        return self.driver is not None

    async def login(self, password: str | None = None, *, connection: Connection | None = None,
                    use_saved: bool = False, remember: bool = False) -> dict[str, Any]:
        async with self._login_lock:
            conn = connection or await self.resolve()
            used_saved = False
            if DRIVERS[conn.driver].needs_password:
                if not password and use_saved:
                    password = config.saved_password(conn)
                    used_saved = True
                if not password:
                    if used_saved:
                        raise PanelError(t("No saved password. Log in once in the panel with 'Remember on this "
                                           "computer' ticked."), 401, relogin=True)
                    raise PanelError(t("Enter the password."))
            await self.logout()
            driver = create(conn)
            try:
                await driver.login(password or "")
            except Exception as ex:
                await driver.close()
                error = driver.to_error(ex) or self.to_error(ex)
                if used_saved and error.relogin:
                    raise PanelError(t("The saved password did not work: {reason} Enter the password again in the panel.",
                                       reason=error.message), 401, relogin=True) from ex
                raise error from ex
            if self.watcher and self.conn and self.conn.host != conn.host:
                self.watcher.reset()
            self.driver, self.conn = driver, conn
            try:
                config.save_connection(conn)
            except OSError:
                log.warning("The connection could not be saved to %s", config.CONFIG_FILE)
            saved = config.save_password(conn, password) if (remember and password and not used_saved) else False
            return {"saved": saved, "about": self.about()}

    async def logout(self, forget: bool = False) -> None:
        driver, self.driver = self.driver, None
        if driver is not None:
            await driver.close()
        if forget and self.conn:
            config.forget_password(self.conn)

    async def ensure_login(self) -> None:
        """For MCP and scripts: opens a session with the saved password if there is none."""
        if self.driver is None:
            await self.login(use_saved=True)

    def _d(self, feature: str | None = None) -> RouterDriver:
        if self.driver is None:
            raise PanelError(t("Log in to the router first."), 401, relogin=True)
        if feature is not None and feature not in self.driver.features:
            raise RouterDriver.unsupported()
        return self.driver

    def to_error(self, ex: BaseException) -> PanelError:
        """Any exception as a readable message."""
        if isinstance(ex, PanelError):
            return ex
        if self.driver is not None:
            error = self.driver.to_error(ex)
            if error is not None:
                return error
        if isinstance(ex, (aiohttp.ClientError, asyncio.TimeoutError, OSError)):
            return PanelError(t("The router cannot be reached (check the network connection)."), 502)
        return PanelError(t("Unexpected error: {detail}", detail=f"{type(ex).__name__}: {ex}"), 500)

    # ---- reading ----------------------------------------------------------------
    async def status(self) -> dict[str, Any]:
        d = self._d()
        s, lat_router, lat_net = await asyncio.gather(
            d.status(), net.tcp_latency(d.host, d.port), net.tcp_latency("1.1.1.1", 443))
        s["latency"] = {"router": lat_router, "internet": lat_net}
        if s["wan"].get("connected") is None:  # the router does not say; measured from this computer
            s["wan"]["connected"] = lat_net is not None
        if self.watcher:
            self.watcher.note(s["router"].get("uptime"))
        return s

    async def _devices(self) -> list[dict[str, Any]]:
        """The driver's list with this computer marked."""
        d = self._d()
        devices, own_ip = await d.devices(), net.local_address(d.host)
        for item in devices:
            item["this_pc"] = own_ip is not None and item["ip"] == own_ip and item["active"]
            if item["this_pc"] and item["mac"]:
                self._own_macs = {item["mac"]}
        return devices

    async def devices(self) -> dict[str, Any]:
        d = self._d()
        devices, blocked = await self._devices(), await d.blocked()
        # Drivers whose block keeps the device connected: mark it in the list
        black = {b["mac"] for b in (blocked or {}).get("blacklist", [])} if (blocked or {}).get("enabled") else set()
        for item in devices:
            item["blocked"] = item["mac"] in black
            item["type_name"] = t(item["type"]) if item["type"] else None
        devices.sort(key=lambda x: (not x["active"], -(x["down"] + x["up"]), (x["name"] or "").lower()))
        return {"devices": devices, "filter": blocked}

    async def find_device(self, query: str) -> dict[str, Any]:
        """Finds a device by MAC, IP or (part of the) name, case-insensitive."""
        q = (query or "").strip().lower()
        if not q:
            raise PanelError(t("Name a device (name, IP or MAC)."))
        hosts = await self._devices()
        exact = [x for x in hosts if q in ((x["mac"] or "").lower(), (x["ip"] or "").lower(), (x["name"] or "").lower())]
        if len(exact) == 1:
            return exact[0]
        partial = [x for x in hosts if q in (x["name"] or "").lower()]
        active = [x for x in (exact or partial) if x["active"]]
        candidates = active or exact or partial
        if len(candidates) == 1:
            return candidates[0]
        if not candidates:
            raise PanelError(t("No device matches '{query}'.", query=query))
        names = ", ".join(f"{x['name']} ({x['ip'] or x['mac']})" for x in candidates[:8])
        raise PanelError(t("More than one device matches: {names}. Be more specific or use the MAC address.", names=names))

    async def filters(self) -> dict[str, Any] | None:
        return await self._d().blocked()

    async def dns_status(self) -> dict[str, Any]:
        current = await self._d("dns").dns()
        profile = match_profile(current["servers"]) if current["manual"] else None
        return {
            **current,
            "profile": profile,
            "profile_name": profile_title(profile) if profile
            else (t("Entered by hand") if current["manual"] else t("Your internet provider's DNS")),
            "backup": self._read_dns_backup(),
            "profiles": dns_profiles_list(),
        }

    async def settings(self) -> dict[str, Any]:
        """All settings plus the presets this router can run and which of them are active."""
        d = self._d()
        s: dict[str, Any] = {"guest": None, "port_mappings": None, "time_rules": None, "url_rules": None,
                             "switches": {}, "wifi": {}, "network": {}, "errors": {}, **await d.settings()}

        async def safe(key: str, coro):
            try:
                return await coro
            except Exception as ex:  # noqa: BLE001
                s["errors"][key] = self.to_error(ex).message
                return None

        s["features"] = sorted(d.features)
        s["network"]["dns"] = await safe("dns", self.dns_status()) if "dns" in d.features else None
        s["filter"] = await safe("access_control", d.blocked()) if "access_control" in d.features else None
        limited = False
        if "speed_limit" in d.features:
            limited = any(x["limit"]["enabled"] for x in await safe("devices", d.devices()) or [])
        power = s["wifi"].get("power")
        s["wifi"]["power_name"] = t(POWER_MODES[power]) if power in POWER_MODES else None
        s["presets"] = presets_for(d.features)
        s["preset_states"] = self._preset_states(s, limited)
        return s

    @staticmethod
    def _preset_states(s: dict[str, Any], limited: bool) -> dict[str, bool]:
        dns, network, wifi = s["network"].get("dns") or {}, s["network"], s["wifi"]
        profile = dns.get("profile")
        return {
            "block_ads": profile == "ads",
            "family_safe": profile == "family",
            "malware_protection": profile == "malware",
            "previous_dns": False,
            "gaming": network.get("upnp") is True,
            "download_guard": limited,
            "cool_mode": wifi.get("power") == 1,
            "full_power": wifi.get("power") == 2,
            "night_mode": any(i.get("enabled") for i in wifi.get("schedules") or []),
            "harden": network.get("firewall") is True and network.get("upnp") is False and not network.get("dmz"),
        }

    async def health(self, hours: int = 24) -> dict[str, Any]:
        d = self._d()
        info, disconnects = await asyncio.gather(d.health(), asyncio.to_thread(net.pc_disconnects, hours))
        return {
            "processes": [], "ports": [], "auto_update": None, **info,
            "reboots": audit.read_reboots(),
            "changes": audit.read_changes(30),
            "pc_disconnects": disconnects,
            "pc_disconnect_hours": hours,
        }

    # ---- writing: devices ----------------------------------------------------
    @audited("Block device")
    async def block(self, mac: str, name: str | None = None) -> dict[str, Any]:
        d = self._d("block")
        mac = norm_mac(mac)
        if mac in self._own_macs:
            raise PanelError(t("This is the computer you are using right now; the panel does not block it."))
        async with self.write_lock:
            note = await d.block(mac, name)
        return {"note": note}

    @audited("Unblock device")
    async def unblock(self, mac: str) -> dict[str, Any]:
        d = self._d("block")
        async with self.write_lock:
            await d.unblock(norm_mac(mac))
        return {}

    @audited("Speed limit")
    async def set_speed_limit(self, mac: str, down_mbit: float | None, up_mbit: float | None = None) -> dict[str, Any]:
        """Speed limit for one device; 0/None = unlimited."""
        d = self._d("speed_limit")
        mac, down, up = norm_mac(mac), _speed(down_mbit), _speed(up_mbit)
        async with self.write_lock:
            name = await d.set_speed_limit(mac, down, up)
        if not (down or up):
            return {"message": t("{name}: speed limit removed.", name=name)}
        parts = []
        if down:
            parts.append(t("download {mbit} Mbit/s", mbit=f"{down / 1000:g}"))
        if up:
            parts.append(t("upload {mbit} Mbit/s", mbit=f"{up / 1000:g}"))
        return {"message": t("{name}: limited to {limits}.", name=name, limits=", ".join(parts))}

    @audited("Rename device")
    async def rename(self, mac: str, name: str) -> dict[str, Any]:
        d = self._d("rename")
        mac, name = norm_mac(mac), (name or "").strip()
        if not 1 <= len(name) <= 32 or not name.isprintable():
            raise PanelError(t("The name must have 1-32 characters."))
        async with self.write_lock:
            await d.rename(mac, name)
        return {"message": t("The device's new name: {name}", name=name)}

    # ---- writing: network -------------------------------------------------------
    @audited("UPnP")
    async def set_upnp(self, on: bool) -> dict[str, Any]:
        d = self._d("upnp")
        async with self.write_lock:
            await d.set_upnp(bool(on))
        return {"message": t("UPnP was turned on.") if on else t("UPnP was turned off.")}

    @audited("Firewall")
    async def set_firewall(self, on: bool) -> dict[str, Any]:
        d = self._d("firewall")
        async with self.write_lock:
            await d.set_firewall(bool(on))
        return {"message": t("The firewall was turned on.") if on else t("The firewall was turned off.")}

    @audited("Turn DMZ off")
    async def set_dmz_off(self) -> dict[str, Any]:
        d = self._d("dmz")
        async with self.write_lock:
            changed = await d.set_dmz_off()
        return {"message": t("DMZ was turned off.") if changed else t("DMZ was already off.")}

    # ---- writing: DNS --------------------------------------------------------------
    def _read_dns_backup(self) -> dict[str, Any] | None:
        try:
            data = json.loads(DNS_BACKUP.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and self.conn and data.get("host") == self.conn.host else None

    def _before_dns_change(self, current: dict[str, Any]) -> None:
        servers = current["servers"]
        audit.note(previous_dns=", ".join(servers) if current["manual"] else "automatic")
        profile = match_profile(servers) if current["manual"] else None
        if profile and DNS_PROFILES[profile]["filter"] != "none":
            return  # one of the filtering profiles, not the user's own setting
        config.DATA_DIR.mkdir(exist_ok=True)
        DNS_BACKUP.write_text(json.dumps({
            "host": self.conn.host if self.conn else None, "manual": current["manual"], "servers": servers,
            "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }), encoding="utf-8")

    @audited("DNS")
    async def set_dns(self, servers: list[str] | None) -> dict[str, Any]:
        """None: the internet provider's DNS. Otherwise 1-2 addresses."""
        d = self._d("dns")
        if servers is not None:
            servers = [_check_dns(s) for s in servers if s and s.strip()]
            if not 1 <= len(servers) <= 2:
                raise PanelError(t("Enter 1 or 2 DNS addresses."))
        async with self.write_lock:
            changed = await d.set_dns(servers, self._before_dns_change)
        if not changed:
            return {"message": t("DNS is already set this way."), "changed": False}
        return {"message": t("DNS was changed and the internet works."), "changed": True}

    @audited("Back to previous DNS")
    async def restore_dns(self) -> dict[str, Any]:
        self._d("dns")
        backup = self._read_dns_backup()
        if not backup:
            raise PanelError(t("There is no saved DNS setting (the panel has not changed DNS yet)."), 404)
        r = await self.set_dns(backup["servers"] if backup.get("manual") else None)
        if r["changed"]:
            r["message"] = t("The previous DNS setting was restored.")
        return r

    @audited("DNS profile")
    async def set_dns_profile(self, profile_id: str) -> dict[str, Any]:
        p = DNS_PROFILES.get(profile_id)
        if p is None:
            raise PanelError(t("Unknown DNS profile: {profile}. Options: {options}", profile=profile_id,
                               options=", ".join(DNS_PROFILES)), 404)
        r = await self.set_dns(p["servers"])
        if r["changed"]:
            r["message"] = t("DNS: {profile}. The internet works.", profile=profile_title(profile_id))
        return r

    # ---- writing: Wi-Fi ---------------------------------------------------------------
    @audited("Wi-Fi band")
    async def set_wifi_band(self, band: str, on: bool) -> dict[str, Any]:
        d = self._d("wifi_band")
        async with self.write_lock:
            await d.set_wifi_band(str(band), bool(on))
        return {"message": t("{band} GHz Wi-Fi was turned on.", band=band) if on
                else t("{band} GHz Wi-Fi was turned off.", band=band)}

    @audited("Wi-Fi power")
    async def set_wifi_power(self, mode: int) -> dict[str, Any]:
        d = self._d("wifi_power")
        if mode not in POWER_MODES:
            raise PanelError(t("The power mode must be 0 (Low), 1 (Medium) or 2 (Maximum)."))
        async with self.write_lock:
            await d.set_wifi_power(int(mode))
        return {"message": t("Wi-Fi power: {mode}.", mode=t(POWER_MODES[mode]))}

    @audited("Add Wi-Fi off hours")
    async def add_wifi_schedule(self, start: str, end: str, days: list[int] | None = None) -> dict[str, Any]:
        d = self._d("wifi_schedule")
        start, end = _check_time(start), _check_time(end)
        if start == end:
            raise PanelError(t("The start and end time cannot be the same."))
        try:
            days = sorted({int(x) for x in (days or [1, 2, 3, 4, 5, 6, 7])})
        except (TypeError, ValueError):
            days = []
        if not days or any(not 1 <= x <= 7 for x in days):
            raise PanelError(t("Days must be 1 (Mon) to 7 (Sun)."))
        async with self.write_lock:
            item = await d.add_wifi_schedule(start, end, days)
        return {"message": t("Wi-Fi will be off {start}-{end} ({days}).", start=start, end=end, days=item["when"])}

    @audited("Delete Wi-Fi off hours")
    async def delete_wifi_schedule(self, sid: Any) -> dict[str, Any]:
        d = self._d("wifi_schedule")
        async with self.write_lock:
            await d.delete_wifi_schedule(sid)
        return {"message": t("The Wi-Fi off hours were deleted.")}

    @audited("Switch Wi-Fi off hours")
    async def toggle_wifi_schedule(self, sid: Any, on: bool) -> dict[str, Any]:
        d = self._d("wifi_schedule")
        async with self.write_lock:
            await d.toggle_wifi_schedule(sid, bool(on))
        return {"message": t("The Wi-Fi off hours were turned on.") if on else t("The Wi-Fi off hours were turned off.")}

    @audited("Guest Wi-Fi")
    async def set_guest_network(self, on: bool, ssid: str | None = None, duration: int | None = None,
                                secure: bool | None = None, password: str | None = None) -> dict[str, Any]:
        """Turns the guest network on or off, or changes it. Values that are not given stay as they are."""
        d = self._d("guest")
        if on and any(x not in (None, "") for x in (ssid, duration, secure, password)):
            self._d("guest_config")
        if on and ssid is not None:
            ssid = _check_guest_ssid(ssid)
        if on and password:
            _check_guest_password(password)
        async with self.write_lock:
            r = await d.set_guest(bool(on), ssid, duration, secure, password)
        if not on:
            return {"message": t("Guest Wi-Fi was turned off.")}
        details = [r.get("ssid")]
        if r.get("secure") is not None:
            details.append(t("password protected") if r["secure"] else t("open, no password"))
        details.append(r.get("duration_name"))
        text = " · ".join(x for x in details if x)
        return {"message": t("Guest Wi-Fi is on: {details}.", details=text) if text else t("Guest Wi-Fi is on.")}

    def require_simple_guest(self) -> None:
        """Refuses a bare "turn on" where name, password and duration have to be chosen."""
        if "guest_config" in self._d("guest").features:
            raise PanelError(t("Invalid request."))

    # ---- writing: switches and rules ---------------------------------------------------
    @audited("Setting")
    async def set_switch(self, name: str, value: bool) -> dict[str, Any]:
        """The on/off switches of the settings page."""
        if name == "guest_network":
            return await self.set_guest_network(value)
        if name == "upnp":
            return await self.set_upnp(value)
        if name == "firewall":
            return await self.set_firewall(value)
        if name.startswith("band:"):
            return await self.set_wifi_band(name.removeprefix("band:"), value)
        d = self._d("access_control" if name == "wlan_filter" else None)
        async with self.write_lock:
            await d.set_switch(name, bool(value))
        return {}

    @audited("Access control mode")
    async def set_filter_mode(self, mode: str) -> dict[str, Any]:
        d = self._d("access_control")
        if mode not in ("blacklist", "whitelist"):
            raise PanelError(t("Invalid mode."))
        async with self.write_lock:
            await d.set_filter_mode(mode)
        return {}

    @audited("Port forwarding")
    async def set_port_mapping(self, rid: str, enabled: bool) -> dict[str, Any]:
        d = self._d("rules")
        async with self.write_lock:
            await d.set_port_mapping(str(rid), bool(enabled))
        return {}

    @audited("Internet time rule")
    async def set_time_rule(self, rid: str, enabled: bool) -> dict[str, Any]:
        d = self._d("rules")
        async with self.write_lock:
            await d.set_time_rule(str(rid), bool(enabled))
        return {}

    @audited("Website rule")
    async def set_url_rule(self, rid: str, enabled: bool) -> dict[str, Any]:
        d = self._d("rules")
        async with self.write_lock:
            await d.set_url_rule(str(rid), bool(enabled))
        return {}

    @audited("Restart router")
    async def reboot(self) -> dict[str, Any]:
        d = self._d("reboot")
        async with self.write_lock:
            await d.reboot()
        return {"message": t("The restart command was sent. The internet will be gone for 1-2 minutes.")}

    # ---- presets ------------------------------------------------------------------------
    @audited("Preset")
    async def apply_preset(self, preset_id: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        dns_presets = {
            "block_ads": ("ads", t("Ad blocking is on (AdGuard DNS).")),
            "family_safe": ("family", t("Family protection is on.")),
            "malware_protection": ("malware", t("Malicious site protection is on.")),
        }
        if preset_id in dns_presets:
            profile, message = dns_presets[preset_id]
            r = await self.set_dns(DNS_PROFILES[profile]["servers"])
            return {"message": message if r["changed"] else r["message"]}
        if preset_id == "previous_dns":
            return await self.restore_dns()
        if preset_id == "gaming":
            await self.set_upnp(True)
            return {"message": t("Gaming mode is on: UPnP is enabled. After restarting the console, the NAT type "
                                 "should be 'Open'.")}
        if preset_id == "download_guard":
            if not params.get("mac"):
                raise PanelError(t("Which device? (mac parameter)"))
            try:
                mbit = float(params.get("mbit") or 0)
            except (TypeError, ValueError):
                mbit = 0
            if mbit <= 0:
                raise PanelError(t("Enter a speed limit (Mbit/s)."))
            return await self.set_speed_limit(params["mac"], mbit)
        if preset_id == "cool_mode":
            return await self.set_wifi_power(1)
        if preset_id == "full_power":
            return await self.set_wifi_power(2)
        if preset_id == "night_mode":
            return await self.add_wifi_schedule(params.get("start") or "00:00", params.get("end") or "07:00",
                                                params.get("days"))
        if preset_id == "harden":
            for feature in ("firewall", "upnp", "dmz"):
                self._d(feature)
            results = [await self.set_firewall(True), await self.set_upnp(False), await self.set_dmz_off()]
            return {"message": " ".join(r["message"] for r in results)}
        raise PanelError(t("Unknown preset."), 404)


__all__ = ["RouterService", "DNS_FILTERS", "DNS_PROFILES", "POWER_MODES"]
