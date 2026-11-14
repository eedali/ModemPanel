"""MAC adresinden üretici ve basit cihaz türü tahmini.

Üretici tablosu `ureticiler/oui.bin` (IEEE kayıtları; TelltaleDNS'ten, MIT). Ayrıntı:
`ureticiler/KAYNAK.md`.

Tür tahmini sadece modemin bildiği iki ipucuna bakar: cihazın kendini tanıttığı ad ve
üretici. Modem DNS sorgularını göstermediği için tahmin kaba kalır; emin olunamıyorsa None döner.
"""

from __future__ import annotations

import re
import struct
from functools import lru_cache
from pathlib import Path
from typing import Any

OUI_FILE = Path(__file__).parent / "ureticiler" / "oui.bin"
MAGIC = b"TTOUI1\0\0"


@lru_cache(maxsize=1)
def _table() -> tuple[dict[int, str], dict[int, str]]:
    """(MA-M 28 bit önek -> üretici, MA-L 24 bit önek -> üretici). Dosya yoksa/bozuksa boş."""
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
    """Yerel yönetilen (rastgele/gizli) MAC: telefonların 'özel Wi-Fi adresi' gibi."""
    n = _mac_int(mac)
    return n is not None and bool((n >> 40) & 0x02)


def vendor(mac: str) -> str | None:
    n = _mac_int(mac)
    if n is None or (n >> 40) & 0x03:  # rastgele ya da çok noktaya yayın adresi: üretici yok
        return None
    mam, mal = _table()
    v = mam.get(n >> 20) or mal.get(n >> 24)
    # MA-S (36 bit) bloklarının üst öneki IEEE'nin kendisine kayıtlı; gerçek üretici bilinmiyor.
    return None if v and "IEEE Registration" in v else v


# (tür, desen) — cihazın kendini tanıttığı adda aranır (büyük/küçük harf duyarsız).
_NAME_RULES: list[tuple[str, re.Pattern[str]]] = [
    (tur, re.compile(p, re.IGNORECASE)) for tur, p in [
        ("Oyun konsolu", r"xbox|playstation|\bps[345]\b|nintendo"),
        ("Saat", r"watch"),
        ("Tablet", r"ipad|galaxy[-_ ]?tab|\btab[-_ ]?[a-z]?\d|tablet|matepad|mediapad"),
        ("Telefon", r"iphone|galaxy|android|redmi|\bpoco|pixel|oneplus|\boppo|\bvivo|realme|"
                    r"huawei[-_ ]?(p|mate|nova)|honor|xiaomi|phone"),
        ("TV / medya", r"\btv\b|[-_ ]tv|tv[-_ ]|bravia|webos|tizen|chromecast|fire[-_ ]?tv|roku|"
                       r"apple[-_ ]?tv|mibox|shield|sonos"),
        ("Akıllı ev", r"^esp[-_]|espressif|tasmota|shelly|tuya|sonoff|wled|\bhue\b|nest|echo|alexa|"
                      r"homepod|google[-_ ]?home|\bplug\b|\bbulb\b|camera|kamera|vacuum|roborock"),
        ("Yazıcı", r"printer|yazici|yazıcı|epson|canon|brother|^hp[0-9a-f]{6}|^npi[0-9a-f]{6}"),
        ("Bilgisayar", r"macbook|\bimac|mac[-_ ]?mini|desktop-|laptop-|\bpc\b|-pc\b|thinkpad|"
                       r"notebook|windows"),
    ]
]

# (tür, üretici adında geçen kelime) — ad bir şey söylemezse kullanılır.
_VENDOR_RULES: list[tuple[str, re.Pattern[str]]] = [
    (tur, re.compile(p, re.IGNORECASE)) for tur, p in [
        ("Oyun konsolu", r"sony interactive|nintendo"),
        ("Akıllı ev", r"espressif|tuya|shelly|allterco|signify|philips lighting|sonoff|itead|"
                      r"ring\b|arlo|ezviz|hikvision|dahua|roborock|ecovacs|irobot|nest labs"),
        ("TV / medya", r"roku|sonos|vestel|tcl|hisense"),
        ("Yazıcı", r"seiko epson|brother|kyocera|lexmark|xerox"),
        ("Bilgisayar", r"intel corporate|liteon|azurewave|hon hai|dell|lenovo|micro-star|asustek|"
                       r"gigabyte|raspberry"),
    ]
]


def guess_type(name: str | None, vendor_name: str | None) -> str | None:
    n = name or ""
    for tur, rx in _NAME_RULES:
        if rx.search(n):
            return tur
    v = vendor_name or ""
    for tur, rx in _VENDOR_RULES:
        if rx.search(v):
            return tur
    return None


def identify(mac: str, name: str | None) -> dict[str, Any]:
    v = vendor(mac)
    return {"vendor": v, "random_mac": is_random_mac(mac), "type": guess_type(name, v)}
