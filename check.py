"""Compatibility check (READ ONLY).

Finds the router, logs in and reads every feature once without changing a setting. The table
at the end shows what works on this router; it is the most useful thing to add to a bug report.

Usage:
    python check.py          # table
    python check.py --raw    # also the router's raw answers (passwords and addresses are masked)
    python check.py --detect # only look for the router, no login
"""

from __future__ import annotations

import asyncio
import getpass
import json
import re
import sys
from dataclasses import replace
from typing import Any, Awaitable, Callable

from panel import config
from panel.detect import detect
from panel.drivers import DRIVERS
from panel.service import RouterService

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

SECRET_HINTS = ("key", "pass", "psk", "pwd", "token", "salt", "nonce", "rsa", "ssid", "serial", "name", "address", "imei")
MAC = re.compile(r"\b([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")
PUBLIC_IP = re.compile(r"\b(?!(?:10|127|0|255)\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.)\d{1,3}(?:\.\d{1,3}){3}\b")


def mask(obj: Any) -> Any:
    """Hides passwords, device names, MAC addresses and public IP addresses."""
    if isinstance(obj, dict):
        return {k: ("***" if any(h in str(k).lower() for h in SECRET_HINTS) and not isinstance(v, (dict, list, bool))
                    else mask(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask(v) for v in obj]
    if isinstance(obj, str):
        return PUBLIC_IP.sub("x.x.x.x", MAC.sub("XX:XX:XX:XX:XX:XX", obj))
    return obj


async def main() -> int:
    service = RouterService(source="check")
    found = await detect(service.conn.host if service.conn else None)
    print(f"Router: {found['driver_name']} · {found['model'] or 'model unknown'} · {found['host']}")
    if "--detect" in sys.argv:
        return 0
    conn = await service.resolve()
    if conn.driver != found["driver"]:
        print(f"Using the saved brand: {conn.driver}")

    password = None
    if DRIVERS[conn.driver].needs_password:
        password = config.saved_password(conn)
        if password:
            print("Using the saved password.")
        else:
            if DRIVERS[conn.driver].asks_username and not conn.username:
                conn = replace(conn, username=input("User name (empty = default): ").strip())
            password = getpass.getpass("Router password (not shown): ")

    results: list[tuple[str, bool, str]] = []

    async def check(label: str, fn: Callable[[], Awaitable[str]]) -> None:
        try:
            results.append((label, True, await fn()))
        except Exception as ex:  # noqa: BLE001
            results.append((label, False, service.to_error(ex).message))

    try:
        try:
            await service.login(password, connection=conn)
        except Exception as ex:  # noqa: BLE001
            print("LOGIN FAILED:", service.to_error(ex).message)
            return 1
        print("Logged in.\n")
        driver = service.driver

        async def status() -> str:
            s = await service.status()
            r, w = s["router"], s["wan"]
            return (f"{r['name']} / {r['model']}, firmware {r['software']}, uptime {r['uptime']} s, connected={w['connected']}, "
                    f"speed {w['down']}/{w['up']} KB/s, cpu {s['load']['cpu']} %, memory {s['load']['mem']} %")

        async def devices() -> str:
            d = await service.devices()
            active = [x for x in d["devices"] if x["active"]]
            kinds = sorted({str(x["interface"]) for x in active})
            return f"{len(d['devices'])} known, {len(active)} connected ({', '.join(kinds)}), {sum(x['blocked'] for x in d['devices'])} blocked"

        async def settings() -> str:
            s = await service.settings()
            shown = {"wifi": s["wifi"].get("bands"), "guest": bool(s["guest"]), "upnp": s["network"].get("upnp"),
                     "firewall": s["network"].get("firewall"), "errors": s["errors"]}
            return json.dumps(shown, ensure_ascii=False)

        async def dns() -> str:
            d = await service.dns_status()
            return f"{d['profile_name']}, editable={d['editable']}"

        async def health() -> str:
            h = await driver.health()
            return f"cpu {h.get('cpu')} %, memory {h.get('mem')} %, {len(h.get('ports') or [])} ports"

        await check("Status", status)
        await check("Devices", devices)
        await check("Settings", settings)
        if "dns" in driver.features:
            await check("DNS", dns)
        await check("Health", health)

        width = max(len(r[0]) for r in results)
        print("RESULT\n" + "-" * 80)
        for label, passed, detail in results:
            print(f"{'OK  ' if passed else 'FAIL'}  {label.ljust(width)}  {detail}")
        print("-" * 80)
        print("Features:", ", ".join(sorted(driver.features)) or "(read only)")
        print(f"{sum(r[1] for r in results)}/{len(results)} parts could be read. No setting was changed.")

        if "--raw" in sys.argv:
            print("\nRAW ANSWERS (masked; still read them before you share them)")
            for path, data in (await driver.raw()).items():
                print(f"\n== {path}\n{json.dumps(mask(data), ensure_ascii=False, indent=1, default=str)[:3000]}")
        return 0 if all(r[1] for r in results) else 1
    finally:
        await service.logout()


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as ex:  # noqa: BLE001
        print("ERROR:", getattr(ex, "message", ex))
        sys.exit(1)
