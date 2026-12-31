"""Finds out which router is on this network. Read only, never sends a password."""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp

from . import net
from .drivers import DRIVERS
from .errors import PanelError
from .i18n import t

GENERIC = "generic"


async def detect(host: str | None = None) -> dict[str, Any]:
    """{"host", "driver", "driver_name", "model", "port", "https"} of the router at `host` (default: the gateway)."""
    host = host or await asyncio.to_thread(net.default_gateway)
    if not host:
        raise PanelError(t("No router was found on this network. Enter its address yourself."), 502)

    # No credentials are sent here, so self-signed certificates do not matter.
    connector = aiohttp.TCPConnector(ssl=False)
    async with aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=4),
                                     cookie_jar=aiohttp.DummyCookieJar()) as http:
        answers = await asyncio.gather(*(cls.probe(http, host) for cls in DRIVERS.values()), return_exceptions=True)

    matches = {driver: a for driver, a in zip(DRIVERS, answers) if isinstance(a, dict)}
    generic = matches.pop(GENERIC, None)
    driver, found = next(iter(matches.items()), (GENERIC, generic or {}))
    return {"host": host, "driver": driver, "driver_name": t(DRIVERS[driver].name),
            "model": found.get("model") or (generic or {}).get("model"),
            "port": found.get("port", 0), "https": found.get("https", False)}
