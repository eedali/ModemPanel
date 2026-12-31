"""Stand-ins for routers, so that no test ever touches a real network."""

from __future__ import annotations

import asyncio
import copy
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from panel import audit, config, service

_real_sleep = asyncio.sleep
MAC_PHONE, MAC_TV, MAC_OLD = "02:00:00:00:00:0A", "02:00:00:00:00:0B", "02:00:00:00:00:0C"


def _host(mac: str, name: str, active: bool = True, interface: str = "5GHz", **extra: Any) -> dict[str, Any]:
    return {"MACAddress": mac, "ActualName": name, "HostName": name.lower(), "IPAddress": f"192.0.2.{int(mac[-2:], 16)}",
            "Active": active, "InterfaceType": interface, "rssi": 55, "ID": f"ID.{mac[-2:]}", "DownRate": 1250, "UpRate": 10,
            "DeviceDownRateEnable": False, "DeviceMaxDownLoadRate": 0, "DeviceMaxUpLoadRate": 0, **extra}


def huawei_state() -> dict[str, Any]:
    guest = {"EnableFrequency": False, "SecOpt": "tkip", "CanEnableFrequency": True, "PwdScore": 1, "ValidTime": 3,
             "WifiSsid": "Guests", "WpaPreSharedKey": "********", "RestTime": 0}
    filters = {"MACAddressControlEnabled": False, "MacFilterPolicy": 0, "WMACAddresses": [],
               "BMACAddresses": [{"MACAddress": MAC_OLD, "HostName": "Old"}]}
    return {
        "system/deviceinfo": {"FriendlyName": "HUAWEI Test", "custinfo": {"CustDeviceName": "WS0000"}, "UpTime": 5000,
                              "SoftwareVersion": "1.0", "HardwareVersion": "A", "EmuiVersion": "1"},
        "system/processstatus": [{"Name": "Total", "CpuUsage": 12, "MemUsage": 40},
                                 {"Name": "x", "Icon": "wifi", "CpuUsage": 3, "MemUsage": 5}],
        "system/autoupgrade": {"Enable": True, "StartTime": "03:00", "EndTime": "05:00"},
        "system/HostInfo": [_host(MAC_PHONE, "Phone"), _host(MAC_TV, "TV", interface="LAN"), _host(MAC_OLD, "Old", False)],
        "ntwk/wandetect": {"Status": "Connected", "ConnectionStatus": "Connected", "ExternalIPAddress": "198.51.100.7",
                           "Uptime": 4000, "DNSServers": "198.51.100.1"},
        "ntwk/wan?type=active": {"ID": "WAN1", "ConnectionType": "IP_Routed", "IPv4AddrType": "DHCP", "MACColoneEnable": False,
                                 "DNSOverrideAllowed": False, "IPv4DnsServers": "", "Password": "", "UpBandwidth": 5,
                                 "DownBandwidth": 700, "Extra": [1, 2]},
        "ntwk/wlanfilterenhance": [{"FrequencyBand": "2.4GHz", "ID": "F2", **copy.deepcopy(filters)},
                                   {"FrequencyBand": "5GHz", "ID": "F5", **copy.deepcopy(filters)}],
        "ntwk/guest_network?type=notshowpassall": [{"ID": "G2", "FrequencyBand": "2.4GHz", **guest},
                                                   {"ID": "G5", "FrequencyBand": "5GHz", **guest}],
        "ntwk/portmapping": [{"ID": "P1", "Name": "Game", "Enable": True, "HostIPAddress": "192.0.2.10", "HostName": "Phone"}],
        "ntwk/timecontrol": [{"ID": "T1", "Enable": True, "DeviceNames": [{"HostName": "TV"}], "Devices": [],
                              "Mondayenable": True, "MondayFrom": "21:00", "MondayTo": "23:00"}],
        "ntwk/urlfilter": [{"ID": "U1", "URL": "example.com", "Status": 2, "DevManual": True, "Devices": [], "DeviceNames": []}],
        "ntwk/WlanGuideBasic?type=notshowpassall": {"Dot11REnable": False, "TWTEnable": True, "WifiConfig": []},
        "ntwk/wlanradio": {"Enable2G": True, "Enable5G": True, "InitEnable2G": True, "InitEnable5G": True, "PowerMode": 2},
        "ntwk/lan_upnp": {"enable": False},
        "ntwk/firewall": {"SetLevel": "Low", "Other": 1},
        "ntwk/dmz": {"Enable": True, "IPAddress": "192.0.2.10", "HostName": "Phone", "HostIPAddress": "192.0.2.10"},
        "ntwk/wlantimeswitch": {"datelist": [{"ID": 1, "Enable": True, "StartTime": "00:00", "EndTime": "06:00",
                                              "RepeatDay": "7,1,2,3,4,5,6", "Unused": 1}]},
        "ntwk/ethnegotiation": {"ethintflist": [{"PortName": "LAN1", "Status": 1, "Speed": 1000}]},
    }


class FakeHuaweiCore:
    """Replaces the HTTP layer of the HUAWEI client and records every write."""

    router_url = "http://192.0.2.1"

    def __init__(self, state: dict[str, Any] | None = None) -> None:
        self.state = state or huawei_state()
        self.posts: list[tuple[str, Any, dict[str, Any]]] = []
        self.rsa_key: Any = SimpleNamespace(rsan="n", rsae="e", signature="s")
        self.answers: dict[str, Any] = {}

    async def get(self, path: str, **_: Any) -> Any:
        return copy.deepcopy(self.state[path.removeprefix("api/")])

    async def post(self, path: str, payload: Any, **kwargs: Any) -> Any:
        path = path.removeprefix("api/")
        self.posts.append((path, copy.deepcopy(payload), copy.deepcopy(kwargs)))
        if path.startswith("ntwk/guest_network") and path not in self.answers:
            for item, key in zip(self.state[path], ("config2g", "config5g")):
                item.update(EnableFrequency=payload[key]["Enable"], WifiSsid=payload[key]["WifiSsid"], SecOpt=payload[key]["SecOpt"])
        if path == "ntwk/wlanfilterenhance":
            for item, key in zip(self.state[path], ("config2g", "config5g")):
                item.update(MACAddressControlEnabled=payload[key]["MACAddressControlEnabled"],
                            MacFilterPolicy=payload[key]["MacFilterPolicy"], BMACAddresses=payload[key]["BMacFilters"],
                            WMACAddresses=payload[key]["WMacFilters"])
        if path == "ntwk/wan":
            self.state["ntwk/wandetect"]["DNSServers"] = payload["IPv4DnsServers"]
        return self.answers.get(path, {"errcode": 0})

    async def disconnect(self) -> None:
        pass


def attach_huawei_core(api: Any, core: FakeHuaweiCore) -> Any:
    """Puts the fake under a HuaweiApi object; every optional feature counts as available."""
    async def ready() -> None:
        pass

    async def available(_feature: Any) -> bool:
        return True

    api._core_api = core
    api._features = SimpleNamespace(is_available=lambda _feature: True)
    api._ensure_features_updated = ready
    api.is_feature_available = available
    return api


async def no_sleep(_seconds: float = 0, *_: Any) -> None:
    """Replaces asyncio.sleep in tests that would otherwise wait for a router."""
    await _real_sleep(0)


class TempData:
    """Context manager: logs, DNS backup and configuration go to a temporary folder."""

    def __enter__(self) -> "TempData":
        self._dir = tempfile.TemporaryDirectory()
        self.path = Path(self._dir.name)
        self._patches = [
            mock.patch.object(config, "DATA_DIR", self.path), mock.patch.object(config, "CONFIG_FILE", self.path / "config.json"),
            mock.patch.object(audit, "CHANGE_LOG", self.path / "changes.jsonl"),
            mock.patch.object(audit, "REBOOT_LOG", self.path / "reboots.jsonl"),
            mock.patch.object(service, "DNS_BACKUP", self.path / "dns_backup.json"),
        ]
        for p in self._patches:
            p.start()
        return self

    def __exit__(self, *_: Any) -> None:
        for p in self._patches:
            p.stop()
        self._dir.cleanup()
