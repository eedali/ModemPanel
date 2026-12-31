"""AVM FRITZ!Box, through TR-064 and the fritzconnection library."""

from __future__ import annotations

from typing import Any

import aiohttp

from .. import net, upnp
from ..errors import PanelError
from ..i18n import t
from .base import LoginError, ThreadedDriver, device, kbytes

HOST_FILTER = "X_AVM-DE_HostFilter1"


class FritzboxDriver(ThreadedDriver):
    id = "fritzbox"
    name = "AVM FRITZ!Box"
    models = "FRITZ!OS 7 and later"
    default_port = 49000
    default_user = ""
    asks_username = True
    poll_interval = 8
    login_hint = ("On the FRITZ!Box, 'Allow access for applications' has to be on (Home Network > Network > "
                  "Network Settings). If it has several users, enter the user name, too.")

    def __init__(self, conn) -> None:
        super().__init__(conn)
        self.port = conn.port or (49443 if conn.https else 49000)
        self.fc: Any = None
        self._status: Any = None
        self._hosts: Any = None
        self._bands: dict[str, int] = {}  # band -> number of the WLANConfiguration service
        self._guest: int | None = None

    @classmethod
    async def probe(cls, http: aiohttp.ClientSession, host: str) -> dict[str, Any] | None:
        async with http.get(f"http://{host}:49000/tr64desc.xml") as resp:
            if resp.status != 200:
                return None
            igd = upnp.parse_description(await net.read_limited(resp, upnp.MAX_XML + 1), str(resp.url), host)
        return {"model": igd.model or igd.name} if igd and "fritz" in f"{igd.name} {igd.model}".lower() else None

    # ---- session -------------------------------------------------------------------
    async def login(self, password: str) -> None:
        await self.run(self._connect, password)
        self.features = {"rename", "wifi_band", "reboot"}
        if self._guest is not None:
            self.features.add("guest")
        if HOST_FILTER in self.fc.services:
            self.features.add("block")

    def _connect(self, password: str) -> None:
        from fritzconnection import FritzConnection
        from fritzconnection.lib.fritzhosts import FritzHosts
        from fritzconnection.lib.fritzstatus import FritzStatus

        self.fc = FritzConnection(address=self.host, port=self.port, user=self.conn.username or None, password=password,
                                  timeout=15, use_tls=self.conn.https)
        self.fc.call_action("DeviceInfo1", "GetInfo")  # the first call that needs the password
        self._status = FritzStatus(fc=self.fc)
        self._hosts = FritzHosts(fc=self.fc)
        self._find_radios()

    def _find_radios(self) -> None:
        """Which WLAN service is which band; the guest network is a service of its own."""
        count = sum(1 for name in self.fc.services if name.startswith("WLANConfiguration"))
        for i in range(1, count + 1):
            try:
                extra = self._wlan(i, "X_AVM-DE_GetWLANExtInfo")
            except Exception:  # noqa: BLE001  # older FRITZ!OS
                extra = {}
            kind = str(extra.get("NewX_AVM-DE_APType") or "")
            if kind == "guest" or (not kind and count >= 3 and i == count):
                self._guest = i
                continue
            frequency = str(extra.get("NewX_AVM-DE_FrequencyBand") or "")[:1]
            band = {"2": "2.4", "5": "5", "6": "6"}.get(frequency) or {1: "2.4", 2: "5"}.get(i)
            if band:
                self._bands[f"{band}-2" if band in self._bands else band] = i

    async def close(self) -> None:
        self.fc = self._status = self._hosts = None

    def to_error(self, ex: BaseException) -> PanelError | None:
        import requests
        from fritzconnection.core import exceptions as errors

        if isinstance(ex, errors.FritzAuthorizationError):
            return LoginError(t("Wrong user name or password, or the user has no permission for this."))
        if isinstance(ex, (errors.FritzConnectionException, requests.RequestException)):
            if isinstance(ex, (errors.FritzServiceError, errors.FritzActionError)):
                return self.unsupported()
            if isinstance(ex, requests.RequestException):
                return PanelError(t("The router cannot be reached (check the network connection)."), 502)
            return PanelError(t("The router refused the request ({reason}).", reason=type(ex).__name__), 502)
        return None

    # ---- reading ---------------------------------------------------------------------
    async def status(self) -> dict[str, Any]:
        def read() -> dict[str, Any]:
            s = self._status
            up, down = s.transmission_rate
            return {
                "router": {"name": self.fc.modelname, "model": self.fc.modelname, "software": self.fc.system_version,
                           "hardware": None, "uptime": s.device_uptime},
                "wan": {"connected": bool(s.is_connected), "address": s.external_ip or None, "uptime": s.connection_uptime,
                        "down": kbytes(down), "up": kbytes(up)},
                "load": {"cpu": None, "mem": None},
            }

        return await self.run(read)

    def _wlan(self, index: int, action: str, **arguments: Any) -> dict[str, Any]:
        return self.fc.call_action(f"WLANConfiguration{index}", action, **arguments)

    async def devices(self) -> list[dict[str, Any]]:
        def read() -> list[dict[str, Any]]:
            try:
                rows = self._hosts.get_hosts_attributes()
            except Exception:  # noqa: BLE001  # older FRITZ!OS
                rows = [{"MACAddress": h["mac"], "IPAddress": h["ip"], "HostName": h["name"], "Active": h["status"],
                         "InterfaceType": h.get("interface_type")} for h in self._hosts.get_hosts_info()]
            return rows

        result = []
        for h in await self.run(read):
            if not h.get("MACAddress"):
                continue
            kind = str(h.get("InterfaceType") or "")
            interface = "LAN" if kind == "Ethernet" else "Wi-Fi" if "802.11" in kind else None
            result.append(device(
                h["MACAddress"], h.get("X_AVM-DE_FriendlyName") or h.get("HostName"), host_name=h.get("HostName"),
                ip=h.get("IPAddress"), active=str(h.get("Active")) in ("1", "True"), interface=interface,
                guest=str(h.get("X_AVM-DE_Guest")) in ("1", "True"),
                no_internet=str(h.get("X_AVM-DE_Disallow")) in ("1", "True")))
        return result

    async def blocked(self) -> dict[str, Any] | None:
        return {"enabled": True, "mode": "blacklist", "whitelist_count": 0,
                "blacklist": [{"mac": d["mac"], "name": d["name"]} for d in await self.devices() if d["no_internet"]]}

    async def settings(self) -> dict[str, Any]:
        def read() -> dict[str, Any]:
            bands = {band: bool(self._wlan(i, "GetInfo").get("NewEnable")) for band, i in self._bands.items()}
            guest, index = None, self._guest
            if index is not None:
                info = self._wlan(index, "GetInfo")
                guest = {"enabled": bool(info.get("NewEnable")), "ssid": info.get("NewSSID"),
                         "secure": str(info.get("NewBeaconType")) != "None", "duration": None, "duration_id": None,
                         "remaining": None, "can_enable": True}
            return {"wifi": {"bands": bands}, "guest": guest}

        return await self.run(read)

    # ---- writing -------------------------------------------------------------------------
    async def _set_internet(self, mac: str, allowed: bool) -> None:
        target = next((d for d in await self.devices() if d["mac"] == mac), None)
        if target is None or not target["ip"]:
            raise PanelError(t("The router does not know this device's address. Connect it once, then try again."), 404)
        await self.run(self.fc.call_action, HOST_FILTER, "DisallowWANAccessByIP",
                       NewIPv4Address=target["ip"], NewDisallow=0 if allowed else 1)
        state = await self.run(self.fc.call_action, HOST_FILTER, "GetWANAccessByIP", NewIPv4Address=target["ip"])
        if bool(state.get("NewDisallow")) is allowed:
            raise PanelError(t("The router did not apply the change."), 502)

    async def block(self, mac: str, name: str | None) -> str | None:
        await self._set_internet(mac, False)
        return None

    async def unblock(self, mac: str) -> None:
        await self._set_internet(mac, True)

    async def rename(self, mac: str, name: str) -> None:
        await self.run(self._hosts.set_host_name, mac, name)

    async def set_wifi_band(self, band: str, on: bool) -> None:
        index = self._bands.get(band)
        if index is None:
            raise self.unsupported()
        await self.run(self._wlan, index, "SetEnable", NewEnable=on)

    async def set_guest(self, on, ssid=None, duration=None, secure=None, password=None) -> dict[str, Any]:
        index = self._guest
        if index is None:
            raise self.unsupported()
        await self.run(self._wlan, index, "SetEnable", NewEnable=on)
        return {}

    async def reboot(self) -> None:
        await self.run(self.fc.reboot)

