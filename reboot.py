"""Restarts the router from the command line (for a scheduled task).

Uses the password saved by "Remember on this computer" in the panel; without one it does
nothing. See "Restart the router every night" in the README.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime

from panel.service import RouterService

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass


async def main() -> int:
    service = RouterService(source="scheduled task")
    try:
        await service.ensure_login()
        text, code = (await service.reboot())["message"], 0
    except Exception as ex:  # noqa: BLE001
        text, code = f"Failed: {service.to_error(ex).message}", 1
    finally:
        await service.logout()
    print(f"{datetime.now():%Y-%m-%d %H:%M} {text}")
    return code


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
