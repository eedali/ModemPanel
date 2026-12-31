# ModemPanel

A local control panel for home routers, plus an MCP server so that Claude (or any other MCP client)
can manage the router for you. It runs on your own computer, talks to the interface the router already
has, and installs nothing on the router.

- **One page for the things you actually need:** who is connected, what uses the bandwidth, block or limit
  a device, guest Wi-Fi, ad-blocking DNS, restart.
- **Recognises your router** and shows only what that brand supports.
- **One-click presets** such as "Block ads", "Gaming mode" or "Night mode".
- **Interface in English and Turkish**; [more languages](#translations) are one JSON file away.

This is an independent project. It is not affiliated with or supported by any router manufacturer.
It changes real network settings; you use it at your own risk.

## Supported routers

| Brand | Models / firmware | Status |
|---|---|---|
| HUAWEI | WiFi AX2 (WS7001); AX3 and other WS models use the same interface | ✅ Used daily on a WiFi AX2 |
| ASUS | ASUSWRT and Asuswrt-Merlin | 🧪 Experimental |
| TP-Link, Mercusys | Archer, Deco, TL-WR, Halo and [more](https://github.com/AlexandrErohin/TP-Link-Archer-C6U#supports) | 🧪 Experimental |
| AVM FRITZ!Box | FRITZ!OS 7 and later | 🧪 Experimental |
| NETGEAR | Nighthawk, Orbi, R and RAX series | 🧪 Experimental |
| OpenWrt | 21.02 and later with LuCI, also GL.iNet | 🧪 Experimental |
| Keenetic, Netcraze | KeeneticOS 3 and later | 🧪 Experimental |
| MikroTik | RouterOS 7.1 and later | 🧪 Experimental |
| Any other router | Read only, without a password: devices in the network, and speed and public address if UPnP is on | ✅ Read only |

**Experimental** means: written from the manufacturer's documentation and well-known open source libraries, and
tested against simulated routers, but not yet on a real device. Start with the read-only
[compatibility check](#compatibility-check-read-only) and please
[report](https://github.com/eedali/ModemPanel/issues) what works and what does not.

### What works on which brand

| | HUAWEI | ASUS | TP-Link | FRITZ!Box | NETGEAR | OpenWrt | Keenetic | MikroTik |
|---|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| Status and devices | ● | ● | ● | ● | ● | ● | ● | ● |
| Current speed per device | ● | | ◐ | | | | ● | |
| Block a device | ● | ● | ◐ | ● | ● | ● | ● | ● |
| Speed limit per device | ● | | | | | | | ● |
| Rename devices | ● | | | ● | | | ● | |
| Guest Wi-Fi | ● | ◐ | ◐ | ◐ | ◐ | | | |
| Wi-Fi bands on/off | ● | ● | ● | ● | | ● | ● | |
| Wi-Fi power, off hours | ● | | | | | | | |
| DNS profiles and ad blocking | ● | | | | | ● | | |
| UPnP | ● | | | | | | | ● |
| Firewall | ● | ● | | | | | | |
| Restart | ● | ● | ● | ● | ● | ● | ● | ● |

◐ Not on every model. For guest Wi-Fi: on/off only; name and password stay as they are set on the router.

Your brand is missing, or a feature is? [docs/DRIVERS.md](docs/DRIVERS.md) explains how to add it.

## Getting started

You need Windows 10/11 and [Python 3.11 or later](https://www.python.org/downloads/).

1. Get the project with **Code > Download ZIP** and unpack it, or clone it:

   ```bat
   git clone https://github.com/eedali/ModemPanel.git
   ```

2. Double-click `start.bat`. The first start installs the required packages, then the panel opens at
   <http://127.0.0.1:8765/>.
3. Your router is detected. Log in with the password of the router's own web interface.

Press `Ctrl+C` in the black window to quit.

<details>
<summary>macOS and Linux (not tested)</summary>

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python server.py
```

The list of this computer's own connection drops is available on Windows only.
</details>

### If the login does not work

| Brand | Check this |
|---|---|
| FRITZ!Box | "Allow access for applications" has to be on (Home Network > Network > Network Settings). Enter the user name if there are several users. |
| TP-Link | Use the local administrator password, not the TP-Link cloud account. Only one administrator can be logged in at a time, so the router may sign you out of its own page. |
| OpenWrt | The user is usually `root`. The web API comes with LuCI (`uhttpd-mod-ubus`). |
| MikroTik | The `www` or `www-ssl` service has to be on (IP > Services), and the user's group needs the `rest-api` permission. |
| All | Wrong brand detected? Choose it yourself on the login page. Port and HTTPS are under "Advanced". |

## Presets

Only the presets your router supports are shown.

| Preset | What it does |
|---|---|
| 🛡 Block ads | DNS → AdGuard DNS. Fewer ads and trackers on every device in the network. |
| 👨‍👩‍👧 Family protection | DNS → AdGuard Family. Blocks ads and adult content, enforces safe search. |
| 🦠 Malicious site protection | DNS → Quad9. Blocks fraud and malware sites. |
| ↩ Back to previous DNS | Restores your own DNS setting from before the presets. |
| 🎮 Gaming mode | Turns UPnP on (open NAT on Xbox and PlayStation). |
| 🧊 Download guard | Limits the download speed of one device, so big downloads do not bring the router down. |
| ❄ Cool mode / 📶 Full power Wi-Fi | Wi-Fi power medium / maximum. |
| 🌙 Night mode | Wi-Fi turns off every night between the hours you choose. |
| 🔒 Tighten security | Firewall on, UPnP and DMZ off. |

### DNS profiles

**Settings > DNS > Choose profile** offers these. Routers accept plain IPv4 DNS only, so providers that need
DoH/DoT (Mullvad, NextDNS…) are not in the list.

| Filter | Profiles |
|---|---|
| Ads + tracking | AdGuard DNS |
| Family (adult content) | AdGuard Family, Cloudflare Family |
| Malicious sites | Quad9, Cloudflare Security, OpenDNS |
| Unfiltered | Cloudflare, Google Public DNS, Quad9 (unfiltered), AdGuard (unfiltered) |

Changing DNS makes the router reconnect; the internet is gone for about 15 seconds. The panel then checks
that it is back. **If it does not come back, the old setting is restored automatically.** Ads that come
from the same domain as the content (YouTube, Instagram) cannot be blocked with DNS.

## MCP server

`mcp_server.py` lets Claude manage the router: *"Who is using the most bandwidth?"*, *"Limit the Xbox to
100 Mbit/s"*. Open Claude Code in this folder and it finds the server through `.mcp.json` (and asks once).

Run `start.bat` once first and log in with **Remember on this computer** ticked: the server uses that saved
password. It never appears in a tool's output.

| | Tools |
|---|---|
| Reading | `router_status`, `list_devices`, `show_settings`, `router_health`, `list_presets`, `dns_status`, `change_history` |
| Writing | `apply_preset`, `set_speed_limit`, `remove_speed_limit`, `unblock_device`, `rename_device`, `set_dns`, `apply_dns_profile`, `set_upnp`, `set_firewall`, `set_guest_wifi`, `set_wifi_power`, `add_wifi_schedule`, `delete_wifi_schedule` |
| Can cut connections | `block_device`, `set_wifi_band`, `reboot_router` |

For another MCP client (replace `C:/ModemPanel` with your folder):

```json
{ "command": "C:/ModemPanel/.venv/Scripts/python.exe", "args": ["C:/ModemPanel/mcp_server.py"] }
```

## Compatibility check (read only)

`check.bat` logs in and reads every feature once without changing anything. The table it prints is the
most useful thing to add to a bug report.

```bat
check.bat --detect
check.bat --raw
```

`--detect` only looks for the router and needs no password. `--raw` adds the router's raw answers;
passwords, names, MAC addresses and public addresses are masked, but look through the text before you post it.

## Security and privacy

- The panel listens on `127.0.0.1` only. Every start creates a random token, so other web sites cannot send
  requests to it.
- Nothing is sent anywhere: no telemetry, no cloud. The panel talks to your router. To measure the
  connection it opens a connection to `1.1.1.1`; after a DNS change it also resolves `www.microsoft.com`.
- The router password is never written to a file. With "Remember on this computer" it is stored in the
  Windows Credential Manager (macOS Keychain, Secret Service on Linux) under the name `ModemPanel`.
- Many routers offer their interface over plain HTTP only. Use the panel in a network you trust, and tick
  HTTPS under "Advanced" if your router supports it. The certificate is not verified, because routers sign
  their own.
- Every change needs a confirmation in the panel and is written to `data/changes.jsonl` (without passwords).
- The panel refuses changes that would lock you out, such as blocking the computer you are using.

## Restart the router every night (optional)

1. Log in once in the panel with "Remember on this computer" ticked.
2. Open a command prompt (cmd) in the project folder and run this (4 a.m., if the computer is on):

```bat
schtasks /Create /TN "ModemPanel nightly restart" /SC DAILY /ST 04:00 /TR "\"%CD%\.venv\Scripts\python.exe\" \"%CD%\reboot.py\""
```

To remove it:

```bat
schtasks /Delete /TN "ModemPanel nightly restart" /F
```

## Settings

The panel remembers the router in `data/config.json`. Environment variables take precedence:

| Variable | Default | |
|---|---|---|
| `MODEMPANEL_HOST` | the network's gateway | Address of the router |
| `MODEMPANEL_DRIVER` | detected | `huawei`, `asus`, `tplink`, `fritzbox`, `netgear`, `openwrt`, `keenetic`, `mikrotik`, `generic` |
| `MODEMPANEL_PORT`, `MODEMPANEL_HTTPS` | the brand's default | Port, and `1` for HTTPS |
| `MODEMPANEL_USER` | the brand's default | User name |
| `MODEMPANEL_WEB_PORT` | `8765` | Local port of the panel |
| `MODEMPANEL_LANG` | the browser's language | `en` or `tr`; also the language of the MCP server |

## Development

```
server.py            local web server, JSON API        mcp_server.py   MCP server
static/index.html    the page                          check.py        compatibility check
panel/service.py     everything both of them do        reboot.py       restart from the command line
panel/drivers/       one file per brand                locales/        translations
huawei_client/       HUAWEI API client (third party)   vendors/        MAC vendor table (third party)
data/                logs, DNS backup, connection (not in git)
```

Run the tests; they use simulated routers and never touch your network:

```bat
.venv\Scripts\python.exe -m unittest
```

### Translations

The English texts in the source code are the keys. To add a language, copy `locales/tr.json`, translate the
values and save it under the language's code, for example `locales/de.json`. `tests/test_i18n.py` reports
missing and unused texts.

## License and credits

[MIT](LICENSE). Parts included in this repository keep their own licenses:

- `huawei_client/`: [vmakeev/huawei_mesh_router](https://github.com/vmakeev/huawei_mesh_router),
  [MIT](huawei_client/LICENSE-huawei_mesh_router.md)
- `vendors/oui.bin`: [paimonsoror/telltaledns](https://github.com/paimonsoror/telltaledns),
  [MIT](vendors/LICENSE-telltaledns-MIT.txt); the data comes from the public IEEE registry

Installed by `start.bat` and not part of this repository, among others:
[asusrouter](https://github.com/Vaskivskyi/asusrouter) (Apache-2.0),
[fritzconnection](https://github.com/kbr/fritzconnection) (MIT),
[pynetgear](https://github.com/MatMaul/pynetgear) (MIT) and
[tplinkrouterc6u](https://github.com/AlexandrErohin/TP-Link-Archer-C6U) (GPL-3.0-or-later). If you distribute
ModemPanel bundled together with tplinkrouterc6u, the GPL applies to that bundle.

Brand names are trademarks of their owners and are used only to say which devices are supported.
