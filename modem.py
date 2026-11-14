"""Modem ile konuşan ortak katman: ayarlar, şifre saklama, veri dönüştürme.

server.py, kontrol.py ve yeniden_baslat.py bu dosyayı kullanır.
"""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any

import aiohttp

from huawei_client.classes import (
    Feature,
    FilterMode,
    HuaweiClientDevice,
    HuaweiFilterInfo,
)
from huawei_client.coreapi import (
    AUTH_FAILURE_CREDENTIALS,
    AUTH_FAILURE_CSRF,
    AUTH_FAILURE_TOO_MANY_USERS,
    ApiCallError,
    AuthenticationError,
)
from huawei_client.huaweiapi import HuaweiApi

MODEM_HOST: str = os.environ.get("MODEMPANEL_HOST", "192.168.3.1")
MODEM_PORT: int = int(os.environ.get("MODEMPANEL_PORT", "80"))
MODEM_USER: str = "admin"  # HUAWEI ev router'larında kullanıcı adı sabit

KEYRING_SERVICE = "ModemPanel"


# ---------------------------------------------------------------------------
# Şifre saklama (Windows Kimlik Bilgisi Yöneticisi)
# ---------------------------------------------------------------------------
def _keyring():
    try:
        import keyring  # noqa: PLC0415

        return keyring
    except Exception:  # keyring kurulu değilse panel yine çalışsın
        return None


def saved_password() -> str | None:
    kr = _keyring()
    if kr is None:
        return None
    try:
        return kr.get_password(KEYRING_SERVICE, MODEM_HOST)
    except Exception:
        return None


def save_password(password: str) -> bool:
    kr = _keyring()
    if kr is None:
        return False
    try:
        kr.set_password(KEYRING_SERVICE, MODEM_HOST, password)
        return True
    except Exception:
        return False


def forget_password() -> None:
    kr = _keyring()
    if kr is None:
        return
    try:
        kr.delete_password(KEYRING_SERVICE, MODEM_HOST)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Bağlantı
# ---------------------------------------------------------------------------
def new_api(password: str) -> HuaweiApi:
    return HuaweiApi(MODEM_HOST, MODEM_PORT, False, MODEM_USER, password, False)


def error_message(ex: BaseException) -> str:
    """Kütüphane hatalarını Türkçe, anlaşılır mesaja çevirir."""
    if isinstance(ex, AuthenticationError):
        return {
            AUTH_FAILURE_CREDENTIALS: "Şifre yanlış.",
            AUTH_FAILURE_CSRF: "Modem oturumu yenilenemedi, tekrar deneyin.",
            AUTH_FAILURE_TOO_MANY_USERS: (
                "Modemde çok fazla açık oturum var (ör. telefon uygulaması veya "
                "başka bir tarayıcı). Birkaç dakika bekleyip tekrar deneyin."
            ),
        }.get(ex.reason_code, "Modeme giriş yapılamadı.")
    if isinstance(ex, ApiCallError):
        if ex.category == "request_error":
            return "Modeme ulaşılamıyor (ağ bağlantısını kontrol edin)."
        if ex.category == "unauthorized":
            return "Modem oturumu düştü, tekrar giriş yapın."
        return f"Modem isteği reddetti (kod {ex.code})."
    return f"Beklenmeyen hata: {ex}"


async def public_info() -> dict[str, Any]:
    """Giriş yapmadan okunabilen bilgiler (model, çalışma süresi)."""
    url = f"http://{MODEM_HOST}:{MODEM_PORT}/api/system/deviceinfo"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=5)) as resp:
                data = await resp.json(content_type=None)
    except Exception as ex:
        return {"reachable": False, "host": MODEM_HOST, "error": str(ex)}
    cust = data.get("custinfo") or {}
    return {
        "reachable": True,
        "host": MODEM_HOST,
        "name": data.get("FriendlyName") or cust.get("CustENFriendlyName"),
        "model": cust.get("CustDeviceName"),
        "hardware": data.get("HardwareVersion"),
        "uptime": data.get("UpTime"),
    }


async def tcp_latency(host: str, port: int, timeout: float = 2.0) -> float | None:
    """TCP bağlantı süresi (ms). ping'e benzer, ama dil ayarından bağımsız."""
    start = time.perf_counter()
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except Exception:
        return None
    elapsed = (time.perf_counter() - start) * 1000
    writer.close()
    try:
        await writer.wait_closed()
    except Exception:
        pass
    return round(elapsed, 1)


# ---------------------------------------------------------------------------
# Veri dönüştürme (kütüphane nesneleri -> JSON)
# ---------------------------------------------------------------------------
def device_to_dict(d: HuaweiClientDevice) -> dict[str, Any]:
    return {
        "mac": d.mac_address,
        "name": d.actual_name or d.host_name or d.mac_address,
        "host_name": d.host_name,
        "ip": d.ip_address,
        "active": d.is_active,
        "interface": d.interface_type,  # "2.4GHz" | "5GHz" | "LAN"
        "rssi": d.rssi,
        "guest": d.is_guest,
        "is_router": d.is_router,
        "down": d.download_rate or 0,  # KB/s
        "up": d.upload_rate or 0,  # KB/s
    }


def filter_to_dict(f: HuaweiFilterInfo | None) -> dict[str, Any] | None:
    if f is None:
        return None
    return {
        "enabled": f.enabled,
        "mode": "whitelist" if f.mode == FilterMode.WHITELIST else "blacklist",
        "blacklist": [{"mac": i.mac_address, "name": i.name} for i in f.blacklist],
        "whitelist": [{"mac": i.mac_address, "name": i.name} for i in f.whitelist],
    }


ALL_FEATURES = [
    Feature.WLAN_FILTER,
    Feature.GUEST_NETWORK,
    Feature.URL_FILTER,
    Feature.PORT_MAPPING,
    Feature.TIME_CONTROL,
    Feature.WIFI_80211R,
    Feature.WIFI_TWT,
    Feature.NFC,
    Feature.DEVICE_TOPOLOGY,
]


def masked_key(key: str | None) -> bool:
    """Modem şifreyi gizlenmiş (****) ya da boş döndürdüyse True."""
    return not key or set(key) <= {"*"}
