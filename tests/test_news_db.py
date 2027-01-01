"""Haberler (app/news.py): karsi tarafin yaptigi ve suresi gelen her is iki tarafa da bir kez soylenir.
Calistirma: test_flow_db.py ile ayni (N3_TEST_ADMIN_URL)."""
import re
from pathlib import Path

import psycopg
import pytest

from app import news
from tests.test_booking_db import _as, _new_guest
from tests.test_booking_tools_db import _body, _free, _page
from tests.test_flow_db import ADMIN, client  # noqa: F401  (fixture)
from tests.test_rooms_db import _esnaf, _job

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


def _sql(q: str, args: tuple = ()) -> None:
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(q, args)


async def _haber(cl, kim) -> list[dict]:
    await _as(cl, kim)
    r = await cl.get("/v1/haberler")
    assert r.status_code == 200, r.text
    return r.json()["news"]


async def _gordum(cl, kim) -> None:
    for x in await _haber(cl, kim):
        assert (await cl.post("/v1/haberler/seen", json={"key": x["key"], "stamp": x["stamp"]})).status_code == 200
    assert await _haber(cl, kim) == []


async def test_randevunun_her_adimi_karsi_tarafa_haber_olur(client):  # noqa: F811
    cl = client
    isletme, _, lid = await _page(cl)
    musteri = await _new_guest(cl)
    gun, saat = await _free(cl, lid)
    await _gordum(cl, isletme)
    await _as(cl, musteri)
    bid = (await cl.post(f"/v1/listings/{lid}/book", json=_body(gun, saat[0]))).json()["booking_id"]
    assert await _haber(cl, musteri) == []                          # kendi istegi haber degildir
    (x,) = await _haber(cl, isletme)
    assert saat[0] in x["say"] and "Onayını bekliyor" in x["say"] and x["href"] == f"/takvim?sayfa={lid}&gun={gun}"

    assert (await cl.post(f"/v1/bookings/{bid}/decide", json={"accept": True})).status_code == 200
    assert await _haber(cl, isletme) == []                          # cevapladi: istek artik beklemiyor
    (x,) = await _haber(cl, musteri)
    assert "onayladı" in x["say"] and saat[0] in x["say"] and x["href"].startswith("/panelim")
    await _gordum(cl, musteri)

    await _as(cl, isletme)
    assert (await cl.post(f"/v1/bookings/{bid}/move", json={"day": gun, "time": saat[4]})).status_code == 200
    (x,) = await _haber(cl, musteri)                                # gorulen kayitta yeni bir sey olunca yeniden soylenir
    assert "değiştirdi" in x["say"] and saat[4] in x["say"]

    assert (await cl.post(f"/v1/bookings/{bid}/cancel", json={})).status_code == 200
    assert await _haber(cl, musteri) == []                          # iptal eden kendisi; eski "saat degisti" de dusmus olur
    (x,) = await _haber(cl, isletme)
    assert "iptal etti" in x["say"]


async def test_yaklasan_ve_cevapsiz_randevu_hatirlatilir(client):  # noqa: F811
    cl = client
    isletme, _, lid = await _page(cl)
    musteri = await _new_guest(cl)
    gun, saat = await _free(cl, lid)
    bid = (await cl.post(f"/v1/listings/{lid}/book", json=_body(gun, saat[0]))).json()["booking_id"]
    await _gordum(cl, isletme)
    _sql("UPDATE core.bookings SET hold_until = now() + interval '90 minutes' WHERE id = %s", (bid,))
    (x,) = await _haber(cl, isletme)                                # gordu ama cevaplamadi: sure dolmadan bir kez daha
    assert "hâlâ cevabını bekliyor" in x["say"]
    _sql("UPDATE core.bookings SET hold_until = now() - interval '1 minute' WHERE id = %s", (bid,))
    assert "zamanında cevap vermedi" in (await _haber(cl, musteri))[0]["say"] and "istek düştü" in (await _haber(cl, isletme))[0]["say"]

    _sql("UPDATE core.bookings SET status = 'confirmed', starts_at = now() + interval '20 hours', ends_at = now() + interval '21 hours' WHERE id = %s", (bid,))
    (x,) = await _haber(cl, musteri)
    assert "randevun var" in x["say"] and (await _haber(cl, isletme))[0]["href"].startswith("/takvim")
    await _gordum(cl, musteri)
    _sql("UPDATE core.bookings SET starts_at = now() + interval '1 hour', ends_at = now() + interval '2 hours' WHERE id = %s", (bid,))
    assert len(await _haber(cl, musteri)) == 1                      # iki saat kala bir kez daha
    _sql("UPDATE core.bookings SET status = 'cancelled' WHERE id = %s", (bid,))
    assert await _haber(cl, musteri) == []                          # iptal edilen randevu hatirlatilmaz


async def test_konusma_ve_kurum_karari_haber_olur_baskasina_gorunmez(client):  # noqa: F811
    cl = client
    isletme, _, lid = await _page(cl)
    musteri = await _new_guest(cl)
    gun, saat = await _free(cl, lid)
    bid = (await cl.post(f"/v1/listings/{lid}/book", json=_body(gun, saat[0]))).json()["booking_id"]
    await _as(cl, isletme)
    await cl.post(f"/v1/bookings/{bid}/decide", json={"accept": True})
    await _gordum(cl, isletme)
    await _gordum(cl, musteri)
    r = await cl.post(f"/v1/talks/booking/{bid}/messages", json={"text": "Park yeri var mı?"})
    assert r.status_code == 200, r.text
    (x,) = await _haber(cl, isletme)
    assert "Park yeri var mı?" in x["say"] and x["href"] == f"/panelim?konusma=booking-{bid}"
    assert await _haber(cl, musteri) == []
    assert await _haber(cl, await _new_guest(cl)) == []             # ucuncu kisi hicbirini gormez

    await cl.get("/v1/haberler")
    _sql("""INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
            SELECT owner_id, 'system', 'app', 'internal', 'seller_rejected', '{"reason": "Vergi numarası okunmuyor"}' FROM core.nodes WHERE id = %s""", (lid,))
    assert any("Gerekçe: Vergi numarası okunmuyor." in x["say"] for x in await _haber(cl, isletme))


async def test_teklif_ve_isteki_mesaj_haber_olur_okununca_duser(client):  # noqa: F811
    cl = client
    ben = await _new_guest(cl)
    iid, (token,) = await _job(cl)
    assert await _haber(cl, ben) == []
    async with _esnaf(cl) as esnaf:
        v = (await esnaf.get(f"/q/{token}")).json()
        r = await esnaf.post(f"/q/{token}", json={"card_id": v["card"]["card_id"], "answers": {"price": {"value": 1250}, "when": {"value": "today"}}})
        assert r.status_code == 200, r.text
        (x,) = await _haber(cl, ben)
        assert x["say"] == "Ahmet Usta teklif verdi: 1.250 TL." and x["href"] == f"/is/{iid}"
        await _gordum(cl, ben)
        for t in ("Parça dahil", "Yarın gelebilirim"):
            assert (await esnaf.post(f"/q/{token}/messages", json={"text": t})).status_code == 200
    (x,) = await _haber(cl, ben)
    assert "2 mesaj" in x["say"] and "Yarın gelebilirim" in x["say"]      # her mesaj ayri haber olmaz
    oda = (await cl.get(f"/v1/jobs/{iid}/rooms")).json()["rooms"][0]["room"]
    await cl.get(f"/v1/jobs/{iid}/rooms/{oda}")
    assert await _haber(cl, ben) == []


async def test_siparis_ilan_suresi_ekip_ve_defter(client, caplog):  # noqa: F811
    """Kaydin kendisinden okunan haberler: cevap bekleyen siparis, biten sayfa, izin, aranacak musteri."""
    cl = client
    isletme, jid, lid = await _page(cl)
    musteri = await _new_guest(cl)
    await cl.get("/v1/jobs")
    with psycopg.connect(ADMIN, autocommit=True) as c:
        sahip = c.execute("SELECT owner_id FROM core.nodes WHERE id = %s", (lid,)).fetchone()[0]
        alici = c.execute("SELECT owner_id FROM core.events WHERE kind = 'guest_started' ORDER BY created_at DESC LIMIT 1").fetchone()
        alici = alici[0] if alici else c.execute("SELECT id FROM core.nodes WHERE kind = 'person' AND id <> %s ORDER BY created_at DESC LIMIT 1", (sahip,)).fetchone()[0]
        oid = c.execute("""INSERT INTO core.shop_orders (owner_id, listing_id, customer_id, items, delivery, hold_until, contact)
                           VALUES (%s, %s, %s, '[{"name": "Şampuan", "qty": 2, "price_try": 90}]', '{"kind": "pickup"}', now() + interval '1 hour', '{"name": "Zeynep"}') RETURNING id""",
                        (sahip, lid, alici)).fetchone()[0]
        c.execute("UPDATE core.nodes SET attributes = attributes || jsonb_build_object('expires_at', now() + interval '30 hours') WHERE id = %s", (lid,))
        c.execute("""INSERT INTO core.staff_leaves (owner_id, listing_id, resource_key, starts_on, ends_on, kind) VALUES (%s, %s, 'a', current_date + 1, current_date + 2, 'annual')""", (sahip, lid))
        c.execute("INSERT INTO core.customer_notes (owner_id, customer_id, follow_up) VALUES (%s, %s, current_date)", (sahip, alici))
        say = {x["key"].split(":")[0]: x for x in await _haber(cl, isletme)}
        assert "Zeynep" in say["order"]["say"] and "Şampuan, 2 adet" in say["order"]["say"]
        assert "yayından kalkacak" in say["ends"]["say"] and say["ends"]["href"] == f"/is/{jid}"
        assert say["leave"]["href"] == "/izinler" and "1 müşteri" in say["follow"]["say"]
        c.execute("UPDATE core.shop_orders SET hold_until = now() - interval '1 minute' WHERE id = %s", (oid,))
        assert ["zamanında cevap vermedi" in x["say"] for x in await _haber(cl, musteri)] == [True]
        c.execute("UPDATE core.shop_orders SET status = 'accepted' WHERE id = %s", (oid,))
        assert not [x for x in await _haber(cl, musteri) if x["key"].startswith("order:")]
    assert not [r for r in caplog.records if r.name == "n3.news"]          # hicbir bolum hata vermedi


async def test_haberin_yanlis_adresi_ve_bozuk_isareti(client):  # noqa: F811
    await _new_guest(client)
    assert (await client.post("/v1/haberler/seen", json={"key": "bid:yok", "stamp": "won"})).status_code == 422
    assert (await client.post("/v1/haberler/seen", json={"key": "<b>", "stamp": "x"})).status_code == 422


def test_yazilan_her_olay_ya_haberdir_ya_neden_olmadigi_yazar():
    """Gocle yeni bir olay eklenince burada yakalanir: haber mi, baska yerde mi soyleniyor, yoksa kisinin kendi isi mi."""
    b, found = news.book(), set()
    for f in Path("db/migrations").glob("*.sql"):
        for m in re.finditer(r"INSERT INTO core\.events\b.*?;", f.read_text(encoding="utf-8"), re.S):
            found |= {k for k in re.findall(r"'([a-z]+_[a-z_]+)'", re.sub(r"jsonb_build_object\((?:[^()]|\([^()]*\))*\)", "", m.group(0))) if not k.endswith("_")}
    for f in Path("db/migrations").glob("*.sql"):
        found |= set(re.findall(r"order_tell\([^;']*'([a-z_]+)'", f.read_text(encoding="utf-8")))
    known = set(b["events"]) | set(b["elsewhere"]) | set(b["quiet"])
    found -= {"magic_link", "ref_kind"}      # kanal ve alan adi
    assert {"booking_cancelled", "order_shipped", "plan_vote"} <= found      # tarama calisiyor
    assert sorted(found - known) == [], "db/seed/news.json: events, elsewhere ya da quiet listesine yaz"


def test_cumleler_kurulur():
    """Her cumle, olayin alanlariyla kurulabilir; gereksiz bosluk ya da doldurulmamis yer kalmaz."""
    x = {k: "x" for k in ("who", "when", "what", "text", "price", "step_label", "name", "reason", "amount", "rating")}
    for kind, spec in news.book()["events"].items():
        for r in spec["say"]:
            assert "{" not in r["say"].format_map({**x, "n": 2}), kind
        assert "{" not in (spec.get("many") or "").format_map({**x, "n": 2})
