"""Etkin odeme kurulusu ve odeme sekilleri: odeme adiminin ve bildirim denetiminin tek okuma yeri.

Kaynak sirasi:
  1. N3_PSP=fake: gelistirme ortami, deneme kurulusu (dogrudan havale yine 2'den okunur).
  2. core.payment_settings(): yonetim ekranindan onaylanmis ayar (gizli anahtar icermez; anahtarlar .env'dedir).
     {"primary": "paytr", "backup": "iyzico"|null, "tester": bool,
      "providers": {"paytr": {"enabled": bool, "test_mode": bool, "methods": ["card", "eft"]}, ...}}
     Istege bagli "transfer" (074): sirketin kendi banka hesabina havale/EFT. Acikken havale icin odeme kurulusu
     gerekmez ve kurulusun EFT'sinin yerine gecer; siparis icin app/credit/transfer.py.
     Fonksiyon kurulu degilse ya da onayli ayar yoksa (NULL) sonraki adima gecilir.
  3. .env: N3_PSP ve N3_PSP_TEST_MODE. Yalniz kart: havale/EFT kurulusta ayri yetki ister, ekrandan acilir.
     N3_PSP=off iken kurulus onay surecindedir: sekiller gorunur ama hicbiri hazir degildir.

Bir sekil, etkin ve HAZIR bir kurulus onu sunuyorsa odenebilir. Hazir: acik, anahtarlari girilmis, adaptoru sekli
destekliyor. Test modunda para cekilmez ama kredi yazilir; bu yuzden yalniz yoneticiye (tester) hazirdir."""
from __future__ import annotations

from dataclasses import dataclass, replace

from psycopg import AsyncConnection

from app import payments
from app.config import get_settings

# Odeme sekillerinin ekran bilgisi. `asks`: kurulusun formunda ne istenecegi (yer tutucu bunu anlatir; bizim
# ekranimizda bu bilgilerin girdigi bir alan yoktur).
METHODS: dict[str, dict] = {
    "card": {"label": "Kredi / banka kartı",
             "asks": ["Kart numarası", "Son kullanma tarihi", "Güvenlik kodu (CVC)"],
             "help": "Kart bilgilerin bize gelmez, ödeme kuruluşunun güvenli formuna yazılır.",
             "after": None},
    "eft": {"label": "Havale / EFT",
            "asks": ["Banka seçimi", "Alıcı hesap (IBAN)", "Havale bildirimi"],
            "help": "Hesap bilgisi ve havale bildirimi ödeme kuruluşunun güvenli formundadır.",
            "after": "Bildirimini gönderdikten sonra sayfayı kapatabilirsin. Havalen onaylanınca kredin kendiliğinden yüklenir."},
}
# Dogrudan havale (074): direct=True ekrana "odeme kurulusunun formu yok" der; asks siparisle birlikte gosterilenlerdir.
TRANSFER = {"direct": True, "asks": ["Alıcı adı ve banka", "IBAN", "Siparişine özel açıklama kodu"],
            "help": "Şirketin banka hesabına kendi bankandan gönderirsin (havale, EFT ya da FAST). Para hesaba geçip onaylanınca kredin yüklenir.",
            "after": None}


@dataclass(frozen=True)
class Provider:
    name: str
    enabled: bool
    test_mode: bool
    methods: tuple[str, ...]


@dataclass(frozen=True)
class Settings:
    providers: tuple[Provider, ...]      # asil once, sonra yedek
    tester: bool = False
    approved: bool = False               # yonetim ekranindan gelen onayli ayar (yoksa .env)
    transfer: bool = False               # sirket hesabina dogrudan havale acik

    def _open(self, p: Provider, method: str) -> bool:
        if not (p.enabled and method in p.methods and method in payments.CAPABILITIES.get(p.name, ())):
            return False
        if self.approved:
            if p.test_mode and not self.tester:
                return False
            # iyzico'da ortami anahtar ve adres belirler: ayarla uyusmuyorsa acilmaz
            if p.name == "iyzico" and p.test_mode != ("sandbox" in get_settings().iyzico_base_url):
                return False
        return payments.configured(p.name)

    def provider(self, method: str) -> Provider | None:
        """Bu sekli simdi alabilecek kurulus: asil hazir degilse yedek. Dogrudan havale acikken EFT icin kurulus aranmaz."""
        if method == "eft" and self.transfer:
            return HAVALE
        return next((p for p in self.providers if self._open(p, method)), None)

    def methods(self) -> list[dict]:
        """Musteriye gosterilecek sekiller. ready=False: henuz hazir degil (kurulus onay surecinde ya da hesap
        tanimlanmamis). Bos: odeme kapali."""
        on = {m for p in self.providers if p.enabled for m in p.methods if m in payments.CAPABILITIES.get(p.name, ())}
        out = []
        for k, v in METHODS.items():
            pv = self.provider(k)
            if k in on or pv:
                direct = k == "eft" and pv in (None, HAVALE)     # hazir kurulus yoksa dogrudan havalenin onizlemesi
                out.append({"id": k, "ready": pv is not None, "direct": False, **v, **(TRANSFER if direct else {})})
        return out

    @property
    def ready(self) -> bool:
        return any(m["ready"] for m in self.methods())

    def test_mode(self, name: str) -> bool:
        """Bu kurulusun test bildirimi kabul edilir mi."""
        return next((p.test_mode for p in self.providers if p.name == name),
                    False if self.approved else get_settings().psp_test_mode)


HAVALE = Provider("havale", True, False, ("eft",))       # adaptoru yok: siparis app/credit/transfer.py


def from_env() -> Settings:
    s = get_settings()
    name = (s.psp or "off").lower()
    if name == "fake":
        return Settings((Provider("fake", True, True, payments.CAPABILITIES["fake"]),), tester=True)
    if name in payments.NAMES:
        return Settings((Provider(name, True, s.psp_test_mode, ("card",)),), tester=True)
    # Kurulus secilmemis: asil kurulusun (PayTR) sekilleri gorunur, anahtari girilmis olsa da odeme acilmaz
    return Settings((Provider("off", True, False, payments.CAPABILITIES["off"]),))


def from_json(v: dict) -> Settings:
    items = v.get("providers") or {}
    out = []
    for name in dict.fromkeys(n for n in (v.get("primary"), v.get("backup")) if n in items):
        p = items[name]
        out.append(Provider(name, bool(p.get("enabled")), bool(p.get("test_mode")), tuple(p.get("methods") or ())))
    return Settings(tuple(out), tester=bool(v.get("tester")), approved=True,
                    transfer=bool((v.get("transfer") or {}).get("enabled")))


async def load(conn: AsyncConnection) -> Settings:
    env = from_env()
    cur = await conn.execute("SELECT to_regprocedure('core.payment_settings()') IS NOT NULL AS ok")
    if not (await cur.fetchone())["ok"]:
        return env
    v = (await (await conn.execute("SELECT core.payment_settings() AS v")).fetchone())["v"]
    if not v:
        return env
    st = from_json(v)
    # Deneme kurulusu .env'den gelir; dogrudan havale kurulustan bagimsizdir, o yine ekrandaki ayardan
    return replace(env, transfer=st.transfer) if (get_settings().psp or "").lower() == "fake" else st
