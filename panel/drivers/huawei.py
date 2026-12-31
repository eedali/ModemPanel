"""HUAWEI home routers (WiFi AX2/AX3 and relatives with the same web API).

The request formats were taken from the JavaScript of the router's own web interface
(http://192.168.3.1/views/<page>/<page>.js); every write sends exactly what that interface sends.
"""

from __future__ import annotations

import asyncio
import copy
from typing import Any, Callable

import aiohttp

from huawei_client.classes import (
    Action,
    DayOfWeek,
    Feature,
    FilterAction,
    FilterMode,
    HuaweiFilterInfo,
    HuaweiTimeControlItem,
    Switch,
)
from huawei_client.const import WIFI_SECURITY_ENCRYPTED, WIFI_SECURITY_OPEN
from huawei_client.coreapi import (
    AUTH_FAILURE_CREDENTIALS,
    AUTH_FAILURE_CSRF,
    AUTH_FAILURE_TOO_MANY_USERS,
    ApiCallError,
    AuthenticationError,
)
from huawei_client.crypto import rsa_encode
from huawei_client.huaweiapi import HuaweiApi

from .. import net
from ..errors import PanelError
from ..i18n import t
from .base import RouterDriver, device

PROCESS_NAMES = {
    "system": "System", "wifi": "Wi-Fi", "dns": "DNS", "hilink": "HiLink",
    "smarthome": "Smart home", "webservice": "Web interface", "sntp": "Clock sync",
}
DAY_NAMES = {
    DayOfWeek.MONDAY: "Mon", DayOfWeek.TUESDAY: "Tue", DayOfWeek.WEDNESDAY: "Wed",
    DayOfWeek.THURSDAY: "Thu", DayOfWeek.FRIDAY: "Fri", DayOfWeek.SATURDAY: "Sat",
    DayOfWeek.SUNDAY: "Sun",
}
REPEAT_DAYS = {1: "Mon", 2: "Tue", 3: "Wed", 4: "Thu", 5: "Fri", 6: "Sat", 7: "Sun"}
REPEAT_ORDER = [7, 1, 2, 3, 4, 5, 6]  # the order the router's own interface uses

GUEST_DURATIONS = {1: "4 hours", 2: "1 day", 3: "Unlimited"}
GUEST_UNLIMITED = 3
GUEST_PATH = "ntwk/guest_network?type=notshowpassall"
# The router always shows a stored password like this; sent back unchanged, the password stays.
GUEST_KEEP_PASSWORD = "********"

ALL_FEATURES = [
    Feature.WLAN_FILTER, Feature.GUEST_NETWORK, Feature.URL_FILTER, Feature.PORT_MAPPING,
    Feature.TIME_CONTROL, Feature.WIFI_80211R, Feature.WIFI_TWT, Feature.NFC, Feature.DEVICE_TOPOLOGY,
]


# ---------------------------------------------------------------------------
# Converting the router's data
# ---------------------------------------------------------------------------
def host_to_dict(h: dict[str, Any]) -> dict[str, Any]:
    """A HostInfo record in the panel's format. The router reports speeds in KB/s, limits in kbit/s."""
    down_k = h.get("DeviceMaxDownLoadRate") or 0
    up_k = h.get("DeviceMaxUpLoadRate") or 0
    limited = bool(h.get("DeviceDownRateEnable")) and bool(down_k or up_k)
    return device(
        h.get("MACAddress"), h.get("ActualName"), host_name=h.get("HostName"),
        ip=h.get("IPAddress"),
        active=h.get("Active") is True,
        interface=h.get("InterfaceType"),  # "2.4GHz" | "5GHz" | "LAN"
        rssi=h.get("rssi") if isinstance(h.get("rssi"), int) else None,
        guest=h.get("IsGuest") is True,
        is_router=h.get("HiLinkDevice") is True and h.get("VendorClassID") == "router",
        down=h.get("DownRate") or 0,
        up=h.get("UpRate") or 0,
        limit={
            "enabled": limited,
            "down_mbit": round(down_k / 1000, 1) if limited else 0,
            "up_mbit": round(up_k / 1000, 1) if limited else 0,
        },
    )


def _filter_to_dict(f: HuaweiFilterInfo | None) -> dict[str, Any] | None:
    if f is None:
        return None
    return {
        "enabled": f.enabled,
        "mode": "whitelist" if f.mode == FilterMode.WHITELIST else "blacklist",
        "blacklist": [{"mac": i.mac_address, "name": i.name} for i in f.blacklist],
        "whitelist": [{"mac": i.mac_address, "name": i.name} for i in f.whitelist],
    }


def _time_rule(item: HuaweiTimeControlItem) -> dict[str, Any]:
    raw = item._data  # noqa: SLF001
    names = [d.get("HostName") or d.get("MACAddress") for d in raw.get("DeviceNames", [])] or list(item.devices_mac)
    days = [d for d in item.days.values() if d.is_enabled]
    when = t("Every day") if len(days) == 7 else (
        ", ".join(t(DAY_NAMES[d.day_of_week]) for d in days) or t("No day selected"))
    if days:
        when += f" {days[0].start:%H:%M}–{days[0].end:%H:%M}"
    return {"id": item.id, "enabled": item.enabled, "devices": names, "when": when}


def _schedule_to_dict(item: dict[str, Any]) -> dict[str, Any]:
    days = [int(x) for x in str(item.get("RepeatDay", "")).split(",") if x.strip().isdigit()]
    if sorted(days) == [1, 2, 3, 4, 5, 6, 7]:
        when = t("Every day")
    elif sorted(days) == [1, 2, 3, 4, 5]:
        when = t("Weekdays")
    elif sorted(days) == [6, 7]:
        when = t("Weekends")
    else:
        when = ", ".join(t(REPEAT_DAYS[d]) for d in sorted(days) if d in REPEAT_DAYS)
    return {
        "id": item.get("ID"), "enabled": item.get("Enable") is True,
        "start": item.get("StartTime"), "end": item.get("EndTime"), "days": days, "when": when,
    }


def _guest_error(res: dict[str, Any]) -> str:
    """Explains why the guest network was refused (field names from the router's wlanguest.js)."""
    if "same_as" in str(res.get("WifiSsid", "")):
        return t("The guest network cannot have the same name as the main Wi-Fi.")
    if "same_as" in str(res.get("WpaPreSharedKey", "")):
        return t("The guest password cannot be the same as the main Wi-Fi password.")
    if "ssid" in res:
        return t("The router did not accept this network name. Use letters, digits and simple symbols.")
    return t("The router did not accept the guest network settings (code {code}).", code=res.get("errcode"))


class HuaweiDriver(RouterDriver):
    id = "huawei"
    name = "HUAWEI"
    models = "WiFi AX2 / AX3 / WS series"
    tested = True
    device_rates = True
    block_scope = "wifi"

    def __init__(self, conn) -> None:
        super().__init__(conn)
        self.api: HuaweiApi | None = None
        self.features = {
            "block", "speed_limit", "rename", "reboot", "guest", "guest_config", "wifi_band", "wifi_power",
            "wifi_schedule", "dns", "upnp", "firewall", "dmz", "access_control", "rules",
        }

    # ---- finding the router ---------------------------------------------
    @classmethod
    async def probe(cls, http: aiohttp.ClientSession, host: str) -> dict[str, Any] | None:
        async with http.get(f"http://{host}/api/system/deviceinfo") as resp:
            data = await resp.json(content_type=None)
        if not isinstance(data, dict) or not ("custinfo" in data or "FriendlyName" in data):
            return None
        return {"model": cls._names(data)["name"]}

    @staticmethod
    def _names(data: dict[str, Any]) -> dict[str, Any]:
        cust = data.get("custinfo") or {}
        return {"name": data.get("FriendlyName") or cust.get("CustENFriendlyName"),
                "model": cust.get("CustDeviceName")}

    async def public_info(self) -> dict[str, Any]:
        url = f"http://{self.host}:{self.port}/api/system/deviceinfo"
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
            async with session.get(url) as resp:
                data = await resp.json(content_type=None)
        return {**self._names(data), "uptime": data.get("UpTime")}

    # ---- session ---------------------------------------------------------
    async def login(self, password: str) -> None:
        api = HuaweiApi(self.host, self.port, self.conn.https, self.username, password, False)
        try:
            await api.authenticate()
        except Exception:
            try:
                await api.disconnect()
            except Exception:  # noqa: BLE001
                pass
            raise
        self.api = api

    async def close(self) -> None:
        if self.api is not None:
            try:
                await self.api.disconnect()
            except Exception:  # noqa: BLE001
                pass
        self.api = None

    def to_error(self, ex: BaseException) -> PanelError | None:
        if isinstance(ex, AuthenticationError):
            message = {
                AUTH_FAILURE_CREDENTIALS: t("Wrong password."),
                AUTH_FAILURE_CSRF: t("The router session could not be renewed, please try again."),
                AUTH_FAILURE_TOO_MANY_USERS: t("The router has too many open sessions (for example the phone app or "
                                               "another browser). Wait a few minutes and try again."),
            }.get(ex.reason_code, t("Could not log in to the router."))
            return PanelError(message, 401, relogin=True)
        if isinstance(ex, ApiCallError):
            if ex.category == "request_error":
                return PanelError(t("The router cannot be reached (check the network connection)."), 502)
            if ex.category == "unauthorized":
                return PanelError(t("The router session has expired, please log in again."), 502)
            return PanelError(t("The router refused the request (code {code}).", code=ex.code), 502)
        return None

    def _api(self) -> HuaweiApi:
        if self.api is None:
            raise PanelError(t("Log in to the router first."), 401, relogin=True)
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

    # ---- reading ---------------------------------------------------------
    async def status(self) -> dict[str, Any]:
        api = self._api()
        router = await api.get_router_info()
        wan = await api.get_wan_connection_info()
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
            "load": {"cpu": total.get("CpuUsage"), "mem": total.get("MemUsage")},
        }

    async def _hosts(self) -> list[dict[str, Any]]:
        return await self._get("system/HostInfo")

    async def _host(self, mac: str) -> dict[str, Any]:
        host = next((h for h in await self._hosts() if (h.get("MACAddress") or "").upper() == mac), None)
        if host is None:
            raise PanelError(t("The router does not know this device."), 404)
        return host

    async def devices(self) -> list[dict[str, Any]]:
        return [host_to_dict(h) for h in await self._hosts()]

    async def blocked(self) -> dict[str, Any] | None:
        api = self._api()
        if not await api.is_feature_available(Feature.WLAN_FILTER):
            return None
        f2, f5 = await api.get_wlan_filter_info()
        d2, d5 = _filter_to_dict(f2), _filter_to_dict(f5)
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

    async def dns(self) -> dict[str, Any]:
        wan = await self._get("ntwk/wan?type=active")
        detect = await self._try_get("ntwk/wandetect") or {}
        return {
            **self._dns_setting(wan),
            "active_servers": [s for s in str(detect.get("DNSServers") or "").split(",") if s],
            "editable": wan.get("ConnectionType") == "IP_Routed" and wan.get("IPv4AddrType") == "DHCP"
            and not wan.get("MACColoneEnable"),
        }

    @staticmethod
    def _dns_setting(wan: dict[str, Any]) -> dict[str, Any]:
        return {"manual": wan.get("DNSOverrideAllowed") is True,
                "servers": [s for s in str(wan.get("IPv4DnsServers") or "").split(",") if s]}

    async def _wifi_schedules(self) -> list[dict[str, Any]]:
        d = await self._get("ntwk/wlantimeswitch")
        return [_schedule_to_dict(i) for i in (d or {}).get("datelist", [])]

    async def settings(self) -> dict[str, Any]:
        api = self._api()
        errors: dict[str, str] = {}

        async def safe(key: str, coro):
            try:
                return await coro
            except Exception as ex:  # noqa: BLE001
                err = self.to_error(ex)
                errors[key] = err.message if err else str(ex)
                return None

        available = {f.value.removeprefix("feature_"): await api.is_feature_available(f) for f in ALL_FEATURES}

        switches: dict[str, bool | None] = {}
        if available.get("wifi_80211r"):
            switches["wifi_80211r"] = await safe("wifi_80211r", api.get_switch_state(Switch.WIFI_80211R))
        if available.get("wifi_twt"):
            switches["wifi_twt"] = await safe("wifi_twt", api.get_switch_state(Switch.WIFI_TWT))

        guest = None
        if available.get("guest_network"):
            pair = await safe("guest", api.get_guest_network_info())
            items = [g for g in (pair or ()) if g is not None]
            if items:
                g = next((i for i in items if i.enabled), items[0])
                duration = int(g.valid_time)
                guest = {
                    "enabled": g.enabled, "ssid": g.ssid, "secure": g.sec_opt != WIFI_SECURITY_OPEN,
                    "duration": t(GUEST_DURATIONS.get(duration, str(duration))), "duration_id": duration,
                    # seconds until it turns itself off; None while off or unlimited
                    "remaining": int(g.rest_rime or 0) if g.enabled and duration != GUEST_UNLIMITED else None,
                    "can_enable": any(i.can_enable for i in items),
                }

        port_maps = None
        if available.get("port_mapping"):
            pm = await safe("port_mapping", api.get_port_mappings())
            if pm is not None:
                port_maps = [{"id": p.id, "name": p.name, "enabled": p.enabled, "host": p.host_name or p.host_ip,
                              "ip": p.host_ip} for p in pm]

        time_rules = None
        if available.get("time_control"):
            tc = await safe("time_control", api.get_time_control_items())
            if tc is not None:
                time_rules = [_time_rule(i) for i in tc]

        url_rules = None
        if available.get("url_filter"):
            uf = await safe("url_filter", api.get_url_filter_info())
            if uf is not None:
                url_rules = [{"id": u.filter_id, "url": u.url, "enabled": u.enabled,
                              "devices": [d.name or d.mac_address for d in u.devices]} for u in uf]

        radio = await safe("wifi_radio", self._get("ntwk/wlanradio")) or {}
        upnp = await safe("upnp", self._get("ntwk/lan_upnp")) or {}
        fw = await safe("firewall", self._get("ntwk/firewall")) or {}
        dmz = await safe("dmz", self._get("ntwk/dmz")) or {}
        schedules = await safe("wifi_schedule", self._wifi_schedules())

        return {
            "switches": switches,
            "guest": guest,
            "port_mappings": port_maps,
            "time_rules": time_rules,
            "url_rules": url_rules,
            "wifi": {
                "bands": {k: v for k, v in (("2.4", radio.get("Enable2G")), ("5", radio.get("Enable5G"))) if v is not None},
                "power": radio.get("PowerMode"),
                "schedules": schedules,
            },
            "network": {
                "upnp": upnp.get("enable"),
                "firewall": (fw.get("SetLevel") or "") != "Disable" if fw else None,
                "dmz": dmz.get("Enable") if dmz else None,
            },
            "errors": errors,
        }

    async def health(self) -> dict[str, Any]:
        procs = await self._try_get("system/processstatus") or []
        ports = (await self._try_get("ntwk/ethnegotiation") or {}).get("ethintflist", [])
        auto = await self._try_get("system/autoupgrade") or {}
        router = await self._api().get_router_info()
        total = next((p for p in procs if p.get("Name") == "Total"), {})
        return {
            "uptime": router.uptime,
            "software": router.software_version,
            "cpu": total.get("CpuUsage"),
            "mem": total.get("MemUsage"),
            "processes": [
                {"name": t(PROCESS_NAMES.get(p.get("Icon"), p.get("Icon") or "?")),
                 "cpu": p.get("CpuUsage"), "mem": p.get("MemUsage")}
                for p in procs if p.get("Name") != "Total"
            ],
            "ports": sorted(
                [{"port": p.get("PortName"), "up": p.get("Status") == 1, "speed": p.get("Speed")} for p in ports],
                key=lambda p: str(p["port"]),
            ),
            "auto_update": {"enabled": auto.get("Enable"),
                            "window": f"{auto.get('StartTime', '?')}–{auto.get('EndTime', '?')}"},
        }

    async def raw(self) -> dict[str, Any]:
        result = {}
        for path in ("system/deviceinfo", "ntwk/wandetect", "ntwk/wan?type=active", "system/HostInfo",
                     "ntwk/wlanfilterenhance", GUEST_PATH, "ntwk/portmapping", "ntwk/timecontrol",
                     "ntwk/urlfilter", "ntwk/wlanradio", "ntwk/lan_upnp", "ntwk/firewall"):
            try:
                result[path] = await self._get(path)
            except Exception as ex:  # noqa: BLE001
                err = self.to_error(ex)
                result[path] = f"ERROR: {err.message if err else ex}"
        return result

    # ---- writing: devices --------------------------------------------------
    async def block(self, mac: str, name: str | None) -> str | None:
        note = await self._ensure_blacklist_mode()
        done = await self._api().apply_wlan_filter(FilterMode.BLACKLIST, FilterAction.ADD, mac, name)
        if not done:
            raise PanelError(t("The router did not block the device."), 502)
        return note

    async def unblock(self, mac: str) -> None:
        done = await self._api().apply_wlan_filter(FilterMode.BLACKLIST, FilterAction.REMOVE, mac)
        if not done:
            raise PanelError(t("The device is not on the block list, or access control is off."), 409)

    async def _ensure_blacklist_mode(self) -> str | None:
        api = self._api()
        if not await api.is_feature_available(Feature.WLAN_FILTER):
            raise PanelError(t("This router does not support Wi-Fi access control this way."))
        f2, f5 = await api.get_wlan_filter_info()
        if f2.mode != FilterMode.BLACKLIST or f5.mode != FilterMode.BLACKLIST:
            raise PanelError(t("Access control is in 'allow list' mode. Switch it to 'block list' before blocking."))
        if f2.enabled and f5.enabled:
            return None
        others = {i.mac_address for i in list(f2.blacklist) + list(f5.blacklist)}
        await api.set_switch_state(Switch.WLAN_FILTER, True)
        if others:
            return t("Access control was turned on. Other devices from the block list that are blocked now, too: {count}.",
                     count=len(others))
        return t("Access control (block list) was turned on.")

    async def set_speed_limit(self, mac: str, down_kbit: int, up_kbit: int) -> str:
        host = await self._host(mac)
        data = copy.deepcopy(host)
        data["DeviceDownRateEnable"] = bool(down_kbit or up_kbit)
        data["DeviceMaxDownLoadRate"] = down_kbit
        data["DeviceMaxUpLoadRate"] = up_kbit
        try:
            await self._post("app/qosclass_host", data)
        except Exception as ex:
            if getattr(ex, "code", None) == 9004:
                raise PanelError(t("The router cannot limit any more devices. Remove another device's limit first."))
            raise
        return host.get("ActualName") or host.get("HostName") or mac

    async def rename(self, mac: str, name: str) -> None:
        host = await self._host(mac)
        await self._post("system/changedevicename", [{"ActualName": name, "ID": host["ID"]}],
                         extra_data={"action": "update"})

    # ---- writing: network ----------------------------------------------------
    async def set_upnp(self, on: bool) -> None:
        await self._post("ntwk/lan_upnp", {"enable": on})

    async def set_firewall(self, on: bool) -> None:
        fw = copy.deepcopy(await self._get("ntwk/firewall"))
        fw["SetLevel"] = "Low" if on else "Disable"
        await self._post("ntwk/firewall", fw)

    async def set_dmz_off(self) -> bool:
        d = await self._get("ntwk/dmz")
        if not d.get("Enable"):
            return False
        await self._post("ntwk/dmz", {"Enable": False, "IPAddress": d.get("IPAddress", ""),
                                      "HostName": d.get("HostName", ""), "HostIPAddress": d.get("HostIPAddress", "")})
        return True

    # ---- writing: DNS (undone automatically if the internet does not return) ---
    def _wan_payload(self, base: dict[str, Any], manual: bool, servers: str) -> dict[str, Any]:
        """Same request as 'Internet > Save' in the router's interface (internet.js: setPostEndData)."""
        data = copy.deepcopy(base)
        data["DNSOverrideAllowed"] = manual
        data["IPv4DnsServers"] = servers
        password = base.get("Password") or ""
        if password:
            data["Password"] = rsa_encode(password, self._rsa_key())
        data["MacSelectValue"] = "none"
        data["isLoadFinish"] = True
        data["X_SpeDialMode"] = 0
        return data

    def _rsa_key(self) -> Any:
        key = self._api()._core_api.rsa_key  # noqa: SLF001
        if key is None:
            raise PanelError(t("The router did not send its encryption key; log in again and retry."), 502)
        return key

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
                if await net.internet_works():
                    return True
            await asyncio.sleep(3)
        return False

    async def set_dns(self, servers: list[str] | None, before_change: Callable[[dict[str, Any]], None]) -> bool:
        wan = await self._get("ntwk/wan?type=active")
        if not isinstance(wan, dict) or not wan.get("ID"):
            raise PanelError(t("The internet connection settings could not be read."), 502)
        if wan.get("ConnectionType") != "IP_Routed" or wan.get("IPv4AddrType") != "DHCP" or wan.get("MACColoneEnable"):
            raise PanelError(t("The panel does not change DNS on this connection type (PPPoE, static IP, MAC cloning); "
                               "use the router's own interface."))
        manual = servers is not None
        target = ",".join(servers) if servers else str(wan.get("IPv4DnsServers") or "")
        if wan.get("DNSOverrideAllowed") is manual and (not manual or wan.get("IPv4DnsServers") == target):
            return False
        original = copy.deepcopy(wan)
        before_change(self._dns_setting(wan))
        await self._post_wan(self._wan_payload(wan, manual, target))
        if await self._wait_wan(target if manual else None):
            return True
        await self._post_wan(self._wan_payload(original, original.get("DNSOverrideAllowed") is True,
                                               str(original.get("IPv4DnsServers") or "")))
        if await self._wait_wan(None):
            raise PanelError(t("The internet did not come back with the new DNS; the old setting was restored."), 502)
        raise PanelError(t("The internet did not come back and the old setting could not be confirmed. Check the DNS "
                           "setting in the router's own interface (http://{host}).", host=self.host), 502)

    # ---- writing: Wi-Fi --------------------------------------------------------
    async def _post_radio(self, changes: dict[str, Any]) -> None:
        r = copy.deepcopy(await self._get("ntwk/wlanradio"))
        r.update(changes)
        r["ConfigTool"] = "PC"
        await self._post("ntwk/wlanradio", r)

    async def set_wifi_band(self, band: str, on: bool) -> None:
        if band not in ("2.4", "5"):
            raise self.unsupported()
        key = "2G" if band == "2.4" else "5G"
        await self._post_radio({f"Enable{key}": on, f"InitEnable{key}": on})

    async def set_wifi_power(self, mode: int) -> None:
        await self._post_radio({"PowerMode": mode})

    async def add_wifi_schedule(self, start: str, end: str, days: list[int]) -> dict[str, Any]:
        cur = (await self._get("ntwk/wlantimeswitch") or {}).get("datelist", [])
        item = {"ID": len(cur) + 1, "Enable": True, "StartTime": start, "EndTime": end,
                "RepeatDay": ",".join(str(d) for d in REPEAT_ORDER if d in days)}
        await self._post("ntwk/wlantimeswitch", {"datelist": item}, extra_data={"action": "add"})
        return _schedule_to_dict(item)

    async def _schedule_item(self, sid: Any) -> dict[str, Any]:
        cur = (await self._get("ntwk/wlantimeswitch") or {}).get("datelist", [])
        item = next((i for i in cur if str(i.get("ID")) == str(sid)), None)
        if item is None:
            raise PanelError(t("The schedule was not found."), 404)
        return {k: item.get(k) for k in ("ID", "Enable", "StartTime", "EndTime", "RepeatDay")}

    async def delete_wifi_schedule(self, sid: Any) -> None:
        item = await self._schedule_item(sid)
        await self._post("ntwk/wlantimeswitch", {"datelist": item}, extra_data={"action": "delete"})

    async def toggle_wifi_schedule(self, sid: Any, on: bool) -> None:
        item = await self._schedule_item(sid)
        item["Enable"] = on
        await self._post("ntwk/wlantimeswitch", {"datelist": item}, extra_data={"action": "changeState"})

    # ---- writing: guest network ---------------------------------------------------
    async def set_guest(self, on: bool, ssid: str | None = None, duration: int | None = None,
                        secure: bool | None = None, password: str | None = None) -> dict[str, Any]:
        """Values that are not given stay as they are on the router; an empty password keeps the old one."""
        if on and duration is not None and duration not in GUEST_DURATIONS:
            raise PanelError(t("Invalid duration."))
        items = await self._get(GUEST_PATH) or []
        bands = {i.get("FrequencyBand"): i for i in items}
        if "2.4GHz" not in bands or "5GHz" not in bands:
            raise PanelError(t("The guest network settings could not be read."), 502)
        cur = next((i for i in items if i.get("EnableFrequency")), bands["2.4GHz"])
        was_secure = cur.get("SecOpt") != WIFI_SECURITY_OPEN
        if on and not any(i.get("CanEnableFrequency") for i in items):
            raise PanelError(t("The guest network cannot be turned on while the main Wi-Fi is off. "
                               "Turn on 2.4 or 5 GHz Wi-Fi first."))

        if not on:  # turning off leaves name, duration and password untouched
            ssid, duration, secure, password = None, None, None, None
        ssid = cur.get("WifiSsid") if ssid is None else ssid
        duration = cur.get("ValidTime") if duration is None else duration
        secure = was_secure if secure is None else bool(secure)
        if not secure:
            password = ""
        elif not password:
            if not was_secure:
                raise PanelError(t("Enter a password for the guest network (at least 8 characters)."))
            password = GUEST_KEEP_PASSWORD
        key = self._rsa_key()

        def config(item: dict[str, Any]) -> dict[str, Any]:
            return {
                "ID": item["ID"], "Enable": bool(on and item.get("CanEnableFrequency")), "WifiSsid": ssid,
                "ValidTime": duration, "SecOpt": WIFI_SECURITY_ENCRYPTED if secure else WIFI_SECURITY_OPEN,
                "WpaPreSharedKey": rsa_encode(password, key),
            }

        res = await self._post(GUEST_PATH, {"config5g": config(bands["5GHz"]), "config2g": config(bands["2.4GHz"])},
                               headers={"Content-Type": "application/json;charset=UTF-8;enp"})
        # A refused request is answered with HTTP 200, too; the error is in the errcode field.
        if isinstance(res, dict) and res.get("errcode"):
            raise PanelError(_guest_error(res), 502)
        await self._verify_guest(on, ssid, secure)
        return {"ssid": ssid, "secure": secure, "duration_name": t(GUEST_DURATIONS.get(duration, str(duration)))}

    async def _verify_guest(self, on: bool, ssid: str, secure: bool, tries: int = 8, delay: float = 1.5) -> None:
        """Reads the setting back until the router has really applied it."""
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
            raise PanelError(t("The router took the request, but the new state could not be read. "
                               "Press 'Refresh' in a few seconds."), 502)
        raise PanelError(t("The router took the request, but the guest network is not in the requested state. "
                           "Press 'Refresh' and check."), 502)

    # ---- writing: switches and rules ------------------------------------------------
    async def set_switch(self, name: str, on: bool) -> None:
        api = self._api()
        if name == "wifi_80211r":
            await api.set_switch_state(Switch.WIFI_80211R, on)
        elif name == "wifi_twt":
            await api.set_switch_state(Switch.WIFI_TWT, on)
        elif name == "wlan_filter":
            if on:
                f2, f5 = await api.get_wlan_filter_info()
                if FilterMode.WHITELIST in (f2.mode, f5.mode):
                    raise PanelError(t("Turning access control on in allow list mode would cut off every device that is "
                                       "not on the list. Switch to 'block list' first."))
            await api.set_switch_state(Switch.WLAN_FILTER, on)
        else:
            await super().set_switch(name, on)

    async def set_filter_mode(self, mode: str) -> None:
        api = self._api()
        f2, f5 = await api.get_wlan_filter_info()
        if mode == "whitelist" and (f2.enabled or f5.enabled):
            raise PanelError(t("Switching to the allow list while access control is on would cut off every device that "
                               "is not on the list. Turn access control off first."))
        await api.set_wlan_filter_mode(FilterMode.WHITELIST if mode == "whitelist" else FilterMode.BLACKLIST)

    async def set_port_mapping(self, rid: str, on: bool) -> None:
        await self._api().set_port_mapping_state(rid, on)

    async def set_time_rule(self, rid: str, on: bool) -> None:
        await self._api().set_time_control_item_state(rid, on)

    async def set_url_rule(self, rid: str, on: bool) -> None:
        api = self._api()
        target = next((r for r in await api.get_url_filter_info() if r.filter_id == rid), None)
        if target is None:
            raise PanelError(t("The rule was not found."), 404)
        target.enabled = on
        await api.apply_url_filter_info(target)

    async def reboot(self) -> None:
        await self._api().execute_action(Action.REBOOT)
