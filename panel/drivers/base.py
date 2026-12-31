"""What every router driver looks like. See docs/DRIVERS.md for a guide."""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Callable

import aiohttp

from .. import vendors
from ..config import Connection
from ..errors import PanelError
from ..i18n import t

# Features a driver can support; the panel shows only what `RouterDriver.features` contains.
FEATURES = {
    "block",           # block / unblock a device
    "speed_limit",     # per-device speed limit
    "rename",          # change a device's name on the router
    "reboot",
    "guest",           # guest Wi-Fi on/off
    "guest_config",    # guest Wi-Fi name, password and duration
    "wifi_band",       # radios on/off
    "wifi_power",
    "wifi_schedule",   # hours in which Wi-Fi is off
    "dns",             # change the DNS servers
    "upnp",
    "firewall",
    "dmz",             # show the DMZ state and turn it off
    "access_control",  # block list / allow list with a master switch
    "rules",           # port forwarding, time and website rules on/off
}


class LoginError(PanelError):
    """Wrong password, locked account... The login form has to be shown again."""

    def __init__(self, message: str) -> None:
        super().__init__(message, 401, relogin=True)


def norm_mac(mac: Any) -> str:
    mac = str(mac or "").strip().upper().replace("-", ":")
    if not re.fullmatch(r"([0-9A-F]{2}:){5}[0-9A-F]{2}", mac):
        raise PanelError(t("Invalid MAC address."))
    return mac


def kbytes(bytes_per_second: Any) -> float:
    """bytes/s -> KB/s (1000 bytes), the unit used everywhere in the panel."""
    try:
        return round(max(0.0, float(bytes_per_second or 0)) / 1000, 1)
    except (TypeError, ValueError):
        return 0


def percent(value: Any) -> int | None:
    try:
        return max(0, min(100, round(float(value))))
    except (TypeError, ValueError):
        return None


def device(mac: str | None, name: str | None = None, *, host_name: str | None = None, ip: str | None = None,
           active: bool = True, interface: str | None = None, rssi: int | None = None, guest: bool = False,
           is_router: bool = False, down: float = 0, up: float = 0, limit: dict[str, Any] | None = None,
           **extra: Any) -> dict[str, Any]:
    """A device in the panel's format.

    interface: "2.4GHz" | "5GHz" | "6GHz" | "Wi-Fi" (band unknown) | "LAN" | None
    rssi: dBm (negative) or the router's own 0-100 scale; down/up: KB/s
    """
    mac = mac.upper().replace("-", ":") if mac else None
    ident = vendors.identify(mac or "", " ".join(str(x) for x in (name, host_name) if x))
    return {
        "mac": mac,
        "name": name or host_name or ip or mac,
        "vendor": ident["vendor"],          # from the MAC (IEEE table); None for random MACs
        "random_mac": ident["random_mac"],  # the 'private Wi-Fi address' of phones
        "type": ident["type"],              # rough guess or None
        "ip": ip or None,
        "active": active,
        "interface": interface,
        "rssi": rssi,
        "guest": guest,
        "is_router": is_router,
        "down": down,
        "up": up,
        "limit": limit or {"enabled": False, "down_mbit": 0, "up_mbit": 0},
        **extra,
    }


class RateMeter:
    """Turns growing byte counters into KB/s."""

    def __init__(self) -> None:
        self._last: dict[str, tuple[float, float, float]] = {}

    def update(self, key: str, down_bytes: Any, up_bytes: Any) -> tuple[float, float]:
        try:
            down, up = float(down_bytes), float(up_bytes)
        except (TypeError, ValueError):
            return 0, 0
        now = time.monotonic()
        prev = self._last.get(key)
        if prev is not None and now - prev[0] < 0.5:  # two readers at once: keep the older sample
            return 0, 0
        self._last[key] = (now, down, up)
        if prev is None or down < prev[1] or up < prev[2]:  # first reading, counter reset or overflow
            return 0, 0
        seconds = now - prev[0]
        return kbytes((down - prev[1]) / seconds), kbytes((up - prev[2]) / seconds)


class RouterDriver:
    """One brand. Reads return the panel's formats; writes raise PanelError with a clear message."""

    id = ""
    name = ""                 # shown in the brand list
    models = ""               # short hint which models/firmware are meant
    default_port = 80
    default_user = "admin"
    asks_username = False     # show the user name field right away
    needs_password = True
    tested = False            # verified on real hardware by the maintainers
    poll_interval = 5         # seconds between two refreshes of the open page
    device_rates = False      # devices() reports the current speed of every device
    block_scope = "internet"  # what blocking cuts off: "wifi" (kicks the device) or "internet"
    login_hint = ""           # shown under the login form

    def __init__(self, conn: Connection) -> None:
        self.conn = conn
        self.host = conn.host
        self.port = conn.port or self.default_port
        self.username = conn.username or self.default_user
        self.features: set[str] = set()

    # ---- finding the router (no login, read only) ------------------------
    @classmethod
    async def probe(cls, http: aiohttp.ClientSession, host: str) -> dict[str, Any] | None:
        """{"model": ...} if the router at `host` is of this brand, otherwise None."""
        return None

    async def public_info(self) -> dict[str, Any]:
        """What the router tells without a login: {"name", "model", "uptime"}; may raise OSError."""
        reader, writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), 5)
        writer.close()
        return {}

    # ---- session ---------------------------------------------------------
    async def login(self, password: str) -> None:
        raise NotImplementedError

    async def close(self) -> None:
        """Logs out; must not raise when the router is gone."""

    def to_error(self, ex: BaseException) -> PanelError | None:
        """Translates library specific exceptions; None = not mine."""
        return None

    # ---- reading ---------------------------------------------------------
    async def status(self) -> dict[str, Any]:
        """{"router": {name, model, software, hardware, uptime},
            "wan": {connected, address, uptime, down, up}, "load": {cpu, mem}}; unknown values are None."""
        raise NotImplementedError

    async def devices(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def blocked(self) -> dict[str, Any] | None:
        """{"enabled", "mode": "blacklist"|"whitelist", "blacklist": [{mac, name}], "whitelist_count"}"""
        return None

    async def settings(self) -> dict[str, Any]:
        """Any of: guest, wifi, network, switches, port_mappings, time_rules, url_rules, errors."""
        return {}

    async def health(self) -> dict[str, Any]:
        """Any of: uptime, software, cpu, mem, processes, ports, auto_update."""
        s = await self.status()
        return {"uptime": s["router"].get("uptime"), "software": s["router"].get("software"),
                "cpu": s["load"].get("cpu"), "mem": s["load"].get("mem")}

    async def dns(self) -> dict[str, Any]:
        """{"manual": bool, "servers": [...], "active_servers": [...], "editable": bool}"""
        raise self.unsupported()

    async def raw(self) -> dict[str, Any]:
        """Unprocessed answers for bug reports (check.py --raw masks secrets)."""
        return {}

    # ---- writing ---------------------------------------------------------
    @staticmethod
    def unsupported() -> PanelError:
        return PanelError(t("This is not supported on your router."), 501)

    async def block(self, mac: str, name: str | None) -> str | None:
        """Returns an extra note for the user or None."""
        raise self.unsupported()

    async def unblock(self, mac: str) -> None:
        raise self.unsupported()

    async def set_speed_limit(self, mac: str, down_kbit: int, up_kbit: int) -> str:
        """0 = unlimited. Returns the device's name."""
        raise self.unsupported()

    async def rename(self, mac: str, name: str) -> None:
        raise self.unsupported()

    async def set_dns(self, servers: list[str] | None, before_change: Callable[[dict[str, Any]], None]) -> bool:
        """None = the provider's DNS. Calls before_change(current dns()) right before writing.

        Returns False if nothing had to be changed. Must restore the old setting (or make the router
        do so) and raise PanelError when the internet does not come back.
        """
        raise self.unsupported()

    async def set_wifi_band(self, band: str, on: bool) -> None:
        raise self.unsupported()

    async def set_wifi_power(self, mode: int) -> None:
        raise self.unsupported()

    async def add_wifi_schedule(self, start: str, end: str, days: list[int]) -> dict[str, Any]:
        raise self.unsupported()

    async def delete_wifi_schedule(self, sid: Any) -> None:
        raise self.unsupported()

    async def toggle_wifi_schedule(self, sid: Any, on: bool) -> None:
        raise self.unsupported()

    async def set_guest(self, on: bool, ssid: str | None = None, duration: int | None = None,
                        secure: bool | None = None, password: str | None = None) -> dict[str, Any]:
        """Returns {"ssid", "secure", "duration_name"} (all optional)."""
        raise self.unsupported()

    async def set_upnp(self, on: bool) -> None:
        raise self.unsupported()

    async def set_firewall(self, on: bool) -> None:
        raise self.unsupported()

    async def set_dmz_off(self) -> bool:
        """False if it was already off."""
        raise self.unsupported()

    async def set_switch(self, name: str, on: bool) -> None:
        """Brand specific switches reported in settings()["switches"], and "wlan_filter"."""
        raise PanelError(t("Unknown setting."))

    async def set_filter_mode(self, mode: str) -> None:
        raise self.unsupported()

    async def set_port_mapping(self, rid: str, on: bool) -> None:
        raise self.unsupported()

    async def set_time_rule(self, rid: str, on: bool) -> None:
        raise self.unsupported()

    async def set_url_rule(self, rid: str, on: bool) -> None:
        raise self.unsupported()

    async def reboot(self) -> None:
        raise self.unsupported()


class ThreadedDriver(RouterDriver):
    """Base for drivers built on a blocking library: one call at a time, outside the event loop."""

    def __init__(self, conn: Connection) -> None:
        super().__init__(conn)
        self._thread_lock = asyncio.Lock()

    async def run(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        async with self._thread_lock:
            return await asyncio.to_thread(fn, *args, **kwargs)
