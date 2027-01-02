"""Islem ucreti iki taraftan esit ve sonuca gore alinir; oteki teklif verenlerin hakki korunur (149)."""
import json
from uuid import UUID

import pytest

from app import news, shares
from app.agent import bidding, jobs
from app.tools.dilim1 import phone_hmac
from app.rooms import MessageIn, RoomError, work
from tests.test_bidding_db import NO, _bitir, _kisi, _kredi, _ol, _ver, _yayinda, _yukle, c  # noqa: F401
from tests.test_deal_fails_db import _olmadi
from tests.test_deal_talk_db import _cevap, _oner, _yaz
from tests.test_flow_db import ADMIN

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


async def _fiyat(c, **kural) -> None:
    await c.execute("SET LOCAL ROLE n3_admin")
    await c.execute("""UPDATE core.nodes SET status = 'active', attributes = attributes || jsonb_build_object('version', 1, 'rule', %s::jsonb)
                        WHERE owner_id IS NULL AND kind = 'price' AND name = 'match_fee'""", (json.dumps(kural),))


YUZDE = {"kind": "percent", "bps": 100, "min_kurus": 500, "max_kurus": 20_000}


async def _kazandi(c, best="low", kural=YUZDE, kredi=20_000):
    """Ucret acikken yayinlanan ilan, iki teklif, sure bitti: (sahip, is, ilan, kazanan, oteki, konusma). Iki tarafin da payi 90 TL (%1)."""
    await _fiyat(c, **kural)
    sahip, iid, lid, _ = await _yayinda(c, best=best)
    await c.execute("RESET ROLE")
    await c.execute("INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at) VALUES (%s, 'phone', %s, now())", (sahip, phone_hmac("+905320000013")))
    ayse, mehmet = await _kisi(c, NO["ayse"]), await _kisi(c, NO["mehmet"])
    for o in (sahip, ayse, mehmet):
        if kredi:
            await _yukle(c, o, kredi)
    await _ver(c, mehmet, lid, 9_500 if best == "low" else 10_000, "mehmet")
    await _ver(c, ayse, lid, 9_000 if best == "low" else 12_000)
    await _bitir(c, lid)
    await _ol(c, sahip)
    return sahip, iid, lid, ayse, mehmet, UUID((await bidding.view(c, lid))["talk"]["ref"])


async def _ayir(c, kim, oda, kurus=9_000):
    await _ol(c, kim)
    return (await work.share(c, kim, oda, work.ShareIn(kurus=kurus)))["room"]["deal"]


async def _konusan(c, **more):
    x = await _kazandi(c, **more)
    for kim in (x[0], x[3]):
        await _ayir(c, kim, x[5], 9_000 if more.get("best") != "high" else 12_000)
        await _yaz(c, kim, x[5], "Merhaba")
    return x


async def test_pay_ayrilmadan_yazilmaz_ve_onaylanmaz(c):  # noqa: F811
    sahip, iid, lid, ayse, mehmet, oda = await _kazandi(c)
    await _ol(c, sahip)
    d = (await work.view(c, "deal", oda))["room"]["deal"]
    assert d["share"]["amount_kurus"] == 9_000 and d["share"]["enough"] and "step" not in d
    for ne in (lambda: work.post(c, "deal", oda, MessageIn(text="Merhaba")), lambda: work.offer(c, sahip, oda, work.OfferIn(terms={"place": "Atakum"})),
               lambda: work.step(c, sahip, oda, work.StepIn(step="handover"), verified=True), lambda: work.share(c, sahip, oda, work.ShareIn(kurus=100))):
        with pytest.raises(RoomError) as e:
            await ne()
        assert e.value.status in (402, 409)
    assert await _kredi(c, sahip) == 20_000
    d = await _ayir(c, sahip, oda)
    assert "share" not in d and "bekliyor" in d["paid"]
    await _ayir(c, sahip, oda)                                                                    # ikinci dokunus bir daha ayirmaz
    await _yaz(c, sahip, oda, "Merhaba")
    assert await _kredi(c, sahip) == 11_000 and await _kredi(c, ayse) == 20_000
    with pytest.raises(RoomError):
        await _ol(c, mehmet)
        await work.share(c, mehmet, oda, work.ShareIn(kurus=9_000))                                # kaybeden odemez, odeyemez


@pytest.mark.parametrize("son,kesilen", [("tamam", "ikisi"), ("no_deal", "hic"), ("sahip_kusurlu", "sahip"), ("kazanan_kusurlu", "kazanan"), ("celisti", "hic"),
                                         ("sahip_vazgecti", "sahip"), ("kazanan_vazgecti", "kazanan")])
async def test_sonuca_gore_kimden_kesilir(c, son, kesilen):  # noqa: F811
    sahip, iid, lid, ayse, mehmet, oda = await _konusan(c)
    if son == "tamam":
        for kim in (sahip, ayse):
            await _ol(c, kim)
            await work.step(c, kim, oda, work.StepIn(step="handover"), verified=True)
    elif son == "sahip_vazgecti":
        await _ol(c, sahip)
        await jobs.close_job(c, sahip, iid)
    elif son == "kazanan_vazgecti":
        await _ol(c, ayse)
        await bidding.confirm(c, ayse, verified=True, listing_id=lid, step="handover", decision="decline")
    else:
        soyleyen, oteki = (sahip, ayse) if son == "kazanan_kusurlu" else (ayse, sahip)
        await _olmadi(c, soyleyen, oda, "no_deal" if son == "no_deal" else "no_show")
        await _cevap(c, oteki, oda, son != "celisti")
        if son == "celisti":
            await _ol(c, ayse)
            await work.part(c, ayse, oda)
    assert (await _kredi(c, sahip), await _kredi(c, ayse)) == tuple(11_000 if kesilen in (k, "ikisi") else 20_000 for k in ("sahip", "kazanan"))
    assert await _kredi(c, mehmet) == 20_000
    for kim, ad in ((sahip, "sahip"), (ayse, "kazanan")):
        await _ol(c, kim)
        v = await bidding.view(c, lid)
        assert v["share"]["state"] == ("taken" if kesilen in (ad, "ikisi") else "back"), ad
        haber = [x["say"] for x in await news.collect(c, kim) if "şlem ücret" in x["say"]]      # parasina ne oldugu kisiye soylenir
        assert len(haber) == 1 and "90" in haber[0] and ("kesildi" if kesilen in (ad, "ikisi") else "geri döndü") in haber[0], haber


async def test_itiraz_eden_kazananin_payi_geri_doner(c):  # noqa: F811
    sahip, iid, lid, ayse, _, oda = await _konusan(c)
    await _olmadi(c, sahip, oda, "no_show")
    await _cevap(c, ayse, oda)
    assert await _kredi(c, ayse) == 11_000
    await c.execute("RESET ROLE")
    await c.execute("UPDATE core.bid_walks SET denied_at = now() WHERE listing_id = %s", (lid,))
    assert await _kredi(c, ayse) == 20_000


async def test_kredisi_yetmeyen_yazamaz_ama_suclanana_cevap_verebilir(c):  # noqa: F811
    sahip, iid, lid, ayse, _, oda = await _kazandi(c, kredi=0)
    await _yukle(c, sahip, 20_000)
    await _ayir(c, sahip, oda)
    await _yaz(c, sahip, oda, "Merhaba")
    await _ol(c, ayse)
    assert not (await work.view(c, "deal", oda))["room"]["deal"]["share"]["enough"]
    with pytest.raises(RoomError):
        await _ayir(c, ayse, oda)
    await _olmadi(c, sahip, oda, "no_show")
    await _cevap(c, ayse, oda, False)                                                             # kendini savunmak ucrete bagli degil


async def test_kural_yayinlaninca_donar_kapaliyken_ucret_yok(c):  # noqa: F811
    sahip, iid, lid, ayse, _, oda = await _kazandi(c)
    await _fiyat(c, **{**YUZDE, "bps": 900})
    await _ol(c, sahip)
    assert (await bidding.view(c, lid))["share"]["due"] == 9_000                                   # sonradan degisen fiyat bu ilana uygulanmaz
    assert any("İşlem ücreti" in t and "%1" in t for t in bidding.terms(await bidding.view(c, lid)))
    await c.execute("RESET ROLE")
    await c.execute("DELETE FROM core.share_terms WHERE subject_id = %s", (lid,))
    await _ol(c, sahip)
    v = await bidding.view(c, lid)
    assert "share" not in v and not any("İşlem ücreti" in t for t in bidding.terms(v))
    await _yaz(c, sahip, oda, "Merhaba")


@pytest.mark.parametrize("best", ["low", "high"])
async def test_kazanan_tutari_siradakinin_gerisine_cekemez(c, best):  # noqa: F811
    sahip, iid, lid, ayse, _, oda = await _konusan(c, best=best)
    with pytest.raises(RoomError) as e:
        await _oner(c, ayse, oda, amount=9_600 if best == "low" else 9_900)
    assert "sıradaki teklif" in str(e.value)
    d = await _oner(c, ayse, oda, amount=9_400 if best == "low" else 10_100)
    assert d["offer"]["mine"]


@pytest.mark.parametrize("best,tutarlar,sorulan", [("low", (9_500, 9_000, 8_500, 8_000), 9_500), ("high", (10_000, 11_000, 12_000, 13_000), 10_000)])
async def test_sisirilen_fiyat_siradakine_yansimaz(c, best, tutarlar, sorulan):  # noqa: F811
    """Ayse'nin karsisinda yalniz birakan vardi: o hic olmasaydi ilk teklifi yeterdi."""
    sahip, iid, lid, _ = await _yayinda(c, best=best)
    ayse, mehmet = await _kisi(c, NO["ayse"]), await _kisi(c, NO["mehmet"])
    for i, t in enumerate(tutarlar):
        await _ver(c, *((ayse, lid, t) if i % 2 == 0 else (mehmet, lid, t, "mehmet")))
    await _bitir(c, lid)
    await _ol(c, mehmet)
    await bidding.view(c, lid)
    await bidding.confirm(c, mehmet, verified=True, listing_id=lid, step="handover", decision="decline")
    await _ol(c, sahip)
    await bidding.next_ask(c, sahip, lid, True, verified=True)
    await _ol(c, ayse)
    v = await bidding.view(c, lid)
    assert v["offer"]["amount"] == sorulan and "saymadım" in bidding.bidder_line(v)
    v = await bidding.offer_answer(c, ayse, lid, True, verified=True)
    assert v["won"] and v["top"] == v["mine"] == sorulan
    oda = UUID(v["talk"]["ref"])
    await _yaz(c, sahip, oda, "Merhaba")
    await _olmadi(c, sahip, oda, "no_deal")
    await _cevap(c, ayse, oda)
    await _ol(c, ayse)
    assert (await bidding.view(c, lid))["talk"]["ref"] == str(oda)                                # kapaninca da kendi konusmasi


async def test_kimden_kesilecegini_kod_degil_islem_kaydi_soyler(c):  # noqa: F811
    """Ayni sonuc, baska kayit: kusursuz bitiste ilan sahibinden. Kosul donmus oldugu icin is kendi kaydina gore biter."""
    x = await _konusan(c)
    await c.execute("RESET ROLE")
    await c.execute("""UPDATE core.share_terms SET pays = pays || '{"clear": ["requester"]}' WHERE subject_id = %s""", (x[2],))
    await _ol(c, x[0])
    assert any("senden kesilir" in t for t in shares.rules((await bidding.view(c, x[2]))["share"], "requester"))
    await _olmadi(c, x[3], x[5], "no_deal")
    await _cevap(c, x[0], x[5])
    assert (await _kredi(c, x[0]), await _kredi(c, x[3])) == (11_000, 20_000)


@pytest.mark.parametrize("sonuc,kusur,kesilen", [("done", None, (1, 1, 1)), ("left", "araci", (0, 0, 1)), ("clear", None, (0, 0, 0)), ("split", None, (1, 0, 0))])
async def test_cekirdek_taraf_sayisini_ve_islemi_bilmez(c, sonuc, kusur, kesilen):  # noqa: F811
    """Teklifle ilgisi olmayan bir is, uc rol: her aktor kendi payini ayirir, sonucta kayitta yazan kesilir, kaniti yazilir."""
    await _fiyat(c, kind="fixed", amount_kurus=1_000)
    kisiler = [await _kisi(c, NO["ayse"]), await _kisi(c, NO["mehmet"]), await _kisi(c, "+905320000077")]
    for o in kisiler:
        await _yukle(c, o, 5_000)
    await c.execute("RESET ROLE")
    isi, anlasma = [(await (await c.execute("SELECT uuidv7() AS x")).fetchone())["x"] for _ in "ab"]
    await c.execute("""INSERT INTO core.share_terms (subject_id, action, price_key, version, rule, who, pays)
                       VALUES (%s, 'deneme', 'match_fee', 1, '{"kind": "fixed", "amount_kurus": 1000}', '{alan,veren,araci}', '{"done": "all", "left": "fault", "clear": "none", "split": ["alan"]}')""", (isi,))
    for o, rol in zip(kisiler, ("alan", "veren", "araci")):
        await c.execute("SELECT set_config('app.owner_id', %s, true)", (str(o),))
        await c.execute("SELECT core.share_hold(%s, %s, %s, NULL, 1000)", (isi, anlasma, rol))
        await c.execute("SELECT core.share_hold(%s, %s, 'baska', NULL, 1000)", (isi, anlasma))        # payi olmayan rolden istenmez
    await c.execute("SELECT core.share_settle(%s, %s, %s, 'deneme')", (anlasma, sonuc, kusur))
    await c.execute("SELECT core.share_settle(%s, 'done', NULL, 'deneme')", (anlasma,))               # ikinci sonuc bir sey degistirmez
    assert tuple([await _kredi(c, o) for o in kisiler]) == tuple(5_000 - 1_000 * k for k in kesilen)
    await c.execute("RESET ROLE")
    n = (await (await c.execute("SELECT count(*) AS n FROM core.events WHERE kind IN ('share_held', 'share_settled') AND payload ->> 'ref_id' = %s", (str(anlasma),))).fetchone())["n"]
    assert n == 6
