"""ModemPanel: the local web server.

Only reachable from this computer (127.0.0.1). The page in static/ calls the JSON endpoints
below; panel.service.RouterService does the work (the MCP server uses the same layer).

Run:  python server.py                (opens the browser, too)
      python server.py --no-browser
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import sys
import webbrowser
from pathlib import Path
from typing import Any, Awaitable, Callable

from aiohttp import web

from panel import i18n
from panel.audit import RebootWatcher
from panel.detect import detect
from panel.errors import PanelError
from panel.i18n import t
from panel.service import RouterService

for _s in (sys.stdout, sys.stderr):  # every console prints all characters
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

WEB_HOST = "127.0.0.1"
WEB_PORT = int(os.environ.get("MODEMPANEL_WEB_PORT", "8765"))
TOKEN = secrets.token_urlsafe(24)  # new at every start; only our own page knows it
STATIC = Path(__file__).parent / "static"
ALLOWED_HOSTS = {f"127.0.0.1:{WEB_PORT}", f"localhost:{WEB_PORT}"}

log = logging.getLogger("modempanel")
svc = RouterService(source="panel")
svc.watcher = RebootWatcher(svc.public_uptime)


# ---------------------------------------------------------------------------
# Security and error handling
# ---------------------------------------------------------------------------
@web.middleware
async def guard(request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]):
    if request.host not in ALLOWED_HOSTS:  # against DNS rebinding
        return web.Response(status=403, text="Forbidden")
    i18n.set_lang(request.headers.get("X-Panel-Lang"))
    if request.path.startswith("/api/") and not secrets.compare_digest(
            request.headers.get("X-Panel-Token", "").encode(), TOKEN.encode()):
        return web.json_response({"ok": False, "error": t("Invalid session token. Reload the page.")}, status=403)
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except Exception as ex:  # noqa: BLE001
        error = svc.to_error(ex)
        if error.status == 500:
            log.exception("Unhandled error")
        if error.relogin:
            await svc.logout()
        return web.json_response({"ok": False, "error": error.message, "relogin": error.relogin}, status=error.status)


def ok(**data: Any) -> web.Response:
    return web.json_response({"ok": True, **data})


async def body(request: web.Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise PanelError(t("Invalid request."))
    return data


def number(value: Any, kind: type = float) -> Any:
    try:
        return kind(value or 0)
    except (TypeError, ValueError):
        raise PanelError(t("Invalid request."))


def flag(d: dict[str, Any], key: str) -> bool:
    if not isinstance(d.get(key), bool):  # an unclear request must not switch anything
        raise PanelError(t("Invalid request."))
    return d[key]


def get_route(fn: Callable[[], Awaitable[dict[str, Any]]]):
    async def handler(request: web.Request) -> web.Response:
        return ok(**await fn())

    return handler


def post_route(fn: Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]):
    async def handler(request: web.Request) -> web.Response:
        return ok(**(await fn(await body(request)) or {}))

    return handler


# ---------------------------------------------------------------------------
# Page and session
# ---------------------------------------------------------------------------
async def index(request: web.Request) -> web.Response:
    # "<" is escaped so that no translation can close the script element
    catalogs = json.dumps(i18n.catalogs(), ensure_ascii=False).replace("<", "\\u003c")
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    html = html.replace("__PANEL_TOKEN__", TOKEN).replace("__DEFAULT_LANG__", os.environ.get("MODEMPANEL_LANG", ""))
    return web.Response(
        text=html.replace('"__CATALOGS__"', catalogs), content_type="text/html",
        headers={
            "Cache-Control": "no-store", "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; "
            "form-action 'none'",
        },
    )


async def api_public() -> dict[str, Any]:
    return {"info": await svc.public_info()}


async def api_login(d: dict[str, Any]) -> dict[str, Any]:
    connection = svc.parse_connection(d["connection"]) if isinstance(d.get("connection"), dict) else None
    return await svc.login(str(d.get("password") or ""), connection=connection, use_saved=bool(d.get("use_saved")),
                           remember=bool(d.get("remember")))


async def api_logout(d: dict[str, Any]) -> None:
    await svc.logout(forget=bool(d.get("forget")))


async def api_detect(d: dict[str, Any]) -> dict[str, Any]:
    from panel.config import check_host

    return await detect(check_host(d["host"]) if d.get("host") else None)


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------
async def api_dns(d: dict[str, Any]) -> dict[str, Any]:
    if d.get("restore"):
        return await svc.restore_dns()
    if d.get("profile"):
        return await svc.set_dns_profile(str(d["profile"]))
    if "servers" not in d or not isinstance(d["servers"], (list, type(None))):
        raise PanelError(t("Invalid request."))
    return await svc.set_dns(None if d["servers"] is None else [str(s) for s in d["servers"]])


async def api_wifi_schedule(d: dict[str, Any]) -> dict[str, Any]:
    action = d.get("action")
    if action == "add":
        return await svc.add_wifi_schedule(str(d.get("start")), str(d.get("end")), d.get("days"))
    if action == "delete":
        return await svc.delete_wifi_schedule(d.get("id"))
    if action == "toggle":
        return await svc.toggle_wifi_schedule(d.get("id"), flag(d, "enabled"))
    raise PanelError(t("Invalid request."))


async def api_guest(d: dict[str, Any]) -> dict[str, Any]:
    if not flag(d, "enabled"):
        return await svc.set_guest_network(False)
    if not d.keys() - {"enabled"}:  # routers whose guest network can only be switched
        svc.require_simple_guest()
        return await svc.set_guest_network(True)
    # `secure` must be given: an unclear request must not open a network without a password
    return await svc.set_guest_network(True, ssid=str(d.get("ssid") or ""), duration=number(d.get("duration"), int),
                                       secure=flag(d, "secure"), password=str(d.get("password") or ""))


ROUTES_GET: dict[str, Callable[[], Awaitable[dict[str, Any]]]] = {
    "/api/public": api_public,
    "/api/session": svc.session,
    "/api/status": svc.status,
    "/api/devices": svc.devices,
    "/api/settings": svc.settings,
    "/api/health": svc.health,
}

ROUTES_POST: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]] = {
    "/api/login": api_login,
    "/api/logout": api_logout,
    "/api/detect": api_detect,
    "/api/devices/block": lambda d: svc.block(str(d.get("mac")), str(d["name"]) if d.get("name") else None),
    "/api/devices/unblock": lambda d: svc.unblock(str(d.get("mac"))),
    "/api/devices/speed-limit": lambda d: svc.set_speed_limit(str(d.get("mac")), number(d.get("down")), number(d.get("up"))),
    "/api/devices/rename": lambda d: svc.rename(str(d.get("mac")), str(d.get("name") or "")),
    "/api/switch": lambda d: svc.set_switch(str(d.get("name")), flag(d, "state")),
    "/api/guest": api_guest,
    "/api/filter-mode": lambda d: svc.set_filter_mode(str(d.get("mode"))),
    "/api/port-mapping": lambda d: svc.set_port_mapping(str(d.get("id")), flag(d, "enabled")),
    "/api/time-rule": lambda d: svc.set_time_rule(str(d.get("id")), flag(d, "enabled")),
    "/api/url-rule": lambda d: svc.set_url_rule(str(d.get("id")), flag(d, "enabled")),
    "/api/dns": api_dns,
    "/api/wifi-power": lambda d: svc.set_wifi_power(number(d.get("mode", -1), int)),
    "/api/wifi-schedule": api_wifi_schedule,
    "/api/preset": lambda d: svc.apply_preset(str(d.get("id")), d.get("params") if isinstance(d.get("params"), dict) else {}),
    "/api/reboot": lambda d: svc.reboot(),
}


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------
async def on_startup(app: web.Application) -> None:
    svc.watcher.start()  # writes router restarts to data/reboots.jsonl


async def on_cleanup(app: web.Application) -> None:
    await svc.watcher.stop()
    await svc.logout()  # leave no open session on the router


def make_app() -> web.Application:
    app = web.Application(middlewares=[guard], client_max_size=64 * 1024)
    app.router.add_get("/", index)
    for path, read in ROUTES_GET.items():
        app.router.add_get(path, get_route(read))
    for path, write in ROUTES_POST.items():
        app.router.add_post(path, post_route(write))
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    url = f"http://{WEB_HOST}:{WEB_PORT}/"
    print(f"ModemPanel: {url}  (Ctrl+C to quit)")
    app = make_app()
    if "--no-browser" not in sys.argv:
        async def open_browser(_: web.Application) -> None:
            asyncio.get_running_loop().call_later(0.5, webbrowser.open, url)

        app.on_startup.append(open_browser)
    web.run_app(app, host=WEB_HOST, port=WEB_PORT, print=None)


if __name__ == "__main__":
    main()
