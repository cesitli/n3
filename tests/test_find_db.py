"""Cumleyle arama uctan uca (Sozlesmeler 1.10): liste sohbette gelir, is acilmaz; kisi isterse ise cevirir."""
import json

import psycopg
import pytest

from tests.ekran import isler
from tests.test_flow_db import ADMIN, _guest, client, pytestmark  # noqa: F401


@pytest.fixture
def temiz():
    yield
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("DELETE FROM core.nodes WHERE kind = 'listing' AND attributes ->> 'topic' = ANY(%s)", ([x.ad.lower() for x in isler.aranabilir()],))


SOZ = "Zerdalik"     # yalniz bu dosyanin kayitlarinda gecer


async def _kur(cl):
    """Uyan iki kayit (ucuzu sonra yazilan), tutari asan, ozelligi baska olan."""
    x = isler.aranabilir()[0]
    a, b, *_ = x.secenek
    await _guest(cl)
    ids = await isler.yayindakiler(cl, [x.kayit(a, 480_000, f" {SOZ}"), x.kayit(a, 410_000, f" {SOZ}"), x.kayit(a, 560_000, f" {SOZ}"), x.kayit(b, 390_000, f" {SOZ}")])
    await _guest(cl)
    return x, ids


async def _yaz(cl, text, **kw):
    r = await cl.post("/v1/chat", json={"message": text, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def _liste(d):
    return next((b for b in (d["screen"] or {}).get("blocks", []) if b["type"] == "results"), None)


async def _isler(cl):
    return (await cl.get("/v1/jobs")).json()["jobs"]


async def test_liste_gelir_is_acilmaz(client, temiz):  # noqa: F811
    x, (pahali, ucuz, asiyor, baska) = await _kur(client)
    d = await _yaz(client, x.cumle(500_000, SOZ))
    b = _liste(d)
    assert d["intent_id"] is None and b and await _isler(client) == []
    assert [i["listing_id"] for i in b["items"]] == [ucuz, pahali]
    assert {i["listing_id"] for i in b["near"]} == {asiyor, baska} and all(i["why"] for i in b["near"])
    assert str(b["total"]) in d["reply"]


async def test_olcut_cikar_ve_sohbetle_daralt(client, temiz):  # noqa: F811
    x, (pahali, ucuz, asiyor, baska) = await _kur(client)
    b = _liste(await _yaz(client, x.cumle(500_000, SOZ)))
    tutar = next(c["key"] for c in b["chips"] if c["key"].startswith("b"))
    r = await client.post("/v1/search", json={"q": b["q"], "drop": [tutar]})
    assert r.status_code == 200, r.text
    assert {i["listing_id"] for i in _liste(r.json())["items"]} == {pahali, ucuz, asiyor}
    d = await _yaz(client, "420 bine kadar", after=b["q"], drop=b["drop"])
    assert [i["listing_id"] for i in _liste(d)["items"]] == [ucuz]
    d = await _yaz(client, f"{x.secenek[1]} olsun", after=b["q"], drop=b["drop"])
    assert [i["listing_id"] for i in _liste(d)["items"]] == [baska]
    assert await _isler(client) == []


async def test_virgullu_cumle_de_tek_aramadir(client, temiz):  # noqa: F811
    x, (pahali, ucuz, *_) = await _kur(client)
    b = _liste(await _yaz(client, f"{x.secenek[0]}, {SOZ} {x.ad}, 500.000 TL altı"))
    assert b and [i["listing_id"] for i in b["items"]] == [ucuz, pahali]
    d = await _yaz(client, b["start"], start=True)
    assert d["intent_id"] and not d["multi"]


async def test_dugme_is_baslatir(client, temiz):  # noqa: F811
    x, _ = await _kur(client)
    b = _liste(await _yaz(client, x.cumle(500_000, SOZ)))
    d = await _yaz(client, b["start"], start=True)
    assert d["intent_id"] and _liste(d) is None


async def test_uyan_yoksa_is_acilir_ve_soylenir(client, temiz):  # noqa: F811
    x = isler.aranabilir()[0]
    await _guest(client)
    d = await _yaz(client, x.cumle(500_000, SOZ))
    assert d["intent_id"] and _liste(d) is None and "uyan" in (d["notice"] or "")


async def test_yapacagini_soyleyene_urun_listesi_cikmaz(client, temiz):  # noqa: F811
    """"Tıraş olacağım" yazana, aciklamasinda "olacağım" gecen urunler dizilmez; ayni adi arayana dizilir."""
    x = isler.aranabilir()[0]
    k = x.kayit(x.secenek[0], 480_000, f" {SOZ}")
    k["attributes"] |= {"text": "Çok mutlu olacağım", "order": {"items": [{"name": SOZ, "price_try": 480_000, "stock": 3}]}}
    await _guest(client)
    lid, = await isler.yayindakiler(client, [k])
    await _guest(client)
    b = _liste(await _yaz(client, f"{SOZ} {x.ad} 500 bine kadar"))
    assert b and [i["listing_id"] for i in b["items"]] == [lid]
    d = await _yaz(client, "bunu da olacağım", after=b["q"], drop=b["drop"])
    assert _liste(d) is None
    d = await _yaz(client, f"{SOZ} olacağım")
    assert _liste(d) is None, d


async def test_yayinda_olmayan_ve_gizli_kayit_gelmez(client, temiz):  # noqa: F811
    x, ids = await _kur(client)
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.nodes SET status = 'archived' WHERE id = %s", (ids[0],))
        c.execute("UPDATE core.nodes SET attributes = attributes || '{\"unlisted\": true}' WHERE id = %s", (ids[1],))
        c.execute("UPDATE core.nodes SET attributes = attributes || '{\"expires_at\": \"2020-01-01T00:00:00Z\"}' WHERE id = %s", (ids[2],))
    b = _liste(await _yaz(client, x.cumle(500_000, SOZ)))
    assert not b or not {i["listing_id"] for i in [*b["items"], *b["near"]]} & set(ids[:3])


async def test_suren_isin_onerileri_olcutlere_gore(client, temiz):  # noqa: F811
    x, (pahali, ucuz, asiyor, baska) = await _kur(client)
    iid = (await _yaz(client, f"{x.secenek[0]} {x.ad} almak istiyorum 500000 e kadar", start=True))["intent_id"]
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.intents SET constraints = constraints || jsonb_build_object('matrix', jsonb_build_object('object', %s::text)) WHERE id = %s",
                  (x.ad.lower(), iid))
    from app.agent import match
    from app.db.pool import owner_tx
    with psycopg.connect(ADMIN) as c:
        sahip = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (iid,)).fetchone()[0]
    async with owner_tx(sahip) as conn:
        found = await match.suggestions(conn, sahip, await match._intent(conn, sahip, iid), limit=6)
    sira = [f["listing_id"] for f in found if f["listing_id"] in (pahali, ucuz, asiyor, baska)]
    assert set(sira[:2]) == {pahali, ucuz} and set(sira) == {pahali, ucuz, asiyor, baska}


async def test_cok_kayitta_tutar_yer_ve_sira_butun_kayitlara_uygulanir(client, temiz, monkeypatch):  # noqa: F811
    """123: aday sayisi sinirli olsa da en ucuz, tutara uyan ve istenen yerdeki eski kayitlar listeden dusmez."""
    from app.agent import find
    x, ids = await _kur(client)
    monkeypatch.setattr(find, "POOL", 5)
    monkeypatch.setattr(find, "NEAR_POOL", 5)
    with psycopg.connect(ADMIN, autocommit=True) as c:      # hepsi daha yeni, daha pahali ve baska ilde
        kopya = """INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes, created_at)
                   SELECT owner_id, kind, name || ' ' || g, visibility, status, source, attributes || jsonb_build_object('area', '{"city": "Ankara", "district": "Çankaya"}'::jsonb,
                          'fields', jsonb_build_array(attributes #> '{fields,0}', jsonb_build_object('label', attributes #>> '{fields,1,label}', 'value', '9' || g || '.000 TL'))),
                          now() + interval '1 minute' FROM core.nodes, generate_series(10, 49) g WHERE id = %s"""
        c.execute(kopya, (ids[0],))
    bul = lambda q: client.post("/v1/search", json={"q": q, "drop": []})  # noqa: E731
    ad = f"sadece {x.on}{x.secenek[0]} {SOZ} {x.ad}"
    pahali, ucuz, asiyor, _ = ids
    b = _liste((await bul(f"{ad} 500000 e kadar")).json())
    assert [i["listing_id"] for i in b["items"]] == [ucuz, pahali]
    b = _liste((await bul(f"en ucuz {ad}")).json())
    assert [i["listing_id"] for i in b["items"]][:3] == [ucuz, pahali, asiyor] and b["more"]
    b = _liste((await bul(f"Samsun {ad}")).json())
    assert {i["listing_id"] for i in b["items"]} == {ucuz, pahali, asiyor}


def test_tutar_yalniz_tek_ve_belliyse_okunur():
    """core.listing_price: urunun yazili tutari, yoksa kayittaki tek TL degeri; aralik ve birden cok tutar belirsizdir."""
    alan = lambda *v: {"fields": [{"label": f"a{i}", "value": x} for i, x in enumerate(v)]}  # noqa: E731
    for a, beklenen in ((alan("480.000 TL"), 480000), (alan("1.250,50 TL"), 1250.5), (alan("450 TL / saat", "Mavi"), 450), (alan("100 - 200 TL"), None),
                        (alan("5 TL", "6 TL"), None), (alan("2,5 milyon TL"), None), (alan("Mavi"), None), ({}, None),
                        ({"product": {"price": {"amount": 145}}, **alan("9 TL", "8 TL")}, 145), ({"product": {"price": {"amount": None}}, **alan("9 TL")}, 9)):
        with psycopg.connect(ADMIN) as c:
            got = c.execute("SELECT core.listing_price(%s::jsonb)", (json.dumps(a),)).fetchone()[0]
        assert (None if got is None else float(got)) == beklenen, a


async def test_adaylari_bulan_islev_yalniz_aciktaki_kaydi_verir(client, temiz):  # noqa: F811
    """119: dizin satir guvenligi altinda da kullanilir; kapali ya da suresi gecmis kaydin kimligi donmez, cok kayitli hesap
    otekini adaylardan dusurmez."""
    x, ids = await _kur(client)
    with psycopg.connect(ADMIN) as c:
        bul = lambda n=600: [str(r[0]) for r in c.execute("SELECT core.listing_find('zerdalik'::tsquery, NULL, %s)", (n,)).fetchall()]  # noqa: E731
        assert set(bul()) == set(ids) and len(bul(2)) == 2
        c.execute("UPDATE core.nodes SET visibility = 'private' WHERE id = %s", (ids[0],))
        c.execute("UPDATE core.nodes SET attributes = attributes || '{\"unlisted\": true}' WHERE id = %s", (ids[1],))
        c.execute("UPDATE core.nodes SET attributes = attributes || '{\"expires_at\": \"2020-01-01T00:00:00Z\"}' WHERE id = %s", (ids[2],))
        assert bul() == [ids[3]]
        # Baska bir hesabin 250 yeni kaydi: ilk 200'unden sonra bu hesabin eski kaydi gelir
        oteki = c.execute("INSERT INTO core.nodes (kind, name) VALUES ('person', 'Çok ürünlü') RETURNING id").fetchone()[0]
        c.execute("UPDATE core.nodes SET owner_id = id WHERE id = %s", (oteki,))
        c.execute("""INSERT INTO core.nodes (owner_id, kind, name, visibility, status, attributes, created_at)
                     SELECT %s, kind, name || ' ' || g, visibility, status, attributes, now() + interval '1 minute' FROM core.nodes, generate_series(1, 250) g WHERE id = %s""", (oteki, ids[3]))
        assert bul().index(ids[3]) == 200
        c.rollback()


async def test_baska_ildeki_kayit_yerindeki_isletmeleri_kapatmaz(client):  # noqa: F811
    """"Samsun İlkadım boyacı var mı?": yalniz baska ilde yayinda kayit varsa oralar dizilmez, sorulan yerin rehberi gelir."""
    tur = isler.rehber_turu()
    lid = isler.yayinda("Uzak Usta", tur, "Van", "Edremit")
    isler.isletme_ekle("Samsun", "İlkadım", "Yakın Usta", "+903620000078", "Deneme Sk. 2")
    try:
        await _guest(client)
        d = await _yaz(client, f"Samsun İlkadım {tur.label} var mı?")
        assert any(b["type"] == "guide" for b in (d["screen"] or {}).get("blocks", [])), json.dumps(d, ensure_ascii=False)[:1500]
        rehber = next(b for b in d["screen"]["blocks"] if b["type"] == "guide")
        assert "Yakın Usta" in {i["name"] for i in rehber["items"]} and d["intent_id"] is None
        b = _liste(await _yaz(client, f"Van Edremit {tur.label} var mı?"))          # kendi ilinde yine bulunur
        assert b and lid in {i["listing_id"] for i in b["items"]}
    finally:
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute("DELETE FROM core.nodes WHERE id = %s", (lid,))
