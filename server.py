"""Modem Paneli — yerel web sunucusu.

Sadece bu bilgisayardan erişilebilir (127.0.0.1). Tarayıcıdaki Türkçe panel buradaki JSON
uç noktalarını çağırır; asıl işi modem_actions.ModemService yapar (MCP sunucusu da aynı katmanı kullanır).

Çalıştırma:  python server.py            (tarayıcıyı da açar)
             python server.py --no-browser
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import sys
import webbrowser
from pathlib import Path
from typing import Any, Awaitable, Callable

from aiohttp import web

import modem
from huawei_client.coreapi import ApiCallError, AuthenticationError
from modem_actions import PRESETS, ActionError, ModemService, RebootWatcher

for _s in (sys.stdout, sys.stderr):  # Türkçe karakterler her konsolda düzgün çıksın
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

WEB_HOST = "127.0.0.1"
WEB_PORT = int(os.environ.get("MODEMPANEL_WEB_PORT", "8765"))
TOKEN = secrets.token_urlsafe(24)  # her açılışta yeni; sadece bizim sayfamız bilir
STATIC = Path(__file__).parent / "static"
ALLOWED_HOSTS = {f"127.0.0.1:{WEB_PORT}", f"localhost:{WEB_PORT}"}

log = logging.getLogger("modempanel")
svc = ModemService(source="panel")
watcher = RebootWatcher()


# ---------------------------------------------------------------------------
# Güvenlik ve hata yönetimi
# ---------------------------------------------------------------------------
@web.middleware
async def guard(request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]):
    if request.host not in ALLOWED_HOSTS:  # DNS rebinding'e karşı
        return web.Response(status=403, text="Forbidden")
    if request.path.startswith("/api/") and request.headers.get("X-Panel-Token") != TOKEN:
        return web.json_response({"ok": False, "error": "Geçersiz oturum jetonu. Sayfayı yenileyin."}, status=403)
    try:
        return await handler(request)
    except ActionError as ex:
        return web.json_response({"ok": False, "error": ex.message}, status=ex.status)
    except AuthenticationError as ex:
        await svc.logout()
        return web.json_response({"ok": False, "error": modem.error_message(ex), "relogin": True}, status=401)
    except ApiCallError as ex:
        return web.json_response({"ok": False, "error": modem.error_message(ex)}, status=502)
    except web.HTTPException:
        raise
    except Exception as ex:  # noqa: BLE001
        log.exception("İşlenmeyen hata")
        return web.json_response({"ok": False, "error": modem.error_message(ex)}, status=500)


def ok(**data: Any) -> web.Response:
    return web.json_response({"ok": True, **data})


async def body(request: web.Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except Exception:  # noqa: BLE001
        raise ActionError("Geçersiz istek gövdesi.")
    if not isinstance(data, dict):
        raise ActionError("Geçersiz istek gövdesi.")
    return data


def post_route(fn: Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]):
    async def handler(request: web.Request) -> web.Response:
        result = await fn(await body(request))
        return ok(**(result or {}))

    return handler


# ---------------------------------------------------------------------------
# Sayfa ve oturum
# ---------------------------------------------------------------------------
async def index(request: web.Request) -> web.Response:
    html = (STATIC / "index.html").read_text(encoding="utf-8").replace("__PANEL_TOKEN__", TOKEN)
    return web.Response(
        text=html, content_type="text/html",
        headers={
            "Cache-Control": "no-store", "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'",
        },
    )


async def api_public(request: web.Request) -> web.Response:
    return ok(info=await modem.public_info())


async def api_session(request: web.Request) -> web.Response:
    return ok(logged_in=svc.logged_in, saved=modem.saved_password() is not None,
              keyring=modem._keyring() is not None, host=modem.MODEM_HOST)  # noqa: SLF001


async def api_login(d: dict[str, Any]) -> dict[str, Any]:
    return await svc.login(str(d.get("password") or ""), use_saved=bool(d.get("use_saved")), remember=bool(d.get("remember")))


async def api_logout(d: dict[str, Any]) -> None:
    await svc.logout(forget=bool(d.get("forget")))


# ---------------------------------------------------------------------------
# Okuma
# ---------------------------------------------------------------------------
async def api_status(request: web.Request) -> web.Response:
    return ok(**await svc.status())


async def api_devices(request: web.Request) -> web.Response:
    return ok(**await svc.devices())


async def api_settings(request: web.Request) -> web.Response:
    return ok(**await svc.settings())


async def api_health(request: web.Request) -> web.Response:
    return ok(**await svc.health())


async def api_presets(request: web.Request) -> web.Response:
    return ok(presets=PRESETS, states=await svc.preset_states())


# ---------------------------------------------------------------------------
# Yazma
# ---------------------------------------------------------------------------
async def api_dns(d: dict[str, Any]) -> dict[str, Any]:
    if d.get("restore"):
        return await svc.restore_dns()
    if d.get("profile"):
        return await svc.set_dns_profile(str(d["profile"]))
    servers = d.get("servers")
    return await svc.set_dns(None if servers is None else [str(s) for s in servers])


async def api_wifi_schedule(d: dict[str, Any]) -> dict[str, Any]:
    action = d.get("action")
    if action == "add":
        return await svc.add_wifi_schedule(str(d.get("start")), str(d.get("end")), d.get("days"))
    if action == "delete":
        return await svc.delete_wifi_schedule(d.get("id"))
    if action == "toggle":
        return await svc.toggle_wifi_schedule(d.get("id"), bool(d.get("enabled")))
    raise ActionError("Bilinmeyen işlem.")


async def api_guest(d: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(d.get("enabled"), bool):
        raise ActionError("Geçersiz istek gövdesi.")
    if not d["enabled"]:
        return await svc.set_guest_network(False)
    if not isinstance(d.get("secure"), bool):  # belirsiz istek ağı şifresiz açmasın
        raise ActionError("Geçersiz istek gövdesi.")
    try:
        duration = int(d.get("duration") or 0)
    except (TypeError, ValueError):
        raise ActionError("Geçersiz süre.")
    return await svc.set_guest_network(True, ssid=str(d.get("ssid") or ""), duration=duration,
                                       secure=d["secure"], password=str(d.get("password") or ""))


ROUTES_POST: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]] = {
    "/api/login": api_login,
    "/api/logout": api_logout,
    "/api/devices/block": lambda d: svc.block(str(d.get("mac")), d.get("name") or None),
    "/api/devices/unblock": lambda d: svc.unblock(str(d.get("mac"))),
    "/api/devices/speed-limit": lambda d: svc.set_speed_limit(str(d.get("mac")), float(d.get("down") or 0), float(d.get("up") or 0)),
    "/api/devices/rename": lambda d: svc.rename(str(d.get("mac")), str(d.get("name") or "")),
    "/api/switch": lambda d: svc.set_switch(str(d.get("name")), bool(d.get("state"))),
    "/api/guest": api_guest,
    "/api/filter-mode": lambda d: svc.set_filter_mode(str(d.get("mode"))),
    "/api/port-mapping": lambda d: svc.set_port_mapping(str(d.get("id")), bool(d.get("enabled"))),
    "/api/time-rule": lambda d: svc.set_time_rule(str(d.get("id")), bool(d.get("enabled"))),
    "/api/url-rule": lambda d: svc.set_url_rule(str(d.get("id")), bool(d.get("enabled"))),
    "/api/dns": api_dns,
    "/api/wifi-power": lambda d: svc.set_wifi_power(int(d.get("mode", -1))),
    "/api/wifi-schedule": api_wifi_schedule,
    "/api/preset": lambda d: svc.apply_preset(str(d.get("id")), d.get("params") or {}),
    "/api/reboot": lambda d: svc.reboot(),
}


# ---------------------------------------------------------------------------
# Uygulama
# ---------------------------------------------------------------------------
async def on_startup(app: web.Application) -> None:
    watcher.start()  # modem çökmelerini veri/cokmeler.jsonl'e yazar


async def on_cleanup(app: web.Application) -> None:
    await watcher.stop()
    await svc.logout()  # modemde açık oturum bırakma


def make_app() -> web.Application:
    app = web.Application(middlewares=[guard], client_max_size=64 * 1024)
    app.router.add_get("/", index)
    app.router.add_get("/api/public", api_public)
    app.router.add_get("/api/session", api_session)
    app.router.add_get("/api/status", api_status)
    app.router.add_get("/api/devices", api_devices)
    app.router.add_get("/api/settings", api_settings)
    app.router.add_get("/api/health", api_health)
    app.router.add_get("/api/presets", api_presets)
    for path, fn in ROUTES_POST.items():
        app.router.add_post(path, post_route(fn))
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    url = f"http://{WEB_HOST}:{WEB_PORT}/"
    print(f"Modem Paneli: {url}  (kapatmak için Ctrl+C)")
    app = make_app()
    if "--no-browser" not in sys.argv:
        async def open_browser(_: web.Application) -> None:
            asyncio.get_running_loop().call_later(0.5, webbrowser.open, url)

        app.on_startup.append(open_browser)
    web.run_app(app, host=WEB_HOST, port=WEB_PORT, print=None)


if __name__ == "__main__":
    main()
