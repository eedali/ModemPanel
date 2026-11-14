"""Modemi komut satırından yeniden başlatır (zamanlanmış görev için).

Panelde "Bu bilgisayarda hatırla" ile kaydedilen şifreyi kullanır; kayıtlı şifre
yoksa hiçbir şey yapmadan çıkar. Ayrıntı için README'deki "Gece otomatik yeniden
başlatma" bölümüne bakın.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime

import modem
from huawei_client.classes import Action
from modem_actions import record_change

SOURCE = "zamanlanmış görev"
ACTION = "Modemi yeniden başlat"

for _s in (sys.stdout, sys.stderr):  # Türkçe karakterler her konsolda düzgün çıksın
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass


async def main() -> int:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    password = modem.saved_password()
    if not password:
        print(f"{stamp} Kayıtlı şifre yok. Önce panelde 'Bu bilgisayarda hatırla' ile giriş yapın.")
        return 1
    api = modem.new_api(password)
    try:
        await api.authenticate()
        await api.execute_action(Action.REBOOT)
        print(f"{stamp} Yeniden başlatma komutu gönderildi.")
        record_change(SOURCE, ACTION, message="Yeniden başlatma komutu gönderildi.")
        return 0
    except Exception as ex:  # noqa: BLE001
        print(f"{stamp} Başarısız: {modem.error_message(ex)}")
        record_change(SOURCE, ACTION, ok=False, message=modem.error_message(ex))
        return 1
    finally:
        try:
            await api.disconnect()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
