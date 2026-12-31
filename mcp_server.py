"""ModemPanel: MCP server (stdio).

Lets Claude (or any other MCP client) manage the home router. Uses the same service layer
as the panel (panel/service.py).

It logs in with the password saved by "Remember on this computer" in the panel. The password
never appears in a tool's output.

Run by hand (for a test):  .venv/Scripts/python.exe mcp_server.py
"""

from __future__ import annotations

import functools
import logging
import sys
from contextlib import asynccontextmanager
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from panel.audit import read_changes
from panel.errors import PanelError
from panel.i18n import t
from panel.presets import DNS_PROFILES, PRESETS
from panel.service import RouterService

# stdout belongs to the MCP protocol; every log line goes to stderr
logging.basicConfig(stream=sys.stderr, level=logging.WARNING)

svc = RouterService(source="mcp")
DnsProfileId = Literal[tuple(DNS_PROFILES)]  # type: ignore[valid-type]
PresetId = Literal[tuple(p["id"] for p in PRESETS)]  # type: ignore[valid-type]


@asynccontextmanager
async def lifespan(_server: MCPServer):
    try:
        yield {}
    finally:
        await svc.logout()  # leave no open session on the router


server = MCPServer(
    "modem",
    title="ModemPanel",
    lifespan=lifespan,
    instructions=(
        "Manages the user's home router (HUAWEI, ASUS, TP-Link, FRITZ!Box, NETGEAR, OpenWrt, Keenetic, MikroTik; other "
        "brands read only): status, connected devices, blocking, speed limits, DNS ad blocking, Wi-Fi, restart. "
        "Which features work depends on the brand: router_status lists them under 'features'; other tools answer that "
        "the feature is not supported. Use the reading tools freely. The writing tools change the real network: call "
        "them only when the user clearly asks, and report the result briefly in the user's language. Changing DNS "
        "interrupts the internet for about 15 seconds and is undone automatically if the internet does not come back. "
        "Speeds in the output are KB/s, limits are Mbit/s. Devices can be given by name, IP or MAC address."
    ),
)

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
RISKY = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False)


def router_tool(fn):
    """Opens the session and turns errors into readable ToolErrors."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            await svc.ensure_login()
            return await fn(*args, **kwargs)
        except Exception as ex:  # noqa: BLE001
            error = svc.to_error(ex)
            if error.relogin:
                await svc.logout()
            raise ToolError(error.message) from None

    return wrapper


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
@server.tool(annotations=READ)
@router_tool
async def router_status() -> dict[str, Any]:
    """The router's state: is the internet up, public IP, current speed (KB/s), latency (ms), uptime (s),
    CPU/memory load (%), brand and the features this router supports. null means the router does not report it."""
    return {**await svc.status(), **(svc.about() or {})}


@server.tool(annotations=READ)
@router_tool
async def list_devices(only_connected: bool = True) -> dict[str, Any]:
    """Devices the router knows: name, IP, MAC, connection (2.4GHz/5GHz/6GHz/LAN), signal, current speed (KB/s),
    speed limit (Mbit/s) and the blocked devices. Each device also has the manufacturer found by its MAC (vendor),
    whether the MAC is random (random_mac) and a rough type guess (type; null when unsure)."""
    data = await svc.devices()
    if only_connected:
        data["devices"] = [d for d in data["devices"] if d["active"]]
    return data


@server.tool(annotations=READ)
@router_tool
async def show_settings() -> dict[str, Any]:
    """All settings the router supports: Wi-Fi bands, power mode, Wi-Fi off hours, guest network, UPnP, firewall, DMZ,
    DNS, access control, port forwarding, time and website rules."""
    data = await svc.settings()
    return {k: v for k, v in data.items() if k not in ("presets", "preset_states")}


@server.tool(annotations=READ)
@router_tool
async def router_health(hours: int = 24) -> dict[str, Any]:
    """Router health: CPU/memory, processes, port speeds, firmware version, the restarts recorded by the panel and this
    computer's connection drops of the last `hours` hours (sleep included)."""
    return await svc.health(hours=max(1, min(int(hours), 24 * 14)))


@server.tool(annotations=READ)
@router_tool
async def list_presets() -> dict[str, Any]:
    """The one-click presets this router can run and which of them are active right now."""
    data = await svc.settings()
    return {"presets": [{**p, "active": data["preset_states"].get(p["id"], False)} for p in data["presets"]]}


@server.tool(annotations=READ)
@router_tool
async def dns_status() -> dict[str, Any]:
    """The router's DNS setting: manual or automatic, servers, active profile, and all DNS profiles to choose from
    (profiles: id, name, kind of filter, addresses)."""
    return await svc.dns_status()


@server.tool(annotations=READ)
def change_history(count: int = 20) -> dict[str, Any]:
    """The latest changes made from the panel, MCP or the scheduled restart (newest first): time, source, action, values,
    result (ok/error), message. For questions like 'why was the internet down last night?' look at it together with
    the restart log (router_health)."""
    return {"changes": read_changes(max(1, min(int(count), 200)))}


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------
@server.tool(annotations=WRITE)
@router_tool
async def apply_preset(
    preset: PresetId,  # type: ignore[valid-type]
    device: str | None = None,
    mbit: float | None = None,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, Any]:
    """Applies a preset. 'download_guard' needs device (name/IP/MAC) and mbit (download limit, Mbit/s). 'night_mode'
    takes start/end (HH:MM, default 00:00-07:00): Wi-Fi is off in these hours every day. The DNS presets (block_ads,
    family_safe, malware_protection, previous_dns) interrupt the internet for about 15 s."""
    params: dict[str, Any] = {"start": start, "end": end, "mbit": mbit}
    if preset == "download_guard":
        if not device:
            raise PanelError(t("Name a device (name, IP or MAC)."))
        params["mac"] = await _mac(device)
    return await svc.apply_preset(preset, params)


async def _mac(query: str) -> str:
    d = await svc.find_device(query)
    if not d["mac"]:
        raise PanelError(t("Invalid MAC address."))
    return d["mac"]


@server.tool(annotations=WRITE)
@router_tool
async def set_speed_limit(device: str, download_mbit: float, upload_mbit: float = 0) -> dict[str, Any]:
    """Limits a device's speed (Mbit/s, 0 = unlimited). The device can be a name, IP or MAC."""
    return await svc.set_speed_limit(await _mac(device), download_mbit, upload_mbit)


@server.tool(annotations=WRITE)
@router_tool
async def remove_speed_limit(device: str) -> dict[str, Any]:
    """Removes a device's speed limit."""
    return await svc.set_speed_limit(await _mac(device), 0, 0)


@server.tool(annotations=RISKY)
@router_tool
async def block_device(device: str) -> dict[str, Any]:
    """Blocks a device. On HUAWEI routers it is thrown off the Wi-Fi (no effect on wired devices); on other brands it
    loses its internet access."""
    d = await svc.find_device(device)
    r = await svc.block(d["mac"], d["name"])
    return {"message": t("{name} was blocked.", name=d["name"]), **r}


@server.tool(annotations=WRITE)
@router_tool
async def unblock_device(device: str) -> dict[str, Any]:
    """Lets a blocked device connect again."""
    q = device.strip().lower()
    blocked = (await svc.filters() or {"blacklist": []})["blacklist"]
    match = [b for b in blocked if q in ((b.get("mac") or "").lower(), (b.get("name") or "").lower())]
    await svc.unblock(match[0]["mac"] if len(match) == 1 else await _mac(device))
    return {"message": t("The block was removed.")}


@server.tool(annotations=WRITE)
@router_tool
async def rename_device(device: str, new_name: str) -> dict[str, Any]:
    """Changes a device's name on the router (for example '192.168.1.50' -> 'Xbox')."""
    return await svc.rename(await _mac(device), new_name)


@server.tool(annotations=WRITE)
@router_tool
async def set_dns(servers: list[str] | None = None) -> dict[str, Any]:
    """Sets the DNS servers by hand (1-2 IPv4 addresses). Empty/None goes back to the internet provider's DNS.
    The internet drops for about 15 s; the old setting is restored automatically if it does not come back."""
    return await svc.set_dns(servers or None)


@server.tool(annotations=WRITE)
@router_tool
async def apply_dns_profile(profile: DnsProfileId) -> dict[str, Any]:  # type: ignore[valid-type]
    """Applies one of the DNS profiles (list and descriptions: dns_status > profiles). Kinds of filter: ads (AdGuard),
    family (AdGuard Family, Cloudflare Family), malicious sites (Quad9, Cloudflare Security, OpenDNS), unfiltered
    (Cloudflare, Google, Quad9/AdGuard unfiltered). The internet drops for about 15 s; the old setting is restored
    automatically if it does not come back."""
    return await svc.set_dns_profile(profile)


@server.tool(annotations=WRITE)
@router_tool
async def set_upnp(on: bool) -> dict[str, Any]:
    """Turns UPnP on or off (game consoles need it for an open NAT type)."""
    return await svc.set_upnp(on)


@server.tool(annotations=RISKY)
@router_tool
async def set_firewall(on: bool) -> dict[str, Any]:
    """Turns the router's firewall on or off."""
    return await svc.set_firewall(on)


@server.tool(annotations=WRITE)
@router_tool
async def set_guest_wifi(on: bool) -> dict[str, Any]:
    """Turns the guest Wi-Fi on or off, with the name and password it already has."""
    return await svc.set_guest_network(on)


@server.tool(annotations=RISKY)
@router_tool
async def set_wifi_band(band: Literal["2.4", "5", "5-2", "6", "6-2"], on: bool) -> dict[str, Any]:
    """Turns a Wi-Fi band on or off (show_settings > wifi.bands lists the router's bands). Devices on a band that is
    turned off lose their connection."""
    return await svc.set_wifi_band(band, on)


@server.tool(annotations=WRITE)
@router_tool
async def set_wifi_power(mode: Literal[0, 1, 2]) -> dict[str, Any]:
    """Wi-Fi signal power: 0 = low, 1 = medium (less heat), 2 = maximum."""
    return await svc.set_wifi_power(mode)


@server.tool(annotations=WRITE)
@router_tool
async def add_wifi_schedule(start: str, end: str, days: list[int] | None = None) -> dict[str, Any]:
    """Adds hours in which Wi-Fi is off (HH:MM). days: 1=Mon ... 7=Sun, every day when empty."""
    return await svc.add_wifi_schedule(start, end, days)


@server.tool(annotations=WRITE)
@router_tool
async def delete_wifi_schedule(schedule_id: int) -> dict[str, Any]:
    """Deletes Wi-Fi off hours (the ids are in show_settings > wifi.schedules)."""
    return await svc.delete_wifi_schedule(schedule_id)


@server.tool(annotations=RISKY)
@router_tool
async def reboot_router() -> dict[str, Any]:
    """Restarts the router. Internet and Wi-Fi are gone for 1-2 minutes."""
    return await svc.reboot()


if __name__ == "__main__":
    server.run("stdio")
