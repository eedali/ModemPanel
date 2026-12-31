# Modem Paneli

> **In English:** A local control panel and MCP server for the HUAWEI WiFi AX2 (WS7001) and similar
> HUAWEI home routers. It runs on your own Windows PC, talks to the router's built-in web API and
> installs nothing on the router. The interface and the documentation are in Turkish.

HUAWEI WiFi AX2 (WS7001) ve aynı ailedeki HUAWEI ev router'ları için yerel kontrol paneli
ve MCP sunucusu. Modemin kendi resmi web API'sini kullanır; modeme hiçbir şey yüklemez,
firmware'e dokunmaz.

Bu bağımsız bir projedir; HUAWEI ile bir bağlantısı yoktur ve HUAWEI tarafından desteklenmez.
Panel gerçek ağ ayarlarını değiştirir, kullanım sorumluluğu size aittir. WiFi AX2 (WS7001)
için geliştirildi; başka bir modelde önce [uyumluluk testini](#uyumluluk-testi-sadece-okuma) çalıştırın.

- Giriş ve temel API istemcisi: açık kaynak [vmakeev/huawei_mesh_router](https://github.com/vmakeev/huawei_mesh_router)
  (MIT, v0.9.3.2). Ayrıntılar `huawei_client/VENDORED.md` içinde.
- Ek özellikler (hız sınırı, DNS, UPnP, Wi-Fi gücü/zamanlaması…): modemin kendi web arayüzünün
  JavaScript kodundaki istek biçimleri birebir taklit edilerek eklendi (`modem_actions.py`).
- MAC üretici tablosu ve DNS sağlayıcı listesi: [paimonsoror/telltaledns](https://github.com/paimonsoror/telltaledns)
  (MIT / Apache-2.0). Üretici verisinin aslı IEEE'nin herkese açık kayıtları. Ayrıntılar `ureticiler/KAYNAK.md` içinde.

## Kurulum ve başlatma

Gerekenler: Windows 10/11 ve [Python 3.12](https://www.python.org/downloads/).

1. Projeyi indirin: **Code > Download ZIP** ile alıp bir klasöre çıkarın ya da klonlayın:

   ```bat
   git clone https://github.com/eedali/ModemPanel.git
   ```

2. `Calistir.bat` dosyasına çift tıklayın. İlk açılışta gerekli paketleri kurar, sonra paneli
   <http://127.0.0.1:8765/> adresinde açar.
3. Modemin yönetici şifresiyle giriş yapın. Kapatmak için siyah pencerede `Ctrl+C`'ye basın.

Paketler ilk açılışta ve `requirements.txt` değiştiğinde otomatik (yeniden) kurulur.

## Hazır ayarlar (tek tuş)

| Hazır ayar | Ne yapar |
|---|---|
| 🛡 Reklam engelle | DNS → AdGuard DNS (94.140.14.14 / 94.140.15.15). Ağdaki bütün cihazlarda reklam ve takip azalır. |
| 👨‍👩‍👧 Aile koruması | DNS → AdGuard Family. Reklam + yetişkin içerik engeli, güvenli arama zorunlu. |
| 🦠 Zararlı site koruması | DNS → Quad9. Dolandırıcılık ve virüs siteleri engellenir. |
| ↩ Önceki DNS'e dön | Hazır ayarlardan önceki kendi DNS ayarınızı geri getirir (`veri/dns_yedek.json`). |
| 🎮 Oyun modu | UPnP'yi açar (Xbox/PlayStation'da Açık NAT). |
| 🧊 İndirme koruması | Seçilen cihaza indirme hızı sınırı koyar (büyük indirmelerde modem çökmesin diye). |
| ❄ Serin mod / 📶 Tam güç | Wi-Fi sinyal gücü Orta / Maksimum. |
| 🌙 Gece modu | Wi-Fi belirlenen saatlerde her gün kapanır. |
| 🔒 Güvenliği sıkılaştır | Güvenlik duvarı açık, UPnP ve DMZ kapalı. |

## DNS profilleri

Ayarlar > DNS > **Profil seç** ile (ya da MCP'de `dns_profili_uygula`) şu profillerden biri uygulanır.
Modem sadece düz IPv4 DNS kabul ettiği için DoH/DoT gerektiren sağlayıcılar (Mullvad, NextDNS…) listede yok.

| Filtre | Profiller |
|---|---|
| Reklam + takip | AdGuard DNS |
| Aile (yetişkin içerik) | AdGuard Family, Cloudflare Family (1.1.1.3) |
| Zararlı siteler | Quad9, Cloudflare Security (1.1.1.2), OpenDNS |
| Filtresiz | Cloudflare (1.1.1.1), Google (8.8.8.8), Quad9 filtresiz, AdGuard filtresiz |

"Önceki DNS'e dön", filtreli profillerden önceki ayarı geri getirir. Filtresiz bir profil ya da elle
girilen adres sizin kendi ayarınız sayılır ve yedeklenir.

**DNS değişiklikleri hakkında:** Modem DNS'i internet bağlantı ayarıyla birlikte kaydeder ve
bağlantıyı yeniden kurar; internet ~15 sn kesilir. Panel değişiklikten sonra internetin
geldiğini doğrular; 75 sn içinde gelmezse **eski ayarı otomatik geri yükler**. DNS ile
YouTube/Instagram gibi içerikle aynı alan adından gelen reklamlar engellenemez.

## Panel bölümleri

- **Durum:** internet, anlık hız, gecikme, bağlı cihaz, modem yükü (işlemci/bellek), açık kalma süresi
- **Rahatlat:** yeniden başlatma, en çok trafik yapan cihazlar
- **Cihazlar:** üretici (MAC adresinden) ve kaba tür tahmini (telefon, konsol, TV, akıllı ev…),
  gizli/rastgele MAC uyarısı, hız sınırı (Mbit/s), cihaza ad verme, Wi-Fi'dan atma/engelleme, engel kaldırma
- **Ayarlar:** 2.4/5 GHz aç-kapa, sinyal gücü, Wi-Fi kapanma saatleri, TWT, misafir Wi-Fi
  (açarken ad, şifre ve süre seçilir: 4 saat, 1 gün, süresiz), DNS,
  UPnP, güvenlik duvarı, DMZ durumu, erişim kontrolü, port yönlendirme, zaman ve site kuralları
- **Modem sağlığı:** işlemci/bellek, süreçler, port hızları, yazılım sürümü, **çökme günlüğü**
  (panel açıkken modemin her kendiliğinden yeniden başlaması `veri/cokmeler.jsonl`'e yazılır)
  ve bu bilgisayarın son 24 saatteki bağlantı kopmaları
- **Değişiklik günlüğü:** panelden, Claude'dan (MCP) ya da gece yeniden başlatma görevinden yapılan
  her değişiklik `veri/degisiklikler.jsonl`'e yazılır: zaman, kaynak, işlem, değerler, sonuç
  (DNS'te önceki adres de). Dosya 1 MB'ı geçince son 2000 kayıt tutulur.

## MCP sunucusu (Claude için)

`mcp_server.py`, Claude'un modemi doğrudan yönetmesini sağlar. Bu klasördeki `.mcp.json`
dosyası sayesinde Claude Code bu klasörde açıldığında sunucuyu tanır (ilk seferde onay ister).

Giriş için panelde **"Bu bilgisayarda hatırla"** ile kaydedilmiş şifre kullanılır; şifre hiçbir
araç çıktısında görünmez.

| Tür | Araçlar |
|---|---|
| Okuma | `modem_durumu`, `cihazlari_listele`, `ayarlari_goster`, `modem_sagligi`, `hazir_ayarlari_listele`, `dns_durumu`, `degisiklik_gecmisi` |
| Yazma | `hazir_ayar_uygula`, `hiz_siniri_koy`, `hiz_sinirini_kaldir`, `cihaz_engelini_kaldir`, `cihaz_adini_degistir`, `dns_ayarla`, `dns_profili_uygula`, `upnp_ayarla`, `guvenlik_duvari_ayarla`, `misafir_agi_ayarla`, `wifi_gucu_ayarla`, `wifi_kapanma_zamani_ekle`, `wifi_kapanma_zamani_sil` |
| Riskli | `cihazi_engelle`, `wifi_bandi_ayarla`, `modemi_yeniden_baslat` |

Cihazlar isim, IP ya da MAC ile belirtilebilir (ör. "XBOX'ı 100 Mbit/s ile sınırla").

Sunucu, paketler kurulduktan sonra çalışır; önce `Calistir.bat`'ı bir kez açın.

Başka bir MCP istemcisine eklemek için (`C:/ModemPanel` yerine kendi klasörünüzü yazın):

```json
{ "command": "C:/ModemPanel/.venv/Scripts/python.exe", "args": ["C:/ModemPanel/mcp_server.py"] }
```

## Uyumluluk testi (sadece okuma)

`kontrol.bat` modeme giriş yapar ve her özelliği hiçbir ayarı değiştirmeden okur.
Ham cevaplar için (şifre alanları maskelenir) şu komutu çalıştırın:

```bat
kontrol.bat --ham
```

## Güvenlik

- Panel sadece `127.0.0.1` adresini dinler; her açılışta rastgele bir jeton üretilir,
  başka web siteleri panele istek gönderemez.
- Modem şifresi hiçbir dosyaya yazılmaz. "Hatırla" seçilirse Windows Kimlik Bilgisi
  Yöneticisi'nde (`ModemPanel` adıyla) saklanır; çıkışta silinebilir.
- Her yazma işlemi panelde onay ister. Tehlikeli kombinasyonlar reddedilir:
  - beyaz liste modunda erişim kontrolünü açmak,
  - PPPoE/statik IP/MAC klonlama bağlantılarında DNS değiştirmek.
- DNS değişikliği başarısız olursa otomatik geri alınır.
- Misafir Wi-Fi şifresi değişiklik günlüğüne yazılmaz.

## Gece otomatik yeniden başlatma (isteğe bağlı)

1. Panelde "Bu bilgisayarda hatırla" kutusunu işaretleyerek bir kez giriş yapın.
2. Komut İstemi'ni (cmd) proje klasöründe açıp çalıştırın (her gece 04:00, bilgisayar açıksa):

```bat
schtasks /Create /TN "ModemPanel Gece Yeniden Baslat" /SC DAILY /ST 04:00 /TR "\"%CD%\.venv\Scripts\python.exe\" \"%CD%\yeniden_baslat.py\""
```

Kaldırmak için:

```bat
schtasks /Delete /TN "ModemPanel Gece Yeniden Baslat" /F
```

## Bu modemde olmayanlar

Modemin kendi zamanlanmış yeniden başlatması, oyun hızlandırma, Wi-Fi kanal analizi ve
URL güvenliği uç noktaları bu modelde yok (404). Yeni port yönlendirme/zaman/site kuralı
eklemek için modemin kendi arayüzü kullanılır; panel mevcut kuralları açıp kapatır.

## Ayarlar

| Ortam değişkeni | Varsayılan | Açıklama |
|---|---|---|
| `MODEMPANEL_HOST` | `192.168.3.1` | Modemin adresi |
| `MODEMPANEL_PORT` | `80` | Modemin web portu |
| `MODEMPANEL_WEB_PORT` | `8765` | Panelin yerel portu |

## Dosyalar

- `server.py`: yerel web sunucusu
- `static/index.html`: panel arayüzü
- `modem_actions.py`: ortak işlem katmanı (panel + MCP), hazır ayarlar, çökme günlüğü
- `mcp_server.py`: MCP sunucusu; `.mcp.json`: Claude Code kaydı
- `modem.py`: bağlantı, şifre saklama, hata mesajları
- `kontrol.py`: uyumluluk testi; `yeniden_baslat.py`: komut satırından yeniden başlatma
- `huawei_client/`: modem API istemcisi (vmakeev/huawei_mesh_router, MIT)
- `uretici.py`: MAC'ten üretici ve tür tahmini; `ureticiler/oui.bin`: IEEE üretici tablosu (TelltaleDNS, MIT)
- `veri/`: çökme günlüğü, değişiklik günlüğü ve DNS yedeği (git'e eklenmez)

## Lisans

[MIT](LICENSE). Projeyle birlikte gelen üçüncü taraf parçalar kendi lisanslarını korur:

- `huawei_client/`: vmakeev/huawei_mesh_router, [MIT](huawei_client/LICENSE-huawei_mesh_router.md)
- `ureticiler/oui.bin`: TelltaleDNS, [MIT](ureticiler/LICENSE-telltaledns-MIT.txt)

HUAWEI, sahibinin tescilli markasıdır; burada sadece uyumlu cihazı belirtmek için kullanılır.
