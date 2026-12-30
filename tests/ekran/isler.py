"""Deneme isleri: tur ve islem adi yazmadan, sozlukteki tanima gore secilir. Yeni bir tur eklenince denemeler onu da kapsar."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import psycopg

from app import actions, catalog
from app.agent import listing_card
from app.agent.flow import answer_row
from app.agent.match import side_of
from app.places.tr import fold

ADMIN = os.environ.get("N3_TEST_ADMIN_URL")


def sunan_isler() -> list[tuple[str, str]]:
    """(tur, islem): tutari sorulan, sunan tarafta ilan acan butun birlesimler."""
    return [(t.key, k) for t in catalog.current().types.values() for k in sorted(t.routes)
            if actions.is_listing(k) and actions.money_question(k) and catalog.listing_fields(t.key)]


def sec(*, urun: bool) -> tuple[str, str]:
    """Urun duzeninde (secenekli) ya da genel duzende gorunen ilk tur ve islemi."""
    for key, kind in sunan_isler():
        s = catalog.listing_for(key)
        multi = [f for f in catalog.listing_fields(key) if f.type == "multi" and f.id in s.get("options", ())]
        if bool(s.get("face")) == urun and (not urun or len(multi) >= 2):
            return key, kind
    raise AssertionError("Sozlukte bu tanima uyan tur yok")


def cevap(comp, raw) -> dict:
    """Kartta verilmis cevap gibi (flow.answer_row)."""
    return {**answer_row(comp, {"state": "answered", "value": raw}), "shared": True}


def cevaplar(type_key: str, kind: str, *, tutar: int | None = 450, en_cok: int = 7) -> list[dict]:
    """Turun secmeli ve sayili alanlarina birer cevap; once alicinin sececegi alanlar."""
    s = catalog.listing_for(type_key)
    out = []
    for f in sorted(catalog.listing_fields(type_key), key=lambda f: f.id not in s.get("options", ())):
        c = listing_card.field_component(f)
        if c.type == "single_select":
            out.append(cevap(c, c.options[0].id))
        elif c.type == "multi_select":
            out.append(cevap(c, [o.id for o in c.options[:2]]))
        elif c.type == "number":
            out.append(cevap(c, 37))
    out = out[:en_cok]
    if tutar:
        out.append(cevap(listing_card.money_component(actions.money_question(kind)), tutar))
    return out


def kayit(type_key: str, kind: str, answers: list[dict]) -> dict:
    """Veritabani olmadan is satiri (match.preview, listing_text.facts bunu okur)."""
    t = catalog.get(type_key)
    return {"id": None, "kind": kind, "phase": "pick_providers", "role_name": "personal", "role_label": None, "role_sensitive": False,
            "goal_summary": "", "constraints": baglam(t, answers)}


def baglam(t, answers: list[dict]) -> dict:
    return {"type": t.key, "matrix": {"object": t.label.split(" / ")[0].lower()}, "facts": {}, "answers": answers,
            "place": {"city": "Samsun", "district": "Atakum", "by": "user"}}


async def yayin_adimi(ekran, *, urun: bool, tutar: int | None = 450) -> dict:
    """Ozeti onaylanmis, yayin adiminda duran is. Donus: id, tur, islem, cevaplar."""
    key, kind = sec(urun=urun)
    assert side_of(kind) == "supply"
    await ekran.guest()
    r = await ekran.api.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})
    assert r.status_code == 200, r.text
    iid, answers = r.json()["intent_id"], cevaplar(key, kind, tutar=tutar)
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("""UPDATE core.intents SET kind = %s, phase = 'pick_providers', state = 'awaiting_external',
                            constraints = (constraints - 'current_card_id') || %s::jsonb WHERE id = %s""",
                  (kind, json.dumps(baglam(catalog.get(key), answers)), iid))
    return {"id": iid, "tur": key, "islem": kind, "cevaplar": answers}


async def yayinla(ekran, iid: str) -> str:
    r = await ekran.api.post(f"/v1/jobs/{iid}/visibility", json={"on": True, "accept_terms": True})
    assert r.status_code == 200, r.text
    with psycopg.connect(ADMIN) as c:
        return c.execute("SELECT constraints ->> 'listing_id' FROM core.intents WHERE id = %s", (iid,)).fetchone()[0]


def yayinda(ad: str, tur, sehir: str, ilce: str, *, sunulan: list | None = None, tutar: str | None = None) -> str:
    """Baska birinin aramaya acik kaydi: sunulan verilirse isletme sayfasi, yoksa ilan."""
    from app.agent.booking import KIND

    yer, a = {"city": sehir, "district": ilce}, {"side": "supply", "type": tur.key, "topic": ad.lower(), "expires_at": "2099-01-01T00:00:00Z"}
    a |= {"kind": KIND, "search": True, "type_label": tur.label, "place": yer, "offerings": sunulan} if sunulan is not None else \
        {"search_terms": "g4", "area": yer, "fields": [{"label": "Fiyat", "value": tutar}] if tutar else []}
    with psycopg.connect(ADMIN, autocommit=True) as c:
        return str(c.execute("""WITH o AS (INSERT INTO core.nodes (id, owner_id, kind, name) SELECT u, u, 'person', 'Usta' FROM (SELECT gen_random_uuid() AS u) x RETURNING id)
            INSERT INTO core.nodes (owner_id, kind, name, status, visibility, city, district, attributes)
            SELECT id, 'listing', %s, 'active', 'public', %s, %s, %s FROM o RETURNING id""", (ad, sehir, ilce, json.dumps(a))).fetchone()[0])


def isletme_ekle(sehir: str, ilce: str, ad: str, telefon: str, adres: str, tur=None) -> str:
    """Rehbere (acik veri) bir isletme; tur, giris sayfasi olan ve rehber karsiligi bulunan ilk turdendir."""
    from uuid import uuid4

    t = tur or rehber_turu()
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SET ROLE n3_admin")
        src = c.execute("SELECT id FROM core.nodes WHERE owner_id IS NULL AND kind = 'data_source' AND name = 'overture_places'").fetchone()[0]
        no = c.execute("""INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, source_ref, source_confidence, city, district, attributes)
                     VALUES (%s, 'provider', %s, 'public', 'active', 'overture', %s, 0.9, %s, %s, %s) RETURNING id""",
                  (src, ad, "ov-" + uuid4().hex, sehir, ilce, json.dumps(
                      {"category": t.cats[0], "categories": [t.cats[0]], "phone": telefon, "phone_mobile": True, "address": adres}))).fetchone()[0]
        c.execute("RESET ROLE")
        c.execute("REFRESH MATERIALIZED VIEW core.place_areas")
    return str(no)


async def telefonu_dogrula(ekran, telefon: str) -> None:
    """Oturumdaki kisinin bu numarayi SMS koduyla dogrulamis hali (deneme sunucusunda SMS yoktur)."""
    import hashlib
    import hmac

    oz = hashlib.sha256(ekran.api.cookies["n3_oturum"].encode()).digest()
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("""INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at)
                     SELECT owner_id, 'phone', %s, now() FROM core.auth_tokens WHERE token_hash = %s""",
                  (hmac.new(b"t" * 64, telefon.encode(), hashlib.sha256).digest(), oz))


def randevulu_tur():
    """Rehber karsiligi olan ve randevu verilen ilk tur (sozlukten)."""
    from app import directory

    return next(t for t in directory.page_types() if t.cats and "booking" in t.capabilities and "booking" in directory.sentences(t))


def rehber_turu():
    """Giris sayfasi, isi baslatan dugmesi ve rehber karsiligi olan ilk tur."""
    from app import directory

    return next(t for t in directory.page_types() if t.parents and t.cats and directory.sentences(t))


@dataclass(frozen=True)
class Aranan:
    """Cumleyle aranabilen bir tur ve islem: secenekli bir ozelligi ve tutari var."""
    tur: str
    islem: str
    ozellik: str
    secenek: tuple[str, ...]

    @property
    def ad(self) -> str:
        return catalog.get(self.tur).label.split(" / ")[0]

    @property
    def on(self) -> str:
        return "kiralık " if actions.hold(self.islem) == "day_range" else ""

    def cumle(self, tutar: int, soz: str = "") -> str:
        """soz: yalniz bu denemenin kayitlarinin adinda gecen sozcuk (veritabaninda baska denemelerin kayitlari da vardir)."""
        return " ".join(f"sadece {self.on}{self.secenek[0]} {soz} {self.ad} {tutar} e kadar".split())

    def kayit(self, secenek: str, tutar: int, ad: str = "") -> dict:
        """Yayindaki kaydin yuzu (match.publish'in yazdigi alanlar)."""
        son = datetime.now(timezone.utc) + timedelta(days=5)
        return {"name": (self.on or "Satılık ").capitalize() + self.ad + ad, "attributes": {
            "side": "supply", "kind": self.islem, "type": self.tur, "topic": self.ad.lower(), "area": {"city": "Samsun", "district": "Atakum"},
            "expires_at": son.isoformat(), "role_label": "Kişisel", "title": self.ad,
            "fields": [{"label": self.ozellik, "value": secenek},
                       {"label": actions.money_question(self.islem)["label"], "value": f"{tutar:,} TL".replace(",", ".")}]}}


def aranabilir() -> list[Aranan]:
    out = []
    for key, kind in sunan_isler():
        for f in catalog.listing_fields(key):
            ops = tuple(o for o in f.options if o.isalpha() and fold(o) not in ("evet", "hayir", "var", "yok", "diger"))
            if f.type in ("choice", "multi") and len(ops) > 1:
                out.append(Aranan(key, kind, f.label, ops))
                break
    return out


async def yayindakiler(ekran_api, kayitlar: list[dict]) -> list[str]:
    """Baska bir kisinin yayindaki kayitlari (dogrudan veritabanina); donus kayit kimlikleri, verilen sirada."""
    r = await ekran_api.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum", "new": True})
    assert r.status_code == 200, r.text
    with psycopg.connect(ADMIN, autocommit=True) as c:
        sahip = c.execute("SELECT owner_id FROM core.intents WHERE id = %s", (r.json()["intent_id"],)).fetchone()[0]
        return [str(c.execute("""INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
                                 VALUES (%s,'listing',%s,'public','active','user',%s) RETURNING id""",
                              (sahip, k["name"], json.dumps(k["attributes"]))).fetchone()[0]) for k in kayitlar]
