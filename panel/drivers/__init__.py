"""The supported brands. The order is the order of detection; the generic driver stays last."""

from __future__ import annotations

from ..config import Connection
from ..errors import PanelError
from ..i18n import t
from .asus import AsusDriver
from .base import RouterDriver
from .fritzbox import FritzboxDriver
from .generic import GenericDriver
from .huawei import HuaweiDriver
from .keenetic import KeeneticDriver
from .mikrotik import MikrotikDriver
from .netgear import NetgearDriver
from .openwrt import OpenwrtDriver
from .tplink import TplinkDriver

DRIVERS: dict[str, type[RouterDriver]] = {cls.id: cls for cls in (
    HuaweiDriver, FritzboxDriver, KeeneticDriver, OpenwrtDriver, MikrotikDriver, NetgearDriver, AsusDriver,
    TplinkDriver, GenericDriver,
)}


def create(conn: Connection) -> RouterDriver:
    if conn.driver not in DRIVERS:
        raise PanelError(t("Choose your router's brand."))
    return DRIVERS[conn.driver](conn)
