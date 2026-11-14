"""Modem Paneli — MCP sunucusu (stdio).

Claude'un (ya da başka bir MCP istemcisinin) HUAWEI modemi doğrudan yönetmesini sağlar.
Panel ile aynı işlem katmanını (modem_actions.py) kullanır.

Giriş için panelde "Bu bilgisayarda hatırla" ile kaydedilmiş şifre kullanılır
(Windows Kimlik Bilgisi Yöneticisi). Şifre hiçbir zaman araç çıktısında görünmez.

Elle çalıştırma (test için):  .venv\\Scripts\\python.exe mcp_server.py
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

import modem
from huawei_client.coreapi import ApiCallError, AuthenticationError
from modem_actions import DNS_PROFILES, PRESETS, ActionError, ModemService, read_changes

# stdout MCP protokolüne ait; bütün günlükler stderr'e
logging.basicConfig(stream=sys.stderr, level=logging.WARNING)

svc = ModemService(source="mcp")
DnsProfileId = Literal[tuple(DNS_PROFILES)]  # type: ignore[valid-type]


@asynccontextmanager
async def lifespan(_server: MCPServer):
    try:
        yield {}
    finally:
        await svc.logout()  # modemde açık oturum bırakma


server = MCPServer(
    "modem",
    title="Modem Paneli",
    lifespan=lifespan,
    instructions=(
        "Kullanıcının evdeki HUAWEI WiFi AX2 (WS7001) modemini yönetir: durum, bağlı cihazlar, hız sınırı, "
        "engelleme, DNS ile reklam engelleme, UPnP, güvenlik duvarı, Wi-Fi gücü/zamanlaması, yeniden başlatma. "
        "Okuma araçlarını serbestçe kullanabilirsin. Yazma araçları gerçek ağ ayarlarını değiştirir: sadece "
        "kullanıcı açıkça istediğinde çağır ve sonucu Türkçe, kısaca anlat. DNS değiştiren işlemler interneti "
        "~15 sn keser ve 75 sn içinde internet gelmezse kendiliğinden geri alınır. Hızlar Mbit/s cinsindendir. "
        "Cihazları isim, IP ya da MAC ile belirtebilirsin."
    ),
)

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
RISKY = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False)


def modem_tool(fn):
    """Oturumu açar ve hataları Türkçe ToolError'a çevirir."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            await svc.ensure_login()
            return await fn(*args, **kwargs)
        except ActionError as ex:
            raise ToolError(ex.message) from None
        except AuthenticationError as ex:
            await svc.logout()
            raise ToolError(modem.error_message(ex)) from None
        except ApiCallError as ex:
            raise ToolError(modem.error_message(ex)) from None

    return wrapper


# ---------------------------------------------------------------------------
# Okuma araçları
# ---------------------------------------------------------------------------
@server.tool(annotations=READ)
@modem_tool
async def modem_durumu() -> dict[str, Any]:
    """Modemin genel durumu: internet bağlı mı, dış IP, anlık hız (KB/s), gecikme (ms),
    modemin açık kalma süresi (sn), işlemci/bellek kullanımı (%)."""
    return await svc.status()


@server.tool(annotations=READ)
@modem_tool
async def cihazlari_listele(sadece_bagli: bool = True) -> dict[str, Any]:
    """Modemin bildiği cihazlar: isim, IP, MAC, bağlantı (2.4GHz/5GHz/LAN), sinyal, anlık hız (KB/s),
    hız sınırı (Mbit/s) ve kara listedeki (engellenmiş) cihazlar. Her cihazda MAC'ten bulunan
    üretici (vendor), rastgele/gizli MAC olup olmadığı (random_mac) ve ad+üreticiden kaba tür
    tahmini (type; emin değilse null) da vardır."""
    data = await svc.devices()
    if sadece_bagli:
        data["devices"] = [d for d in data["devices"] if d["active"]]
    return data


@server.tool(annotations=READ)
@modem_tool
async def ayarlari_goster() -> dict[str, Any]:
    """Bütün ayarlar: Wi-Fi bantları, güç modu, Wi-Fi kapanma zamanlamaları, misafir ağı, UPnP,
    güvenlik duvarı, DMZ, DNS, erişim kontrolü, port yönlendirme, zaman ve site kuralları."""
    return await svc.settings()


@server.tool(annotations=READ)
@modem_tool
async def modem_sagligi(saat: int = 24) -> dict[str, Any]:
    """Modem sağlığı: işlemci/bellek, süreçler, port hızları, yazılım sürümü, panelin kaydettiği
    çökmeler ve bu bilgisayarın son `saat` saatteki bağlantı kopmaları (uyku dahil)."""
    return await svc.health(hours=max(1, min(int(saat), 24 * 14)))


@server.tool(annotations=READ)
@modem_tool
async def hazir_ayarlari_listele() -> dict[str, Any]:
    """Tek tuşla uygulanabilen hazır ayarlar ve hangilerinin şu an etkin olduğu."""
    states = await svc.preset_states()
    return {"hazir_ayarlar": [{**p, "etkin": states.get(p["id"], False)} for p in PRESETS]}


@server.tool(annotations=READ)
@modem_tool
async def dns_durumu() -> dict[str, Any]:
    """Modemin DNS ayarı: elle mi otomatik mi, sunucular, hangi profil etkin ve seçilebilecek
    bütün DNS profilleri (profiles: id, ad, filtre türü, adresler)."""
    return await svc.dns_status()


@server.tool(annotations=READ)
def degisiklik_gecmisi(adet: int = 20) -> dict[str, Any]:
    """Panelden, MCP'den ya da gece yeniden başlatma görevinden yapılan son değişiklikler
    (en yeni başta): zaman, kaynak, işlem, değerler, sonuç (tamam/hata), mesaj.
    'Dün akşam internet neden kesildi?' gibi sorularda çökme günlüğüyle (modem_sagligi) birlikte bak."""
    return {"degisiklikler": read_changes(max(1, min(int(adet), 200)))}


# ---------------------------------------------------------------------------
# Yazma araçları
# ---------------------------------------------------------------------------
@server.tool(annotations=WRITE)
@modem_tool
async def hazir_ayar_uygula(
    ayar: Literal["reklam_engelle", "aile_korumasi", "zararli_koruma", "dns_onceki", "oyun_modu",
                  "indirme_korumasi", "serin_mod", "tam_guc", "gece_modu", "guvenlik"],
    cihaz: str | None = None,
    mbit: float | None = None,
    baslangic: str | None = None,
    bitis: str | None = None,
) -> dict[str, Any]:
    """Hazır ayarı uygular. 'indirme_korumasi' için cihaz (isim/IP/MAC) ve mbit (indirme sınırı, Mbit/s) gerekir.
    'gece_modu' için baslangic/bitis (SS:DD, varsayılan 00:00–07:00): Wi-Fi bu saatlerde her gün kapanır.
    DNS hazır ayarları (reklam/aile/zararlı/dns_onceki) interneti ~15 sn keser."""
    params: dict[str, Any] = {"baslangic": baslangic, "bitis": bitis, "mbit": mbit}
    if ayar == "indirme_korumasi":
        if not cihaz:
            raise ActionError("indirme_korumasi için 'cihaz' gerekli.")
        params["mac"] = (await svc.find_device(cihaz))["mac"]
    return await svc.apply_preset(ayar, params)


@server.tool(annotations=WRITE)
@modem_tool
async def hiz_siniri_koy(cihaz: str, indirme_mbit: float, yukleme_mbit: float = 0) -> dict[str, Any]:
    """Bir cihaza hız sınırı koyar (Mbit/s, 0 = sınırsız). Cihaz isim, IP ya da MAC olabilir."""
    d = await svc.find_device(cihaz)
    return await svc.set_speed_limit(d["mac"], indirme_mbit, yukleme_mbit)


@server.tool(annotations=WRITE)
@modem_tool
async def hiz_sinirini_kaldir(cihaz: str) -> dict[str, Any]:
    """Cihazın hız sınırını kaldırır."""
    d = await svc.find_device(cihaz)
    return await svc.set_speed_limit(d["mac"], 0, 0)


@server.tool(annotations=RISKY)
@modem_tool
async def cihazi_engelle(cihaz: str) -> dict[str, Any]:
    """Cihazı Wi-Fi'dan atar ve tekrar bağlanmasını engeller (kara liste). Kablolu cihazlarda etkisizdir."""
    d = await svc.find_device(cihaz)
    r = await svc.block(d["mac"], d["name"])
    return {"mesaj": f"{d['name']} engellendi.", **r}


@server.tool(annotations=WRITE)
@modem_tool
async def cihaz_engelini_kaldir(cihaz: str) -> dict[str, Any]:
    """Engellenmiş cihazın tekrar Wi-Fi'a bağlanmasına izin verir."""
    filt = await svc.filters() or {"blacklist": []}
    q = cihaz.strip().lower()
    match = [b for b in filt["blacklist"] if q in ((b.get("mac") or "").lower(), (b.get("name") or "").lower())]
    mac = match[0]["mac"] if len(match) == 1 else (await svc.find_device(cihaz))["mac"]
    await svc.unblock(mac)
    return {"mesaj": "Engel kaldırıldı."}


@server.tool(annotations=WRITE)
@modem_tool
async def cihaz_adini_degistir(cihaz: str, yeni_ad: str) -> dict[str, Any]:
    """Cihazın modemde görünen adını değiştirir (ör. '192.168.3.111' -> 'Xbox')."""
    d = await svc.find_device(cihaz)
    return await svc.rename(d["mac"], yeni_ad)


@server.tool(annotations=WRITE)
@modem_tool
async def dns_ayarla(sunucular: list[str] | None = None) -> dict[str, Any]:
    """DNS'i elle ayarlar (1–2 IPv4 adresi). sunucular boş/None ise internet sağlayıcısının DNS'ine döner.
    İnternet ~15 sn kesilir; 75 sn içinde gelmezse eski ayar otomatik geri yüklenir."""
    return await svc.set_dns(sunucular or None)


@server.tool(annotations=WRITE)
@modem_tool
async def dns_profili_uygula(profil: DnsProfileId) -> dict[str, Any]:  # type: ignore[valid-type]
    """Hazır DNS profillerinden birini uygular (liste ve açıklamalar: dns_durumu > profiles).
    Filtre türleri: reklam (AdGuard), aile (AdGuard Family, Cloudflare Family), zararlı site
    (Quad9, Cloudflare Security, OpenDNS), filtresiz (Cloudflare, Google, Quad9/AdGuard filtresiz).
    İnternet ~15 sn kesilir; 75 sn içinde gelmezse eski ayar otomatik geri yüklenir."""
    return await svc.set_dns_profile(profil)


@server.tool(annotations=WRITE)
@modem_tool
async def upnp_ayarla(acik: bool) -> dict[str, Any]:
    """UPnP'yi açar/kapatır (oyun konsollarında NAT türü için gerekli)."""
    return await svc.set_upnp(acik)


@server.tool(annotations=WRITE)
@modem_tool
async def guvenlik_duvari_ayarla(acik: bool) -> dict[str, Any]:
    """Modemin güvenlik duvarını açar/kapatır."""
    return await svc.set_firewall(acik)


@server.tool(annotations=WRITE)
@modem_tool
async def misafir_agi_ayarla(acik: bool) -> dict[str, Any]:
    """Misafir Wi-Fi'ı açar/kapatır."""
    await svc.set_switch("guest_network", acik)
    return {"mesaj": f"Misafir Wi-Fi {'açıldı' if acik else 'kapatıldı'}."}


@server.tool(annotations=RISKY)
@modem_tool
async def wifi_bandi_ayarla(bant: Literal["2.4", "5"], acik: bool) -> dict[str, Any]:
    """2.4 GHz ya da 5 GHz Wi-Fi'ı açar/kapatır. Kapatılan banttaki cihazların bağlantısı kopar."""
    return await svc.set_wifi_band(bant, acik)


@server.tool(annotations=WRITE)
@modem_tool
async def wifi_gucu_ayarla(mod: Literal[0, 1, 2]) -> dict[str, Any]:
    """Wi-Fi sinyal gücü: 0 = Düşük, 1 = Orta (daha az ısınma), 2 = Maksimum."""
    return await svc.set_wifi_power(mod)


@server.tool(annotations=WRITE)
@modem_tool
async def wifi_kapanma_zamani_ekle(baslangic: str, bitis: str, gunler: list[int] | None = None) -> dict[str, Any]:
    """Wi-Fi'ın otomatik kapalı kalacağı zaman aralığı ekler (SS:DD). gunler: 1=Pzt … 7=Paz, boşsa her gün."""
    return await svc.add_wifi_schedule(baslangic, bitis, gunler)


@server.tool(annotations=WRITE)
@modem_tool
async def wifi_kapanma_zamani_sil(zamanlama_id: int) -> dict[str, Any]:
    """Wi-Fi kapanma zamanlamasını siler (id'ler ayarlari_goster > wifi.schedules içinde)."""
    return await svc.delete_wifi_schedule(zamanlama_id)


@server.tool(annotations=RISKY)
@modem_tool
async def modemi_yeniden_baslat() -> dict[str, Any]:
    """Modemi yeniden başlatır. İnternet ve Wi-Fi 1–2 dakika kesilir."""
    return await svc.reboot()


if __name__ == "__main__":
    server.run("stdio")
