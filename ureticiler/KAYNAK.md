# MAC üretici tablosu (`oui.bin`)

- **Kaynak:** [paimonsoror/telltaledns](https://github.com/paimonsoror/telltaledns) `presets/oui.bin`
  (commit `af49c8f9e1856997c54e8e6425491f8d60d7fc0c`), değiştirilmeden kopyalandı.
- **Lisans:** TelltaleDNS, Apache-2.0 veya MIT ikili lisanslıdır. Burada MIT seçildi:
  `LICENSE-telltaledns-MIT.txt`.
- **Verinin aslı:** IEEE Registration Authority'nin herkese açık MAC adres bloğu kayıtları
  (MA-L: 24 bit önekler, MA-M: 28 bit önekler). TelltaleDNS bu tabloyu 2026-10-09'da indirdiği
  CSV'lerden `presets/build-oui.py` ile üretti. Şirket adlarındaki "Inc.", "Co., Ltd." gibi ekler
  atılmış, adlar en çok 32 bayta kısaltılmıştır.

## Biçim (little-endian)

```
b"TTOUI1\0\0"
u32 üretici sayısı, u32 MA-M kayıt sayısı, u32 MA-L kayıt sayısı
üreticiler: her biri u8 uzunluk + UTF-8 (sıralı; sıra numarası = indeks)
MA-M: u32 önek (28 bit) + u16 üretici indeksi, öneke göre sıralı
MA-L: 3 bayt önek (big-endian) + u16 üretici indeksi, öneke göre sıralı
```

Okuyan kod: `uretici.py`.

## Güncelleme

IEEE sitesi otomatik indirmeleri engelleyebiliyor. Güncel tablo için TelltaleDNS'in son
`presets/oui.bin` dosyasını alıp buradakinin üzerine kopyalayın ve commit numarasını yukarıda
güncelleyin.
