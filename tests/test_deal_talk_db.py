"""Anlasan iki taraf sitede yazisir, is bu yazismadan izlenir (147): numara gorunmez, kosul iki onayla degisir, sira kimde bellidir,
susan tarafa hatirlatilir ve is her durumda sonucla kapanir."""
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from app.agent import bidding
from app.rooms import MessageIn, RoomError, leaks, work
from tests.test_bidding_db import NO, _bitir, _kisi, _ol, _ver, _yayinda, c  # noqa: F401
from tests.test_flow_db import ADMIN

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


async def _kazandi(c, best="low"):
    """Suresi bitmis ilan, iki teklif: (sahip, is, ilan, kazanan, oteki, konusma)."""
    sahip, iid, lid, _ = await _yayinda(c, best=best)
    ayse, mehmet = await _kisi(c, NO["ayse"]), await _kisi(c, NO["mehmet"])
    await _ver(c, mehmet, lid, 9_500 if best == "low" else 10_000, "mehmet")
    await _ver(c, ayse, lid, 9_000 if best == "low" else 12_000)
    await _bitir(c, lid)
    await _ol(c, sahip)
    return sahip, iid, lid, ayse, mehmet, UUID((await bidding.view(c, lid))["talk"]["ref"])


async def _yaz(c, kim, oda, metin):
    await _ol(c, kim)
    return (await work.post(c, "deal", oda, MessageIn(text=metin)))["room"]


async def _oner(c, kim, oda, **kosul):
    await _ol(c, kim)
    return (await work.offer(c, kim, oda, work.OfferIn(terms=kosul)))["room"]["deal"]


async def _cevap(c, kim, oda, evet=True):
    await _ol(c, kim)
    o = (await work.view(c, "deal", oda))["room"]["deal"]["offer"]
    return (await work.answer(c, kim, oda, work.AnswerIn(offer=o["id"], yes=evet)))["room"]["deal"]


async def _gec(c, lid, gun: float) -> None:
    """Bu kadar gun gecmis gibi: konusma, oneri, onay ve sayaclar geriye alinir; takip bakar."""
    await c.execute("RESET ROLE")
    await c.execute("ALTER TABLE core.events DISABLE TRIGGER USER")
    await c.execute("""UPDATE core.events SET created_at = created_at - make_interval(hours => %s) WHERE kind IN ('room_msg', 'deal_offer', 'deal_answer', 'step_confirmed')""", (int(gun * 24),))
    await c.execute("ALTER TABLE core.events ENABLE TRIGGER USER")
    await c.execute("""UPDATE core.biddings SET follow_due = follow_due - make_interval(hours => %(s)s), talked_at = talked_at - make_interval(hours => %(s)s),
                         decided_at = decided_at - make_interval(hours => %(s)s), follow_key = follow_key WHERE listing_id = %(l)s""", {"s": int(gun * 24), "l": lid})
    # Sayacin anahtari olayin anindan kurulur: ayni sira sayilsin diye birlikte kayar
    await c.execute("""UPDATE core.biddings SET follow_key = split_part(follow_key, ':', 1) || ':' || (split_part(follow_key, ':', 2)::bigint - %s)
                        WHERE listing_id = %s AND follow_key IS NOT NULL""", (int(gun * 24) * 3600, lid))
    await _ol(c, None)
    await bidding.settle_due(c)


async def _haber(c, kim) -> list[str]:
    await _ol(c, kim)
    return [n["say"] for n in (await bidding.news(c, kim))["news"]]


async def _durum(c, lid, iid) -> tuple:
    await c.execute("RESET ROLE")
    r = await (await c.execute("""SELECT b.status, b.lapsed, i.state, i.result ->> 'outcome' AS son, i.result ->> 'declared_by' AS kim FROM core.biddings b, core.intents i
                                   WHERE b.listing_id = %s AND i.id = %s""", (lid, iid))).fetchone()
    return tuple(r.values())


def test_iletisim_kalibi():
    for t in ("0532 111 22 33", "beş değil 0 5 3 2 1 1 1 2 2 3 3", "+90(532)111-22-33", "bana yaz: a.b@c.com", "wa.me/905321112233", "www.sitem.com'dan bak"):
        assert leaks(t), t
    for t in ("Cumartesi 10:30'da gelirim", "15.000 TL olsun, 120 m² var", "TR33 0006 1005 1978 6457 8413 26 hesabıma", "3. kat daire 5, no: 12"):
        assert not leaks(t), t


async def test_iki_taraf_sitede_yazisir_numara_gecmez(c):  # noqa: F811
    sahip, iid, lid, ayse, mehmet, oda = await _kazandi(c)
    v = await bidding.view(c, lid)
    assert v["talk"]["turn"]["why"] == "write" and v["answer_by"] and "phone" not in v["winner"]
    r = await _yaz(c, ayse, oda, "Merhaba, hangi gün uygunsunuz?")                  # once kazanan yazabilir; ilan sahibinin suresi durmaz
    assert r["side"] == "provider" and r["counterpart"] == "Alıcı"
    await _ol(c, sahip)
    v = await bidding.view(c, lid)
    assert v["answer_by"] and v["talk"]["unread"] == 1
    assert (await work.inbox(c))[0]["kind"] == "deal"
    r = await _yaz(c, sahip, oda, "Cumartesi olur mu?")
    assert r["counterpart"] == "Ayse" and [i["text"] for i in r["items"] if i["type"] == "msg"] == ["Merhaba, hangi gün uygunsunuz?", "Cumartesi olur mu?"]
    v = await bidding.view(c, lid)
    assert "answer_by" not in v and v["talk"]["turn"]["why"] == "day" and v["talk"]["unread"] == 0      # "gorustuk" demek gerekmez
    for metin in ("0532 111 22 33", "wa.me/905321112233"):
        with pytest.raises(RoomError, match="Gönderilmedi"):
            await _yaz(c, ayse, oda, metin)
    await _yaz(c, ayse, oda, "Kaporayı IBAN'a yatırır mısın?")
    await _ol(c, sahip)
    assert (await work.view(c, "deal", oda))["room"]["items"][-1]["warn"]           # on odeme isteyen mesaja uyari
    for yabanci in (mehmet, None):                                                  # kaybeden ve ziyaretci goremez
        await _ol(c, yabanci)
        with pytest.raises(RoomError):
            await work.view(c, "deal", oda)


@pytest.mark.parametrize("best", ["low", "high"])
async def test_kosul_iki_onayla_degisir_ve_is_yeni_tutarla_biter(c, best):  # noqa: F811
    sahip, iid, lid, ayse, _, oda = await _kazandi(c, best)
    gun = datetime.now(timezone.utc) + timedelta(days=2)
    yeni = 9_200 if best == "low" else 10_200                                       # siradaki teklifin gerisine dusmez (149)
    d = await _oner(c, sahip, oda, day=gun.isoformat(), place="Atakum, sahil yolu 5")
    assert d["offer"]["mine"] and "answer_by" not in await bidding.view(c, lid)       # oneri de sozdur
    with pytest.raises(RoomError):                                                  # kendi onerisini kendi kabul edemez
        await _cevap(c, sahip, oda)
    assert any("önerdi: Gün ve saat:" in h for h in await _haber(c, ayse))
    d = await _oner(c, ayse, oda, amount=yeni, term="Malzeme benden")              # karsi oneri, bekleyenin yerine gecer
    assert d["offer"]["mine"]
    d = await _cevap(c, sahip, oda)
    assert [x["value"] for x in d["agreed"]] == [bidding.tl(yeni), "Malzeme benden"] and "Gün henüz belli değil" in d["say"]
    assert any("kabul etti" in h for h in await _haber(c, ayse))
    await _oner(c, sahip, oda, day=gun.isoformat())
    d = await _cevap(c, ayse, oda)
    assert "Gün belli" in d["say"] and len(d["agreed"]) == 3
    await c.execute("RESET ROLE")
    q = (await (await c.execute("SELECT constraints -> 'match' -> 'quote' AS q FROM core.intents WHERE id = %s", (iid,))).fetchone())["q"]
    assert (q["price"], q["price_won"]) == (yeni, 9_000 if best == "low" else 12_000)
    for kotu in ({"day": (gun - timedelta(days=9)).isoformat()}, {"day": "yarın"}, {"amount": 0}, {"baska": "x"}, {"term": "0532 111 22 33"}):
        with pytest.raises(RoomError):
            await _oner(c, sahip, oda, **kotu)
    # Gun gecer: iki tarafa da sorulur, ikisi konusmadan onaylar
    await _gec(c, lid, 1)
    await c.execute("RESET ROLE")
    await c.execute("""UPDATE core.biddings SET follow_due = now(), agreed = jsonb_set(agreed, '{terms,day}', to_jsonb(now() - interval '3 hours')) WHERE listing_id = %s""", (lid,))
    await _ol(c, None)
    await bidding.settle_due(c)
    for kim in (sahip, ayse):
        assert any("gün geçti" in h for h in await _haber(c, kim))
    step = (await work.view(c, "deal", oda))["room"]["deal"]["step"]
    await work.step(c, ayse, oda, work.StepIn(step=step["id"]), verified=True)
    await _ol(c, sahip)
    r = (await work.step(c, sahip, oda, work.StepIn(step=step["id"]), verified=True))["room"]
    assert any(i["text"].startswith("İş tamamlandı") for i in r["items"]) and (await _durum(c, lid, iid))[0] == "sold"
    await _ol(c, ayse)
    assert bidding.tl(yeni) in (await bidding.public(c, lid))["line"]


async def test_hic_cevap_vermeyen_kazanan_duser_siradakine_sorulur(c):  # noqa: F811
    sahip, iid, lid, ayse, mehmet, oda = await _kazandi(c)
    await _yaz(c, sahip, oda, "Merhaba")
    await _gec(c, lid, 0.5)
    assert not any("bekliyor" in h for h in await _haber(c, ayse))
    await _gec(c, lid, 1)
    assert any("cevabını bekliyor" in h for h in await _haber(c, ayse))
    await _gec(c, lid, 2.1)
    assert any("bırakmış sayılır" in h for h in await _haber(c, sahip))
    assert (await _durum(c, lid, iid))[0] == "won"
    await _gec(c, lid, 7.1)
    assert (await _durum(c, lid, iid))[:2] == ("dropped", "reply")
    assert any("cevap vermedi" in h and "Sıradaki" in h for h in await _haber(c, sahip))
    await _ol(c, ayse)
    assert "cevap vermedin" in (await bidding.public(c, lid))["line"]
    await _ol(c, sahip)
    await bidding.next_ask(c, sahip, lid, True, verified=True)
    await _ol(c, mehmet)
    v = await bidding.offer_answer(c, mehmet, lid, True, verified=True)
    assert v["talk"]["ref"] != str(oda) and v["talk"]["turn"]["why"] == "write" and "lapsed" not in v      # yeni kisiyle yeni konusma
    with pytest.raises(RoomError):
        await work.view(c, "deal", oda)


async def test_cevap_gelince_hatirlatma_bastan_baslar(c):  # noqa: F811
    sahip, iid, lid, ayse, _, oda = await _kazandi(c)
    await _yaz(c, sahip, oda, "Merhaba")
    await _gec(c, lid, 1.1)
    await _gec(c, lid, 2.1)
    await _yaz(c, ayse, oda, "Buradayım, kusura bakmayın")
    await _gec(c, lid, 0.5)
    assert not any("sırada" in h.lower() or "kapanır" in h for h in await _haber(c, ayse))
    await _gec(c, lid, 7)
    assert (await _durum(c, lid, iid))[0] == "won"                                  # bir adim atlamaz: once hatirlatir
    for kim in (sahip, ayse):
        assert any("Gün henüz belli değil" in h for h in await _haber(c, kim))


@pytest.mark.parametrize("onaylayan", ["sahip", "kazanan", None])
async def test_susulan_is_sonucla_kapanir(c, onaylayan):  # noqa: F811
    sahip, iid, lid, ayse, _, oda = await _kazandi(c)
    await _yaz(c, sahip, oda, "Merhaba")
    await _yaz(c, ayse, oda, "Merhaba, yarın gelirim")
    if onaylayan:
        kim = sahip if onaylayan == "sahip" else ayse
        await _ol(c, kim)
        adim = (await work.view(c, "deal", oda))["room"]["deal"]["step"]["id"]
        await work.step(c, kim, oda, work.StepIn(step=adim), verified=True)
    for gun in (1.1, 2.1, 7.1):
        await _gec(c, lid, gun)
    durum = await _durum(c, lid, iid)
    if onaylayan:
        assert durum == ("sold", "confirm", "closed", "one_word", "requester" if onaylayan == "sahip" else "provider")
    else:
        assert durum == ("dropped", "day", "cancelled", "no_word", "system")
        assert (await (await c.execute("SELECT count(*) AS n FROM core.bid_walks WHERE listing_id = %s", (lid,))).fetchone())["n"] == 0      # kimse suclanmaz
    for kim in (sahip, ayse):
        assert any("kapandı" in h for h in await _haber(c, kim))
    assert any("kapandı" in i["text"] for i in (await work.view(c, "deal", oda))["room"]["items"])


@pytest.mark.parametrize("yazan", ["sahip", "kazanan"])
async def test_sikayetle_kapanan_konusmada_susan_suclanmaz(c, yazan):  # noqa: F811
    sahip, iid, lid, ayse, _, oda = await _kazandi(c)
    await _yaz(c, sahip if yazan == "sahip" else ayse, oda, "Uygunsuz bir söz")
    await c.execute("RESET ROLE")
    await c.execute("""INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
                       SELECT id, 'system', 'platform', 'internal', 'room_blocked', jsonb_build_object('ref_kind', 'deal', 'room', %s::text, 'side', 'admin')
                         FROM core.nodes WHERE id = %s""", (str(oda), ayse))      # oda satirin sahibinindir: kazanan
    for kim in (sahip, ayse):
        await _ol(c, kim)
        assert (await bidding.view(c, lid))["talk"]["turn"]["why"] == "shut"
        with pytest.raises(RoomError):
            await work.post(c, "deal", oda, MessageIn(text="Merhaba"))
    await c.execute("RESET ROLE")
    await c.execute("UPDATE core.biddings SET follow_n = 2, follow_due = now(), follow_key = core.deal_key(core.deal_turn(biddings)) WHERE listing_id = %s", (lid,))
    await _ol(c, None)
    await bidding.settle_due(c)
    assert await _durum(c, lid, iid) == ("dropped", "shut", "cancelled", "no_word", "system")
    assert (await (await c.execute("SELECT count(*) AS n FROM core.bid_walks WHERE listing_id = %s", (lid,))).fetchone())["n"] == 0


async def test_suren_anlasmanin_konusmasi_silinmez(c):  # noqa: F811
    sahip, _, lid, ayse, _, oda = await _kazandi(c)
    await _yaz(c, sahip, oda, "Merhaba")
    await c.execute("RESET ROLE")
    await c.execute("SELECT core.work_room_purge(30)")
    say = "SELECT count(*) AS n FROM core.events WHERE payload ->> 'room' = %s"
    assert (await (await c.execute(say, (str(oda),))).fetchone())["n"] >= 1
    await c.execute("UPDATE core.biddings SET status = 'dropped', decided_at = now() - interval '200 days' WHERE listing_id = %s", (lid,))
    await c.execute("SELECT core.work_room_purge(30)")
    assert (await (await c.execute(say, (str(oda),))).fetchone())["n"] == 0


@pytest.mark.parametrize("sira", ["oneri", "onay", "gun"])
async def test_yazisirken_is_kapanmaz(c, sira):  # noqa: F811
    """Cevap bekleyen oneri, onay ya da gecmis gun varken yazilan her mesaj sayaci bastan baslatir, kapanisi yaklastirmaz."""
    sahip, iid, lid, ayse, _, oda = await _kazandi(c)
    await _yaz(c, sahip, oda, "Merhaba")
    await _yaz(c, ayse, oda, "Merhaba")
    if sira == "onay":
        await _ol(c, sahip)
        adim = (await work.view(c, "deal", oda))["room"]["deal"]["step"]["id"]
        await work.step(c, sahip, oda, work.StepIn(step=adim), verified=True)
    else:
        await _oner(c, sahip, oda, day=(datetime.now(timezone.utc) + timedelta(hours=30)).isoformat())
    if sira == "gun":
        await _cevap(c, ayse, oda)
        await c.execute("RESET ROLE")
        await c.execute("UPDATE core.biddings SET agreed = jsonb_set(agreed, '{terms,day}', to_jsonb(now() - interval '20 days')) WHERE listing_id = %s", (lid,))
    await _gec(c, lid, 0.05)      # onaydan, oneriden sonra bir saat gecer: denemede saat ilerlemez
    for _ in range(5):
        await _yaz(c, ayse, oda, "Henüz olmadı, konuşalım")
        await _gec(c, lid, 0)
    assert (await _durum(c, lid, iid))[:2] == ("won", None)
    for gun in (1.1, 2.1):
        await _gec(c, lid, gun)
    assert (await _durum(c, lid, iid))[0] == "won"
    await _gec(c, lid, 7.1)
    durum = await _durum(c, lid, iid)
    assert durum[0] == "dropped" and durum[3] == "no_word"      # yazan taraf susmus sayilmaz: onay tek basina "tamamlandi" yapmaz


async def test_ust_uste_yazmak_cevap_suresini_kisaltmaz(c):  # noqa: F811
    sahip, iid, lid, ayse, _, oda = await _kazandi(c)
    for _ in range(4):
        await _yaz(c, sahip, oda, "Merhaba, orada mısın?")
        await _gec(c, lid, 0.3)
    assert (await _durum(c, lid, iid))[:2] == ("won", None)
    for gun in (1.1, 2.1):
        await _gec(c, lid, gun)
    assert (await _durum(c, lid, iid))[0] == "won"
    await _gec(c, lid, 7.1)
    assert (await _durum(c, lid, iid))[:2] == ("dropped", "reply")
