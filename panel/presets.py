"""DNS profiles and one-click presets."""

from __future__ import annotations

from typing import Any

from .i18n import t

# Addresses come from the providers' own documentation; the list was cross-checked with the
# presets/upstreams.toml catalogue of TelltaleDNS. Home routers accept plain IPv4 DNS here, so
# providers that need DoH/DoT (Mullvad, NextDNS...) are not listed.
# filter: ads | family | malware | none
DNS_FILTERS = {"ads": "Ads + tracking", "family": "Family (adult content)", "malware": "Malicious sites", "none": "Unfiltered"}
DNS_PROFILES: dict[str, dict[str, Any]] = {
    "ads": {"name": "AdGuard DNS", "filter": "ads", "servers": ["94.140.14.14", "94.140.15.15"],
            "description": "Blocks ads, trackers and malicious sites."},
    "family": {"name": "AdGuard Family", "filter": "family", "servers": ["94.140.14.15", "94.140.15.16"],
               "description": "Blocks ads and adult content, enforces safe search."},
    "cloudflare_family": {"name": "Cloudflare Family", "filter": "family", "servers": ["1.1.1.3", "1.0.0.3"],
                          "description": "Blocks malicious sites and adult content. Leaves ads alone."},
    "malware": {"name": "Quad9", "filter": "malware", "servers": ["9.9.9.9", "149.112.112.112"],
                "description": "Blocks known fraud and malware sites."},
    "cloudflare_security": {"name": "Cloudflare Security", "filter": "malware", "servers": ["1.1.1.2", "1.0.0.2"],
                            "description": "Blocks malicious sites; very fast."},
    "opendns": {"name": "OpenDNS (Cisco)", "filter": "malware", "servers": ["208.67.222.222", "208.67.220.220"],
                "description": "Blocks phishing sites."},
    "cloudflare": {"name": "Cloudflare", "filter": "none", "servers": ["1.1.1.1", "1.0.0.1"],
                   "description": "Blocks nothing; fast and privacy-focused."},
    "google": {"name": "Google Public DNS", "filter": "none", "servers": ["8.8.8.8", "8.8.4.4"],
               "description": "Blocks nothing."},
    "quad9_unfiltered": {"name": "Quad9 (unfiltered)", "filter": "none", "servers": ["9.9.9.10", "149.112.112.10"],
                         "description": "Blocks nothing; Quad9's privacy policy."},
    "adguard_unfiltered": {"name": "AdGuard (unfiltered)", "filter": "none", "servers": ["94.140.14.140", "94.140.14.141"],
                           "description": "Blocks nothing; AdGuard's privacy policy."},
}


def dns_profiles_list() -> list[dict[str, Any]]:
    return [{"id": pid, "name": p["name"], "filter": p["filter"], "filter_name": t(DNS_FILTERS[p["filter"]]),
             "servers": p["servers"], "description": t(p["description"])} for pid, p in DNS_PROFILES.items()]


def match_profile(servers: list[str]) -> str | None:
    return next((pid for pid, p in DNS_PROFILES.items() if servers == p["servers"]), None)


def profile_title(pid: str) -> str:
    p = DNS_PROFILES[pid]
    return f"{p['name']} ({t(DNS_FILTERS[p['filter']]).lower()})"


# needs: the preset is offered when the router supports all of these features
PRESETS: list[dict[str, Any]] = [
    {"id": "block_ads", "icon": "🛡", "name": "Block ads", "needs": ["dns"], "params": [],
     "description": "Switches DNS to AdGuard DNS. Fewer ads and trackers on every device in the network. "
                    "YouTube and Instagram ads cannot be blocked this way.",
     "warning": "The internet drops for a short time (about 15 s) while the router reconnects."},
    {"id": "family_safe", "icon": "👨‍👩‍👧", "name": "Family protection", "needs": ["dns"], "params": [],
     "description": "Blocks ads and adult content, enforces safe search on Google and YouTube.",
     "warning": "The internet drops for about 15 s."},
    {"id": "malware_protection", "icon": "🦠", "name": "Malicious site protection", "needs": ["dns"], "params": [],
     "description": "Blocks known fraud and malware sites (Quad9). Leaves ads alone.",
     "warning": "The internet drops for about 15 s."},
    {"id": "previous_dns", "icon": "↩", "name": "Back to previous DNS", "needs": ["dns"], "params": [],
     "description": "Restores your own DNS setting from before the presets.",
     "warning": "The internet drops for about 15 s."},
    {"id": "gaming", "icon": "🎮", "name": "Gaming mode", "needs": ["upnp"], "params": [],
     "description": "Turns UPnP on. Fixes the 'Strict NAT' problem on Xbox and PlayStation.",
     "warning": "UPnP lets devices in your network open ports on their own."},
    {"id": "download_guard", "icon": "🧊", "name": "Download guard", "needs": ["speed_limit"], "params": ["mac", "mbit"],
     "description": "Limits the download speed of one device, so big downloads do not bring the router down.",
     "warning": ""},
    {"id": "cool_mode", "icon": "❄", "name": "Cool mode", "needs": ["wifi_power"], "params": [],
     "description": "Lowers the Wi-Fi power to 'Medium'. The router stays cooler; the signal drops a little in far rooms.",
     "warning": "Wi-Fi may drop for a few seconds."},
    {"id": "full_power", "icon": "📶", "name": "Full power Wi-Fi", "needs": ["wifi_power"], "params": [],
     "description": "Raises the Wi-Fi power to 'Maximum' (widest coverage).",
     "warning": "Wi-Fi may drop for a few seconds."},
    {"id": "night_mode", "icon": "🌙", "name": "Night mode", "needs": ["wifi_schedule"], "params": ["start", "end"],
     "description": "Wi-Fi turns off every night between the hours you choose (wired devices are not affected).",
     "warning": ""},
    {"id": "harden", "icon": "🔒", "name": "Tighten security", "needs": ["firewall", "upnp", "dmz"], "params": [],
     "description": "Turns the firewall on; turns UPnP and DMZ off.",
     "warning": "Turns gaming mode (UPnP) off."},
]


def presets_for(features: set[str]) -> list[dict[str, Any]]:
    """The presets a router with these features can run, translated."""
    return [{**p, "name": t(p["name"]), "description": t(p["description"]),
             "warning": t(p["warning"]) if p["warning"] else ""}
            for p in PRESETS if features.issuperset(p["needs"])]
