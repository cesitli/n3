"""Deneme tedarikcisi: katalog gorevini (app/supply/worker.py) dosyasi ve resimleri hazir bir tedarikciyle calistirir.
Ekran denemelerinde sunucu ayri surectir ve ag yoktur; siradaki katalog bu surecle okunur."""
import asyncio
import io
import os
import subprocess
import sys
import time

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from tests.ekran.conftest import ADMIN, PW, ROOT

DOSYA = "<Urunler>" + "".join(f"""<Urun><StokKodu>K{i}</StokKodu><UrunAdi>{ad}</UrunAdi><Kategori>{cat}</Kategori><AlisFiyati>{alis},90</AlisFiyati>
  <ParaBirimi>TL</ParaBirimi><Stok>{stok}</Stok><Resim1>https://bayi.ornek-tedarik.com/{i}.png</Resim1></Urun>""" for i, (ad, cat, alis, stok) in enumerate([
    ("Pamuklu basic tişört", "Giyim &gt; Tişört", 129, 40), ("Keten yazlık gömlek", "Giyim &gt; Gömlek", 249, 25), ("Cam saklama kabı üçlü set", "Mutfak &gt; Saklama Kapları", 89, 60),
    ("Kablosuz mini el süpürgesi", "Elektronik &gt; Ev Aletleri", 399, 12), ("Çelik termos 500 ml", "Mutfak &gt; Termos", 179, 1)])) + "</Urunler>"
# Buyuk tedarikci: 120 kategori, uc ana baslik
COK = "<Urunler>" + "".join(f"""<Urun><StokKodu>C{i}</StokKodu><UrunAdi>Deneme ürünü {i}</UrunAdi><Kategori>{ana} &gt;&gt;&gt; Çeşitli ürünler ve aksesuarları &gt;&gt;&gt; {ana} çeşidi {i % 120}</Kategori>
  <AlisFiyati>{50 + i}</AlisFiyati><ParaBirimi>TL</ParaBirimi><Stok>9</Stok><Resim1>https://bayi.ornek-tedarik.com/{i}.png</Resim1></Urun>""" for i in range(240) for ana in [("Mutfak", "Bahçe", "Oyuncak")[i % 3]]) + "</Urunler>"

# Ikinci tedarikci: iki urunu birincide de var (barkodu yok, adi ve resmi ayni)
OTEKI = "<Urunler>" + "".join(f"""<Urun><StokKodu>T{i}</StokKodu><UrunAdi>{ad}</UrunAdi><Kategori>Yeni sezon</Kategori><AlisFiyati>{alis}</AlisFiyati>
  <ParaBirimi>TL</ParaBirimi><Stok>15</Stok><Resim1>https://oteki-toptan.com/{i}.png</Resim1></Urun>""" for i, (ad, alis) in enumerate([
    ("Basic pamuklu tişört", 99), ("Keten yazlık gömlek", 229), ("Bambu kesme tahtası", 75)])) + "</Urunler>"


def oku(iid: str, cok: bool = False) -> None:
    """Sunucunun kendi denemesi (ag yok) bitince katalogun sirasini one alir ve gorevi calistirir."""
    p = conninfo_to_dict(ADMIN)
    host = p.get("host") or "127.0.0.1"
    db = make_conninfo(host="127.0.0.1" if host.startswith("/") else host, port=p.get("port") or "5432", dbname=p["dbname"], password=PW, user="n3_api")
    with psycopg.connect(ADMIN, autocommit=True) as c:
        for _ in range(100):
            if c.execute("SELECT 1 FROM core.supply_feeds WHERE intent_id = %s AND locked_at IS NULL AND due_at > now()", (iid,)).fetchone():
                time.sleep(0.5)            # sunucu bir kez daha bakip birakir
                c.execute("UPDATE core.supply_feeds SET due_at = now() - interval '1 second' WHERE intent_id = %s", (iid,))
                break
            time.sleep(0.1)
        else:
            raise AssertionError("sunucu katalogu birakmadi")
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("N3_")}, "N3_DATABASE_URL": db, "N3_HMAC_KEY": "t" * 64, "N3_LLM_PROVIDER": "fake", "TED_COK": "1" if cok else ""}
    subprocess.run([sys.executable, "-m", "tests.ekran.tedarikci"], cwd=ROOT, env=env, check=True, timeout=60)


async def _main() -> None:
    from PIL import Image, ImageDraw

    from app.supply import feed, send, worker

    async def fetch(url, limit=feed.MAX_FILE, timeout=90.0):
        if not url.endswith(".png"):
            return (OTEKI if "oteki-toptan" in url else COK if os.environ.get("TED_COK") else DOSYA).encode()
        b = io.BytesIO()
        n = int(url[-5]) % 5
        im = Image.new("RGB", (900, 900), ["#b9d4e8", "#e8d9b9", "#c9e8b9", "#d5c4ee", "#eec4c4"][n])
        for k in range(7):                     # duz zemin karsilastirilamaz: her urunun kendi deseni var
            ImageDraw.Draw(im).ellipse([(k * (131 + 40 * n)) % 800, (k * (211 + 30 * n)) % 800, (k * (131 + 40 * n)) % 800 + 170, (k * (211 + 30 * n)) % 800 + 170], fill="#4a5568")
        im.save(b, "PNG")
        return b.getvalue()
    async def bos(*_):                        # iletim sunucunun taklit hizmetiyle denenir (sunucu.py)
        return 0
    feed.fetch, send.run = fetch, bos
    await worker.main()


if __name__ == "__main__":
    assert os.environ.get("N3_LLM_PROVIDER") == "fake"
    asyncio.run(_main())
