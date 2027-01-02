"""Herkese acik kurumsal sayfalar: fiyatlar (satin alinabilir hizmet kredisi paketleri), hakkimizda, iletisim,
mesafeli satis sozlesmesi, on bilgilendirme formu, teslimat/iade/iptal, gizlilik ve KVKK aydinlatma metni.

Odeme kuruluslarinin (PayTR, iyzico) uye isyeri incelemesi bu sayfalari oturum acmadan gorur. Is modeli tek
cumledir ve butun metinler bununla tutarlidir: odeme yalniz platform ici hizmet kredisinin satin alinmasi icindir,
kredi odeme onaylaninca aninda hesaba tanimlanir, kargosu yoktur; ilandan satilan urun ayri anlatilir (tuketici mevzuati).

Kaynaklar:
  - Sirket bilgisi `sirket.json` (koseli parantezli deger = doldurulmamis yer tutucu; sayfada isaretli gorunur).
  - Satis kosullari yururlukteki kredi politikasindan (067 `core.credit_offer()`); politika acik degilse paket ve
    fiyat gosterilmez (onaylanmamis fiyat yayimlanmaz, 7.9), metinlerdeki iade suresi gibi kosullar tohumdan
    (`db/seed/credit.json`) okunur. Paket sirasi ve aciklama maddeleri yoneticiden (075). Fiyat kalemleri (ilan, sponsorlu yer ...) `core.credit_prices()`'tan.
  - Metinler `metinler/*.html`: duz HTML parcasi, `{{alan}}` yerine kacislanmis deger, `{{html_alan}}` yerine
    sunucuda kurulmus HTML gelir. Bilinmeyen alan sayfayi bozar (test yakalar).
"""
from __future__ import annotations

import html
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from app.cashbook import tl
from app.config import get_settings
from app.credit.packages import auto_notes, items, rights, rights_note, sold_out, terms

log = logging.getLogger("n3.legal")
HERE = Path(__file__).parent
TEXTS = HERE / "metinler"
SEED = HERE.parent.parent / "db" / "seed" / "credit.json"
TZ = timezone(timedelta(hours=3))

# Ziyaretcinin gordugu sira: alt bilgi ve sayfa basligi bu listeden kurulur.
# info: tanitim sayfasi; yalniz sitede bugun calisan ozelligi anlatir, listeleri modullerden ve vekil sozlugunden gelir.
PAGES: dict[str, dict] = {
    "nasil-calisir": {"title": "Niyetini Söyle, Asistanın Sonuca Götürsün", "short": "Asistan", "info": True,
                      "description": "Asistanın işini anlar, doğru kişileri bulur, teklif isteğini hazırlar, gelenleri "
                                     "karşılaştırır; sen seçer ve onaylarsın. Form yok, filtre yok."},
    "isletme-asistani": {"title": "İşletmenin Hafızası ve Asistanı", "short": "İşletme asistanı", "info": True,
                         "description": "Müşteri geçmişi, tedarikçi kayıtları, sipariş takibi tek yerde. Çeşitli İlanlar "
                                        "işletmenin hafızası olur; sohbete yazar, kaydını bulursun."},
    "ajan": {"title": "Ajanın Pazarlığı Hazırlar, Sen Onaylarsın", "short": "Ajan", "info": True,
             "description": "Ajanın gelen istekleri toplar, teklifleri karşılaştırır, pazarlıkta karşı teklifi yazar. "
                            "Göndermek ve onaylamak sende; son sözü hep sen söylersin."},
    "fiyatlar": {"title": "Fiyatlar ve hizmet kredisi paketleri", "short": "Fiyatlar",
                 "description": "İşletmeler için hizmet kredisi paketleri ve platform hizmetlerinin fiyatları. "
                                "Kredi ödeme onaylanınca anında hesabınıza tanımlanır; fiziksel ürün yoktur."},
    "hakkimizda": {"title": "Hakkımızda", "short": "Hakkımızda",
                   "description": "Çeşitli İlanlar kişisel asistanınızdır: kişi, işletme, yarı kurum, kurum ve yapay zekâ vekili aynı ekrandan iş yapar; "
                                  "her iş bir sonuçla kapanır."},
    "iletisim": {"title": "İletişim ve şirket bilgileri", "short": "İletişim",
                 "description": "Şirket unvanı, adres, telefon, e-posta ve vergi bilgileri."},
    "mesafeli-satis-sozlesmesi": {"title": "Mesafeli satış sözleşmesi", "short": "Mesafeli satış sözleşmesi",
                                  "description": "Hizmet kredisi satışına ilişkin mesafeli satış sözleşmesi."},
    "on-bilgilendirme-formu": {"title": "Ön bilgilendirme formu", "short": "Ön bilgilendirme formu",
                               "description": "Hizmet kredisi satın almadan önce bilmeniz gerekenler."},
    "teslimat-iade-ve-iptal": {"title": "Teslimat, iade ve iptal koşulları", "short": "Teslimat, iade ve iptal",
                               "description": "Kredi anında tanımlanır. Kullanılmayan kredinin iadesi ve iptal koşulları."},
    "gizlilik-ve-kvkk": {"title": "Gizlilik politikası ve KVKK aydınlatma metni", "short": "Gizlilik ve KVKK",
                         "description": "Kişisel verilerin hangi amaçla işlendiği, kimlere aktarıldığı, saklama süreleri ve haklarınız."},
}
PSP_NAMES = "PayTR ve iyzico"          # anahtar girilmemis gelistirme ortaminda; canlida psp_names()
PSP_LABELS = (("paytr", "PayTR"), ("iyzico", "iyzico"))


def psp_names() -> str:
    """Metinlerde adi gecen odeme kuruluslari: anahtari sunucuda girilmis olanlar ve N3_PSP_SHOWN'dakiler (basvuru
    incelemesi suresince). Kapanan kurulusun adi yazilmaz. Hicbiri yoksa (gelistirme) PSP_NAMES."""
    from app import payments
    shown = {x.strip().lower() for x in (get_settings().psp_shown or "").split(",") if x.strip()}
    names = [label for key, label in PSP_LABELS if key in shown or payments.configured(key)]
    return " ve ".join(names) if names else PSP_NAMES
# Kurulusun uye isyeri sozlesmesinin sitede istedigi cumle ve baglanti (PayTR 10.3). Yalniz acik olan kurulus icin yazilir.
PSP_SAYS = {"paytr": ("Bu internet sitesinde/uygulamadaki ödeme hizmetleri PAYTR Ödeme ve Elektronik Para Kuruluşu A.Ş. tarafından sağlanmaktadır.",
                      "https://www.paytr.com", "paytr.com")}


# ---------------------------------------------------------------------------
# Sirket bilgisi
# ---------------------------------------------------------------------------
REQUIRED = ("unvan", "adres", "il", "telefon", "eposta", "kvkk_eposta", "vergi_dairesi", "vergi_no", "mersis_no", "yururluk")
OPTIONAL = ("ticaret_sicil_no", "kep")


@lru_cache(maxsize=1)
def company() -> dict[str, str]:
    raw = json.loads((HERE / "sirket.json").read_text(encoding="utf-8"))
    out = {"marka": str(raw.get("marka") or "Çeşitli İlanlar")}
    for k in (*REQUIRED, *OPTIONAL):
        out[k] = " ".join(str(raw.get(k) or "").split())
    return out


def is_placeholder(v: str) -> bool:
    return not v or v.startswith("[")


def missing() -> list[str]:
    """Doldurulmamis zorunlu sirket alanlari (yer tutucu ya da bos)."""
    c = company()
    return [k for k in REQUIRED if is_placeholder(c[k])]


def _v(value: object) -> str:
    """Kacislanmis deger; yer tutucu isaretli gorunur (doldurulmasi gerektigi belli olsun)."""
    s = html.escape(str(value), quote=True)
    return f'<mark class="ph">{s}</mark>' if str(value).startswith("[") else s


def seller_html() -> str:
    """Satici / veri sorumlusu kimligi (sozlesme, on bilgilendirme, iletisim, aydinlatma metninde ayni blok)."""
    c = company()
    rows = [("Unvan", c["unvan"]), ("Marka", c["marka"]), ("Adres", c["adres"]), ("Telefon", c["telefon"]),
            ("E-posta", c["eposta"]), ("Vergi dairesi / no", None), ("MERSİS no", c["mersis_no"]),
            ("Ticaret sicil no", c["ticaret_sicil_no"]), ("KEP adresi", c["kep"]), ("İnternet sitesi", _site())]
    out = []
    for k, v in rows:
        if k == "Vergi dairesi / no":
            out.append(f"<dt>{k}</dt><dd>{_v(c['vergi_dairesi'])} / {_v(c['vergi_no'])}</dd>")
        elif v:
            out.append(f"<dt>{k}</dt><dd>{_v(v)}</dd>")
    return '<dl class="seller">' + "".join(out) + "</dl>"


def _site() -> str:
    from app import seo
    return seo.base()


# ---------------------------------------------------------------------------
# Satis kosullari (yururlukteki politika; yoksa tohum) ve fiyat kalemleri
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def seed_policy() -> dict:
    return json.loads(SEED.read_text(encoding="utf-8"))["policy"]


_CACHE: dict = {"at": 0.0, "val": None}
CACHE_SECONDS = 60


async def _load_offer() -> tuple[dict | None, list[dict], bool]:
    """Veritabanindan (oturumsuz): yururlukteki politika, aktif fiyat kalemleri ve odeme alinip alinamadigi."""
    from app import credit
    from app.db.pool import anon_tx
    from app.payments import settings as pay_settings
    async with anon_tx() as conn:
        pol = (await (await conn.execute("SELECT core.credit_offer() AS o")).fetchone())["o"]
        prices = await credit.prices(conn)
        ready = (await pay_settings.load(conn)).ready
    return pol, prices, ready


async def offer() -> dict:
    """Sayfalarin okudugu satis kosullari. Veritabanina ulasilamazsa (ya da 067 kurulu degilse) satis kapali
    gorunur ve metinler tohum kosullariyla kurulur; sayfa yine acilir."""
    now = time.monotonic()
    if _CACHE["val"] is not None and now - _CACHE["at"] < CACHE_SECONDS:
        return _CACHE["val"]
    pol, prices, ready = None, [], False
    try:
        pol, prices, ready = await _load_offer()
    except Exception as e:   # noqa: BLE001  sayfa her durumda acilmali
        log.warning("kredi teklifi okunamadi: %s", e)
    active = bool(pol and pol.get("topup_open"))
    terms = {**seed_policy(), **({k: v for k, v in pol.items() if v is not None} if active else {})}
    packs = [p for p in items(pol) if not p.get("hidden")] if active else []      # baglantiyla satilan paket listelenmez (091)
    val = {"policy_open": active, "open": active and ready,
           "packages": [p["amount_kurus"] for p in packs], "notes": {p["amount_kurus"]: p["notes"] for p in packs},
           "bonus": {p["amount_kurus"]: p["bonus_kurus"] for p in packs if p["bonus_kurus"]},
           "info": {p["amount_kurus"]: p for p in packs}, "units": (pol or {}).get("right_units") or {},
           "terms": terms, "prices": prices}
    _CACHE.update(at=now, val=val)
    return val


def _pct(rate: float | int | str | None) -> str:
    r = float(rate or 0) * 100
    return "%" + (f"{r:.0f}" if r == int(r) else f"{r:.1f}".replace(".", ","))


def vat_split(kurus: int, rate: float) -> tuple[int, int]:
    """KDV dahil tutardan (net, KDV), kurus. Fatura hesabiyla ayni yuvarlama: KDV = toplam - net."""
    net = round(kurus / (1 + float(rate)))
    return net, kurus - net


def credits(kurus: int) -> str:
    lira, k = divmod(int(kurus), 100)
    return f"{lira:,}".replace(",", ".") + (f",{k:02d}" if k else "")


def _says_html() -> str:
    """Isletme asistaninin anladigi hazir cumleler: modullerin kendi tanimindan (Act.say); yeni modul kendiliginden girer."""
    from app import modules

    mods = sorted((m for m in modules.REGISTRY.values() if any(a.say for a in m.actions)), key=lambda m: m.order)
    out, seen = [], set()
    for m in mods:
        says = [a.say for a in m.actions if a.say and a.say not in seen]   # randevu ve kiralama ayni cumleyi kullanir
        seen.update(says)
        if says:
            out.append(f"<li><b>{html.escape(m.label)}:</b> " + ", ".join(f"“{html.escape(x)}”" for x in says) + "</li>")
    return "<ul>" + "".join(out) + "</ul>"


def _skills_html() -> str:
    """Vekilin yapabildigi isler: vekil sozlugunden (agent_skills.json)."""
    raw = json.loads((SEED.parent / "agent_skills.json").read_text(encoding="utf-8"))["skills"]
    return "<ul>" + "".join(f"<li>{html.escape(x['label'])}</li>"
                            for x in sorted(raw.values(), key=lambda x: x.get("order", 99))) + "</ul>"


def _fields(o: dict) -> dict[str, str]:
    """Metinlerdeki {{alan}} degerleri (kacislanmis) ve {{html_alan}} bloklari."""
    t = o["terms"]
    c = company()
    s = get_settings()
    lot = t.get("lot_valid_days")
    days = int(t.get("refund_window_days") or 0)
    f = {k: _v(v) for k, v in c.items()}
    f.update({
        "html_asistan_cumleleri": _says_html(),
        "html_vekil_isleri": _skills_html(),
        "site": _v(_site()),
        "psp": psp_names(),
        "kdv": _pct(t.get("vat_rate")),
        "iade_gun": str(days),
        "iade_ay": str(int(t.get("refunds_per_month") or 0)),
        "gecerlilik": "süresizdir; kullanılana kadar hesabınızda kalır" if not lot
                      else f"yüklemeden itibaren {int(lot)} gündür",
        "tek_yukleme": tl(int(t.get("max_topup_kurus") or 0)),
        "en_cok_bakiye": tl(int(t.get("max_balance_kurus") or 0)),
        "odeme_sure": str(int(t.get("payment_ttl_minutes") or 30)),
        "metin_surumu": _v(t.get("terms_version") or ""),
        "oturum_cerezi": html.escape(s.session_cookie),
        "sohbet_gun": str(s.loose_chat_retention_days),
        "is_ay": str(max(1, round(s.closed_job_retention_days * 12 / 365))),
        "misafir_gun": str(s.guest_grace_days),
        "adres_yil": str(max(1, round(s.order_address_keep_days / 365.25))),
        "misafir_sure": str(s.guest_ttl_days),
        "html_satici": seller_html(),
        "html_paketler": packages_list_html(o),
        "html_hizmetler": services_html(o),
    })
    return f


_TOKEN = re.compile(r"\{\{\s*([a-z_]+)\s*\}\}")


def fill(text: str, fields: dict[str, str]) -> str:
    def rep(m: re.Match) -> str:
        return fields[m.group(1)]       # bilinmeyen alan: KeyError (metin hatasi, test yakalar)
    return _TOKEN.sub(rep, text)


def packages_list_html(o: dict) -> str:
    """Sozlesme ve on bilgilendirmede paket/fiyat listesi (yururlukteki politikadan)."""
    if not o["packages"]:
        return "<p>Güncel paketler ve fiyatları <a href=\"/fiyatlar\">Fiyatlar</a> sayfasında ve ödeme ekranında gösterilir.</p>"
    rate = float(o["terms"].get("vat_rate") or 0)
    rows = []
    for k in o["packages"]:
        net, vat = vat_split(k, rate)
        gift = f" + {credits(o['bonus'][k])} hediye kredi" if k in o["bonus"] else ""
        p = o.get("info", {}).get(k, {})
        name = f"<b>{html.escape(p['name'])}</b><br>" if p.get("name") else ""
        gift += "".join(f", {html.escape(x)}" for x in rights(p, o.get("units")))
        if p.get("rights_days"):
            gift += f" (haklar {int(p['rights_days'])} gün geçerli)"
        rows.append(f"<tr><td>{name}{credits(k)} kredi{gift}</td><td>{tl(k)}</td><td>{tl(net)}</td><td>{tl(vat)}</td></tr>")
    return ('<table class="ptab"><thead><tr><th>Paket</th><th>Toplam (KDV dahil)</th><th>KDV hariç</th>'
            f'<th>KDV ({_pct(rate)})</th></tr></thead><tbody>' + "".join(rows) + "</tbody></table>")


def services_html(o: dict) -> str:
    """Kredinin harcandigi platform hizmetleri: aktif fiyat kalemleri tutariyla; yoksa genel liste."""
    if o["prices"]:
        items = "".join(
            f"<li><b>{html.escape(p['label'])}</b>"
            + (f" · {html.escape(p['rule_text'])}" if p.get("rule_text") else "")
            + (f"<br><small>{html.escape(p['description'])}</small>" if p.get("description") else "") + "</li>"
            for p in o["prices"])
        return f'<ul class="svc">{items}</ul>'
    return ('<ul class="svc"><li>İlan kayıt ücreti</li><li>Sponsorlu görünürlük (arama ve listelerde “Sponsorlu” '
            'etiketli yer)</li><li>Sonuç başına tanıtım ücreti</li><li>İşlem ücreti (anlaşan iki taraftan eşit)</li></ul>'
            '<p class="muted">Her hizmetin tutarı, kullanmadan önce onay ekranında gösterilir; onayınız olmadan '
            'krediniz düşülmez.</p>')


# ---------------------------------------------------------------------------
# Sayfalar
# ---------------------------------------------------------------------------
def _doc(slug: str, inner: str) -> str:
    # yururluk tarihi yasal metinlerindir; tanitim sayfasinda yazilmaz
    date = "" if PAGES[slug].get("info") else f'<p class="legal-meta">Son güncelleme: {_v(company()["yururluk"])}</p>'
    return f'<article id="legal" class="legal-doc" data-page="{slug}">' + inner + date + "</article>"


def render(slug: str, o: dict) -> str:
    if slug == "fiyatlar":
        return _doc(slug, prices_page(o))
    text = (TEXTS / f"{slug}.html").read_text(encoding="utf-8")
    return _doc(slug, fill(text, _fields(o)))


def prices_page(o: dict) -> str:
    t = o["terms"]
    rate = float(t.get("vat_rate") or 0)
    days = int(t.get("refund_window_days") or 0)
    out = [f"<h1>{PAGES['fiyatlar']['title']}</h1>",
           '<p class="lead">Platformdaki ücretli hizmetler (ilan, sponsorlu görünürlük, sonuç başına tanıtım, '
           "eşleşme) hizmet kredisiyle ödenir. İşletmeniz için bir paket seçin; ödeme onaylanınca kredi "
           "<b>anında</b> hesabınıza tanımlanır. Fiziksel ürün ya da kargo yoktur.</p>",
           f'<p class="muted">Ödediğiniz her 1 TL için 1 kredi alırsınız, KDV dahil. Fatura ödeme anında kesilir ve e-postanıza gelir. '
           f"Ödeme {psp_names()} güvenli ödeme sayfasında alınır; kart bilgileriniz bize ulaşmaz.</p>"]
    if o["packages"]:
        cards = []
        for k in o["packages"]:
            net, vat = vat_split(k, rate)
            gift = o["bonus"].get(k, 0)
            p = o.get("info", {}).get(k, {})
            perks = [*o["notes"][k], *terms(p), *auto_notes(t)]      # maddeler yoneticiden, kosullar paketten ve politikadan
            if gift:
                perks.append("Hediye kredi paraya çevrilmez; iade alırsanız iptal olur")
            if note := rights_note(p):
                perks.append(note)
            buy = ('<span class="btn buy off" aria-disabled="true">Tükendi</span>' if sold_out(p) else
                   f'<a class="btn primary buy" href="/kredim?paket={k}" rel="nofollow">Satın al</a>' if o["policy_open"]
                   else '<span class="btn buy off" aria-disabled="true">Satış kısa süre içinde açılacak</span>')
            cards.append(
                f'<div class="pack{" pack-star" if p.get("highlight") else ""}" data-kurus="{k}">'
                + (f'<span class="tag">{html.escape(p["badge"])}</span>' if p.get("badge") else "")
                + (f'<h2>{html.escape(p["name"])}</h2><p class="amount">{credits(k + gift)} kredi</p>' if p.get("name")
                   else f"<h2>{credits(k + gift)} kredi</h2>")
                + (f'<p class="muted small">{html.escape(p["intro"])}</p>' if p.get("intro") else "")
                + (f'<p class="gift">{credits(k)} + {credits(gift)} hediye</p>' if gift else "") +
                f'<p class="price">{tl(k)} <small>KDV dahil</small></p>'
                f'<p class="muted small">{tl(net)} + KDV {tl(vat)}</p>'
                + ("<ul class=\"rights\">" + "".join(f"<li>{html.escape(x)}</li>" for x in rights(p, o.get("units"))) + "</ul>" if p.get("rights") else "")
                + "<ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in perks) + "</ul>" + buy + "</div>")
        out.append('<section class="packs" aria-label="Kredi paketleri">' + "".join(cards) + "</section>")
        if not o["open"]:
            out.append('<p class="note">Ödeme altyapımız onay sürecinde. Paket seçip satın alma adımlarını '
                       "görebilirsiniz; onay tamamlanana kadar ödeme alınmaz.</p>")
    else:
        out.append('<p class="note">Kredi paketleri ve fiyatları kısa süre içinde burada yayımlanacak.</p>')
    out += ["<h2>Kredinin kullanıldığı hizmetler</h2>", services_html(o),
            "<h2>Nasıl satın alınır?</h2>",
            "<ol><li>Yukarıdan bir paket seçip <b>Satın al</b>’a dokunun.</li>"
            "<li>Giriş yapın ya da cep telefonunuzla kayıt olun (tek kullanımlık kodla doğrulanır).</li>"
            "<li>Fatura bilgilerinizi yazın: bireysel ya da kurumsal (unvan, vergi numarası, vergi dairesi).</li>"
            "<li><a href=\"/on-bilgilendirme-formu\">Ön bilgilendirme formunu</a> ve "
            "<a href=\"/mesafeli-satis-sozlesmesi\">mesafeli satış sözleşmesini</a> onaylayın.</li>"
            f"<li>{psp_names()} güvenli ödeme sayfasında kartınızla ödeyin.</li>"
            "<li>Ödeme onaylanınca kredi anında hesabınıza yüklenir; bakiyenizi, faturanızı ve hareketlerinizi "
            "<b>Kredim</b> sayfasında görürsünüz.</li></ol>",
            "<h2>Bilmeniz gerekenler</h2>",
            "<ul><li>Kredi yalnız bu platformun kendi hizmetlerinde kullanılır; nakde çevrilmez, başka bir hesaba "
            "aktarılmaz, esnafa ya da başka bir kişiye ödeme için kullanılamaz.</li>"
            + (f"<li>Hiç kullanılmamış kredinin kalanını yüklemeden sonraki {days} gün içinde, gerekçe göstermeden "
               "ödediğiniz karta (havaleyle ödediyseniz gönderdiğiniz hesaba) iade alabilirsiniz.</li>" if days else "")
            + "<li>Sonuca bağlı ücretlerde (ör. eşleşme) kredi önce ayrılır; sonuç doğrulanmazsa geri döner.</li>"
            "<li>Ayrıntılar: <a href=\"/teslimat-iade-ve-iptal\">Teslimat, iade ve iptal</a> · "
            "<a href=\"/mesafeli-satis-sozlesmesi\">Mesafeli satış sözleşmesi</a> · "
            "<a href=\"/gizlilik-ve-kvkk\">Gizlilik ve KVKK</a></li></ul>"]
    return "".join(out)


def offers_json_ld(o: dict) -> str:
    """Arama motorlari icin paketler (schema.org OfferCatalog). Yalniz satis aciksa."""
    if not o["open"] or not o["packages"]:
        return ""
    base = _site()
    d = {"@context": "https://schema.org", "@type": "OfferCatalog", "name": "Hizmet kredisi paketleri",
         "url": base + "/fiyatlar",
         "itemListElement": [{"@type": "Offer", "price": f"{k / 100:.2f}", "priceCurrency": "TRY",
                              "availability": "https://schema.org/" + ("SoldOut" if sold_out(o.get("info", {}).get(k, {})) else "InStock"), "url": f"{base}/kredim?paket={k}",
                              "itemOffered": {"@type": "Service", "name": f"{credits(k + o['bonus'].get(k, 0))} hizmet kredisi"}}
                             for k in o["packages"]]}
    return ('<script type="application/ld+json">' + json.dumps(d, ensure_ascii=False).replace("<", "\\u003c")
            + "</script>")


def footer_html() -> str:
    """Her sayfanin alt bilgisi: kurumsal ve yasal sayfalar, unvan, odeme notu."""
    c = company()
    links = "".join(f'<a href="/{slug}">{html.escape(p["short"])}</a>' for slug, p in PAGES.items()) + '<a href="/?bildir=1">Geri bildirim</a>'
    year = datetime.now(TZ).year
    say = PSP_SAYS.get(get_settings().psp)
    psp = f'<p class="sf-note">{html.escape(say[0])} <a href="{say[1]}" target="_blank" rel="noopener">{say[2]}</a></p>' if say else ""
    # iyzico uye isyeri sarti: "iyzico ile Ode", Visa ve Mastercard logolari (iyzico logo paketi, footer bandi)
    band = ('<p class="sf-pay"><img src="/static/iyzico-logo-band.png" srcset="/static/iyzico-logo-band@2x.png 2x" '
            'width="429" height="32" alt="iyzico ile Öde, Mastercard, Visa, American Express, Troy" loading="lazy"></p>'
            if "iyzico" in psp_names() else "")
    return ('<footer class="site-foot" aria-label="Site bilgileri"><nav class="sf-links">' + links + "</nav>"
            f'<p class="sf-note">© {year} {_v(c["unvan"])} · {_v(c["adres"])} · {_v(c["eposta"])}</p>'
            f'<p class="sf-note">Ödemeler {psp_names()} altyapısıyla alınır; kart bilgileriniz bize ulaşmaz. '
            "Satın alınan hizmet kredisi anında hesabınıza tanımlanır; satın alınan ürünü satıcısı gönderir.</p>" + psp + band + "</footer>")
