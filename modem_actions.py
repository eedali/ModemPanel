"""Ortak işlem katmanı.

Panel (server.py) ve MCP sunucusu (mcp_server.py) modemle ilgili her işi buradan yapar.
Uç noktaların biçimleri modemin kendi web arayüzünün (http://192.168.3.1) JavaScript
kodundan çıkarıldı; her yazma işlemi arayüzün gönderdiği veriyi birebir taklit eder.
"""

from __future__ import annotations

import asyncio
import contextvars
import copy
import functools
import inspect
import ipaddress
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import modem
import uretici
from huawei_client.classes import (
    Action,
    DayOfWeek,
    Feature,
    FilterAction,
    FilterMode,
    HuaweiTimeControlItem,
    Switch,
)
from huawei_client.const import WIFI_SECURITY_ENCRYPTED, WIFI_SECURITY_OPEN
from huawei_client.crypto import rsa_encode
from huawei_client.huaweiapi import HuaweiApi

DATA_DIR = Path(__file__).parent / "veri"
REBOOT_LOG = DATA_DIR / "cokmeler.jsonl"
DNS_BACKUP = DATA_DIR / "dns_yedek.json"
CHANGE_LOG = DATA_DIR / "degisiklikler.jsonl"
CHANGE_LOG_MAX_BYTES = 1_000_000  # aşılınca son CHANGE_LOG_KEEP kayıt tutulur
CHANGE_LOG_KEEP = 2000


class ActionError(Exception):
    """Kullanıcıya gösterilecek, Türkçe açıklamalı hata."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


# ---------------------------------------------------------------------------
# Sabitler
# ---------------------------------------------------------------------------
# Adresler sağlayıcıların kendi belgelerinden; liste TelltaleDNS'in presets/upstreams.toml
# kataloğuyla karşılaştırıldı. Modem sadece düz (UDP) IPv4 DNS kabul ettiği için DoH/DoT
# gerektiren sağlayıcılar (Mullvad, NextDNS…) burada yok.
# filtre: reklam | aile | zararli | yok
DNS_FILTER_TR = {"reklam": "Reklam + takip", "aile": "Aile (yetişkin içerik)", "zararli": "Zararlı siteler", "yok": "Filtresiz"}
DNS_PROFILES: dict[str, dict[str, Any]] = {
    "reklam": {"ad": "AdGuard DNS", "filtre": "reklam", "servers": ["94.140.14.14", "94.140.15.15"],
               "aciklama": "Reklam, takip ve zararlı siteleri engeller."},
    "aile": {"ad": "AdGuard Family", "filtre": "aile", "servers": ["94.140.14.15", "94.140.15.16"],
             "aciklama": "Reklam + yetişkin içerik engeli, güvenli arama zorunlu."},
    "cloudflare_aile": {"ad": "Cloudflare Family", "filtre": "aile", "servers": ["1.1.1.3", "1.0.0.3"],
                        "aciklama": "Zararlı siteler + yetişkin içerik engeli. Reklamlara dokunmaz."},
    "zararli": {"ad": "Quad9", "filtre": "zararli", "servers": ["9.9.9.9", "149.112.112.112"],
                "aciklama": "Bilinen dolandırıcılık ve virüs sitelerini engeller."},
    "cloudflare_guvenlik": {"ad": "Cloudflare Security", "filtre": "zararli", "servers": ["1.1.1.2", "1.0.0.2"],
                            "aciklama": "Zararlı siteleri engeller; çok hızlıdır."},
    "opendns": {"ad": "OpenDNS (Cisco)", "filtre": "zararli", "servers": ["208.67.222.222", "208.67.220.220"],
                "aciklama": "Oltalama (phishing) sitelerini engeller."},
    "cloudflare": {"ad": "Cloudflare", "filtre": "yok", "servers": ["1.1.1.1", "1.0.0.1"],
                   "aciklama": "Hiçbir şey engellemez; hızlı ve gizlilik odaklı."},
    "google": {"ad": "Google Public DNS", "filtre": "yok", "servers": ["8.8.8.8", "8.8.4.4"],
               "aciklama": "Hiçbir şey engellemez."},
    "quad9_filtresiz": {"ad": "Quad9 (filtresiz)", "filtre": "yok", "servers": ["9.9.9.10", "149.112.112.10"],
                        "aciklama": "Hiçbir şey engellemez; Quad9'un gizlilik politikası."},
    "adguard_filtresiz": {"ad": "AdGuard (filtresiz)", "filtre": "yok", "servers": ["94.140.14.140", "94.140.14.141"],
                          "aciklama": "Hiçbir şey engellemez; AdGuard'ın gizlilik politikası."},
}


def dns_profiles_list() -> list[dict[str, Any]]:
    return [{"id": pid, "ad": p["ad"], "filtre": p["filtre"], "filtre_ad": DNS_FILTER_TR[p["filtre"]],
             "servers": p["servers"], "aciklama": p["aciklama"]} for pid, p in DNS_PROFILES.items()]

POWER_MODES = {0: "Düşük", 1: "Orta", 2: "Maksimum"}

PROCESS_NAMES = {
    "system": "Sistem", "wifi": "Wi-Fi", "dns": "DNS", "hilink": "HiLink",
    "smarthome": "Akıllı ev", "webservice": "Web arayüzü", "sntp": "Saat eşitleme",
}

DAY_TR = {
    DayOfWeek.MONDAY: "Pzt", DayOfWeek.TUESDAY: "Sal", DayOfWeek.WEDNESDAY: "Çar",
    DayOfWeek.THURSDAY: "Per", DayOfWeek.FRIDAY: "Cum", DayOfWeek.SATURDAY: "Cmt",
    DayOfWeek.SUNDAY: "Paz",
}
REPEAT_DAY_TR = {1: "Pzt", 2: "Sal", 3: "Çar", 4: "Per", 5: "Cum", 6: "Cmt", 7: "Paz"}
REPEAT_ORDER = [7, 1, 2, 3, 4, 5, 6]  # modemin arayüzü bu sırayla yazıyor

GUEST_DURATION_TR = {1: "4 saat", 2: "1 gün", 3: "Süresiz"}
GUEST_UNLIMITED = 3
GUEST_PATH = "ntwk/guest_network?type=notshowpassall"
# Modem kayıtlı şifreyi hep bu şekilde gösterir; aynısı geri gönderilirse şifre değişmez.
GUEST_KEEP_PASSWORD = "********"

PRESETS: list[dict[str, Any]] = [
    {"id": "reklam_engelle", "ikon": "🛡", "ad": "Reklam engelle",
     "aciklama": "DNS'i AdGuard DNS yapar. Ağdaki bütün cihazlarda reklam ve takip azalır. "
                 "YouTube/Instagram reklamları bu yolla engellenemez.",
     "uyari": "İnternet ~15 sn kesilir (modem bağlantıyı yeniden kurar).", "params": []},
    {"id": "aile_korumasi", "ikon": "👨‍👩‍👧", "ad": "Aile koruması",
     "aciklama": "Reklam + yetişkin içerik engeli, Google/YouTube'da güvenli arama zorunlu.",
     "uyari": "İnternet ~15 sn kesilir.", "params": []},
    {"id": "zararli_koruma", "ikon": "🦠", "ad": "Zararlı site koruması",
     "aciklama": "Bilinen dolandırıcılık ve virüs sitelerini engeller (Quad9). Reklamlara dokunmaz.",
     "uyari": "İnternet ~15 sn kesilir.", "params": []},
    {"id": "dns_onceki", "ikon": "↩", "ad": "Önceki DNS'e dön",
     "aciklama": "Hazır ayarlardan önceki kendi DNS ayarınızı geri getirir.",
     "uyari": "İnternet ~15 sn kesilir.", "params": []},
    {"id": "oyun_modu", "ikon": "🎮", "ad": "Oyun modu",
     "aciklama": "UPnP'yi açar. Xbox/PlayStation'da 'Katı NAT' sorununu çözer.",
     "uyari": "UPnP, ağdaki cihazların kendi kendine port açmasına izin verir.", "params": []},
    {"id": "indirme_korumasi", "ikon": "🧊", "ad": "İndirme koruması",
     "aciklama": "Seçtiğiniz cihazın indirme hızını sınırlar; büyük indirmelerde modem çökmez.",
     "uyari": "", "params": ["mac", "mbit"]},
    {"id": "serin_mod", "ikon": "❄", "ad": "Serin mod",
     "aciklama": "Wi-Fi gücünü 'Orta'ya indirir. Modem daha az ısınır; uzak odalarda sinyal biraz düşer.",
     "uyari": "Wi-Fi birkaç saniye kopabilir.", "params": []},
    {"id": "tam_guc", "ikon": "📶", "ad": "Tam güç Wi-Fi",
     "aciklama": "Wi-Fi gücünü 'Maksimum'a çıkarır (en geniş kapsama).",
     "uyari": "Wi-Fi birkaç saniye kopabilir.", "params": []},
    {"id": "gece_modu", "ikon": "🌙", "ad": "Gece modu",
     "aciklama": "Wi-Fi her gece belirlediğiniz saatlerde otomatik kapanır (kablolu cihazlar etkilenmez).",
     "uyari": "", "params": ["baslangic", "bitis"]},
    {"id": "guvenlik", "ikon": "🔒", "ad": "Güvenliği sıkılaştır",
     "aciklama": "Güvenlik duvarını açar, UPnP ve DMZ'yi kapatır.",
     "uyari": "Oyun modunu (UPnP) kapatır.", "params": []},
]


# ---------------------------------------------------------------------------
# Yardımcılar
# ---------------------------------------------------------------------------
def _norm_mac(mac: str) -> str:
    mac = (mac or "").strip().upper().replace("-", ":")
    if not re.fullmatch(r"([0-9A-F]{2}:){5}[0-9A-F]{2}", mac):
        raise ActionError("Geçersiz MAC adresi.")
    return mac


def _check_ipv4(value: str) -> str:
    try:
        ip = ipaddress.IPv4Address(value.strip())
    except Exception:
        raise ActionError(f"Geçersiz DNS adresi: {value}")
    if ip.is_private or ip.is_loopback or ip.is_unspecified or ip.is_multicast:
        raise ActionError(f"DNS adresi internette bir sunucu olmalı: {value}")
    return str(ip)


def _check_time(value: str) -> str:
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value or ""):
        raise ActionError("Saat SS:DD biçiminde olmalı (ör. 23:30).")
    return value


def _check_guest_ssid(value: str) -> str:
    value = (value or "").strip()
    if not value:
        raise ActionError("Misafir ağına bir ad verin.")
    if len(value.encode("utf-8")) > 32:
        raise ActionError("Ağ adı çok uzun (en fazla 32 karakter; Türkçe harfler 2 sayılır).")
    if not value.isprintable():
        raise ActionError("Ağ adında geçersiz karakter var.")
    return value


def _check_guest_password(value: str) -> str:
    if not 8 <= len(value) <= 63:
        raise ActionError("Misafir şifresi 8–63 karakter olmalı (Wi-Fi kuralı).")
    if not re.fullmatch(r"[\x20-\x7e]+", value):
        raise ActionError("Misafir şifresinde Türkçe harf ya da özel simge kullanılamaz.")
    if set(value) == {"*"}:
        raise ActionError("Şifre sadece yıldızdan oluşamaz.")
    return value


def _guest_error(res: dict[str, Any]) -> str:
    """Modemin misafir ağı hata cevabını Türkçeye çevirir (alan adları modemin wlanguest.js'inden)."""
    if "same_as" in str(res.get("WifiSsid", "")):
        return "Misafir ağının adı ana Wi-Fi'ın adıyla aynı olamaz."
    if "same_as" in str(res.get("WpaPreSharedKey", "")):
        return "Misafir şifresi ana Wi-Fi'ın şifresiyle aynı olamaz."
    if "ssid" in res:
        return "Modem bu ağ adını kabul etmedi. Harf, rakam ve basit simgeler kullanın."
    return f"Modem misafir ağı ayarını kabul etmedi (kod {res.get('errcode')})."


def host_to_dict(h: dict[str, Any]) -> dict[str, Any]:
    """Modemin HostInfo kaydını panel/MCP için sadeleştirir. Hızlar KB/s."""
    down_k = h.get("DeviceMaxDownLoadRate") or 0
    up_k = h.get("DeviceMaxUpLoadRate") or 0
    limited = bool(h.get("DeviceDownRateEnable")) and bool(down_k or up_k)
    ident = uretici.identify(h.get("MACAddress") or "", " ".join(
        str(x) for x in (h.get("ActualName"), h.get("HostName")) if x))
    return {
        "mac": h.get("MACAddress"),
        "name": h.get("ActualName") or h.get("HostName") or h.get("MACAddress"),
        "vendor": ident["vendor"],          # MAC'ten üretici (IEEE), rastgele MAC'te None
        "random_mac": ident["random_mac"],  # telefonların 'özel Wi-Fi adresi'
        "type": ident["type"],              # kaba tür tahmini ya da None
        "ip": h.get("IPAddress"),
        "active": h.get("Active") is True,
        "interface": h.get("InterfaceType"),  # "2.4GHz" | "5GHz" | "LAN"
        "rssi": h.get("rssi") if isinstance(h.get("rssi"), int) else None,
        "guest": h.get("IsGuest") is True,
        "is_router": h.get("HiLinkDevice") is True and h.get("VendorClassID") == "router",
        "down": h.get("DownRate") or 0,
        "up": h.get("UpRate") or 0,
        "limit": {
            "enabled": limited,
            "down_mbit": round(down_k / 1000, 1) if limited else 0,
            "up_mbit": round(up_k / 1000, 1) if limited else 0,
        },
    }


def _time_rule(item: HuaweiTimeControlItem) -> dict[str, Any]:
    raw = item._data  # noqa: SLF001
    names = [d.get("HostName") or d.get("MACAddress") for d in raw.get("DeviceNames", [])] or list(item.devices_mac)
    days = [d for d in item.days.values() if d.is_enabled]
    when = "Her gün" if len(days) == 7 else (", ".join(DAY_TR[d.day_of_week] for d in days) or "Gün seçilmemiş")
    if days:
        when += f" {days[0].start:%H:%M}–{days[0].end:%H:%M}"
    return {"id": item.id, "enabled": item.enabled, "devices": names, "when": when}


def _schedule_to_dict(item: dict[str, Any]) -> dict[str, Any]:
    days = [int(x) for x in str(item.get("RepeatDay", "")).split(",") if x.strip().isdigit()]
    if sorted(days) == [1, 2, 3, 4, 5, 6, 7]:
        when = "Her gün"
    elif sorted(days) == [1, 2, 3, 4, 5]:
        when = "Hafta içi"
    elif sorted(days) == [6, 7]:
        when = "Hafta sonu"
    else:
        when = ", ".join(REPEAT_DAY_TR[d] for d in sorted(days) if d in REPEAT_DAY_TR)
    return {
        "id": item.get("ID"), "enabled": item.get("Enable") is True,
        "start": item.get("StartTime"), "end": item.get("EndTime"), "days": days, "when": when,
    }


# ---------------------------------------------------------------------------
# Çökme günlüğü
# ---------------------------------------------------------------------------
def record_reboot(previous_uptime: int, new_uptime: int) -> dict[str, Any]:
    DATA_DIR.mkdir(exist_ok=True)
    boot = datetime.now() - timedelta(seconds=new_uptime)
    rec = {"zaman": boot.strftime("%Y-%m-%d %H:%M:%S"), "onceki_acik_kalma_dk": round(previous_uptime / 60, 1)}
    with REBOOT_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def read_reboots(limit: int = 50) -> list[dict[str, Any]]:
    if not REBOOT_LOG.exists():
        return []
    rows = []
    for line in REBOOT_LOG.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except Exception:  # noqa: BLE001
            pass
    return rows[-limit:][::-1]


# ---------------------------------------------------------------------------
# Değişiklik günlüğü (audit log)
# ---------------------------------------------------------------------------
# Panelden, MCP'den ya da komut satırından yapılan her yazma işlemi veri/degisiklikler.jsonl'e
# bir satır olarak yazılır: ne zaman, nereden, hangi işlem, hangi değerlerle, sonuç.
# İç içe çağrılarda (ör. hazır ayar -> DNS değiştir) sadece en dıştaki işlem kaydedilir;
# içteki işlemler not ekleyebilir (ör. DNS'in önceki değeri).
_audit_current: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("audit_current", default=None)


def record_change(source: str, action: str, params: dict[str, Any] | None = None, *,
                  ok: bool = True, message: str | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    rec: dict[str, Any] = {"zaman": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "kaynak": source, "islem": action}
    if params:
        rec["degerler"] = params
    if extra:
        rec.update(extra)
    rec["sonuc"] = "tamam" if ok else "hata"
    if message:
        rec["mesaj"] = message
    try:
        DATA_DIR.mkdir(exist_ok=True)
        with CHANGE_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        if CHANGE_LOG.stat().st_size > CHANGE_LOG_MAX_BYTES:
            lines = CHANGE_LOG.read_text(encoding="utf-8").splitlines()[-CHANGE_LOG_KEEP:]
            tmp = CHANGE_LOG.with_suffix(".tmp")
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            tmp.replace(CHANGE_LOG)
    except Exception:  # noqa: BLE001  # günlük yazılamadı diye işlem bozulmasın
        pass
    return rec


def read_changes(limit: int = 50) -> list[dict[str, Any]]:
    """En yeni kayıt başta."""
    if not CHANGE_LOG.exists():
        return []
    rows = []
    for line in CHANGE_LOG.read_text(encoding="utf-8").splitlines()[-max(1, limit):]:
        try:
            rows.append(json.loads(line))
        except Exception:  # noqa: BLE001
            pass
    return rows[::-1]


def audit_note(**kw: Any) -> None:
    """Sürmekte olan kaydedilen işleme ek bilgi ekler (ör. onceki_dns)."""
    cur = _audit_current.get()
    if cur is not None:
        cur.update({k: v for k, v in kw.items() if v is not None})


# Değişiklik günlüğüne asla yazılmayacak parametreler
AUDIT_SECRET_PARAMS = {"password"}


def audited(action: str):
    """ModemService yazma metodlarını değişiklik günlüğüne kaydeder."""

    def deco(fn):
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        async def wrapper(self: "ModemService", *args: Any, **kwargs: Any) -> Any:
            if _audit_current.get() is not None:  # iç çağrı: dıştaki işlem kaydediyor
                return await fn(self, *args, **kwargs)
            try:
                bound = sig.bind(self, *args, **kwargs)
                params = {}
                for k, v in bound.arguments.items():
                    if isinstance(v, dict):
                        v = {kk: vv for kk, vv in v.items() if vv not in (None, "", [])}
                    if k != "self" and k not in AUDIT_SECRET_PARAMS and v not in (None, {}, []):
                        params[k] = v
            except TypeError:
                params = {}
            notes: dict[str, Any] = {}
            token = _audit_current.set(notes)
            try:
                result = await fn(self, *args, **kwargs)
            except Exception as ex:
                msg = ex.message if isinstance(ex, ActionError) else modem.error_message(ex)
                record_change(self.source, action, params, ok=False, message=msg, extra=notes)
                raise
            finally:
                _audit_current.reset(token)
            msg = (result.get("mesaj") or result.get("note")) if isinstance(result, dict) else None
            record_change(self.source, action, params, message=msg, extra=notes)
            return result

        return wrapper

    return deco


def windows_disconnects(hours: int = 24) -> list[str]:
    """Bu bilgisayarın ağ bağlantısının koptuğu anlar (Windows olay günlüğü).

    Not: Bilgisayar uyku moduna girdiğinde de kayıt düşer.
    """
    if sys.platform != "win32":
        return []
    ps = (
        "Get-WinEvent -FilterHashtable @{LogName='Microsoft-Windows-NetworkProfile/Operational'; Id=10001; "
        f"StartTime=(Get-Date).AddHours(-{int(hours)})}} -ErrorAction SilentlyContinue | "
        "Sort-Object TimeCreated -Descending | ForEach-Object { $_.TimeCreated.ToString('yyyy-MM-dd HH:mm:ss') }"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return [x.strip() for x in out.stdout.splitlines() if x.strip()]
    except Exception:  # noqa: BLE001
        return []


class RebootWatcher:
    """Modemin açık kalma süresini izler; sıfırlanırsa çökme günlüğüne yazar (giriş gerektirmez)."""

    def __init__(self, interval: float = 10.0) -> None:
        self.interval = interval
        self.last: int | None = None
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None

    async def _run(self) -> None:
        while True:
            try:
                info = await modem.public_info()
                up = info.get("uptime") if info.get("reachable") else None
                if isinstance(up, int):
                    if self.last is not None and up < self.last:
                        record_reboot(self.last, up)
                    self.last = up
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(self.interval)


# ---------------------------------------------------------------------------
# Servis
# ---------------------------------------------------------------------------
class ModemService:
    def __init__(self, source: str = "panel") -> None:
        self.api: HuaweiApi | None = None
        self.write_lock = asyncio.Lock()
        self.source = source  # değişiklik günlüğünde "kaynak": panel | mcp

    # ---- oturum ---------------------------------------------------------
    @property
    def logged_in(self) -> bool:
        return self.api is not None

    async def login(self, password: str | None = None, *, use_saved: bool = False, remember: bool = False) -> dict:
        used_saved = False
        if not password and use_saved:
            password = modem.saved_password()
            used_saved = True
        if not password:
            raise ActionError(
                "Şifre yok. Panelde 'Bu bilgisayarda hatırla' ile bir kez giriş yapın." if used_saved else "Şifre girin.",
                401 if used_saved else 400,
            )
        await self.logout()
        api = modem.new_api(password)
        try:
            await api.authenticate()
        except Exception:
            try:
                await api.disconnect()
            except Exception:  # noqa: BLE001
                pass
            if used_saved:
                raise ActionError("Kayıtlı şifreyle giriş yapılamadı. Panelden şifreyi yeniden girin.", 401)
            raise
        self.api = api
        saved = modem.save_password(password) if (remember and not used_saved) else False
        return {"saved": saved}

    async def logout(self, forget: bool = False) -> None:
        if self.api is not None:
            try:
                await self.api.disconnect()
            except Exception:  # noqa: BLE001
                pass
        self.api = None
        if forget:
            modem.forget_password()

    async def ensure_login(self) -> None:
        """MCP için: oturum yoksa kayıtlı şifreyle açar."""
        if self.api is None:
            await self.login(use_saved=True)

    def _api(self) -> HuaweiApi:
        if self.api is None:
            raise ActionError("Önce modeme giriş yapın.", 401)
        return self.api

    async def _get(self, path: str) -> Any:
        return await self._api()._core_api.get("api/" + path)  # noqa: SLF001

    async def _post(self, path: str, payload: Any, **kwargs: Any) -> Any:
        return await self._api()._core_api.post("api/" + path, payload, **kwargs)  # noqa: SLF001

    async def _try_get(self, path: str) -> Any:
        try:
            return await self._get(path)
        except Exception:  # noqa: BLE001
            return None

    # ---- okuma ----------------------------------------------------------
    async def status(self) -> dict[str, Any]:
        api = self._api()
        router = await api.get_router_info()
        wan = await api.get_wan_connection_info()
        lat_modem, lat_net = await asyncio.gather(
            modem.tcp_latency(modem.MODEM_HOST, modem.MODEM_PORT),
            modem.tcp_latency("1.1.1.1", 443),
        )
        procs = await self._try_get("system/processstatus") or []
        total = next((p for p in procs if p.get("Name") == "Total"), {})
        return {
            "router": {
                "name": router.name, "model": router.model, "software": router.software_version,
                "hardware": router.hardware_version, "uptime": router.uptime,
            },
            "wan": {
                "connected": wan.connected, "address": wan.address, "uptime": wan.uptime,
                "down": wan.download_rate, "up": wan.upload_rate,
            },
            "latency": {"modem": lat_modem, "internet": lat_net},
            "load": {"cpu": total.get("CpuUsage"), "mem": total.get("MemUsage")},
        }

    async def raw_hosts(self) -> list[dict[str, Any]]:
        return await self._get("system/HostInfo")

    async def devices(self) -> dict[str, Any]:
        devices = [host_to_dict(h) for h in await self.raw_hosts()]
        devices.sort(key=lambda d: (not d["active"], -(d["down"] + d["up"]), (d["name"] or "").lower()))
        return {"devices": devices, "filter": await self.filters()}

    async def find_device(self, query: str) -> dict[str, Any]:
        """MAC, IP ya da isimle (büyük/küçük harf duyarsız, parça eşleşme) cihaz bulur."""
        q = (query or "").strip().lower()
        if not q:
            raise ActionError("Cihaz belirtin (isim, IP ya da MAC).")
        hosts = [host_to_dict(h) for h in await self.raw_hosts()]
        exact = [d for d in hosts if q in ((d["mac"] or "").lower(), (d["ip"] or "").lower(), (d["name"] or "").lower())]
        if len(exact) == 1:
            return exact[0]
        partial = [d for d in hosts if q in (d["name"] or "").lower()]
        active = [d for d in (exact or partial) if d["active"]]
        cands = active or exact or partial
        if len(cands) == 1:
            return cands[0]
        if not cands:
            raise ActionError(f"'{query}' ile eşleşen cihaz yok.")
        names = ", ".join(f"{d['name']} ({d['ip'] or d['mac']})" for d in cands[:8])
        raise ActionError(f"Birden fazla cihaz eşleşti: {names}. Daha belirgin yazın ya da MAC kullanın.")

    async def filters(self) -> dict[str, Any] | None:
        api = self._api()
        if not await api.is_feature_available(Feature.WLAN_FILTER):
            return None
        f2, f5 = await api.get_wlan_filter_info()
        d2, d5 = modem.filter_to_dict(f2), modem.filter_to_dict(f5)
        black: dict[str, dict] = {}
        for d in (d2, d5):
            for item in (d or {}).get("blacklist", []):
                black.setdefault(item["mac"], item)
        return {
            "enabled": bool(d2 and d2["enabled"]) and bool(d5 and d5["enabled"]),
            "mode": (d5 or d2 or {}).get("mode", "blacklist"),
            "blacklist": list(black.values()),
            "whitelist_count": len((d5 or d2 or {}).get("whitelist", [])),
        }

    async def dns_status(self) -> dict[str, Any]:
        wan = await self._get("ntwk/wan?type=active")
        override = wan.get("DNSOverrideAllowed") is True
        servers = [s for s in str(wan.get("IPv4DnsServers") or "").split(",") if s]
        profile = None
        if override:
            for pid, p in DNS_PROFILES.items():
                if servers == p["servers"]:
                    profile = pid
        detect = await self._try_get("ntwk/wandetect") or {}
        return {
            "manual": override,
            "servers": servers,
            "active_servers": [s for s in str(detect.get("DNSServers") or "").split(",") if s],
            "profile": profile,
            "profile_name": (f"{DNS_PROFILES[profile]['ad']} ({DNS_FILTER_TR[DNS_PROFILES[profile]['filtre']].lower()})"
                             if profile else ("Elle girilmiş" if override else "İnternet sağlayıcısının DNS'i")),
            "backup": self._read_dns_backup(),
            "profiles": dns_profiles_list(),
            "editable": wan.get("ConnectionType") == "IP_Routed" and wan.get("IPv4AddrType") == "DHCP"
            and not wan.get("MACColoneEnable"),
        }

    async def wifi_schedules(self) -> list[dict[str, Any]]:
        d = await self._get("ntwk/wlantimeswitch")
        return [_schedule_to_dict(i) for i in (d or {}).get("datelist", [])]

    async def settings(self) -> dict[str, Any]:
        api = self._api()
        errors: dict[str, str] = {}

        async def safe(key: str, coro):
            try:
                return await coro
            except Exception as ex:  # noqa: BLE001
                errors[key] = modem.error_message(ex)
                return None

        features = {f.value.removeprefix("feature_"): await api.is_feature_available(f) for f in modem.ALL_FEATURES}

        switches: dict[str, bool | None] = {}
        if features.get("wifi_80211r"):
            switches["wifi_80211r"] = await safe("wifi_80211r", api.get_switch_state(Switch.WIFI_80211R))
        if features.get("wifi_twt"):
            switches["wifi_twt"] = await safe("wifi_twt", api.get_switch_state(Switch.WIFI_TWT))

        guest = None
        if features.get("guest_network"):
            pair = await safe("guest", api.get_guest_network_info())
            items = [g for g in (pair or ()) if g is not None]
            if items:
                g = next((i for i in items if i.enabled), items[0])
                duration = int(g.valid_time)
                guest = {
                    "enabled": g.enabled, "ssid": g.ssid, "secure": g.sec_opt != WIFI_SECURITY_OPEN,
                    "duration": GUEST_DURATION_TR.get(duration, str(duration)), "duration_id": duration,
                    # kapanmasına kalan süre (sn); kapalıyken ya da süresizken yok
                    "remaining": int(g.rest_rime or 0) if g.enabled and duration != GUEST_UNLIMITED else None,
                    "can_enable": any(i.can_enable for i in items),
                }

        port_maps = None
        if features.get("port_mapping"):
            pm = await safe("port_mapping", api.get_port_mappings())
            if pm is not None:
                port_maps = [{"id": p.id, "name": p.name, "enabled": p.enabled, "host": p.host_name or p.host_ip,
                              "ip": p.host_ip} for p in pm]

        time_rules = None
        if features.get("time_control"):
            tc = await safe("time_control", api.get_time_control_items())
            if tc is not None:
                time_rules = [_time_rule(t) for t in tc]

        url_rules = None
        if features.get("url_filter"):
            uf = await safe("url_filter", api.get_url_filter_info())
            if uf is not None:
                url_rules = [{"id": u.filter_id, "url": u.url, "enabled": u.enabled,
                              "devices": [d.name or d.mac_address for d in u.devices]} for u in uf]

        radio = await safe("wifi_radio", self._get("ntwk/wlanradio")) or {}
        upnp = await safe("upnp", self._get("ntwk/lan_upnp")) or {}
        fw = await safe("firewall", self._get("ntwk/firewall")) or {}
        dmz = await safe("dmz", self._get("ntwk/dmz")) or {}
        dns = await safe("dns", self.dns_status())
        schedules = await safe("wifi_schedule", self.wifi_schedules())

        return {
            "features": features,
            "switches": switches,
            "guest": guest,
            "filter": await safe("wlan_filter", self.filters()),
            "port_mappings": port_maps,
            "time_rules": time_rules,
            "url_rules": url_rules,
            "wifi": {
                "band_24": radio.get("Enable2G"), "band_5": radio.get("Enable5G"),
                "power": radio.get("PowerMode"), "power_name": POWER_MODES.get(radio.get("PowerMode")),
                "schedules": schedules,
            },
            "network": {
                "upnp": upnp.get("enable"),
                "firewall": (fw.get("SetLevel") or "") != "Disable" if fw else None,
                "dmz": dmz.get("Enable") if dmz else None,
                "dns": dns,
            },
            "errors": errors,
        }

    async def health(self, hours: int = 24) -> dict[str, Any]:
        procs = await self._try_get("system/processstatus") or []
        ports = (await self._try_get("ntwk/ethnegotiation") or {}).get("ethintflist", [])
        auto = await self._try_get("system/autoupgrade") or {}
        router = await self._api().get_router_info()
        total = next((p for p in procs if p.get("Name") == "Total"), {})
        disconnects = await asyncio.to_thread(windows_disconnects, hours)
        return {
            "uptime": router.uptime,
            "software": router.software_version,
            "cpu": total.get("CpuUsage"),
            "mem": total.get("MemUsage"),
            "processes": [
                {"name": PROCESS_NAMES.get(p.get("Icon"), p.get("Icon") or "?"), "cpu": p.get("CpuUsage"), "mem": p.get("MemUsage")}
                for p in procs if p.get("Name") != "Total"
            ],
            "ports": sorted(
                [{"port": p.get("PortName"), "up": p.get("Status") == 1, "speed": p.get("Speed")} for p in ports],
                key=lambda p: str(p["port"]),
            ),
            "auto_update": {"enabled": auto.get("Enable"), "window": f"{auto.get('StartTime', '?')}–{auto.get('EndTime', '?')}"},
            "reboots": read_reboots(),
            "changes": read_changes(30),
            "pc_disconnects": disconnects,
            "pc_disconnect_hours": hours,
        }

    # ---- yazma: cihazlar -------------------------------------------------
    @audited("Cihazı engelle")
    async def block(self, mac: str, name: str | None = None) -> dict[str, Any]:
        api = self._api()
        mac = _norm_mac(mac)
        async with self.write_lock:
            note = await self._ensure_blacklist_mode()
            done = await api.apply_wlan_filter(FilterMode.BLACKLIST, FilterAction.ADD, mac, name)
        if not done:
            raise ActionError("Modem engellemeyi uygulamadı.", 502)
        return {"note": note}

    @audited("Cihaz engelini kaldır")
    async def unblock(self, mac: str) -> dict[str, Any]:
        api = self._api()
        mac = _norm_mac(mac)
        async with self.write_lock:
            done = await api.apply_wlan_filter(FilterMode.BLACKLIST, FilterAction.REMOVE, mac)
        if not done:
            raise ActionError("Cihaz kara listede bulunamadı ya da erişim kontrolü kapalı.", 409)
        return {}

    async def _ensure_blacklist_mode(self) -> str | None:
        api = self._api()
        if not await api.is_feature_available(Feature.WLAN_FILTER):
            raise ActionError("Bu modem Wi-Fi erişim kontrolünü bu yolla desteklemiyor.")
        f2, f5 = await api.get_wlan_filter_info()
        if f2.mode != FilterMode.BLACKLIST or f5.mode != FilterMode.BLACKLIST:
            raise ActionError("Erişim kontrolü 'beyaz liste' modunda. Engelleme için önce 'kara liste' moduna alın.")
        if f2.enabled and f5.enabled:
            return None
        others = {i.mac_address for i in list(f2.blacklist) + list(f5.blacklist)}
        await api.set_switch_state(Switch.WLAN_FILTER, True)
        if others:
            return f"Erişim kontrolü açıldı. Kara listedeki diğer {len(others)} cihaz da engellendi."
        return "Erişim kontrolü (kara liste) açıldı."

    @audited("Hız sınırı")
    async def set_speed_limit(self, mac: str, down_mbit: float | None, up_mbit: float | None = None) -> dict[str, Any]:
        """Cihaz başına hız sınırı. 0/None = sınırsız. Modem Kbps cinsinden saklar (100–1.000.000)."""
        mac = _norm_mac(mac)
        down_k = int(round((down_mbit or 0) * 1000))
        up_k = int(round((up_mbit or 0) * 1000))
        for v in (down_k, up_k):
            if v and not 100 <= v <= 1_000_000:
                raise ActionError("Hız 0,1 ile 1000 Mbit/s arasında olmalı (0 = sınırsız).")
        async with self.write_lock:
            hosts = await self.raw_hosts()
            host = next((h for h in hosts if (h.get("MACAddress") or "").upper() == mac), None)
            if host is None:
                raise ActionError("Cihaz modemin listesinde yok.", 404)
            data = copy.deepcopy(host)
            data["DeviceDownRateEnable"] = bool(down_k or up_k)
            data["DeviceMaxDownLoadRate"] = down_k
            data["DeviceMaxUpLoadRate"] = up_k
            try:
                await self._post("app/qosclass_host", data)
            except Exception as ex:
                if getattr(ex, "code", None) == 9004:
                    raise ActionError("Modemin hız sınırı koyabildiği cihaz sayısı doldu. Önce başka bir cihazın sınırını kaldırın.")
                raise
        name = host.get("ActualName") or host.get("HostName") or mac
        if down_k or up_k:
            parts = []
            if down_k:
                parts.append(f"indirme {down_k / 1000:g} Mbit/s")
            if up_k:
                parts.append(f"yükleme {up_k / 1000:g} Mbit/s")
            return {"mesaj": f"{name}: {', '.join(parts)} sınırı kondu."}
        return {"mesaj": f"{name}: hız sınırı kaldırıldı."}

    @audited("Cihaz adı")
    async def rename(self, mac: str, name: str) -> dict[str, Any]:
        mac = _norm_mac(mac)
        name = (name or "").strip()
        if not 1 <= len(name) <= 32:
            raise ActionError("İsim 1–32 karakter olmalı.")
        async with self.write_lock:
            host = next((h for h in await self.raw_hosts() if (h.get("MACAddress") or "").upper() == mac), None)
            if host is None:
                raise ActionError("Cihaz modemin listesinde yok.", 404)
            await self._post("system/changedevicename", [{"ActualName": name, "ID": host["ID"]}],
                             extra_data={"action": "update"})
        return {"mesaj": f"Cihazın yeni adı: {name}"}

    # ---- yazma: ağ ----------------------------------------------------------
    @audited("UPnP")
    async def set_upnp(self, on: bool) -> dict[str, Any]:
        async with self.write_lock:
            await self._post("ntwk/lan_upnp", {"enable": bool(on)})
        return {"mesaj": f"UPnP {'açıldı' if on else 'kapatıldı'}."}

    @audited("Güvenlik duvarı")
    async def set_firewall(self, on: bool) -> dict[str, Any]:
        async with self.write_lock:
            fw = await self._get("ntwk/firewall")
            fw = copy.deepcopy(fw)
            fw["SetLevel"] = "Low" if on else "Disable"
            await self._post("ntwk/firewall", fw)
        return {"mesaj": f"Güvenlik duvarı {'açıldı' if on else 'kapatıldı'}."}

    @audited("DMZ kapat")
    async def set_dmz_off(self) -> dict[str, Any]:
        async with self.write_lock:
            d = await self._get("ntwk/dmz")
            if not d.get("Enable"):
                return {"mesaj": "DMZ zaten kapalı."}
            await self._post("ntwk/dmz", {"Enable": False, "IPAddress": d.get("IPAddress", ""),
                                          "HostName": d.get("HostName", ""), "HostIPAddress": d.get("HostIPAddress", "")})
        return {"mesaj": "DMZ kapatıldı."}

    # ---- yazma: DNS (otomatik geri alma korumalı) -----------------------------
    def _read_dns_backup(self) -> dict[str, Any] | None:
        try:
            return json.loads(DNS_BACKUP.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return None

    def _save_dns_backup(self, wan: dict[str, Any]) -> None:
        servers = [s for s in str(wan.get("IPv4DnsServers") or "").split(",") if s]
        if wan.get("DNSOverrideAllowed") and any(servers == p["servers"] for p in DNS_PROFILES.values()
                                                 if p["filtre"] != "yok"):
            return  # filtreli hazır profillerden biri; kullanıcının kendi ayarı değil
        DATA_DIR.mkdir(exist_ok=True)
        DNS_BACKUP.write_text(json.dumps({
            "manual": wan.get("DNSOverrideAllowed") is True, "servers": servers,
            "zaman": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }, ensure_ascii=False), encoding="utf-8")

    def _wan_payload(self, base: dict[str, Any], manual: bool, servers: str) -> dict[str, Any]:
        """Modemin arayüzündeki 'İnternet > Kaydet' isteğini taklit eder (internet.js: setPostEndData)."""
        data = copy.deepcopy(base)
        data["DNSOverrideAllowed"] = manual
        data["IPv4DnsServers"] = servers
        password = base.get("Password") or ""
        if password:
            key = self._api()._core_api.rsa_key  # noqa: SLF001
            if key is None:
                raise ActionError("Şifreleme anahtarı alınamadı; tekrar giriş yapıp deneyin.", 502)
            data["Password"] = rsa_encode(password, key)
        data["MacSelectValue"] = "none"
        data["isLoadFinish"] = True
        data["X_SpeDialMode"] = 0
        return data

    async def _post_wan(self, data: dict[str, Any]) -> None:
        await self._post("ntwk/wan", data, extra_data={"action": "update"},
                         headers={"Content-Type": "application/json;charset=utf-8;enp"})

    async def _wait_wan(self, expected_dns: str | None, timeout: float = 75) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        await asyncio.sleep(6)
        while loop.time() < deadline:
            d = await self._try_get("ntwk/wandetect")
            if d and d.get("ConnectionStatus") == "Connected" and (expected_dns is None or d.get("DNSServers") == expected_dns):
                if await modem.tcp_latency("1.1.1.1", 443) is not None:
                    try:
                        await asyncio.wait_for(loop.getaddrinfo("www.microsoft.com", 443), 5)
                        return True
                    except Exception:  # noqa: BLE001
                        pass
            await asyncio.sleep(3)
        return False

    @audited("DNS")
    async def set_dns(self, servers: list[str] | None) -> dict[str, Any]:
        """servers=None: internet sağlayıcısının DNS'ine döner. Aksi halde elle DNS (1–2 adres)."""
        if servers is not None:
            servers = [_check_ipv4(s) for s in servers if s and s.strip()]
            if not 1 <= len(servers) <= 2:
                raise ActionError("1 ya da 2 DNS adresi girin.")
        async with self.write_lock:
            wan = await self._get("ntwk/wan?type=active")
            if not isinstance(wan, dict) or not wan.get("ID"):
                raise ActionError("İnternet bağlantı ayarı okunamadı.", 502)
            if wan.get("ConnectionType") != "IP_Routed" or wan.get("IPv4AddrType") != "DHCP" or wan.get("MACColoneEnable"):
                raise ActionError("Bu bağlantı türünde (PPPoE/statik IP/MAC klonlama) DNS'i panelden değiştirmiyorum; "
                                  "modemin kendi arayüzünü kullanın.")
            manual = servers is not None
            target = ",".join(servers) if servers else str(wan.get("IPv4DnsServers") or "")
            if wan.get("DNSOverrideAllowed") is manual and (not manual or wan.get("IPv4DnsServers") == target):
                return {"mesaj": "DNS zaten bu ayarda.", "degisti": False}
            audit_note(onceki_dns=str(wan.get("IPv4DnsServers") or "") if wan.get("DNSOverrideAllowed") else "otomatik")
            original = copy.deepcopy(wan)
            self._save_dns_backup(wan)
            await self._post_wan(self._wan_payload(wan, manual, target))
            if await self._wait_wan(target if manual else None):
                return {"mesaj": "DNS değiştirildi, internet çalışıyor.", "degisti": True}
            # Geri al
            await self._post_wan(self._wan_payload(original, original.get("DNSOverrideAllowed") is True,
                                                   str(original.get("IPv4DnsServers") or "")))
            back = await self._wait_wan(None)
        if back:
            raise ActionError("Yeni DNS ile internet geri gelmedi; eski ayar otomatik geri yüklendi.", 502)
        raise ActionError("İnternet geri gelmedi ve eski ayar da doğrulanamadı. Modemin arayüzünden "
                          "(http://192.168.3.1 > İnternet) DNS ayarını kontrol edin.", 502)

    @audited("Önceki DNS'e dön")
    async def restore_dns(self) -> dict[str, Any]:
        b = self._read_dns_backup()
        if not b:
            raise ActionError("Kayıtlı önceki DNS ayarı yok (panel DNS'i henüz hiç değiştirmedi).", 404)
        r = await self.set_dns(b["servers"] if b.get("manual") else None)
        r["mesaj"] = "Önceki DNS ayarı geri getirildi." if r.get("degisti") else r["mesaj"]
        return r

    @audited("DNS profili")
    async def set_dns_profile(self, profile_id: str) -> dict[str, Any]:
        p = DNS_PROFILES.get(profile_id)
        if p is None:
            raise ActionError(f"Bilinmeyen DNS profili: {profile_id}. Seçenekler: {', '.join(DNS_PROFILES)}", 404)
        r = await self.set_dns(p["servers"])
        if r.get("degisti"):
            r["mesaj"] = f"DNS: {p['ad']} ({DNS_FILTER_TR[p['filtre']].lower()}). İnternet çalışıyor."
        return r

    # ---- yazma: Wi-Fi -----------------------------------------------------------
    async def _post_radio(self, changes: dict[str, Any]) -> None:
        r = copy.deepcopy(await self._get("ntwk/wlanradio"))
        r.update(changes)
        r["ConfigTool"] = "PC"
        await self._post("ntwk/wlanradio", r)

    @audited("Wi-Fi bandı")
    async def set_wifi_band(self, band: str, on: bool) -> dict[str, Any]:
        if band not in ("2.4", "5"):
            raise ActionError("Bant '2.4' ya da '5' olmalı.")
        key = "2G" if band == "2.4" else "5G"
        async with self.write_lock:
            await self._post_radio({f"Enable{key}": bool(on), f"InitEnable{key}": bool(on)})
        return {"mesaj": f"{band} GHz Wi-Fi {'açıldı' if on else 'kapatıldı'}."}

    @audited("Wi-Fi gücü")
    async def set_wifi_power(self, mode: int) -> dict[str, Any]:
        if mode not in POWER_MODES:
            raise ActionError("Güç modu 0 (Düşük), 1 (Orta) ya da 2 (Maksimum) olmalı.")
        async with self.write_lock:
            await self._post_radio({"PowerMode": int(mode)})
        return {"mesaj": f"Wi-Fi gücü: {POWER_MODES[mode]}."}

    @audited("Wi-Fi kapanma saati ekle")
    async def add_wifi_schedule(self, start: str, end: str, days: list[int] | None = None) -> dict[str, Any]:
        start, end = _check_time(start), _check_time(end)
        if start == end:
            raise ActionError("Başlangıç ve bitiş saati aynı olamaz.")
        days = sorted({int(d) for d in (days or [1, 2, 3, 4, 5, 6, 7])})
        if not days or any(d not in REPEAT_DAY_TR for d in days):
            raise ActionError("Günler 1 (Pzt) – 7 (Paz) arasında olmalı.")
        async with self.write_lock:
            cur = (await self._get("ntwk/wlantimeswitch") or {}).get("datelist", [])
            item = {"ID": len(cur) + 1, "Enable": True, "StartTime": start, "EndTime": end,
                    "RepeatDay": ",".join(str(d) for d in REPEAT_ORDER if d in days)}
            await self._post("ntwk/wlantimeswitch", {"datelist": item}, extra_data={"action": "add"})
        return {"mesaj": f"Wi-Fi her {_schedule_to_dict(item)['when'].lower()} {start}–{end} arası kapalı olacak."}

    async def _schedule_item(self, sid: Any) -> dict[str, Any]:
        cur = (await self._get("ntwk/wlantimeswitch") or {}).get("datelist", [])
        item = next((i for i in cur if str(i.get("ID")) == str(sid)), None)
        if item is None:
            raise ActionError("Zamanlama bulunamadı.", 404)
        return {k: item.get(k) for k in ("ID", "Enable", "StartTime", "EndTime", "RepeatDay")}

    @audited("Wi-Fi kapanma saati sil")
    async def delete_wifi_schedule(self, sid: Any) -> dict[str, Any]:
        async with self.write_lock:
            item = await self._schedule_item(sid)
            await self._post("ntwk/wlantimeswitch", {"datelist": item}, extra_data={"action": "delete"})
        return {"mesaj": "Wi-Fi zamanlaması silindi."}

    @audited("Wi-Fi kapanma saati aç/kapat")
    async def toggle_wifi_schedule(self, sid: Any, on: bool) -> dict[str, Any]:
        async with self.write_lock:
            item = await self._schedule_item(sid)
            item["Enable"] = bool(on)
            await self._post("ntwk/wlantimeswitch", {"datelist": item}, extra_data={"action": "changeState"})
        return {"mesaj": f"Wi-Fi zamanlaması {'açıldı' if on else 'kapatıldı'}."}

    # ---- yazma: mevcut anahtarlar ---------------------------------------------
    @audited("Ayar anahtarı")
    async def set_switch(self, name: str, value: bool) -> dict[str, Any]:
        if name == "guest_network":
            return await self.set_guest_network(value)
        api = self._api()
        async with self.write_lock:
            if name == "wifi_80211r":
                await api.set_switch_state(Switch.WIFI_80211R, value)
            elif name == "wifi_twt":
                await api.set_switch_state(Switch.WIFI_TWT, value)
            elif name == "wlan_filter":
                if value:
                    f2, f5 = await api.get_wlan_filter_info()
                    if FilterMode.WHITELIST in (f2.mode, f5.mode):
                        raise ActionError("Beyaz liste modunda erişim kontrolünü açmak, listede olmayan bütün cihazların "
                                          "Wi-Fi'ını keser. Önce 'kara liste' moduna alın.")
                await api.set_switch_state(Switch.WLAN_FILTER, value)
            elif name == "upnp":
                await self._post("ntwk/lan_upnp", {"enable": bool(value)})
            elif name == "firewall":
                fw = copy.deepcopy(await self._get("ntwk/firewall"))
                fw["SetLevel"] = "Low" if value else "Disable"
                await self._post("ntwk/firewall", fw)
            elif name in ("band_24", "band_5"):
                key = "2G" if name == "band_24" else "5G"
                await self._post_radio({f"Enable{key}": bool(value), f"InitEnable{key}": bool(value)})
            else:
                raise ActionError("Bilinmeyen ayar.")
        return {}

    # ---- yazma: misafir ağı ----------------------------------------------------
    @audited("Misafir Wi-Fi")
    async def set_guest_network(self, on: bool, ssid: str | None = None, duration: int | None = None,
                                secure: bool | None = None, password: str | None = None) -> dict[str, Any]:
        """Misafir ağını açar, değiştirir ya da kapatır. Verilmeyen değerler modemdeki gibi kalır.

        Şifre boşsa ve ağ zaten şifreliyse mevcut şifre korunur.
        """
        if on and ssid is not None:
            ssid = _check_guest_ssid(ssid)
        if on and duration is not None and duration not in GUEST_DURATION_TR:
            raise ActionError("Geçersiz süre.")
        if on and password:
            _check_guest_password(password)

        async with self.write_lock:
            items = await self._get(GUEST_PATH) or []
            bands = {i.get("FrequencyBand"): i for i in items}
            if "2.4GHz" not in bands or "5GHz" not in bands:
                raise ActionError("Misafir ağı bilgisi okunamadı.", 502)
            cur = next((i for i in items if i.get("EnableFrequency")), bands["2.4GHz"])
            was_secure = cur.get("SecOpt") != WIFI_SECURITY_OPEN
            if on and not any(i.get("CanEnableFrequency") for i in items):
                raise ActionError("Ana Wi-Fi kapalıyken misafir ağı açılamaz. Önce 2.4 ya da 5 GHz Wi-Fi'ı açın.")

            if not on:  # kapatırken ad, süre ve şifre olduğu gibi kalır
                ssid, duration, secure, password = None, None, None, None
            ssid = cur.get("WifiSsid") if ssid is None else ssid
            duration = cur.get("ValidTime") if duration is None else duration
            secure = was_secure if secure is None else bool(secure)
            if not secure:
                password = ""
            elif not password:
                if not was_secure:
                    raise ActionError("Misafir ağı için bir şifre girin (en az 8 karakter).")
                password = GUEST_KEEP_PASSWORD

            key = self._api()._core_api.rsa_key  # noqa: SLF001
            if key is None:
                raise ActionError("Şifreleme anahtarı alınamadı; tekrar giriş yapıp deneyin.", 502)

            def config(item: dict[str, Any]) -> dict[str, Any]:
                return {
                    "ID": item["ID"], "Enable": bool(on and item.get("CanEnableFrequency")), "WifiSsid": ssid,
                    "ValidTime": duration, "SecOpt": WIFI_SECURITY_ENCRYPTED if secure else WIFI_SECURITY_OPEN,
                    "WpaPreSharedKey": rsa_encode(password, key),
                }

            res = await self._post(GUEST_PATH, {"config5g": config(bands["5GHz"]), "config2g": config(bands["2.4GHz"])},
                                   headers={"Content-Type": "application/json;charset=UTF-8;enp"})
            # Modem reddettiğinde de HTTP 200 döner; hata errcode alanındadır.
            if isinstance(res, dict) and res.get("errcode"):
                raise ActionError(_guest_error(res), 502)
            await self._verify_guest(on, ssid, secure)

        if not on:
            return {"mesaj": "Misafir Wi-Fi kapatıldı."}
        return {"mesaj": f"Misafir Wi-Fi açık: {ssid} · {'şifreli' if secure else 'şifresiz'} · "
                         f"{GUEST_DURATION_TR.get(duration, duration)}."}

    async def _verify_guest(self, on: bool, ssid: str, secure: bool, tries: int = 8, delay: float = 1.5) -> None:
        """Ayarın gerçekten uygulandığını modemden geri okuyarak doğrular."""
        items = None
        for _ in range(tries):
            await asyncio.sleep(delay)
            items = await self._try_get(GUEST_PATH) or items
            active = [i for i in items or [] if i.get("EnableFrequency")]
            if items and not on and not active:
                return
            if on and active and all(i.get("WifiSsid") == ssid and (i.get("SecOpt") != WIFI_SECURITY_OPEN) == secure
                                     for i in active):
                return
        if items is None:
            raise ActionError("Modem isteği aldı ama yeni durum okunamadı. Birkaç saniye sonra 'Yenile'ye basın.", 502)
        raise ActionError("Modem isteği aldı ama misafir ağı istenen duruma geçmedi. 'Yenile'ye basıp kontrol edin.", 502)

    @audited("Erişim kontrolü modu")
    async def set_filter_mode(self, mode: str) -> dict[str, Any]:
        api = self._api()
        if mode not in ("blacklist", "whitelist"):
            raise ActionError("Geçersiz mod.")
        async with self.write_lock:
            f2, f5 = await api.get_wlan_filter_info()
            if mode == "whitelist" and (f2.enabled or f5.enabled):
                raise ActionError("Erişim kontrolü açıkken beyaz listeye geçmek, listede olmayan cihazları keser. "
                                  "Önce erişim kontrolünü kapatın.")
            await api.set_wlan_filter_mode(FilterMode.WHITELIST if mode == "whitelist" else FilterMode.BLACKLIST)
        return {}

    @audited("Port yönlendirme")
    async def set_port_mapping(self, pid: str, enabled: bool) -> dict[str, Any]:
        async with self.write_lock:
            await self._api().set_port_mapping_state(str(pid), bool(enabled))
        return {}

    @audited("İnternet zaman kuralı")
    async def set_time_rule(self, rid: str, enabled: bool) -> dict[str, Any]:
        async with self.write_lock:
            await self._api().set_time_control_item_state(str(rid), bool(enabled))
        return {}

    @audited("Web sitesi kuralı")
    async def set_url_rule(self, rid: str, enabled: bool) -> dict[str, Any]:
        api = self._api()
        async with self.write_lock:
            rules = list(await api.get_url_filter_info())
            target = next((r for r in rules if r.filter_id == str(rid)), None)
            if target is None:
                raise ActionError("Kural bulunamadı.", 404)
            target.enabled = bool(enabled)
            await api.apply_url_filter_info(target)
        return {}

    @audited("Modemi yeniden başlat")
    async def reboot(self) -> dict[str, Any]:
        async with self.write_lock:
            await self._api().execute_action(Action.REBOOT)
        return {"mesaj": "Yeniden başlatma komutu gönderildi. İnternet 1–2 dakika kesilecek."}

    # ---- hazır ayarlar --------------------------------------------------------
    async def preset_states(self) -> dict[str, bool]:
        self._api()  # giriş şart
        dns = await self._try_get("ntwk/wan?type=active") or {}
        servers = [s for s in str(dns.get("IPv4DnsServers") or "").split(",") if s] if dns.get("DNSOverrideAllowed") else []
        radio = await self._try_get("ntwk/wlanradio") or {}
        upnp = (await self._try_get("ntwk/lan_upnp") or {}).get("enable")
        fw = await self._try_get("ntwk/firewall") or {}
        dmz = (await self._try_get("ntwk/dmz") or {}).get("Enable")
        schedules = (await self._try_get("ntwk/wlantimeswitch") or {}).get("datelist", [])
        hosts = await self._try_get("system/HostInfo") or []
        return {
            "reklam_engelle": servers == DNS_PROFILES["reklam"]["servers"],
            "aile_korumasi": servers == DNS_PROFILES["aile"]["servers"],
            "zararli_koruma": servers == DNS_PROFILES["zararli"]["servers"],
            "dns_onceki": False,
            "oyun_modu": upnp is True,
            "indirme_korumasi": any(host_to_dict(h)["limit"]["enabled"] for h in hosts),
            "serin_mod": radio.get("PowerMode") == 1,
            "tam_guc": radio.get("PowerMode") == 2,
            "gece_modu": any(i.get("Enable") for i in schedules),
            "guvenlik": (fw.get("SetLevel") not in (None, "Disable")) and upnp is False and not dmz,
        }

    @audited("Hazır ayar")
    async def apply_preset(self, preset_id: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        if preset_id == "reklam_engelle":
            r = await self.set_dns(DNS_PROFILES["reklam"]["servers"])
            return {"mesaj": "Reklam engelleme açıldı (AdGuard DNS)." if r.get("degisti") else r["mesaj"]}
        if preset_id == "aile_korumasi":
            r = await self.set_dns(DNS_PROFILES["aile"]["servers"])
            return {"mesaj": "Aile koruması açıldı." if r.get("degisti") else r["mesaj"]}
        if preset_id == "zararli_koruma":
            r = await self.set_dns(DNS_PROFILES["zararli"]["servers"])
            return {"mesaj": "Zararlı site koruması açıldı." if r.get("degisti") else r["mesaj"]}
        if preset_id == "dns_onceki":
            return await self.restore_dns()
        if preset_id == "oyun_modu":
            await self.set_upnp(True)
            return {"mesaj": "Oyun modu açık: UPnP etkin. Konsolu yeniden başlatınca NAT türü 'Açık' olmalı."}
        if preset_id == "indirme_korumasi":
            mac = params.get("mac")
            if not mac:
                raise ActionError("Hangi cihaz? (mac parametresi)")
            mbit = float(params.get("mbit") or 0)
            if mbit <= 0:
                raise ActionError("Hız sınırı (Mbit/s) girin.")
            return await self.set_speed_limit(mac, mbit, params.get("up_mbit"))
        if preset_id == "serin_mod":
            return await self.set_wifi_power(1)
        if preset_id == "tam_guc":
            return await self.set_wifi_power(2)
        if preset_id == "gece_modu":
            return await self.add_wifi_schedule(params.get("baslangic") or "00:00", params.get("bitis") or "07:00",
                                                params.get("gunler"))
        if preset_id == "guvenlik":
            msgs = [(await self.set_firewall(True))["mesaj"], (await self.set_upnp(False))["mesaj"],
                    (await self.set_dmz_off())["mesaj"]]
            return {"mesaj": " ".join(msgs)}
        raise ActionError("Bilinmeyen hazır ayar.", 404)
