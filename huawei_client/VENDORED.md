# Kaynak

Bu klasördeki kod şu projeden kopyalandı:

- Proje: https://github.com/vmakeev/huawei_mesh_router
- Sürüm: v0.9.3.2
- Commit: 440b6c776bbc8e4dbb8dc18d39f4111abe6a2b24
- Klasör: `custom_components/huawei_mesh_router/client/`
- Lisans: MIT (`LICENSE-huawei_mesh_router.md`)

## Yapılan değişiklikler

1. `crypto.py`: Giriş nonce'u `random.randbytes` yerine `secrets.token_bytes` ile üretiliyor (kriptografik olarak güvenli rastgele sayı).
2. `__init__.py` eklendi (klasörü paket yapmak için).

Kodun geri kalanı orijinaliyle aynı. Güncellemek için aynı klasörü yeni sürümden kopyalayıp yukarıdaki değişiklikleri tekrar uygulamak yeterli.
