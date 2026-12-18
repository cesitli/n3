"""Is turu <-> Overture kategori eslemesi.

Talep metnindeki sozcuk kokleri (katlanmis: "boyat", "musluk") bir is turunu secer; is turu
Overture `taxonomy.primary` kategorilerine baglanir. Iki kume vardir:
- `cats`: dogrudan o isi yapan isletmeler (boyaci = painting).
- `near`: genis kategoriler (insaat, tadilat); yalniz isletme adinda `name_words`'ten biri
  geciyorsa sayilir ("Hayal Yapı Dekorasyon" -> boya isi icin aday, "Mytaş" degil).
`avoid`: adda geciyorsa elenir ("Oto Kaporta Boya" boya isi icin aday degildir).

Ayni tablo ETL'de hangi kategorilerin aktarilacagini da belirler (ALL_CATEGORIES).
Model kategori uretmez; esleme koddadir.
"""
from __future__ import annotations

from dataclasses import dataclass

from app.places.tr import fold

SERVICE_ROUTES = frozenset({"get_service", "booking"})


@dataclass(frozen=True)
class Trade:
    key: str
    label: str                    # tekil: "boyacı"
    words: tuple[str, ...]        # talep metninde aranan kokler (katlanmis)
    cats: tuple[str, ...]
    near: tuple[str, ...] = ()
    name_words: tuple[str, ...] = ()
    avoid: tuple[str, ...] = ()
    routes: frozenset[str] = SERVICE_ROUTES


_HOME_NEAR = ("contractor", "building_or_construction_service", "handyman", "home_service")
_AUTO = ("oto", "otomotiv", "kaporta", "arac", "galeri", "lastik")

TRADES: tuple[Trade, ...] = (
    Trade("boya", "boyacı", ("boya", "boyat", "badana", "alci", "siva", "duvar kagit", "macun"),
          ("painting",), _HOME_NEAR + ("interior_design", "damage_restoration"),
          ("boya", "badana", "dekor", "alci", "siva", "tadilat", "renovasyon", "dizayn"), _AUTO + ("resim", "sanat", "kurs")),
    Trade("tesisat", "tesisatçı", ("musluk", "tesisat", "su kac", "kacak", "lavabo", "klozet", "tikan",
                                   "rezervuar", "batarya", "sifon", "su borusu", "boru patla", "sizinti", "banyo"),
          ("plumbing", "water_heater_installation_repair"), _HOME_NEAR, ("tesisat", "sihhi", "su", "boru"), _AUTO),
    Trade("elektrik", "elektrikçi", ("elektrik", "priz", "sigorta", "kablo", "aydinlatma", "avize", "kacak akim",
                                     "elektrikci"),
          ("electrician",), _HOME_NEAR, ("elektrik",), _AUTO),
    Trade("isitma", "kombi ve klima servisi", ("klima", "kombi", "kalorifer", "petek", "isitma", "sogutmuyor",
                                               "isitmiyor", "dogalgaz", "sofben"),
          ("hvac_service",), ("appliance_repair_service", "plumbing") + _HOME_NEAR,
          ("klima", "kombi", "isi", "isitma", "dogalgaz", "sogutma", "iklimlendirme", "servis"), _AUTO),
    Trade("beyaz_esya", "beyaz eşya servisi", ("camasir makin", "bulasik makin", "buzdolab", "derin dondurucu",
                                               "beyaz esya", "kurutma makin", "firin"),
          ("appliance_repair_service",), ("appliance_store", "home_service"), ("servis", "teknik", "beyaz esya"), _AUTO),
    Trade("marangoz", "marangoz", ("marangoz", "dolap", "mutfak dolab", "kapi", "parke", "mobilya tamir",
                                   "ahsap", "vestiyer", "gardrop"),
          ("carpenter", "furniture_assembly"), ("furniture_store",) + _HOME_NEAR,
          ("marangoz", "ahsap", "mobilya", "dekor", "kapi", "parke", "mutfak"), _AUTO),
    Trade("cilingir", "çilingir", ("cilingir", "kilit", "anahtar", "kapida kaldim", "kapi acma"),
          ("key_and_locksmith",), ("home_security",), ("cilingir", "anahtar", "kilit"), _AUTO),
    Trade("temizlik", "temizlik firması", ("temizlik", "temizle", "hali yika", "koltuk yika", "cam sil", "insaat sonrasi"),
          ("home_cleaning", "carpet_cleaning"), ("home_service", "dry_cleaning"), ("temizlik", "hali", "yikama"), _AUTO),
    Trade("nakliyat", "nakliyeci", ("nakliye", "nakliyat", "evden eve", "tasima", "tasin", "esya tasi"),
          ("mover",), ("freight_and_cargo_service", "storage_facility"), ("nakliyat", "nakliye", "tasima", "evden eve"), ()),
    Trade("cam", "camcı / PVC", ("cam", "pencere", "pvc", "cambalkon", "sineklik", "dograma", "panjur"),
          ("glass_and_mirror_sales_service", "windows_installation"), _HOME_NEAR,
          ("cam", "pvc", "pencere", "dograma", "aluminyum"), _AUTO),
    Trade("cati", "çatı ve yalıtım ustası", ("cati", "oluk", "akinti", "izolasyon", "yalitim", "mantolama", "kiremit",
                                            "su aliyor", "rutubet", "nem"),
          ("roofing",), _HOME_NEAR, ("cati", "izolasyon", "yalitim", "mantolama"), _AUTO),
    Trade("tadilat", "tadilat ustası", ("tadilat", "renovasyon", "insaat", "fayans", "seramik", "yenile", "duvar or",
                                       "mutfak yenile", "banyo yenile", "alcipan", "asma tavan", "usta"),
          ("contractor", "building_or_construction_service", "handyman"), ("interior_design", "home_service"),
          ("tadilat", "insaat", "yapi", "dekor", "renovasyon", "usta", "tamir"), _AUTO + ("beton", "mermer", "maden")),
    Trade("bahce", "bahçe ve peyzaj", ("bahce", "peyzaj", "cim", "agac kes", "budama", "cit cek"),
          ("landscaping",), ("nursery_and_gardening_store", "home_service"), ("peyzaj", "bahce", "fidan"), _AUTO),
    Trade("ilaclama", "ilaçlama", ("bocek", "ilacla", "fare", "hamam bocegi", "pire", "akrep", "tahta kurusu"),
          ("pest_control_service",), ("home_service",), ("ilaclama", "ilac"), _AUTO),
    Trade("oto", "oto servis", ("araba", "otomobil", "arac", "motor arizasi", "kaporta", "fren", "debriyaj", "sanziman",
                                "lastik", "aku", "egzoz", "yag degis", "oto"),
          ("automotive_repair", "auto_body_shop", "automotive_service", "tire_dealer_and_repair", "towing_service"),
          ("auto_parts_store", "auto_detailing"), ("oto", "servis", "tamir", "kaporta", "lastik"), ()),
    Trade("bilgisayar", "bilgisayar ve telefon tamiri", ("bilgisayar", "laptop", "notebook", "ekran kir", "telefon tamir",
                                                          "tablet", "yazici", "modem", "internet"),
          ("it_service_and_computer_repair",), ("mobile_phone_store", "computer_store"), ("tamir", "teknik", "servis"), _AUTO),
    Trade("terzi", "terzi", ("terzi", "paca", "elbise", "kiyafet", "fermuar", "dikis"),
          ("sewing_and_alterations", "tailor"), ("dry_cleaning",), ("terzi", "dikis"), _AUTO),
    Trade("kuru_temizleme", "kuru temizleme", ("kuru temizle", "utu"), ("dry_cleaning",), (), (), _AUTO),
    Trade("fotograf", "fotoğrafçı", ("fotograf", "dugun cekim", "video cekim", "drone cekim"),
          ("event_photography_service",), ("camera_and_photography_store",), ("foto", "studyo", "produksiyon"), _AUTO),
    Trade("ozel_ders", "özel ders / kurs", ("ozel ders", "kurs", "dershane", "etut", "ogretmen", "matematik", "ingilizce"),
          ("tutoring_service", "educational_service", "language_school"), (), (), _AUTO),
    Trade("veteriner", "veteriner", ("veteriner", "kedim", "kopegim", "kisirlas"),
          ("veterinarian",), ("pet_groomer",), ("veteriner", "pet"), _AUTO),
    Trade("kuafor", "kuaför / berber", ("kuafor", "sacim", "sac kes", "sacimi boya", "berber", "tiras", "manikur", "gelin saci", "makyaj"),
          ("hair_salon", "barber", "beauty_salon"), ("nail_salon",), ("kuafor", "berber", "guzellik"), _AUTO),
    Trade("organizasyon", "organizasyon / catering", ("dugun", "organizasyon", "nisan", "kina", "catering", "dogum gunu",
                                                      "sunnet"),
          ("party_and_event_planning", "wedding_planning", "caterer"), (), (), _AUTO),
    Trade("uydu", "uydu ve anten", ("uydu", "anten", "tv montaj", "televizyon montaj"),
          ("television_service_provider", "tv_mounting"), ("electrician",), ("uydu", "anten"), _AUTO),
    Trade("asansor", "asansör servisi", ("asansor",), ("elevator_service",), (), (), _AUTO),
    Trade("guvenlik", "kamera ve alarm", ("kamera", "alarm", "guvenlik sistemi", "diafon", "goruntulu"),
          ("home_security",), ("electrician",), ("guvenlik", "kamera", "alarm"), _AUTO),
    Trade("gunes", "güneş enerjisi", ("gunes panel", "gunes enerji", "solar"), ("solar_installation",), (), (), _AUTO),
    Trade("kuyu", "su kuyusu", ("kuyu", "sondaj"), ("well_drilling",), (), (), _AUTO),
    Trade("emlak", "emlakçı", ("ev", "daire", "arsa", "dukkan", "kiralik", "satilik", "emlak", "3+1", "2+1", "1+1"),
          ("real_estate_agent",), ("real_estate_service",), ("emlak", "gayrimenkul"), _AUTO,
          frozenset({"rent", "sell_asset", "buy"})),
)
BY_KEY = {t.key: t for t in TRADES}
ALL_CATEGORIES: frozenset[str] = frozenset(c for t in TRADES for c in t.cats + t.near)


_SOFT = {"k": "g", "p": "b", "t": "d", "c": "c"}  # unsuz yumusamasi: musluk -> muslugum, dolap -> dolabi


def _hits(stem: str, text: str, toks: list[str]) -> bool:
    if " " in stem or not stem.isalpha():
        return f" {stem}" in f" {text}"
    alts = (stem, stem[:-1] + _SOFT[stem[-1]]) if stem[-1] in _SOFT else (stem,)
    return any(w.startswith(alts) for w in toks)


def trade_for(text: str, route: str | None = None) -> Trade | None:
    """Talep metninden is turu. En uzun/en cok kok eslesmesi kazanir; esitlikte tablodaki sira."""
    t = fold(text)
    toks = t.split()
    best, best_score = None, 0
    for tr in TRADES:
        if route and route not in tr.routes:
            continue
        score = sum(len(s) for s in tr.words if _hits(s, t, toks))
        if score > best_score:
            best, best_score = tr, score
    return best


def name_has(name: str, stems: tuple[str, ...]) -> bool:
    t = fold(name)
    toks = t.split()
    return any(_hits(s, t, toks) for s in stems)
