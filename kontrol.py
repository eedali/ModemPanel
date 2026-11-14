"""Aşama 1 — Uyumluluk testi (SADECE OKUMA).

Modeme giriş yapar ve hiçbir ayarı değiştirmeden her özelliği tek tek okur.
Sonunda hangi özelliklerin bu modemde çalıştığını gösteren bir tablo basar.

Kullanım:
    python kontrol.py          # özet tablo
    python kontrol.py --ham    # ham JSON cevaplarını da göster (şifreler maskelenir)
"""

from __future__ import annotations

import asyncio
import getpass
import json
import sys
from typing import Any, Awaitable, Callable

from huawei_client.classes import Switch
from huawei_client.const import (
    URL_DEVICE_INFO,
    URL_GUEST_NETWORK,
    URL_HOST_INFO,
    URL_PORT_MAPPING,
    URL_TIME_CONTROL,
    URL_URL_FILTER,
    URL_WAN_INFO,
    URL_WANDETECT,
    URL_WLAN_FILTER,
)
import modem

for _s in (sys.stdout, sys.stderr):  # Türkçe karakterler her konsolda düzgün çıksın
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

SECRET_HINTS = ("key", "pass", "psk", "pwd", "token", "salt", "nonce", "rsa")


def mask(obj: Any) -> Any:
    """Şifre benzeri alanları gizler."""
    if isinstance(obj, dict):
        return {
            k: ("***" if any(h in k.lower() for h in SECRET_HINTS) else mask(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [mask(v) for v in obj]
    return obj


async def main() -> int:
    show_raw = "--ham" in sys.argv

    print(f"Modem: {modem.MODEM_HOST}")
    info = await modem.public_info()
    if not info.get("reachable"):
        print("Modeme ulaşılamıyor:", info.get("error"))
        return 2
    print(f"Model: {info.get('name')} ({info.get('model')})\n")

    password = modem.saved_password()
    if password:
        print("Kayıtlı şifre kullanılıyor (Windows Kimlik Bilgisi Yöneticisi).")
    else:
        password = getpass.getpass("Modem yönetici şifresi (ekranda görünmez): ")

    api = modem.new_api(password)
    results: list[tuple[str, bool, str]] = []

    async def check(label: str, fn: Callable[[], Awaitable[str]]) -> None:
        try:
            detail = await fn()
            results.append((label, True, detail))
        except Exception as ex:  # noqa: BLE001
            results.append((label, False, modem.error_message(ex)))

    try:
        try:
            await api.authenticate()
        except Exception as ex:  # noqa: BLE001
            print("GİRİŞ BAŞARISIZ:", modem.error_message(ex))
            return 1
        print("Giriş başarılı.\n")

        async def router_info() -> str:
            r = await api.get_router_info()
            return f"{r.name} / {r.model}, yazılım {r.software_version}, çalışma {r.uptime} sn"

        async def wan() -> str:
            w = await api.get_wan_connection_info()
            return f"bağlı={w.connected}, çalışma {w.uptime} sn"

        async def devices() -> str:
            ds = list(await api.get_known_devices())
            active = [d for d in ds if d.is_active]
            return f"{len(ds)} bilinen, {len(active)} bağlı cihaz"

        async def wlan_filter() -> str:
            f2, f5 = await api.get_wlan_filter_info()
            return (
                f"açık={f5.enabled}, mod={'beyaz' if f5.mode else 'kara'} liste, "
                f"kara listede {len(list(f5.blacklist))} cihaz"
            )

        async def guest() -> str:
            g2, g5 = await api.get_guest_network_info()
            on = bool((g2 and g2.enabled) or (g5 and g5.enabled))
            key = (g2 or g5).key if (g2 or g5) else None
            readable = "okunabiliyor" if not modem.masked_key(key) else "gizli/boş"
            return f"açık={on}, misafir şifresi {readable}"

        async def ports() -> str:
            return f"{len(list(await api.get_port_mappings()))} kural"

        async def timectl() -> str:
            return f"{len(list(await api.get_time_control_items()))} kural"

        async def urlf() -> str:
            return f"{len(list(await api.get_url_filter_info()))} kural"

        async def sw(s: Switch) -> str:
            return f"açık={await api.get_switch_state(s)}"

        async def features() -> str:
            ok = [f.value.removeprefix("feature_") for f in modem.ALL_FEATURES
                  if await api.is_feature_available(f)]
            return ", ".join(ok) or "(hiçbiri)"

        await check("Router bilgisi", router_info)
        await check("İnternet (WAN)", wan)
        await check("Cihaz listesi", devices)
        await check("Algılanan özellikler", features)
        await check("Wi-Fi erişim kontrolü", wlan_filter)
        await check("Misafir Wi-Fi", guest)
        await check("Port yönlendirme", ports)
        await check("İnternet zaman kontrolü", timectl)
        await check("Web sitesi filtresi", urlf)
        await check("802.11r hızlı dolaşım", lambda: sw(Switch.WIFI_80211R))
        await check("Wi-Fi 6 TWT", lambda: sw(Switch.WIFI_TWT))

        width = max(len(r[0]) for r in results)
        print("SONUÇ")
        print("-" * (width + 50))
        for label, ok, detail in results:
            print(f"{'OK ' if ok else 'YOK'}  {label.ljust(width)}  {detail}")
        print("-" * (width + 50))
        n_ok = sum(1 for r in results if r[1])
        print(f"{n_ok}/{len(results)} özellik okunabildi. Hiçbir ayar değiştirilmedi.")

        if show_raw:
            print("\nHAM CEVAPLAR (şifre alanları maskeli)")
            core = api._core_api  # noqa: SLF001
            for path in (URL_DEVICE_INFO, URL_WANDETECT, URL_WAN_INFO, URL_HOST_INFO,
                         URL_WLAN_FILTER, URL_GUEST_NETWORK, URL_PORT_MAPPING,
                         URL_TIME_CONTROL, URL_URL_FILTER):
                try:
                    data = await core.get(path)
                    text = json.dumps(mask(data), ensure_ascii=False, indent=1)
                    print(f"\n== {path}\n{text[:3000]}")
                except Exception as ex:  # noqa: BLE001
                    print(f"\n== {path}\nHATA: {modem.error_message(ex)}")
        return 0
    finally:
        await api.disconnect()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
