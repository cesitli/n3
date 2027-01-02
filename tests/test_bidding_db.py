"""Sureli teklif toplama (140, acik artirma): kosullar, teklif kurallari, sure bitince sonuc, iki tarafin onayi, gizlilik."""
import json
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from app import actions, catalog
from app.agent import bidding, jobs, match, outcomes
from app.agent.bidding import SetupIn
from app.agent.flow import FlowError
from app.config import get_settings
from app.tools.dilim1 import phone_hmac
from app.tools.registry import PhoneRequired
from tests.test_flow_db import ADMIN

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
NO = {"ayse": "+905320000011", "mehmet": "+905320000012"}


def _islem(best: str = "high") -> str:
    return next(x.key for x in actions.current().ordered() if (actions.bid_spec(x.key) or {}).get("best") == best)


@pytest.fixture
async def c(monkeypatch):
    """Yonetici baglantisi, uygulamanin roluyle; ne yazilirsa geri alinir."""
    monkeypatch.setattr(get_settings(), "hmac_key", "t" * 64)
    async with await psycopg.AsyncConnection.connect(ADMIN, row_factory=dict_row) as conn:
        yield conn
        await conn.rollback()


async def _kisi(c, no: str | None = None) -> UUID:
    await c.execute("RESET ROLE")
    o = uuid4()
    await c.execute("INSERT INTO core.nodes (id, owner_id, kind, name) VALUES (%s, %s, 'person', 'Deneme')", (o, o))
    if no:
        await c.execute("INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at) VALUES (%s, 'phone', %s, now())", (o, phone_hmac(no)))
    return o


async def _ol(c, o: UUID | None) -> None:
    """Bundan sonraki sorgular bu kisinin."""
    await c.execute("RESET ROLE")
    await c.execute("SELECT set_config('app.owner_id', %s, true)", (str(o or ""),))
    await c.execute("SET LOCAL ROLE n3_app")


async def _is(c, o: UUID, kind: str, answers: list[dict], first: str = "Açık artırma yapmak istiyorum", **more) -> UUID:
    await c.execute("RESET ROLE")
    cons = {"first_message": first, "matrix": {}, "answers": answers, "place": {"city": "Samsun", "district": "Atakum"}, **more}
    cur = await c.execute("""INSERT INTO core.intents (owner_id, kind, state, phase, goal_summary, constraints, ttl_expires_at)
                             VALUES (%s, %s, 'awaiting_external', 'pick_providers', 'Açık artırma', %s, now() + interval '30 days') RETURNING id""",
                          (o, kind, json.dumps(cons)))
    return (await cur.fetchone())["id"]


def _cevap(i, label, value, raw=None) -> dict:
    return {"id": i, "label": label, "value": value, "raw": raw, "shared": True, "type": "text"}


async def _yayinda(c, start=10_000, step=100, days=7, best="high"):
    o = await _kisi(c)
    iid = await _is(c, o, _islem(best), [_cevap("esya", "Satışa çıkaracağın şey", "Mobilya")] if best == "high" else [],
                    **({"matrix": {"object": "ofis boyası", "action": "yaptırmak"}} if best == "low" else {}))
    await _ol(c, o)
    await bidding.save(c, o, iid, SetupIn(start=start, step=step, days=days))
    r = await match.set_visibility(c, o, iid, on=True, accept_terms=True)
    lid = (await (await c.execute("SELECT constraints ->> 'listing_id' AS l FROM core.intents WHERE id = %s", (iid,))).fetchone())["l"]
    return o, iid, UUID(lid), r


async def _ver(c, o, lid, tutar, kim="ayse"):
    await _ol(c, o)
    return await bidding.place(c, o, verified=True, listing_id=lid, amount=tutar, name=kim.title(), phone_e164=NO[kim])


async def _bitir(c, lid) -> None:
    await c.execute("RESET ROLE")
    await c.execute("UPDATE core.biddings SET ends_at = now() - interval '1 minute' WHERE listing_id = %s", (lid,))


async def test_teklif_kurallari_ve_kazananla_kapanis(c):
    sahip, iid, lid, r = await _yayinda(c)
    v = await bidding.view(c, lid)
    assert (v["status"], v["start"], v["next"], v["bids"], v["own"]) == ("open", 10_000, 10_000, 0, True)
    assert r["until"][:16] == v["ends_at"][:16]                                  # ilanin bitisi teklif suresinin bitisidir
    ayse, mehmet = await _kisi(c, NO["ayse"]), await _kisi(c, NO["mehmet"])
    with pytest.raises(FlowError, match="10.000"):
        await _ver(c, ayse, lid, 9_999)
    assert (await _ver(c, ayse, lid, 10_000))["leading"] is True
    with pytest.raises(FlowError, match="zaten senin"):
        await _ver(c, ayse, lid, 12_000)
    with pytest.raises(FlowError, match="10.100"):                               # artistan az
        await _ver(c, mehmet, lid, 10_050, "mehmet")
    x = await _ver(c, mehmet, lid, 10_500, "mehmet")
    assert x["top"] == 10_500 and x["bidders"] == 2 and "winner" not in x
    await _ol(c, ayse)
    assert "geçildi" in (await bidding.mine(c))[0]["state"]
    # Kosul ve ilan teklif gelince degismez
    await _ol(c, sahip)
    with pytest.raises(FlowError, match="değiştirilemez"):
        await bidding.save(c, sahip, iid, SetupIn(start=1, step=1, days=7))
    with pytest.raises(FlowError, match="teklif geldi"):
        await match.refresh_listing(c, sahip, iid)
    with pytest.raises(FlowError, match="Kendi ilanına"):
        await c.execute("RESET ROLE")
        await c.execute("INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at) VALUES (%s, 'phone', %s, now())", (sahip, phone_hmac("+905320000019")))
        await _ol(c, sahip)
        await bidding.place(c, sahip, verified=True, listing_id=lid, amount=20_000, name="Sahip", phone_e164="+905320000019")
    # Sure bitti: en yuksek teklif kazanir, adi yalniz sahibine; numarasi kimseye (147)
    await _bitir(c, lid)
    await _ol(c, None)
    assert await bidding.settle_due(c) >= 1
    with pytest.raises(FlowError, match="bitti"):
        await _ver(c, ayse, lid, 30_000)
    await _ol(c, sahip)
    v = await bidding.view(c, lid)
    assert v["status"] == "won" and v["winner"] == {"name": "Mehmet"} and NO["mehmet"][-7:] not in json.dumps(v)
    job = await (await c.execute("SELECT phase, constraints -> 'match' -> 'quote' AS q FROM core.intents WHERE id = %s", (iid,))).fetchone()
    assert job["phase"] == "fulfil" and job["q"]["price"] == 10_500 and NO["mehmet"] not in json.dumps(job["q"])
    await _ol(c, ayse)
    v = await bidding.view(c, lid)
    assert v["won"] is False and "winner" not in v and "steps" not in v
    with pytest.raises(FlowError):
        await bidding.confirm(c, ayse, verified=True, listing_id=lid, step="handover", decision="confirm")
    # Iki tarafin onayi
    await _ol(c, mehmet)
    step = (await bidding.view(c, lid))["steps"]["current"]
    await bidding.confirm(c, mehmet, verified=True, listing_id=lid, step=step, decision="confirm")
    await _ol(c, sahip)
    son = await outcomes.step_confirm(c, sahip, iid, step)
    assert son["closed"] and son["result"]["declared_by"] == "both"
    kapanan = await (await c.execute("SELECT state, result FROM core.intents WHERE id = %s", (iid,))).fetchone()
    assert kapanan["state"] == "closed" and kapanan["result"]["label"] == actions.get(_islem()).result
    assert (await bidding.view(c, lid))["status"] == "sold"
    # Biten ilani tarafi olmayan goremez
    await _ol(c, None)
    assert await match.public_listing(c, lid, None, ended=True) is None
    yabanci = await _kisi(c)
    await _ol(c, yabanci)
    assert await match.public_listing(c, lid, yabanci, ended=True) is None
    await _ol(c, ayse)
    assert (await match.public_listing(c, lid, ayse, ended=True))["bidding"]["status"] == "sold"


async def test_teklif_gelmezse_satilmadi(c):
    sahip, iid, lid, _ = await _yayinda(c)
    await _bitir(c, lid)
    await _ol(c, sahip)
    assert (await bidding.view(c, lid))["status"] == "unsold"                    # bakan ilk kisi de kapatir
    r = await (await c.execute("SELECT state, result FROM core.intents WHERE id = %s", (iid,))).fetchone()
    assert r["state"] == "closed" and r["result"]["label"] == "Satılmadı" and r["result"]["matched"] is False


async def test_son_dakika_uzar_ve_numara_kendisinin_olmali(c):
    _, _, lid, _ = await _yayinda(c)
    ayse = await _kisi(c, NO["ayse"])
    with pytest.raises(FlowError, match="Doğruladığın"):
        await _ver(c, ayse, lid, 10_000, "mehmet")
    misafir = await _kisi(c)
    await _ol(c, misafir)
    with pytest.raises(FlowError) as e:
        await bidding.place(c, misafir, verified=False, listing_id=lid, amount=10_000, name="Misafir", phone_e164=NO["ayse"])
    assert isinstance(e.value.__cause__, PhoneRequired)
    await c.execute("RESET ROLE")
    await c.execute("UPDATE core.biddings SET ends_at = now() + interval '1 minute' WHERE listing_id = %s", (lid,))
    await _ver(c, ayse, lid, 10_000)
    await c.execute("RESET ROLE")
    r = await (await c.execute("""SELECT b.ends_at - now() AS kalan, (n.attributes ->> 'expires_at')::timestamptz = b.ends_at AS ayni
                                    FROM core.biddings b JOIN core.nodes n ON n.id = b.listing_id WHERE listing_id = %s""", (lid,))).fetchone()
    assert r["kalan"] == timedelta(minutes=actions.bid_spec(_islem())["extend"]) and r["ayni"]


async def test_kaldirinca_iptal_kazanan_birakilinca_yeniden_yayin(c):
    sahip, iid, lid, _ = await _yayinda(c)
    ayse = await _kisi(c, NO["ayse"])
    await _ver(c, ayse, lid, 11_000)
    await _ol(c, sahip)
    await match.set_visibility(c, sahip, iid, on=False)
    await _ol(c, ayse)
    assert (await bidding.mine(c))[0]["status"] == "cancelled"
    await _ol(c, sahip)
    await match.set_visibility(c, sahip, iid, on=True, accept_terms=True)                            # yeni ilan, teklifler sifirdan
    lid2 = UUID((await (await c.execute("SELECT constraints ->> 'listing_id' AS l FROM core.intents WHERE id = %s", (iid,))).fetchone())["l"])
    assert lid2 != lid and (await bidding.view(c, lid2))["bids"] == 0
    await _ver(c, ayse, lid2, 11_000)
    await _bitir(c, lid2)
    await _ol(c, sahip)
    assert (await bidding.view(c, lid2))["status"] == "won"
    await outcomes.match_leave(c, iid)                                            # alici odemedi (TBK 278)
    assert (await bidding.view(c, lid2))["status"] == "dropped"
    await match.set_visibility(c, sahip, iid, on=True, accept_terms=True)
    r = await (await c.execute("SELECT phase, state FROM core.intents WHERE id = %s", (iid,))).fetchone()
    assert r["phase"] in match.OPEN_PHASES


async def test_eski_ilan_teklif_almaya_baslar_ve_tekrar_yazmaz(c):
    """Ekran goruntusundeki ilan: baska islemle acilmis, tutar iki kez yaziyor, basligi kisinin cumlesi."""
    sahip = await _kisi(c)
    eski = next(k for k in actions.routes() if actions.is_listing(k) and not actions.bid_spec(k) and k != _islem())
    q = actions.money_question(eski)
    iid = await _is(c, sahip, eski, [
        _cevap(q["id"], q["short"], "10.000 TL", 10_000), _cevap("a1", "Başlangıç fiyatı", "10.000 TL"),
        _cevap("a2", "Her artırımda en az ne kadar artsın?", "100 TL"), _cevap("a3", "Satışa çıkaracağın şey", "Mobilya")])
    await _ol(c, sahip)
    await match.set_visibility(c, sahip, iid, on=True, accept_terms=True)
    v = (await match.match_view(c, sahip, iid, ask=False))["visibility"]
    assert v["preview"]["title"].endswith("mobilya") or v["preview"]["title"].endswith("Mobilya")
    b = v["bidding"]
    assert (b["start"], b["step"], b["live"], b["needed"]) == (10_000, 100, None, False)
    await bidding.save(c, sahip, iid, SetupIn(start=b["start"], step=b["step"], days=b["days"]))
    x = await match.public_listing(c, UUID(v["listing_id"]), sahip, ended=True)
    assert x["bidding"]["status"] == "open" and str(x["listing_id"]) == v["listing_id"]
    yazi = json.dumps([k for k in x["screen"]["head"] if k["type"] == "facts"], ensure_ascii=False)
    assert "10.000" not in yazi and "artırımda" not in yazi and "Mobilya" in yazi


async def test_modelin_istemine_ve_ture_girer():
    kind = _islem()
    assert f"- {kind}:" in actions.prompt_lines() and actions.guess("Ofisimi boyatmak için ters ihale açacağım") == (_islem("low"), True)
    assert f"- {kind}:" in actions.prompt_lines() and actions.guess("Antika saatimi açık artırmayla satmak istiyorum") == (kind, True)
    like = actions.get(kind).like
    assert like and all(t.allows(kind) == (like in t.routes) for t in catalog.current().types.values())




async def test_teklif_adimi_yalniz_dogru_kurulursa_sozluge_girer(c):
    """Yeni bir islem ayni adimi yalniz sozluk kaydiyla kullanir; yarim tanim reddedilir."""
    await c.execute("RESET ROLE")
    rows = json.loads((Path(__file__).resolve().parents[1] / "db/seed/actions.json").read_text(encoding="utf-8"))["actions"]
    d = {k: v for k, v in next(x for x in rows if x["key"] == _islem()).items() if k != "key"}

    async def olur(**degisen) -> bool:
        try:
            async with c.transaction():
                await c.execute("SELECT core.action_check('deneme_islem', %s)", (json.dumps({**d, **degisen}),))
            return True
        except psycopg.errors.InvalidParameterValue:
            return False

    bid = next(s for s in d["steps"] if s.get("bid"))
    diger = [s for s in d["steps"] if not s.get("bid")]
    assert await olur()
    assert not await olur(steps=[*diger, bid, {**bid, "id": "ikinci"}])
    assert not await olur(steps=[*diger, {**bid, "bid": {**bid["bid"], "days": [90]}}])
    assert not await olur(steps=[*diger, {**bid, "bid": {**bid["bid"], "start": "yok"}}])
    assert not await olur(flow="plan")
    assert await olur(steps=[*diger, {**bid, "bid": {**bid["bid"], "best": "low"}}])
    assert not await olur(steps=[*diger, {**bid, "bid": {**bid["bid"], "best": "orta"}}])
    # Cevap suresi, ucret ve depozito da kayittadir (144); depozito cevap suresi olmadan anlamsiz, hatirlatma sureden once olur
    sade = {k: v for k, v in bid["bid"].items() if k not in ("answer", "fee", "deposit", "places", "follow", "fail")}
    assert await olur(steps=[*diger, {**bid, "bid": sade}])
    assert not await olur(steps=[*diger, {**bid, "bid": {**sade, "deposit": "bid_deposit"}}])
    # Susan tarafa hatirlatma ve iki onayli kosullar (147)
    for kotu in ({"remind": 3, "days": 3, "close": 10}, {"remind": 1, "days": 5, "close": 4}, {"remind": 1}, 3):
        assert not await olur(steps=[*diger, {**bid, "bid": {**bid["bid"], "follow": kotu}}])
    assert not await olur(steps=[*diger, {**bid, "bid": {**sade, "follow": {"remind": 1, "days": 3, "close": 10}}}])
    for kotu in ([], [{"id": "gun", "label": "Gün", "input": "resim"}], [{"id": "1", "label": "Gün", "input": "time"}], "gun"):
        assert not await olur(steps=[*diger, {**bid, "bid": {**bid["bid"], "agree": kotu}}])
    # "Olmadi" sebepleri (148): kusur ve soyleyen taraf bellidir
    iyi = {"id": "gelmedi", "label": "Gelmedi", "fault": "other"}
    assert await olur(steps=[*diger, {**bid, "bid": {**bid["bid"], "fail": {"remind": 1, "close": 3, "why": [iyi]}}}])
    for kotu in ([], [{**iyi, "fault": "ceza"}], [{**iyi, "side": "herkes"}], [{**iyi, "late": "evet"}], [{**iyi, "x": 1}]):
        assert not await olur(steps=[*diger, {**bid, "bid": {**bid["bid"], "fail": {"remind": 1, "close": 3, "why": kotu}}}])
    assert not await olur(steps=[*diger, {**bid, "bid": {**bid["bid"], "fail": {"remind": 3, "close": 3, "why": [iyi]}}}])
    # Islem ucreti (149): roller serbesttir, her sonucta kimden kesilecegi yazilir
    pay = {"price": "match_fee", "who": ["requester", "provider", "araci"], "pays": {"done": "all", "left": "fault", "clear": ["araci"], "split": "none"}}
    assert await olur(share=pay)
    for kotu in ({**pay, "price": "%5"}, {**pay, "who": []}, {**pay, "pays": {"done": "all"}}, {**pay, "pays": {**pay["pays"], "done": "fault"}},
                 {**pay, "pays": {**pay["pays"], "split": ["yok"]}}, {**pay, "x": 1}, "match_fee"):
        assert not await olur(share=kotu), kotu
    for kotu in ([], [0], [500], "10", [5, 6, 7, 8, 9, 10]):                      # kac kisilik depozito secenekleri (145)
        assert not await olur(steps=[*diger, {**bid, "bid": {**bid["bid"], "places": kotu}}])
    assert not await olur(steps=[*diger, {**bid, "bid": {**sade, "places": [5]}}])
    assert not await olur(steps=[*diger, {**bid, "bid": {**sade, "answer": {"days": 3, "remind": 3}}}])


async def test_ters_ihalede_en_dusuk_teklif_kazanir(c):
    sahip, iid, lid, _ = await _yayinda(c, start=20_000, step=500, best="low")
    v = await bidding.view(c, lid)
    assert (v["best"], v["next"], v["bids"]) == ("low", 20_000, 0)
    x = await match.public_listing(c, lid, None, ended=False)
    assert x["side"] == "demand" and "ofis boyası" in x["title"].lower() and "Satılık" not in x["title"]
    ayse, mehmet = await _kisi(c, NO["ayse"]), await _kisi(c, NO["mehmet"])
    with pytest.raises(FlowError, match="en çok 20.000"):
        await _ver(c, ayse, lid, 20_001)
    await _ver(c, ayse, lid, 18_000)
    with pytest.raises(FlowError, match="en çok 17.500"):
        await _ver(c, mehmet, lid, 17_600, "mehmet")
    x = await _ver(c, mehmet, lid, 15_000, "mehmet")
    assert x["top"] == 15_000 and x["leading"] and "En düşük" in x["line"]
    await _ol(c, ayse)
    assert "geçildi" in (await bidding.mine(c))[0]["state"] and (await bidding.view(c, lid))["mine"] == 18_000
    await _ver(c, ayse, lid, 14_000)
    await _bitir(c, lid)
    await _ol(c, sahip)
    v = await bidding.view(c, lid)
    assert v["status"] == "won" and v["top"] == 14_000 and v["winner"] == {"name": "Ayse"}
    step = v["steps"]["current"]
    await _ol(c, ayse)
    await bidding.confirm(c, ayse, verified=True, listing_id=lid, step=step, decision="confirm")
    await _ol(c, sahip)
    son = await outcomes.step_confirm(c, sahip, iid, step)
    assert son["closed"] and "Ayse" in outcomes.done_text(son["result"])
    r = await (await c.execute("SELECT state, result FROM core.intents WHERE id = %s", (iid,))).fetchone()
    assert r["state"] == "closed" and r["result"]["label"] == actions.get(_islem("low")).result


async def test_ters_ihalede_teklif_gelmezse_ve_tavan_bitince(c):
    sahip, iid, lid, _ = await _yayinda(c, start=1000, step=900, best="low")
    ayse, mehmet = await _kisi(c, NO["ayse"]), await _kisi(c, NO["mehmet"])
    await _ver(c, ayse, lid, 900)                                                 # altinda gecerli tutar kalmadi
    assert "next" not in await bidding.view(c, lid)
    with pytest.raises(FlowError, match="Daha düşük"):
        await _ver(c, mehmet, lid, 1, "mehmet")
    await _ol(c, sahip)
    with pytest.raises(FlowError, match="küçük"):
        await bidding.save(c, sahip, iid, SetupIn(start=100, step=100, days=7))
    sahip, iid, lid, _ = await _yayinda(c, best="low")
    await _bitir(c, lid)
    await _ol(c, sahip)
    await bidding.view(c, lid)
    r = await (await c.execute("SELECT state, result FROM core.intents WHERE id = %s", (iid,))).fetchone()
    assert r["state"] == "closed" and r["result"]["label"] == "Teklif gelmedi"


async def _haber(c, o) -> list[str]:
    await _ol(c, o)
    return [x["say"] for x in (await bidding.news(c, o))["news"]]


async def test_haber_iki_tarafa_bir_kez_ve_yalniz_karsi_tarafin_yaptigi(c):
    """Teklif geldi, gecildi, kazandi, baskasi kazandi, adim sirasi: herkes yalniz kendisinin yapmadigini duyar."""
    sahip, iid, lid, _ = await _yayinda(c, start=20_000, step=500, best="low")
    ayse, mehmet = await _kisi(c, NO["ayse"]), await _kisi(c, NO["mehmet"])
    assert await _haber(c, sahip) == []
    await _ver(c, ayse, lid, 15_000)
    assert await _haber(c, ayse) == []                          # kendi teklifi haber degildir
    (ilk,) = await _haber(c, sahip)
    assert "1 teklif" in ilk and "15.000 TL" in ilk
    await bidding.mark(c, sahip, lid)
    assert await _haber(c, sahip) == []                         # goruldu
    await _ver(c, mehmet, lid, 14_500, "mehmet")
    assert "2 teklif" in (await _haber(c, sahip))[0] and "14.500 TL" in (await _haber(c, sahip))[0]
    assert "geçildi" in (await _haber(c, ayse))[0] and "14.500 TL" in (await _haber(c, ayse))[0]
    await _ol(c, ayse)
    await bidding.public(c, lid, ayse)                          # sayfasi acikti, gordu
    assert await _haber(c, ayse) == [] and await _haber(c, mehmet) == []
    await _bitir(c, lid)
    assert "Mehmet" in (await _haber(c, sahip))[0] and "14.500 TL" in (await _haber(c, sahip))[0]
    assert "Kazanan: Mehmet" in (await _haber(c, ayse))[0] and NO["mehmet"][-7:] not in (await _haber(c, ayse))[0]   # adi gorunur (144), numarasi degil
    assert "İşi aldın" in (await _haber(c, mehmet))[0]
    await _ol(c, mehmet)
    v = await bidding.view(c, lid)
    await bidding.confirm(c, mehmet, verified=True, listing_id=lid, step=v["steps"]["current"], decision="confirm")
    assert await _haber(c, mehmet) == [] and "Senin onayın" in (await _haber(c, sahip))[0]
    await outcomes.step_confirm(c, sahip, iid, v["steps"]["current"])
    assert await _haber(c, sahip) == [] and "kapandı" in (await _haber(c, mehmet))[0]


async def test_kaldirilan_ve_teklif_gelmeyen_ilan_haber_olur(c):
    sahip, iid, lid, _ = await _yayinda(c)
    ayse = await _kisi(c, NO["ayse"])
    await _ver(c, ayse, lid, 10_000)
    await _ol(c, sahip)
    await match.set_visibility(c, sahip, iid, on=False)
    assert "kaldırdı" in (await _haber(c, ayse))[0] and await _haber(c, sahip) == []
    bos, _, lid2, _ = await _yayinda(c)
    await _bitir(c, lid2)
    assert "teklif gelmedi" in (await _haber(c, bos))[0]


async def test_isin_ekrani_tutari_ve_bitisi_soyler(c):
    """Vekilin cumlesi modelden degil kayittan; kazanani sure belirlerken teklif secmesi onerilmez."""
    from app.agent.jobs import list_jobs
    from app.agent.timeline import job_timeline
    from app.screens import live

    sahip, iid, lid, _ = await _yayinda(c, start=20_000, step=500, best="low")
    await _ver(c, await _kisi(c, NO["ayse"]), lid, 14_500)
    await _ol(c, sahip)
    ctx = await live.job_context(c, sahip, iid)
    assert ctx["teklif_toplama"]["en_dusuk"] == "14.500 TL" and "winner" not in json.dumps(ctx["teklif_toplama"])
    s = live.finalize({"layout": "side", "say": "1 teklif geldi, en düşük 9.999 TL.", "next": ["Teklifi kabul etmek istiyorum", "İlanı düzenlemek istiyorum", "Süre ne zaman bitiyor?"],
                       "inline": [{"type": "note", "text": "En düşük teklif 9.999 TL."}],
                       "stage": {"title": "Gelen teklifler", "blocks": [{"type": "stats", "items": [{"value": "14.500 TL", "label": "en düşük"}]},
                                 {"type": "actions", "buttons": [{"label": "Teklifi kabul etmek istiyorum", "say": "Teklifi kabul etmek istiyorum"}]}]}}, ctx, by="model")
    assert "14.500 TL" in s["say"] and bidding.until(await bidding.view(c, lid)) in s["say"] and s["next"] == ["Süre ne zaman bitiyor?"]
    assert s["inline"] == [] and [b["type"] for b in s["stage"]["blocks"]] == ["stats"] and s["stage"]["blocks"][0]["items"][0]["value"] == "14.500 TL"
    (is_,) = await list_jobs(c, sahip)
    assert (is_["bids"], is_["best_bid"]) == (1, 14_500) and "14.500 TL" in is_["status"]
    assert any("14.500" in x["text"] for x in await job_timeline(c, sahip, iid) if x["who"] == "trace")


async def test_teklifler_tek_tek_gorunur_kimin_oldugu_yazmaz(c):
    """143: herkes tutari ve zamani gorur; sahibi kacinci teklif veren ve tamamladigi isi; ad ve numara kimseye gitmez."""
    sahip, _, lid, _ = await _yayinda(c, start=20_000, step=500, best="low")
    ayse, mehmet = await _kisi(c, NO["ayse"]), await _kisi(c, NO["mehmet"])
    await _ver(c, ayse, lid, 18_000)
    await _ver(c, mehmet, lid, 17_000, "mehmet")
    await _ver(c, ayse, lid, 16_000)
    await _ol(c, sahip)
    r = await bidding.rows(c, lid)
    assert [(x["amount"], x["who"], x["done"]) for x in r] == [(16_000, 1, 0), (17_000, 2, 0), (18_000, 1, 0)]
    assert all(x["at"] and "mine" not in x for x in r) and not any(k in json.dumps(r) for k in ("Ayse", "Mehmet", NO["ayse"], str(ayse)))
    await _ol(c, mehmet)
    r = await bidding.rows(c, lid)
    assert [x.get("mine") for x in r] == [None, True, None] and not any("who" in x or "done" in x for x in r)
    await _ol(c, None)
    assert [set(x) for x in await bidding.rows(c, lid)] == [{"amount", "at"}] * 3
    # Kosullarda okumamis olanin is sayisi donmez
    await c.execute("RESET ROLE")
    await c.execute("UPDATE core.bids SET terms = 'b1' WHERE bidder_id = %s", (ayse,))
    await _ol(c, sahip)
    assert ["done" in x for x in await bidding.rows(c, lid)] == [False, True, False]
    assert any("iş sayısını görür" in t for t in bidding.terms(await bidding.view(c, lid)))
    # Tamamlanan is sayilir, kazanan isaretlenir
    await _bitir(c, lid)
    await _ol(c, sahip)
    assert (await bidding.view(c, lid))["status"] == "won" and [x.get("won") for x in await bidding.rows(c, lid)] == [True, None, None]
    await c.execute("RESET ROLE")
    await c.execute("UPDATE core.bids SET terms = 'b2' WHERE bidder_id = %s", (ayse,))
    await c.execute("UPDATE core.biddings SET status = 'sold' WHERE listing_id = %s", (lid,))
    await _ol(c, sahip)
    assert (await bidding.rows(c, lid))[0]["done"] == 1
    # Kaldirilan (denetlenen) ilanin teklifleri gorunmez
    await c.execute("RESET ROLE")
    await c.execute("""UPDATE core.nodes SET attributes = attributes || '{"moderation": {"by": "x"}}' WHERE id = %s""", (lid,))
    await _ol(c, sahip)
    assert await bidding.rows(c, lid) == []


# ---------------------------------------------------------------------------
# 144: teklif ucreti, sart, kazananin yuzu, cevapsiz kalan ilan
# ---------------------------------------------------------------------------
async def _ucret(c, ucretsiz: int = 0, kurus: int = 200, kalem: str = "bid_fee") -> None:
    await c.execute("SET LOCAL ROLE n3_admin")
    rule = {"kind": "fixed", "amount_kurus": kurus, **({"free_first": ucretsiz} if ucretsiz else {})}
    await c.execute("""UPDATE core.nodes SET status = 'active', attributes = attributes || jsonb_build_object('version', 1, 'rule', %s::jsonb)
                        WHERE owner_id IS NULL AND kind = 'price' AND name = %s""", (json.dumps(rule), kalem))


async def _yukle(c, o, kurus: int) -> None:
    await c.execute("RESET ROLE")
    await c.execute("SET LOCAL session_replication_role = replica")                # odeme saglayicisi yok: yukleme satiri dogrudan
    await c.execute("""INSERT INTO core.credit_ledger (id, owner_id, op_id, lot_id, entry_kind, amount_kurus, payment_id, lot_expires_at)
                       SELECT x, %s, x, x, 'topup', %s, x, now() + interval '1 year' FROM (SELECT uuidv7() AS x) t""", (o, kurus))
    await c.execute("SET LOCAL session_replication_role = origin")


async def _kredi(c, o) -> int:
    await _ol(c, o)
    return (await (await c.execute("SELECT (core.credit_balance() ->> 'available_kurus')::int AS n")).fetchone())["n"]


async def _teklif(c, o, lid, tutar, kim="ayse", **more):
    await _ol(c, o)
    return await bidding.place(c, o, verified=True, listing_id=lid, amount=tutar, name=f"{kim.title()} Kaya", phone_e164=NO[kim], **more)


async def _sure(c, lid, gun: str) -> None:
    """Gorusme suresinin bitmesine bu kadar kalsin; zamanlanmis is bir kez calissin. Kalan sure yoksa hatirlatma da eskimis olsun."""
    await c.execute("RESET ROLE")
    await c.execute("SELECT set_config('app.owner_id', '', true)")
    await c.execute("""UPDATE core.biddings SET answer_by = now() + %s::interval, remind_at = now(), nudged_at = CASE WHEN %s THEN now() - interval '25 hours' END
                        WHERE listing_id = %s""", (gun, gun.startswith("-"), lid))
    await c.execute("SELECT core.biddings_due(200)")


@pytest.mark.parametrize("best", ["high", "low"])
async def test_teklif_ucreti_ilan_basina_bir_kez_ve_kaldirilinca_doner(c, best):
    await _ucret(c)
    sahip, iid, lid, _ = await _yayinda(c, best=best)
    ayse, mehmet = await _kisi(c, NO["ayse"]), await _kisi(c, NO["mehmet"])
    yon = 1 if best == "high" else -1
    await _ol(c, ayse)
    f = (await bidding.public(c, lid))["fee"]
    assert f["state"] == "due" and f["amount_kurus"] == 200 and f["enough"] is False
    with pytest.raises(FlowError) as e:                                           # ucreti gormeden teklif verilmez
        await _teklif(c, ayse, lid, 10_000)
    assert e.value.status == 402
    with pytest.raises(FlowError):                                                # kredi yetmez: teklif de yazilmaz
        await _teklif(c, ayse, lid, 10_000, fee_kurus=200)
    assert (await bidding.view(c, lid))["bids"] == 0
    for o in (ayse, mehmet):
        await _yukle(c, o, 1000)
    with pytest.raises(FlowError):                                                # gordugu tutar eskimis
        await _teklif(c, ayse, lid, 10_000, fee_kurus=100)
    await _teklif(c, ayse, lid, 10_000, fee_kurus=200)
    assert await _kredi(c, ayse) == 800
    await _teklif(c, mehmet, lid, 10_000 + yon * 500, "mehmet", fee_kurus=200)
    x = await _teklif(c, ayse, lid, 10_000 + yon * 1000)                          # ayni ilanda ikinci teklif ucretsiz
    assert x["leading"] and "fee" not in x and await _kredi(c, ayse) == 800
    await _ol(c, sahip)
    await match.set_visibility(c, sahip, iid, on=False)
    assert await _kredi(c, ayse) == 1000 and await _kredi(c, mehmet) == 1000
    await _ol(c, ayse)
    assert "krediye döndü" in (await bidding.public(c, lid))["line"]


async def test_ilk_ilanlar_ucretsiz_ve_kaldirilan_ilan_hakki_geri_verir(c):
    await _ucret(c, ucretsiz=1)
    s1, i1, l1, _ = await _yayinda(c)
    _, _, l2, _ = await _yayinda(c)
    ayse = await _kisi(c, NO["ayse"])
    await _ol(c, ayse)
    assert (await bidding.public(c, l1))["fee"]["state"] == "free"
    await _teklif(c, ayse, l1, 10_000)
    assert (await bidding.public(c, l2))["fee"]["state"] == "due"
    await _ol(c, s1)
    await match.set_visibility(c, s1, i1, on=False)
    await _ol(c, ayse)
    assert (await bidding.public(c, l2))["fee"]["state"] == "free"


async def test_fiyat_kapaliyken_teklif_ucretsiz_ve_iletisim_sarta_yazilmaz(c):
    _, _, lid, _ = await _yayinda(c)
    ayse = await _kisi(c, NO["ayse"])
    await _ol(c, ayse)
    assert "fee" not in await bidding.public(c, lid)
    for kotu in ("beni ara 0532 000 00 11", "a@b.com yaz"):
        with pytest.raises(FlowError, match="Şartına"):
            await _teklif(c, ayse, lid, 10_000, note=kotu)
    assert (await _teklif(c, ayse, lid, 10_000, note="  cumartesi   alırım "))["leading"]
    assert (await bidding.rows(c, lid))[0]["note"] == "cumartesi alırım"


async def test_kaybeden_kazananin_kisa_adini_ve_sartini_gorur(c):
    sahip, _, lid, _ = await _yayinda(c, best="low")
    ayse, mehmet, disari = await _kisi(c, NO["ayse"]), await _kisi(c, NO["mehmet"]), await _kisi(c)
    await _teklif(c, ayse, lid, 9_000, note="malzeme hariç")
    await _teklif(c, mehmet, lid, 8_000, "mehmet", note="malzeme dahil, 3 günde biter")
    await _ol(c, ayse)
    v = await bidding.public(c, lid)                                              # sure bitmeden kimin ne sart yazdigi gizli
    assert "winner_face" not in v and [b.get("note") for b in await bidding.rows(c, lid)] == [None, "malzeme hariç"]
    await _bitir(c, lid)
    await c.execute("SELECT core.biddings_due(200)")
    await _ol(c, ayse)
    v = await bidding.public(c, lid)
    assert v["winner_face"]["name"] == "Mehmet K." and "Mehmet K." in v["line"] and "3 günde biter" in v["line"]
    assert "Kaya" not in json.dumps(v, ensure_ascii=False) and NO["mehmet"] not in json.dumps(v)
    await _ol(c, disari)                                                          # teklif vermeyen gormez
    v = await bidding.public(c, lid)
    assert "winner_face" not in v and not any(b.get("note") for b in await bidding.rows(c, lid))
    await _ol(c, sahip)
    v = await bidding.view(c, lid)
    assert v["winner"]["name"] == "Mehmet Kaya" and v["answer_by"]
    # Eski kosulla teklif vermis kazananin adi kimseye gitmez
    await c.execute("RESET ROLE")
    await c.execute("UPDATE core.bids SET terms = 'b2' WHERE listing_id = %s", (lid,))
    await _ol(c, ayse)
    assert "winner_face" not in await bidding.public(c, lid)


async def test_cevap_vermeyen_ilan_hatirlatilir_kapanir_ve_ucret_doner(c):
    await _ucret(c)
    sahip, iid, lid, _ = await _yayinda(c, best="low")
    ayse, mehmet = await _kisi(c, NO["ayse"]), await _kisi(c, NO["mehmet"])
    for o, kim, t in ((ayse, "ayse", 9_000), (mehmet, "mehmet", 8_000)):
        await _yukle(c, o, 1000)
        await _teklif(c, o, lid, t, kim, fee_kurus=200)
    await _bitir(c, lid)
    await c.execute("SELECT core.biddings_due(200)")
    await _sure(c, lid, "47 hours")
    assert any("yazmanı bekliyor" in h for h in await _haber(c, sahip))
    await c.execute("RESET ROLE")
    assert (await (await c.execute("SELECT status FROM core.biddings WHERE listing_id = %s", (lid,))).fetchone())["status"] == "won"
    await _sure(c, lid, "-1 minute")
    r = await (await c.execute("SELECT i.phase, i.result ->> 'outcome' AS o, b.status, b.silent FROM core.intents i, core.biddings b WHERE i.id = %s AND b.listing_id = %s",
                               (iid, lid))).fetchone()
    assert (r["phase"], r["o"], r["status"], r["silent"]) == ("done", "no_answer", "dropped", True)
    assert await _kredi(c, ayse) == 1000 and await _kredi(c, mehmet) == 1000
    assert any("yazmadı" in h and "krediye döndü" in h for h in await _haber(c, mehmet))
    await _ol(c, ayse)
    assert "yazmadı" in (await bidding.public(c, lid))["line"]
    # Sicili sonraki ilaninda, teklif vermeden once gorunur
    await c.execute("RESET ROLE")
    iki = await _is(c, sahip, _islem("low"), [], matrix={"object": "ofis boyası", "action": "yaptırmak"})
    await _ol(c, sahip)
    await bidding.save(c, sahip, iki, SetupIn(start=5_000, step=100, days=7))
    await match.set_visibility(c, sahip, iki, on=True, accept_terms=True)
    l2 = UUID((await (await c.execute("SELECT constraints ->> 'listing_id' AS l FROM core.intents WHERE id = %s", (iki,))).fetchone())["l"])
    await _ol(c, ayse)
    assert (await bidding.public(c, l2))["owner_silent"] == 1


@pytest.mark.parametrize("taraf", ["sahip", "kazanan"])
async def test_gorustuk_denince_is_cevapsizliktan_kapanmaz(c, taraf):
    sahip, _, lid, _ = await _yayinda(c)
    ayse, mehmet = await _kisi(c, NO["ayse"]), await _kisi(c, NO["mehmet"])
    await _teklif(c, mehmet, lid, 10_000, "mehmet")
    await _teklif(c, ayse, lid, 11_000)
    await _bitir(c, lid)
    await c.execute("SELECT core.biddings_due(200)")
    await _ol(c, mehmet)
    with pytest.raises(FlowError):                                                # kaybeden diyemez
        await bidding.talked(c, mehmet, lid)
    o = sahip if taraf == "sahip" else ayse
    await _ol(c, o)
    assert "answer_by" not in await bidding.talked(c, o, lid)
    await _sure(c, lid, "-1 minute")
    assert (await (await c.execute("SELECT status FROM core.biddings WHERE listing_id = %s", (lid,))).fetchone())["status"] == "won"


async def test_144ten_once_kazanilan_is_kendiliginden_kapanmaz_ve_adimi_onaylanan_gorusmustur(c):
    _, _, l1, _ = await _yayinda(c)
    _, _, l2, _ = await _yayinda(c)
    ayse = await _kisi(c, NO["ayse"])
    for lid in (l1, l2):
        await _teklif(c, ayse, lid, 10_000)
        await _bitir(c, lid)
    await c.execute("SELECT core.biddings_due(200)")
    await c.execute("UPDATE core.biddings SET answer_by = NULL WHERE listing_id = %s", (l1,))
    await c.execute("SELECT core.biddings_due(200)")
    await _ol(c, ayse)
    v = await bidding.view(c, l2)
    await bidding.confirm(c, ayse, verified=True, listing_id=l2, step=v["steps"]["current"], decision="confirm")
    await _sure(c, l2, "-1 minute")
    cur = await c.execute("SELECT status FROM core.biddings WHERE listing_id = ANY (%s)", ([l1, l2],))
    assert [r["status"] for r in await cur.fetchall()] == ["won", "won"]


# --- Secmeli depozito ve celisen sozler
async def _depozitolu(c, sayi: int = 2, kisi: int = 5):
    """Depozitolu ters ihale, iki teklif, sure bitmis: (sahip, is, ilan, kazanan, kaybeden)."""
    await _ucret(c, kurus=1001, kalem="bid_deposit")      # kisi basi
    sahip, iid, lid, _ = await _yayinda(c, best="low")
    await c.execute("RESET ROLE")
    await c.execute("INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at) VALUES (%s, 'phone', %s, now())", (sahip, phone_hmac("+905320000013")))
    await _yukle(c, sahip, 10_000)
    await _ol(c, sahip)
    d = (await bidding.public(c, lid))["deposit"]
    assert d["state"] == "offer" and d["ask"]["unit_kurus"] == 1001
    assert [(s["places"], s["enough"]) for s in d["ask"]["sizes"]] == [(5, True), (10, False), (20, False)]
    with pytest.raises(FlowError):                                                # gordugu tutar eskimis
        await bidding.deposit_set(c, sahip, lid, True, 900, kisi, verified=True)
    with pytest.raises(FlowError):                                                # secenekte olmayan kisi sayisi
        await bidding.deposit_set(c, sahip, lid, True, 1001, 3, verified=True)
    assert (await bidding.deposit_set(c, sahip, lid, True, 1001, kisi, verified=True))["deposit"]["state"] == "on"
    assert await _kredi(c, sahip) == 10_000 - 1001 * kisi
    ayse, mehmet = await _kisi(c, NO["ayse"]), await _kisi(c, NO["mehmet"])
    for o, kim, t in ((ayse, "ayse", 9_000), (mehmet, "mehmet", 8_000))[:sayi]:
        await _teklif(c, o, lid, t, kim)
    return sahip, iid, lid, mehmet, ayse


async def _son(c, lid) -> None:
    await _bitir(c, lid)
    await c.execute("SELECT set_config('app.owner_id', '', true)")
    await c.execute("SELECT core.biddings_due(200)")


async def _temiz(c) -> None:
    await c.execute("RESET ROLE")
    kotu = await (await c.execute("SELECT * FROM core.credit_audit() WHERE check_name IN ('lot_negative', 'hold_closed_twice', 'spend_without_release')")).fetchall()
    assert kotu == []


async def test_depozito_teklif_gelmeden_geri_alinir_sonra_alinmaz(c):
    sahip, _, lid, mehmet, _ = await _depozitolu(c, 0)
    assert (await bidding.deposit_set(c, sahip, lid, False, None, verified=True))["deposit"]["state"] == "offer" and await _kredi(c, sahip) == 10_000
    await bidding.deposit_set(c, sahip, lid, True, 1001, 5, verified=True)                           # yeniden ayirabilir
    await _ol(c, mehmet)
    d = (await bidding.public(c, lid))["deposit"]
    assert d["state"] == "on" and "10,01 TL" in d["say"] and "ask" not in d
    with pytest.raises(FlowError):                                                # baskasi dokunamaz
        await bidding.deposit_set(c, mehmet, lid, False, None, verified=True)
    await _teklif(c, mehmet, lid, 9_000, "mehmet")
    await _ol(c, sahip)
    with pytest.raises(FlowError, match="Teklif geldi"):
        await bidding.deposit_set(c, sahip, lid, False, None, verified=True)


@pytest.mark.parametrize("son", ["teklif gelmedi", "kaldirildi", "kazanan vazgecti", "sahibi birakti", "tamamlandi"])
async def test_depozito_cevapsizlik_disinda_hep_geri_doner(c, son):
    sahip, iid, lid, mehmet, _ = await _depozitolu(c, 0 if son == "teklif gelmedi" else 2)
    if son == "kaldirildi":
        await _ol(c, sahip)
        await match.set_visibility(c, sahip, iid, on=False)
    else:
        await _son(c, lid)
    if son in ("kazanan vazgecti", "tamamlandi"):
        await _ol(c, mehmet)
        adim = (await bidding.view(c, lid))["steps"]["current"]
        await bidding.confirm(c, mehmet, verified=True, listing_id=lid, step=adim, decision="confirm" if son == "tamamlandi" else "decline")
    if son == "tamamlandi":
        await _ol(c, sahip)
        await outcomes.step_confirm(c, sahip, iid, adim)
    if son == "sahibi birakti":
        await _ol(c, sahip)
        await outcomes.match_leave(c, iid, sahip)
    assert await _kredi(c, sahip) == 10_000 and await _kredi(c, mehmet) == 0
    assert (await bidding.public(c, lid, mehmet))["status"] != "open"
    await _temiz(c)


async def test_cevapsiz_kalinca_depozito_teklif_verenlere_hediye_olur(c):
    sahip, _, lid, mehmet, ayse = await _depozitolu(c)
    await _son(c, lid)
    await _sure(c, lid, "-1 minute")
    assert await _kredi(c, sahip) == 10_000 - 2 * 1001                            # yalniz iki kisinin payi yandi, kalani dondu
    assert await _kredi(c, mehmet) == 1001 and await _kredi(c, ayse) == 1001
    await _ol(c, ayse)
    assert "10,01 TL hediye kredi" in (await bidding.public(c, lid))["line"]
    assert any("20,02 TL kadarı yandı, kalanı sana döndü" in h for h in await _haber(c, sahip))
    await c.execute("RESET ROLE")
    await c.execute("SELECT core.biddings_due(200)")                               # ikinci kez dagilmaz
    assert await _kredi(c, ayse) == 1001
    await _temiz(c)


async def test_depozito_yetmeyince_sonrakiler_guvencesiz_teklif_verir(c):
    await c.execute("RESET ROLE")
    await c.execute("""UPDATE core.nodes SET attributes = jsonb_set(attributes, '{steps}', (SELECT jsonb_agg(CASE WHEN s ? 'bid' THEN
                         jsonb_set(s, '{bid,places}', '[1, 5]') ELSE s END ORDER BY i) FROM jsonb_array_elements(attributes -> 'steps') WITH ORDINALITY t(s, i)))
                        WHERE owner_id IS NULL AND kind = 'action' AND attributes -> 'steps' @> '[{"bid": {}}]'""")
    await _ucret(c, kurus=1001, kalem="bid_deposit")
    sahip, _, lid, _ = await _yayinda(c, best="low")
    await c.execute("RESET ROLE")
    await c.execute("INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at) VALUES (%s, 'phone', %s, now())", (sahip, phone_hmac("+905320000013")))
    await _yukle(c, sahip, 10_000)
    await _ol(c, sahip)
    await bidding.deposit_set(c, sahip, lid, True, 1001, 1, verified=True)
    ayse, mehmet = await _kisi(c, NO["ayse"]), await _kisi(c, NO["mehmet"])
    await _teklif(c, ayse, lid, 9_000, "ayse")
    await _ol(c, mehmet)
    assert "güvencesiz olur" in (await bidding.public(c, lid))["deposit"]["say"]                  # teklif vermeden once gorur
    await _teklif(c, mehmet, lid, 8_000, "mehmet")                                                # yer dolsa da teklif kapanmaz
    assert "güvencesiz" in (await bidding.public(c, lid))["deposit"]["say"]
    await _ol(c, ayse)
    assert "Teklifin güvenceli" in (await bidding.public(c, lid))["deposit"]["say"]               # onun yeri gecilse de durur
    await _ol(c, sahip)
    assert "yer doldu" in (await bidding.public(c, lid))["deposit"]["say"]
    await _ucret(c, kurus=3000, kalem="bid_deposit")                                              # kalemin fiyati degisti: eklenen de ilk pay kadar
    await _ol(c, sahip)
    d = (await bidding.deposit_set(c, sahip, lid, True, 1001, 5, verified=True))["deposit"]
    assert d["places"] == 6 and await _kredi(c, sahip) == 10_000 - 6 * 1001
    await _ol(c, mehmet)
    assert "Teklifin güvenceli" in (await bidding.public(c, lid))["deposit"]["say"]
    await _son(c, lid)
    await _sure(c, lid, "-1 minute")
    assert await _kredi(c, sahip) == 10_000 - 2 * 1001
    assert await _kredi(c, mehmet) == 1001 and await _kredi(c, ayse) == 1001
    await _temiz(c)


async def test_guvencesiz_teklif_verene_hediye_verilmez(c):
    sahip, _, lid, mehmet, ayse = await _depozitolu(c)
    await c.execute("RESET ROLE")
    await c.execute("UPDATE core.biddings SET deposit_places = 1 WHERE listing_id = %s", (lid,))
    await _son(c, lid)
    await _sure(c, lid, "-1 minute")
    assert await _kredi(c, ayse) == 1001 and await _kredi(c, mehmet) == 0                         # once teklif veren
    assert await _kredi(c, sahip) == 10_000 - 1001
    await _ol(c, mehmet)
    assert "hediye" not in (await bidding.public(c, lid))["line"]
    await _temiz(c)


async def test_hatirlatma_gitmeden_kapanmaz_ve_gizlenen_ilan_cevapsiz_sayilmaz(c):
    sahip, _, lid, _, ayse = await _depozitolu(c)
    await _son(c, lid)
    await c.execute("UPDATE core.biddings SET answer_by = now() - interval '5 days', remind_at = now() - interval '7 days' WHERE listing_id = %s", (lid,))      # site bu sure kapali kalmis
    await c.execute("SELECT core.biddings_due(200)")
    r = await (await c.execute("SELECT status, nudged_at, answer_by > now() + interval '23 hours' AS ek FROM core.biddings WHERE listing_id = %s", (lid,))).fetchone()
    assert r["status"] == "won" and r["nudged_at"] and r["ek"]
    await c.execute("UPDATE core.nodes SET attributes = attributes || '{\"moderation\": {}}' WHERE id = %s", (lid,))
    await _sure(c, lid, "-1 minute")
    r = await (await c.execute("SELECT status, silent FROM core.biddings WHERE listing_id = %s", (lid,))).fetchone()
    assert (r["status"], r["silent"]) == ("dropped", False)
    assert await _kredi(c, sahip) == 10_000 and await _kredi(c, ayse) == 0


async def test_sahibi_gorustuk_kazanan_aramadi_derse(c):
    await _ucret(c)
    sahip, iid, lid, _ = await _yayinda(c, best="low")
    ayse = await _kisi(c, NO["ayse"])
    await _yukle(c, ayse, 1000)
    await _teklif(c, ayse, lid, 9_000, fee_kurus=200)
    await _son(c, lid)
    await _ol(c, ayse)
    with pytest.raises(FlowError):                                                # sahibi bir sey demeden: sure zaten isliyor
        await bidding.talked(c, ayse, lid, False)
    await _ol(c, sahip)
    await bidding.talked(c, sahip, lid)
    with pytest.raises(FlowError):
        await bidding.talked(c, sahip, lid, False)
    assert any("görüştüğünü söyledi" in h for h in await _haber(c, ayse))
    v = await bidding.talked(c, ayse, lid, False)
    assert v["denied"] and "can_deny" not in v
    assert any("ulaşmadığını söyledi" in h for h in await _haber(c, sahip))
    await outcomes.match_leave(c, iid, sahip)                                     # is tamamlanmadi: ucret doner, kayit kalir
    assert await _kredi(c, ayse) == 1000
    await c.execute("RESET ROLE")
    iki = await _is(c, sahip, _islem("low"), [], matrix={"object": "ofis boyası", "action": "yaptırmak"})
    await _ol(c, sahip)
    await bidding.save(c, sahip, iki, SetupIn(start=5_000, step=100, days=7))
    await match.set_visibility(c, sahip, iki, on=True, accept_terms=True)
    l2 = UUID((await (await c.execute("SELECT constraints ->> 'listing_id' AS l FROM core.intents WHERE id = %s", (iki,))).fetchone())["l"])
    await _ol(c, ayse)
    v = await bidding.public(c, l2)
    assert v["owner_denied"] == 1 and "owner_silent" not in v


async def test_sahibi_aramadan_birakirsa_kazanan_bildirir(c):
    sahip, iid, lid, _ = await _yayinda(c, best="low")
    ayse = await _kisi(c, NO["ayse"])
    await _teklif(c, ayse, lid, 9_000)
    await _son(c, lid)
    await _ol(c, sahip)
    await outcomes.match_leave(c, iid, sahip)
    await _ol(c, ayse)
    assert (await bidding.public(c, lid))["can_deny"]
    assert "can_deny" not in await bidding.talked(c, ayse, lid, False)


async def test_kural_islem_kaydindadir(c):
    """Kaydinda cevap suresi, ucret ve depozito olmayan islemde hicbiri calismaz; kod islem adi bilmez (N3)."""
    await _ucret(c)
    await _ucret(c, kurus=5000, kalem="bid_deposit")
    await c.execute("RESET ROLE")
    await c.execute("""UPDATE core.nodes SET attributes = jsonb_set(attributes, '{steps}', (SELECT jsonb_agg(CASE WHEN s ? 'bid' THEN
                         jsonb_set(s, '{bid}', (s -> 'bid') - 'answer' - 'fee' - 'deposit' - 'places') ELSE s END ORDER BY i) FROM jsonb_array_elements(attributes -> 'steps') WITH ORDINALITY t(s, i)))
                        WHERE owner_id IS NULL AND kind = 'action' AND name = %s""", (_islem("low"),))
    sahip, _, lid, _ = await _yayinda(c, best="low")
    await _ol(c, sahip)
    assert "deposit" not in await bidding.public(c, lid)
    ayse = await _kisi(c, NO["ayse"])
    await _ol(c, ayse)
    assert "fee" not in await bidding.public(c, lid)
    await _teklif(c, ayse, lid, 9_000)
    await _son(c, lid)
    await c.execute("SELECT core.biddings_due(200)")
    r = await (await c.execute("SELECT status, answer_by, nudged_at FROM core.biddings WHERE listing_id = %s", (lid,))).fetchone()
    assert (r["status"], r["answer_by"], r["nudged_at"]) == ("won", None, None)


# --- 145: siradaki teklif, birakanin kaydi
NO["zeynep"] = "+905320000014"


async def _uclu(c, **more):
    """Uc teklif, sure bitmis, en iyisi mehmet: (sahip, is, ilan, mehmet, ayse, zeynep)."""
    sahip, iid, lid, _ = await _yayinda(c, best="low")
    ks = [await _kisi(c, NO[k]) for k in ("zeynep", "ayse", "mehmet")]
    for o, kim, t in zip(ks, ("zeynep", "ayse", "mehmet"), (9_000, 8_500, 8_000)):
        await _teklif(c, o, lid, t, kim, **more)
    await _son(c, lid)
    return sahip, iid, lid, ks[2], ks[1], ks[0]


async def _vazgec(c, o, lid) -> None:
    await _ol(c, o)
    v = await bidding.view(c, lid)
    await bidding.confirm(c, o, verified=True, listing_id=lid, step=v["steps"]["current"], decision="decline")


async def _sor(c, sahip, lid, on=True) -> dict:
    await _ol(c, sahip)
    return await bidding.next_ask(c, sahip, lid, on, verified=True)


async def _cevap_ver(c, o, lid, yes) -> dict:
    await _ol(c, o)
    return await bidding.offer_answer(c, o, lid, yes, verified=True)


async def test_kazanan_vazgecince_siradaki_kabul_eder_ve_is_onunla_biter(c):
    await _ucret(c, ucretsiz=5)
    sahip, iid, lid, mehmet, ayse, zeynep = await _uclu(c)
    await _vazgec(c, mehmet, lid)
    assert any("8.500 TL" in h for h in await _haber(c, sahip))
    v = await bidding.view(c, lid)
    assert (v["next_left"], v["next_top"]) == (2, 8_500)
    await _ol(c, ayse)
    with pytest.raises(FlowError):                                                # sorulmadan kabul edilmez, baskasi sorduramaz
        await bidding.offer_answer(c, ayse, lid, True, verified=True)
    with pytest.raises(FlowError):
        await bidding.next_ask(c, ayse, lid, True, verified=True)
    assert (await _sor(c, sahip, lid))["offer"]["amount"] == 8_500
    await _ol(c, zeynep)
    assert "offer" not in await bidding.public(c, lid)                             # sirasi gelmeyene gorunmez
    assert any("sıra sende" in h for h in await _haber(c, ayse))
    v = await _cevap_ver(c, ayse, lid, True)
    assert v["won"] and v["status"] == "won" and v["answer_by"] and "fee" not in v
    await _ol(c, sahip)
    v = await bidding.view(c, lid)
    assert v["winner"]["name"] == "Ayse Kaya" and v["top"] == 8_500
    assert any("Ayse" in h and "8.500" in h for h in await _haber(c, sahip))
    assert await _haber(c, mehmet) == []                                          # birakan artik haber almaz
    adim = v["steps"]["current"]
    await _ol(c, ayse)
    await bidding.confirm(c, ayse, verified=True, listing_id=lid, step=adim, decision="confirm")
    await _ol(c, sahip)
    await outcomes.step_confirm(c, sahip, iid, adim)
    assert (await bidding.view(c, lid))["status"] == "sold"
    await c.execute("RESET ROLE")
    assert (await (await c.execute("SELECT count(*) AS n FROM core.bid_fees WHERE listing_id = %s", (lid,))).fetchone())["n"] == 3      # yeniden alinmadi


async def test_istemezse_ya_da_sure_dolarsa_bir_sonrakine_sorulur(c):
    sahip, _, lid, mehmet, ayse, zeynep = await _uclu(c)
    await _vazgec(c, mehmet, lid)
    await _sor(c, sahip, lid)
    await _cevap_ver(c, ayse, lid, False)
    await _ol(c, zeynep)
    assert (await bidding.public(c, lid))["offer"]["amount"] == 9_000
    await c.execute("RESET ROLE")
    await c.execute("UPDATE core.biddings SET offer_by = now() - interval '1 minute' WHERE listing_id = %s", (lid,))
    await _ol(c, zeynep)
    with pytest.raises(FlowError, match="artık geçerli değil"):
        await bidding.offer_answer(c, zeynep, lid, True, verified=True)
    await c.execute("RESET ROLE")
    await c.execute("SELECT set_config('app.owner_id', '', true)")
    await c.execute("SELECT core.biddings_due(200)")
    assert any("onlarla da olmadı" in h or "verenlerle de olmadı" in h for h in await _haber(c, sahip))
    with pytest.raises(FlowError, match="başka teklif kalmadı"):
        await _sor(c, sahip, lid)
    await c.execute("RESET ROLE")                                                 # istememek kayda gecmez
    assert [r["bidder_id"] for r in await (await c.execute("SELECT bidder_id FROM core.bid_walks WHERE listing_id = %s", (lid,))).fetchall()] == [mehmet]


async def test_sahibi_vazgecer_ya_da_yeniden_yayinlarsa_soru_duser(c):
    sahip, iid, lid, mehmet, ayse, _ = await _uclu(c)
    await _vazgec(c, mehmet, lid)
    await _sor(c, sahip, lid)
    assert "offer" not in await _sor(c, sahip, lid, False)
    with pytest.raises(FlowError):
        await _cevap_ver(c, ayse, lid, True)
    await _sor(c, sahip, lid)
    await match.set_visibility(c, sahip, iid, on=True, accept_terms=True)
    await _ol(c, ayse)
    assert "offer" not in await bidding.public(c, lid)
    with pytest.raises(FlowError):
        await bidding.offer_answer(c, ayse, lid, True, verified=True)


async def _sicil(c, sahip, kim, o) -> dict:
    """Bu kisinin yeni bir ilandaki teklifinde ilan sahibinin gordugu."""
    s2, _, l2, _ = await _yayinda(c, best="low")
    await _teklif(c, o, l2, 9_000, kim)
    await _ol(c, s2)
    return (await bidding.rows(c, l2))[0]


async def test_kazanip_vazgecen_sonraki_teklifinde_gorunur(c):
    sahip, _, lid, mehmet, _, _ = await _uclu(c)
    await _vazgec(c, mehmet, lid)
    assert (await _sicil(c, sahip, "mehmet", mehmet))["left"] == 1
    await c.execute("RESET ROLE")                                                 # bunu kosullarda okumamis kazanan sayilmaz
    await c.execute("UPDATE core.bid_walks SET terms = 'b3' WHERE bidder_id = %s", (mehmet,))
    assert "left" not in await _sicil(c, sahip, "mehmet", mehmet)


@pytest.mark.parametrize("itiraz", [False, True])
async def test_sahibinin_sozu_ancak_itiraz_edilmezse_gorunur(c, itiraz):
    sahip, iid, lid, mehmet, ayse, _ = await _uclu(c)
    await _ol(c, sahip)
    await outcomes.match_leave(c, iid, sahip)
    assert any("Doğru değilse" in h for h in await _haber(c, mehmet))
    await _sor(c, sahip, lid)
    await _cevap_ver(c, ayse, lid, True)                                           # is baskasina gecse de itiraz hakki durur
    if itiraz:
        await _ol(c, mehmet)
        assert "can_deny" not in await bidding.talked(c, mehmet, lid, False)
        await _ol(c, ayse)
        assert "denied" not in await bidding.public(c, lid)                        # yeni kazananin isine karismaz
    assert "failed" not in await _sicil(c, sahip, "mehmet", mehmet)                 # 3 gun dolmadan gorunmez
    await c.execute("RESET ROLE")
    await c.execute("UPDATE core.bid_walks SET at = now() - interval '4 days' WHERE bidder_id = %s", (mehmet,))
    assert (await _sicil(c, sahip, "mehmet", mehmet)).get("failed") == (None if itiraz else 1)


async def _sonraki_ilan(c, sahip) -> UUID:
    """Ayni kisinin ayni roldeki yeni ilani."""
    await c.execute("RESET ROLE")
    iki = await _is(c, sahip, _islem("low"), [], matrix={"object": "ofis boyası", "action": "yaptırmak"})
    await _ol(c, sahip)
    await bidding.save(c, sahip, iki, SetupIn(start=5_000, step=100, days=7))
    await match.set_visibility(c, sahip, iki, on=True, accept_terms=True)
    return UUID((await (await c.execute("SELECT constraints ->> 'listing_id' AS l FROM core.intents WHERE id = %s", (iki,))).fetchone())["l"])


@pytest.mark.parametrize("ne_zaman", ["sure bitmeden", "kazanan belliyken"])
async def test_teklif_toplayan_vazgecerse_ucretler_doner_ve_sonraki_ilaninda_yazar(c, ne_zaman):
    await _ucret(c)
    sahip, iid, lid, _ = await _yayinda(c, best="low")
    ks = [await _kisi(c, NO[k]) for k in ("zeynep", "ayse", "mehmet")]
    for o, kim, t in zip(ks, ("zeynep", "ayse", "mehmet"), (9_000, 8_500, 8_000)):
        await _yukle(c, o, 1000)
        await _teklif(c, o, lid, t, kim, fee_kurus=200)
    if ne_zaman == "sure bitmeden":
        await _ol(c, sahip)
        await match.set_visibility(c, sahip, iid, on=False)
    else:
        await _son(c, lid)
        await _ol(c, sahip)
        assert "sonraki ilanlarında görünür" in (await jobs.give_up(c, sahip, iid))["reply"]
        await jobs.close_job(c, sahip, iid)
    for o in ks:
        assert await _kredi(c, o) == 1000
        await _ol(c, o)
        v = await bidding.public(c, lid)
        assert "krediye döndü" in v["line"] and "can_deny" not in v
        assert any(("kaldırdı" if ne_zaman == "sure bitmeden" else "vazgeçti") in h for h in await _haber(c, o))
    await c.execute("RESET ROLE")
    assert (await (await c.execute("SELECT count(*) AS n FROM core.bid_walks WHERE listing_id = %s", (lid,))).fetchone())["n"] == 0
    l2 = await _sonraki_ilan(c, sahip)
    await _ol(c, ks[0])
    assert (await bidding.public(c, l2))["owner_quit"] == 1
    await _temiz(c)


@pytest.mark.parametrize("son", ["teklif yok", "kazanan birakti", "bu kisiyle olmadi", "yonetim gizledi"])
async def test_vazgecme_sayilmayanlar(c, son):
    if son == "teklif yok":
        sahip, iid, lid, _ = await _yayinda(c, best="low")
        await _ol(c, sahip)
        await match.set_visibility(c, sahip, iid, on=False)
    else:
        sahip, iid, lid, mehmet, _, _ = await _uclu(c)
        if son == "kazanan birakti":
            await _vazgec(c, mehmet, lid)
        elif son == "yonetim gizledi":
            await c.execute("RESET ROLE")
            await c.execute("UPDATE core.nodes SET attributes = attributes || '{\"moderation\": {}}' WHERE id = %s", (lid,))
        await _ol(c, sahip)
        if son == "bu kisiyle olmadi":
            await outcomes.match_leave(c, iid, sahip)
        await jobs.close_job(c, sahip, iid)
    await c.execute("RESET ROLE")
    assert (await (await c.execute("SELECT quit_at FROM core.biddings WHERE listing_id = %s", (lid,))).fetchone())["quit_at"] is None


async def test_isi_toptan_kapatan_sahibi_kazanana_kayit_dusurmez(c):
    _, iid, lid, mehmet, _, _ = await _uclu(c)
    await c.execute("RESET ROLE")
    sahip = (await (await c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (iid,))).fetchone())["owner_id"]
    await c.execute("SELECT set_config('app.owner_id', %s, true)", (str(sahip),))
    await c.execute("UPDATE core.intents SET state = 'cancelled', phase = 'done' WHERE id = %s", (iid,))
    assert (await (await c.execute("SELECT count(*) AS n FROM core.bid_walks WHERE listing_id = %s", (lid,))).fetchone())["n"] == 0
