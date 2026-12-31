"""Manufacturer lookup from the MAC address and a rough device type guess.

The manufacturer table is `vendors/oui.bin` (IEEE registrations; from TelltaleDNS, MIT). Details:
`vendors/SOURCE.md`.

The type guess only uses the two hints a router has: the name a device announces and its
manufacturer. Routers do not show DNS queries, so the guess stays rough; when unsure it is None.
"""

from __future__ import annotations

import re
import struct
from functools import lru_cache
from pathlib import Path
from typing import Any

OUI_FILE = Path(__file__).resolve().parent.parent / "vendors" / "oui.bin"
MAGIC = b"TTOUI1\0\0"


@lru_cache(maxsize=1)
def _table() -> tuple[dict[int, str], dict[int, str]]:
    """(MA-M 28 bit prefix -> vendor, MA-L 24 bit prefix -> vendor). Empty if the file is missing or broken."""
    try:
        data = OUI_FILE.read_bytes()
        if not data.startswith(MAGIC):
            return {}, {}
        pos = len(MAGIC)
        n_vendors, n_mam, n_mal = struct.unpack_from("<III", data, pos)
        pos += 12
        vendors: list[str] = []
        for _ in range(n_vendors):
            ln = data[pos]
            vendors.append(data[pos + 1:pos + 1 + ln].decode("utf-8", "replace"))
            pos += 1 + ln
        mam: dict[int, str] = {}
        for _ in range(n_mam):
            prefix, idx = struct.unpack_from("<IH", data, pos)
            mam[prefix] = vendors[idx]
            pos += 6
        mal: dict[int, str] = {}
        for _ in range(n_mal):
            prefix = int.from_bytes(data[pos:pos + 3], "big")
            (idx,) = struct.unpack_from("<H", data, pos + 3)
            mal[prefix] = vendors[idx]
            pos += 5
        return mam, mal
    except Exception:  # noqa: BLE001
        return {}, {}


def _mac_int(mac: str) -> int | None:
    hexs = re.sub(r"[^0-9A-Fa-f]", "", mac or "")
    return int(hexs, 16) if len(hexs) == 12 else None


def is_random_mac(mac: str) -> bool:
    """Locally administered (random) MAC, like the 'private Wi-Fi address' of phones."""
    n = _mac_int(mac)
    return n is not None and bool((n >> 40) & 0x02)


def vendor(mac: str) -> str | None:
    n = _mac_int(mac)
    if n is None or (n >> 40) & 0x03:  # random or multicast address: no manufacturer
        return None
    mam, mal = _table()
    v = mam.get(n >> 20) or mal.get(n >> 24)
    # The upper prefix of MA-S (36 bit) blocks is registered to the IEEE itself; the real vendor is unknown.
    return None if v and "IEEE Registration" in v else v


DEVICE_TYPES = ["Game console", "Watch", "Tablet", "Phone", "TV / media", "Smart home", "Printer", "Computer"]

# (type, pattern) searched in the name the device announces (case-insensitive)
_NAME_RULES: list[tuple[str, re.Pattern[str]]] = [
    (kind, re.compile(p, re.IGNORECASE)) for kind, p in [
        ("Game console", r"xbox|playstation|\bps[345]\b|nintendo"),
        ("Watch", r"watch"),
        ("Tablet", r"ipad|galaxy[-_ ]?tab|\btab[-_ ]?[a-z]?\d|tablet|matepad|mediapad"),
        ("Phone", r"iphone|galaxy|android|redmi|\bpoco|pixel|oneplus|\boppo|\bvivo|realme|"
                  r"huawei[-_ ]?(p|mate|nova)|honor|xiaomi|phone"),
        ("TV / media", r"\btv\b|[-_ ]tv|tv[-_ ]|bravia|webos|tizen|chromecast|fire[-_ ]?tv|roku|"
                       r"apple[-_ ]?tv|mibox|shield|sonos"),
        ("Smart home", r"^esp[-_]|espressif|tasmota|shelly|tuya|sonoff|wled|\bhue\b|nest|echo|alexa|"
                       r"homepod|google[-_ ]?home|\bplug\b|\bbulb\b|camera|kamera|vacuum|roborock"),
        ("Printer", r"printer|yazici|yaz\u0131c\u0131|epson|canon|brother|^hp[0-9a-f]{6}|^npi[0-9a-f]{6}"),
        ("Computer", r"macbook|\bimac|mac[-_ ]?mini|desktop-|laptop-|\bpc\b|-pc\b|thinkpad|"
                     r"notebook|windows"),
    ]
]

# (type, word in the manufacturer's name), used when the name says nothing
_VENDOR_RULES: list[tuple[str, re.Pattern[str]]] = [
    (kind, re.compile(p, re.IGNORECASE)) for kind, p in [
        ("Game console", r"sony interactive|nintendo"),
        ("Smart home", r"espressif|tuya|shelly|allterco|signify|philips lighting|sonoff|itead|"
                       r"ring\b|arlo|ezviz|hikvision|dahua|roborock|ecovacs|irobot|nest labs"),
        ("TV / media", r"roku|sonos|vestel|tcl|hisense"),
        ("Printer", r"seiko epson|brother|kyocera|lexmark|xerox"),
        ("Computer", r"intel corporate|liteon|azurewave|hon hai|dell|lenovo|micro-star|asustek|"
                     r"gigabyte|raspberry"),
    ]
]


def guess_type(name: str | None, vendor_name: str | None) -> str | None:
    for text, rules in ((name or "", _NAME_RULES), (vendor_name or "", _VENDOR_RULES)):
        for kind, rx in rules:
            if rx.search(text):
                return kind
    return None


def identify(mac: str, name: str | None) -> dict[str, Any]:
    v = vendor(mac)
    return {"vendor": v, "random_mac": is_random_mac(mac), "type": guess_type(name, v)}
