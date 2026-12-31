# ModemPanel

HUAWEI WiFi AX2 (WS7001) için yerel kontrol paneli (aiohttp + tek sayfa HTML) ve MCP sunucusu.
Ayrıntılar README.md'de.

## Yapı
- `modem_actions.py`: bütün modem işlemleri; panel (`server.py`) ve MCP (`mcp_server.py`) bunu kullanır.
- `static/index.html`: panel arayüzü. `huawei_client/`: kopyalanmış kütüphane, değiştirme (`VENDORED.md`).
- Derleme adımı ve otomatik test yok. Sürüm numarası tutulmuyor, yayında değil.

## Çalıştırma
- Başlatıcı: `Calistir.bat` (Gezgin'den çift tıkla; `baslat.bat`'ı çağırır, ilk açılışta paketleri kurar).
- Terminalden (proje kökünde): `powershell -NoProfile -Command "& '.\Calistir.bat'"`
- Adres: <http://127.0.0.1:8765/>. Python dosyası değişince paneli kapatıp yeniden aç.

## GitHub
- Depo: <https://github.com/eedali/ModemPanel>, ana branch `master`, lisans MIT. Şimdilik private, sonra public olacak.
- Commit'lenen her şey herkese açık olacakmış gibi davran: kişisel yol (`D:\...`), gerçek cihaz adı, MAC adresi,
  şifre ya da `veri/` içeriği ekleme. Dosyalarda göreli yol kullan.

## Bilinmesi gerekenler
- Yazma işlemleri gerçek ev ağını değiştirir; testte sahte `_core_api` kullan, `CHANGE_LOG`'u geçici klasöre al.
- Modem reddettiği istekte de HTTP 200 döner, hata `errcode` alanındadır; kütüphane bunu kontrol etmez.
- Modem kayıtlı şifreleri `********` gösterir; aynısı geri gönderilirse şifre değişmez.
- İstek biçimleri için kaynak, modemin kendi kodu: `http://192.168.3.1/views/<sayfa>/<sayfa>.js`.
