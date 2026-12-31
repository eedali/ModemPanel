"""Where the router is and how to reach it, plus password storage.

The connection (brand, address, user name) is kept in data/config.json. The password never is:
it goes to the operating system's credential store, and only when the user asks for it.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from .errors import PanelError
from .i18n import t

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CONFIG_FILE = DATA_DIR / "config.json"
KEYRING_SERVICE = "ModemPanel"

_HOST_RE = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")


@dataclass(frozen=True)
class Connection:
    driver: str
    host: str
    port: int = 0  # 0 = the driver's default
    https: bool = False
    username: str = ""  # empty = the driver's default

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def check_host(value: Any) -> str:
    """Accepts a plain IPv4 address or host name, nothing that could change the URL."""
    host = str(value or "").strip()
    if not _HOST_RE.fullmatch(host) or ".." in host:
        raise PanelError(t("Enter the router's address, for example 192.168.1.1."))
    return host


def check_port(value: Any) -> int:
    try:
        port = int(value or 0)
    except (TypeError, ValueError):
        port = -1
    if not 0 <= port <= 65535:
        raise PanelError(t("The port must be between 1 and 65535."))
    return port


def load_connection() -> Connection | None:
    """The saved connection with MODEMPANEL_* overrides. None if no address is known yet.

    `driver` may be empty when only the address is set; the caller then has to detect it.
    """
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    env = os.environ
    env_host = env.get("MODEMPANEL_HOST")
    if env_host and env_host != data.get("host"):
        data = {}  # another router: the saved brand and user do not apply
    host = env_host or data.get("host")
    if not host:
        return None
    try:
        conn = Connection(
            driver=str(env.get("MODEMPANEL_DRIVER") or data.get("driver") or ""),
            host=check_host(host),
            port=check_port(env.get("MODEMPANEL_PORT") or data.get("port")),
            https=bool(data.get("https")),
            username=str(env.get("MODEMPANEL_USER") or data.get("username") or ""),
        )
    except PanelError:
        return None
    if "MODEMPANEL_HTTPS" in env:
        conn = replace(conn, https=env["MODEMPANEL_HTTPS"].strip().lower() in ("1", "true", "yes", "on"))
    return conn


def save_connection(conn: Connection) -> None:
    """Remembers the router. An address given through the environment is temporary and is not saved."""
    if os.environ.get("MODEMPANEL_HOST") or load_connection() == conn:
        return
    DATA_DIR.mkdir(exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(conn.as_dict(), indent=1), encoding="utf-8")


# ---------------------------------------------------------------------------
# Password storage (Windows Credential Manager, macOS Keychain, Secret Service)
# ---------------------------------------------------------------------------
def _keyring():
    try:
        import keyring  # noqa: PLC0415

        return keyring
    except Exception:  # noqa: BLE001  # the panel also works without keyring
        return None


def keyring_available() -> bool:
    return _keyring() is not None


def _account(conn: Connection) -> str:
    # HUAWEI entries were keyed by the address alone before other brands were supported.
    return conn.host if conn.driver == "huawei" else f"{conn.driver}:{conn.username}@{conn.host}"


def saved_password(conn: Connection) -> str | None:
    kr = _keyring()
    if kr is None:
        return None
    try:
        return kr.get_password(KEYRING_SERVICE, _account(conn))
    except Exception:  # noqa: BLE001
        return None


def save_password(conn: Connection, password: str) -> bool:
    kr = _keyring()
    if kr is None:
        return False
    try:
        kr.set_password(KEYRING_SERVICE, _account(conn), password)
        return True
    except Exception:  # noqa: BLE001
        return False


def forget_password(conn: Connection) -> None:
    kr = _keyring()
    if kr is None:
        return
    try:
        kr.delete_password(KEYRING_SERVICE, _account(conn))
    except Exception:  # noqa: BLE001
        pass
