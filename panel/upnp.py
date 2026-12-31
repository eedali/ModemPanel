"""Minimal UPnP IGD client: what nearly every home router tells without a password.

Read only. Used to recognise the brand and by the "Other router" driver.
"""

from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit
from xml.sax.saxutils import escape

import aiohttp

from .net import read_limited

SSDP = ("239.255.255.250", 1900)
MAX_XML = 512 * 1024
TARGETS = ("urn:schemas-upnp-org:device:InternetGatewayDevice:1", "upnp:rootdevice")


@dataclass
class Igd:
    location: str
    manufacturer: str = ""
    name: str = ""
    model: str = ""
    services: dict[str, str] = field(default_factory=dict)  # service type -> control URL

    def service(self, *names: str) -> tuple[str, str] | None:
        """(service type, control URL) of the first service found, for example 'WANIPConnection'."""
        for name in names:
            for kind, url in self.services.items():
                if f":service:{name}:" in kind:
                    return kind, url
        return None


def parse_xml(data: bytes) -> ET.Element:
    if len(data) > MAX_XML or b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError("refusing suspicious XML")
    return ET.fromstring(data.strip())


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _text(node: ET.Element, name: str) -> str:
    return next(((c.text or "").strip() for c in node if _local(c.tag) == name), "")


def same_host(url: str, host: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "http" and parts.hostname == host


def parse_description(data: bytes, location: str, host: str) -> Igd | None:
    root = parse_xml(data)
    base = _text(root, "URLBase") or location
    device = next((c for c in root if _local(c.tag) == "device"), None)
    if device is None:
        return None
    igd = Igd(location, manufacturer=_text(device, "manufacturer"), name=_text(device, "friendlyName"),
              model=" ".join(x for x in (_text(device, "modelName"), _text(device, "modelNumber")) if x))
    for node in device.iter():
        if _local(node.tag) != "service":
            continue
        kind, control = _text(node, "serviceType"), urljoin(base, _text(node, "controlURL"))
        if kind and same_host(control, host):  # never follow an address outside the router
            igd.services.setdefault(kind, control)
    return igd


class _Search(asyncio.DatagramProtocol):
    def __init__(self, host: str) -> None:
        self.host = host
        self.locations: list[str] = []
        self.found = asyncio.Event()

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        match = re.search(rb"^location:\s*(\S+)", data, re.IGNORECASE | re.MULTILINE)
        if not match or addr[0] != self.host:
            return
        url = match.group(1).decode("latin-1")
        if same_host(url, self.host) and url not in self.locations:
            self.locations.append(url)
            self.found.set()

    def error_received(self, exc: Exception) -> None:  # port unreachable: no UPnP there
        pass


async def discover(http: aiohttp.ClientSession, host: str, timeout: float = 2.0) -> Igd | None:
    """The router's UPnP description, or None when UPnP is off."""
    loop = asyncio.get_running_loop()
    try:
        transport, search = await loop.create_datagram_endpoint(lambda: _Search(host), local_addr=("0.0.0.0", 0))
    except OSError:
        return None
    try:
        for address in ((host, SSDP[1]), SSDP):
            for target in TARGETS:
                message = (f"M-SEARCH * HTTP/1.1\r\nHOST: {SSDP[0]}:{SSDP[1]}\r\nMAN: \"ssdp:discover\"\r\n"
                           f"MX: 1\r\nST: {target}\r\n\r\n")
                try:
                    transport.sendto(message.encode("ascii"), address)
                except OSError:
                    continue
        try:
            await asyncio.wait_for(search.found.wait(), timeout)
            await asyncio.sleep(0.3)  # other descriptions of the same router
        except asyncio.TimeoutError:
            return None
    finally:
        transport.close()
    best: Igd | None = None
    for url in search.locations[:5]:
        try:
            async with http.get(url, allow_redirects=False) as resp:
                igd = parse_description(await read_limited(resp, MAX_XML + 1), url, host)
        except (aiohttp.ClientError, asyncio.TimeoutError, ET.ParseError, ValueError, OSError):
            continue
        if igd and (best is None or len(igd.services) > len(best.services)):
            best = igd
    return best


async def call(http: aiohttp.ClientSession, igd: Igd, service: tuple[str, str] | None, action: str,
               **arguments: Any) -> dict[str, str]:
    """Runs a SOAP action; {} if the router does not support it."""
    if service is None:
        return {}
    kind, url = service
    args = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in arguments.items())
    body = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:{action} xmlns:u="{kind}">{args}</u:{action}></s:Body></s:Envelope>')
    headers = {"Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": f'"{kind}#{action}"'}
    try:
        async with http.post(url, data=body.encode("utf-8"), headers=headers, allow_redirects=False) as resp:
            if resp.status != 200:
                return {}
            root = parse_xml(await read_limited(resp, MAX_XML + 1))
    except (aiohttp.ClientError, asyncio.TimeoutError, ET.ParseError, ValueError, OSError):
        return {}
    answer = next((n for n in root.iter() if _local(n.tag) == f"{action}Response"), None)
    return {_local(c.tag): (c.text or "").strip() for c in answer} if answer is not None else {}
