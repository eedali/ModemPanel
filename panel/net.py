"""Network helpers that do not depend on the router's brand."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import subprocess
import sys
import time

import aiohttp

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _run(*cmd: str, timeout: float = 20) -> str:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout,
                             creationflags=NO_WINDOW)
        return out.stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""


# ---------------------------------------------------------------------------
# Reachability
# ---------------------------------------------------------------------------
async def tcp_latency(host: str, port: int, timeout: float = 2.0) -> float | None:
    """TCP connect time in ms. Close to a ping, but independent of the system language."""
    start = time.perf_counter()
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (OSError, asyncio.TimeoutError):
        return None
    elapsed = (time.perf_counter() - start) * 1000
    writer.close()
    try:
        await writer.wait_closed()
    except (OSError, asyncio.TimeoutError):
        pass
    return round(elapsed, 1)


async def internet_works() -> bool:
    """True if a public address answers and names can be resolved."""
    if await tcp_latency("1.1.1.1", 443) is None:
        return False
    try:
        await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo("www.microsoft.com", 443), 5)
        return True
    except (OSError, asyncio.TimeoutError):
        return False


async def wait_for_internet(timeout: float, *, first_delay: float = 3, interval: float = 3) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    await asyncio.sleep(first_delay)
    while loop.time() < deadline:
        if await internet_works():
            return True
        await asyncio.sleep(interval)
    return False


async def read_limited(resp: aiohttp.ClientResponse, limit: int) -> bytes:
    """At most `limit` bytes of a page (a single content.read() may stop after the first packet)."""
    data = bytearray()
    async for chunk in resp.content.iter_chunked(16 * 1024):
        data += chunk
        if len(data) >= limit:
            break
    return bytes(data[:limit])


# ---------------------------------------------------------------------------
# Default gateway
# ---------------------------------------------------------------------------
def _is_ipv4(value: str) -> bool:
    try:
        ipaddress.IPv4Address(value)
        return True
    except ValueError:
        return False


def parse_windows_routes(text: str) -> str | None:
    """Best default gateway in `route print -4 0.0.0.0` output (the numbers are language independent)."""
    best: tuple[int, str] | None = None
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 5 and parts[0] == parts[1] == "0.0.0.0" and _is_ipv4(parts[2]) and parts[4].isdigit():
            metric = int(parts[4])
            if best is None or metric < best[0]:
                best = (metric, parts[2])
    return best[1] if best else None


def default_gateway() -> str | None:
    """IPv4 address of the default gateway, which is the router in a home network."""
    if sys.platform == "win32":
        return parse_windows_routes(_run("route", "print", "-4", "0.0.0.0"))
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/net/route", encoding="ascii") as f:
                for line in f.readlines()[1:]:
                    fields = line.split()
                    if len(fields) > 3 and fields[1] == "00000000" and int(fields[3], 16) & 2:
                        return socket.inet_ntoa(int(fields[2], 16).to_bytes(4, "little"))
        except (OSError, ValueError):
            pass
        return None
    match = re.search(r"gateway:\s*(\d+\.\d+\.\d+\.\d+)", _run("route", "-n", "get", "default"))
    return match.group(1) if match else None


# ---------------------------------------------------------------------------
# ARP table: which devices this computer can see
# ---------------------------------------------------------------------------
_ARP_RE = re.compile(r"(\d{1,3}(?:\.\d{1,3}){3})\D.*?((?:[0-9a-fA-F]{1,2}[:-]){5}[0-9a-fA-F]{1,2})")


def parse_arp(text: str) -> dict[str, str]:
    """{ip: MAC} from `arp -a` output (Windows, macOS, Linux), without multicast and broadcast."""
    result: dict[str, str] = {}
    for line in text.splitlines():
        match = _ARP_RE.search(line)
        if not match or not _is_ipv4(match.group(1)):
            continue
        octets = [int(x, 16) for x in re.split("[:-]", match.group(2))]
        if octets[0] & 1 or not any(octets):
            continue
        result[match.group(1)] = ":".join(f"{o:02X}" for o in octets)
    return result


def local_address(router: str) -> str | None:
    """This computer's address on the network the router is in (no packet is sent)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((router, 9))
            return s.getsockname()[0]
    except OSError:
        return None


def _touch_neighbours(network: ipaddress.IPv4Network) -> None:
    """Sends one empty datagram to every address so the system asks for their MACs (ARP)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setblocking(False)
        for ip in network.hosts():
            try:
                s.sendto(b"", (str(ip), 9))
            except OSError:
                continue


def neighbours(router: str, *, refresh: bool = True) -> dict[str, str]:
    """{ip: MAC} of the devices in the router's /24 network, including this computer's entry if known."""
    try:
        network = ipaddress.ip_network(f"{router}/24", strict=False)
    except ValueError:
        return {}
    if refresh and isinstance(network, ipaddress.IPv4Network) and network.is_private:
        try:
            _touch_neighbours(network)
        except OSError:
            pass
        time.sleep(1.5)
    table = parse_arp(_run("arp", "-a"))
    return {ip: mac for ip, mac in table.items() if ipaddress.ip_address(ip) in network}


def host_name(ip: str) -> str | None:
    try:
        name = socket.gethostbyaddr(ip)[0]
    except OSError:
        return None
    return None if name == ip else name.split(".")[0]


# ---------------------------------------------------------------------------
# This computer's own connection drops
# ---------------------------------------------------------------------------
def pc_disconnects(hours: int = 24) -> list[str]:
    """Moments this computer lost its network connection (Windows event log).

    Going to sleep is recorded as a disconnect, too.
    """
    if sys.platform != "win32":
        return []
    script = (
        "Get-WinEvent -FilterHashtable @{LogName='Microsoft-Windows-NetworkProfile/Operational'; Id=10001; "
        f"StartTime=(Get-Date).AddHours(-{int(hours)})}} -ErrorAction SilentlyContinue | "
        "Sort-Object TimeCreated -Descending | ForEach-Object { $_.TimeCreated.ToString('yyyy-MM-dd HH:mm:ss') }"
    )
    out = _run("powershell", "-NoProfile", "-NonInteractive", "-Command", script)
    return [line.strip() for line in out.splitlines() if line.strip()]
