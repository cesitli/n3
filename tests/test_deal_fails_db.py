"""Anlasan iki taraftan biri "olmadi" der, otekine sorulur (148): dogruysa is o sebeple kapanir, degilse surer; kusuru olmayanin
kaydina bir sey gecmez, cevap vermeyenin sozu kabul edilmis sayilir."""
from uuid import UUID

import pytest

from app.agent import bidding, jobs
from app.rooms import RoomError, work
from tests.test_bidding_db import _bitir, _kisi, _kredi, _ol, _teklif, _ucret, _ver, _yayinda, _yukle, NO, c  # noqa: F401
from tests.test_deal_talk_db import _cevap, _gec, _haber, _kazandi, _oner, _yaz
from tests.test_flow_db import ADMIN

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


async def _olmadi(c, kim, oda, neden):
    await _ol(c, kim)
    return (await work.fail(c, kim, oda, work.FailIn(why=neden)))["room"]["deal"]


async def _kayit(c, lid) -> tuple | None:
    await c.execute("RESET ROLE")
    r = await (await c.execute("SELECT by, how, fault FROM core.bid_walks WHERE listing_id = %s", (lid,))).fetchone()
    return tuple(r.values()) if r else None


async def _konusan(c, best="low"):
    x = await _kazandi(c, best)
    await _yaz(c, x[0], x[5], "Merhaba")
    await _yaz(c, x[3], x[5], "Merhaba")
    return x


@pytest.mark.parametrize("soyleyen", ["sahip", "kazanan"])
async def test_dogrulanan_kusur_yalniz_kusurlunun_kaydina_gecer(c, soyleyen):  # noqa: F811
    sahip, iid, lid, ayse, mehmet, oda = await _konusan(c)
    kim, oteki = (sahip, ayse) if soyleyen == "sahip" else (ayse, sahip)
    d = await _olmadi(c, kim, oda, "no_show")
    assert d["offer"]["mine"] and not d["fails"]
    assert any("Gelmedi" in h and "Doğru mu" in h for h in await _haber(c, oteki)) and not any("Gelmedi" in h for h in await _haber(c, kim))
    await _cevap(c, oteki, oda)
    assert await _kayit(c, lid) == (("bidder", "yes", "provider") if soyleyen == "sahip" else ("none", "yes", "requester"))
    await _ol(c, sahip)
    v = await bidding.view(c, lid)
    assert v["status"] == "dropped" and v["next_left"] == 1 and "quit" not in v                  # siradakine sorulabilir
    for kim in (sahip, ayse):
        await _ol(c, kim)
        assert any(i["text"].startswith("İş kapandı: “Gelmedi”") for i in (await work.view(c, "deal", oda))["room"]["items"])    # konusma ve sonucu ikisinde de durur
    # sonraki ilaninda teklif verenler gorur: yalniz kusurlu ilan sahibininkini
    await c.execute("RESET ROLE")
    yeni = await (await c.execute("""INSERT INTO core.nodes (owner_id, kind, name, visibility, status) VALUES (%s, 'listing', 'Yeni', 'public', 'active') RETURNING id""", (sahip,))).fetchone()
    await c.execute("INSERT INTO core.biddings SELECT (jsonb_populate_record(b, jsonb_build_object('listing_id', %s::text, 'status', 'open', 'winner_bid', NULL, 'lapsed', NULL))).* FROM core.biddings b WHERE listing_id = %s", (yeni["id"], lid))
    say = (await (await c.execute("SELECT core.bid_quits(%s) AS v", (yeni["id"],))).fetchone())["v"]
    assert say.get("owner_failed") == (1 if soyleyen == "kazanan" else None)


async def test_kosulda_anlasamamak_kimsenin_kaydina_gecmez(c):  # noqa: F811
    sahip, iid, lid, ayse, mehmet, oda = await _konusan(c)
    await _olmadi(c, ayse, oda, "no_deal")
    await _cevap(c, sahip, oda)
    assert await _kayit(c, lid) == ("none", "yes", None)
    for kim in (sahip, ayse):
        assert any("Kimsenin kaydına geçmedi" in h for h in await _haber(c, kim)) or kim == sahip
    await _ol(c, sahip)
    await bidding.next_ask(c, sahip, lid, True, verified=True)
    await _ol(c, mehmet)
    v = await bidding.offer_answer(c, mehmet, lid, True, verified=True)
    assert "fail" not in v and v["status"] == "won"
    await _ol(c, ayse)
    assert "Koşulda anlaşamadık" in (await bidding.public(c, lid))["line"]                       # is baskasina gecse de kendi sonucu durur


async def test_sozler_celisirse_is_surer_ya_da_anlasmazlikla_kapanir(c):  # noqa: F811
    sahip, iid, lid, ayse, _, oda = await _konusan(c)
    with pytest.raises(RoomError):
        await _ol(c, sahip)
        await work.part(c, sahip, oda)                                                            # celiski yokken kapatilamaz
    await _olmadi(c, sahip, oda, "no_show")
    d = await _cevap(c, ayse, oda, False)
    assert d["split"] and "çelişti" in d["say"] and d["step"]
    await _ol(c, ayse)
    await work.part(c, ayse, oda)
    assert await _kayit(c, lid) == ("none", "split", None)
    await _ol(c, sahip)
    assert (await bidding.view(c, lid))["fail"]["how"] == "split"
    assert any("çelişti" in h for h in await _haber(c, sahip))


async def test_yeni_gun_sozun_yerine_gecer_ve_gun_gelmeden_gelmedi_denmez(c):  # noqa: F811
    from datetime import datetime, timedelta, timezone

    sahip, iid, lid, ayse, _, oda = await _konusan(c)
    await _olmadi(c, sahip, oda, "no_show")
    await _gec(c, lid, 0.1)
    d = await _oner(c, ayse, oda, day=(datetime.now(timezone.utc) + timedelta(days=2)).isoformat())
    assert d["offer"]["lines"] and "claim" not in d["offer"]
    d = await _cevap(c, sahip, oda)
    assert {f["id"] for f in d["fails"]} == {"no_deal", "hindered"}
    with pytest.raises(RoomError):
        await _olmadi(c, sahip, oda, "no_show")


@pytest.mark.parametrize("yazdi", [False, True])
async def test_cevap_vermeyenin_sozu_kabul_sayilir_yazan_suclanmaz(c, yazdi):  # noqa: F811
    sahip, iid, lid, ayse, _, oda = await _konusan(c)
    await _olmadi(c, sahip, oda, "not_done")
    await _gec(c, lid, 0.1)
    if yazdi:
        await _yaz(c, ayse, oda, "Yarın getireceğim")
    await _gec(c, lid, 1.1)
    assert any("Doğru mu" in h for h in await _haber(c, ayse)) and await _kayit(c, lid) is None
    await _gec(c, lid, 2.1)
    assert await _kayit(c, lid) == (("none", "open", None) if yazdi else ("owner", "silent", "provider"))
    await _ol(c, ayse)
    v = await bidding.view(c, lid)
    assert v["status"] == "dropped" and bool(v.get("can_deny")) is not yazdi                      # 3 gun icinde itiraz edebilir


async def test_sebepler_taraflara_gore_ve_listede_olmayan_gecmez(c):  # noqa: F811
    sahip, _, _, ayse, _, oda = await _konusan(c, "high")
    for kim, var, yok in ((sahip, "unpaid", "not_given"), (ayse, "not_given", "unpaid")):
        await _ol(c, kim)
        d = (await work.view(c, "deal", oda))["room"]["deal"]
        ids = {f["id"] for f in d["fails"]}
        assert var in ids and yok not in ids
        with pytest.raises(RoomError):
            await _olmadi(c, kim, oda, yok)


@pytest.mark.parametrize("son,doner", [("no_deal", "hic"), ("sahip_kusurlu", "kazanan"), ("celisti", "kazanan"), ("vazgecti", "kazanan"), ("yazmadan_vazgecti", "hepsi")])
async def test_hizmeti_alan_kaybedenin_ucreti_sistemde_kalir(c, son, doner):  # noqa: F811
    """Ilan sahibi yazdiysa teklif iletilmis, sonuc gorulmustur: yalniz kazananin ucreti doner. Kusursuz kapanista hicbiri donmez."""
    sahip, iid, lid, _ = await _yayinda(c, best="low")
    ayse, mehmet = await _kisi(c, NO["ayse"]), await _kisi(c, NO["mehmet"])
    await _ucret(c)
    for o, kim, tutar in ((mehmet, "mehmet", 9_500), (ayse, "ayse", 9_000)):
        await _yukle(c, o, 1000)
        await _teklif(c, o, lid, tutar, kim, fee_kurus=200)
    await _bitir(c, lid)
    await _ol(c, sahip)
    oda = UUID((await bidding.view(c, lid))["talk"]["ref"])
    if son != "yazmadan_vazgecti":
        await _yaz(c, sahip, oda, "Merhaba")
        await _yaz(c, ayse, oda, "Merhaba")
    if son.endswith("vazgecti"):
        await _ol(c, sahip)
        await jobs.close_job(c, sahip, iid)
    else:
        await _olmadi(c, ayse, oda, "no_deal" if son == "no_deal" else "no_show")
        await _cevap(c, sahip, oda, son != "celisti")
        if son == "celisti":
            await _ol(c, ayse)
            await work.part(c, ayse, oda)
    assert (await _kredi(c, ayse), await _kredi(c, mehmet)) == {"hic": (800, 800), "kazanan": (1000, 800), "hepsi": (1000, 1000)}[doner]
    for o, geri in ((ayse, doner != "hic"), (mehmet, doner == "hepsi")):                          # soylenen, olanla ayni
        await _ol(c, o)
        assert ("krediye döndü" in (await bidding.public(c, lid))["line"]) is geri
