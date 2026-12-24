"""Yerel isletme rehberi (acik veri: Overture Maps Places).

- `tr`     : Turkce harf katlama, il plaka tablosu, il/ilce adlarinin duzgun yazimi.
- `trades` : is turu (boyaci, tesisatci, ...) <-> Overture kategori eslemesi.
- `search` : talebe gore il/ilce + is turu ile yerel isletme arama (yalniz okur).
- `etl`    : Overture satirlarini okuma ve temizleme.
- `load`   : rehberi dosyasiz yukleme; her gece yeni surum var mi diye bakar (cron).
- `areas`  : tum il / ilce / mahalle listesi ve "Konumumu bul" (data/tr_areas.json.gz, `areas_etl` uretir).
"""
