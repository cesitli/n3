"""Uygulama ayarlari (ortam degiskenleri, N3_ onekiyle)."""
import logging
from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# httpx her istegin tam adresini INFO ile yazar; adreste gizli anahtar olabilir (tedarikci baglantisi, SMS hesabi): kayda dusmesin
logging.getLogger("httpx").setLevel(logging.WARNING)

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="N3_", env_file=".env", extra="ignore")

    database_url: str = "postgresql://n3_api@127.0.0.1:5436/n3_dev"
    db_pool_min: int = 4      # sayfa acilisinda birkac istek ayni anda gelir; baglanti hazir dursun
    db_pool_max: int = 10

    hmac_key: str = Field(default="", description="Telefon HMAC anahtari")
    # Sifreli saklanan bilgiler (siparis adresi, 113) icin ayri anahtar, en az 32 karakter. Bossa hmac_key'den turetilir;
    # sonradan yazilirsa eski kayitlar da acilir (app/privacy/seal.py). Degistirilirse eski adresler okunamaz.
    seal_key: str = ""
    public_base_url: str = "http://127.0.0.1:8000"
    # IndexNow (Bing, Yandex): yeni ve degisen aramaya acik sayfayi bildirir. Bos: kapali. 8-128 harf/rakam/tire;
    # anahtar dosyasi /<anahtar>.txt adresinde sunulur (app/indexnow.py).
    indexnow_key: str = ""
    cookie_secure: bool = True
    session_cookie: str = "n3_oturum"

    # Kimlik / sureler
    guest_ttl_days: int = 30
    intent_ttl_days: int = 14
    magic_link_ttl_hours: int = 72
    card_ttl_hours: int = 24
    # Tamamlanmamis taslak (ozet onaylanmamis is) bu kadar saat dokunulmazsa Arsiv'e duser; silinmez, geri alinir.
    draft_ttl_hours: int = 48
    # Hic ilerletilmemis (tek cevabi bile olmayan) taslak bu kadar dakika sonra ana listeden Arsiv'e duser.
    empty_draft_minutes: int = 60
    # Saklama sureleri (KVKK; 034, gece gorevi: python -m app.privacy.retention).
    # Sure dolunca kisisel kayit silinir. Ogrenme bunu beklemez: ornek ayni gece alinir (126).
    loose_chat_retention_days: int = 30      # ise baglanmamis sohbet
    closed_job_retention_days: int = 1095    # kapanmis isin sohbeti (is kaydi kalir, 089)
    guest_grace_days: int = 7                # misafir oturumu bittikten sonra
    order_address_keep_days: int = Field(default=3653, ge=1)   # teslimat adresi siparis kaydiyla saklanir (6563 md. 11: 10 yil), sonra silinir (8.7)
    learn_now: bool = True                   # biten is ve sohbetler kisisel bilgilerinden arindirilip ayni gece ogrenmeye girer (126)
    learning_batch_min: int = 20             # veri setine en az bu kadar ornek birlikte, karisik sirayla gecer

    # Emsal kararlar: Yargitay'in herkese acik karar aramasi soruldugu anda okunur (app/law/cases.py). Bos: okunmaz.
    case_law_url: str = "https://karararama-services.yargitay.gov.tr/api"
    case_law_timeout_s: float = 8.0

    # LLM (saglayici degisimi yapilandirmadir)
    llm_provider: str = "fake"  # fake | deepseek
    llm_timeout_s: float = 30.0
    # Isci basina saglayiciya en cok kac eszamanli baglanti (httpx varsayilani 100)
    llm_max_connections: int = 500
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-flash"
    # Cikti siniri; dusunme tokenleri de buna sayilir. 1500'de uzun cevaplar yarida kesiliyordu (JSON bozuk).
    deepseek_max_tokens: int = 8000
    deepseek_price_in_per_m: float = 0.0
    deepseek_price_out_per_m: float = 0.0
    # Ozel nitelikli veri icin yurt disi aktarim dayanagi (KVKK md.6 ve 9):
    # none | standard_contract | adequacy | domestic. Dayanak yoksa rizali hassas isler yerel kartla ilerler.
    llm_transfer_basis: str = "none"

    # Butce: kullanici basina son 24 saatteki model cagrisi siniri.
    # Bir sohbet turu 1 cagri (gecersiz cikti olursa 2). Deneme yaparken .env'de artirin.
    # Ekran kurma, SEO metni gibi arka plan cagrilari bu sinira sayilmaz (app/llm/client.py BACKGROUND_PURPOSES).
    guest_daily_llm_calls: int = 60
    # Telefonu dogrulanmis hesap ve platform yoneticisi (017 admin_me) icin ayri sinirlar; 0 = sinirsiz.
    verified_daily_llm_calls: int = 300
    admin_daily_llm_calls: int = 0
    # Sinirsiz hesaplar (virgulle ayrilmis hesap kimlikleri; kendi kimligin: GET /v1/admin/whoami). Ornek:
    # N3_LLM_UNLIMITED_OWNERS=0190...,0191...
    llm_unlimited_owners: str = ""
    # Arka plan cagrilari icin amac basina ayri 24 saatlik tavan; dolunca kural tabanli yol kullanilir.
    background_daily_llm_calls: int = 150
    listing_text_daily_llm_calls: int = 80   # ilan metni ve sayfa tanitimi onerisi (kisi basina); dolunca oneri gelmez, kullanici kendi yazar
    # Ilan sahneleri (088; gorev: python -m app.scenes.worker): 24 saatte en cok kac sahne uretilir; 0 = kapali.
    # Bir sahne tur x islem icin bir kez uretilir: 4-12 model cagrisi, ortalama 1-5 dakika.
    # Sahne kisiye degil ture aittir: ilan sahibinin background_daily_llm_calls payindan dusmez, tavani yalniz budur.
    scene_daily_max: int = 40
    # Tedarikci katalogu (116; gorev: python -m app.supply.worker): bir katalogda ayni anda yayindaki en cok urun.
    # Urun basina 0,3-0,5 MB resim veritabaninda durur; 15 bin urun olculdu (README).
    supply_max_items: int = 20_000
    # Katalog urunlerine ozgun metin (120): satici basina 24 saatte en cok bu kadar cagri; 10 urun iki cagridir. 0: metin yazilmaz.
    # 15 bin urun yaklasik 3.000 cagri, 2-5 dolar (DeepSeek, Aralik 2026; ucuz saat ve pahali saat).
    supply_text_daily_llm_calls: int = 5000
    # Bilgisi az urunun fotografina bakmak (metni ondan yazilir): urun basina bir cagri, 1.000 urun yaklasik 0,4 dolar. 0: bakilmaz.
    supply_look_daily_llm_calls: int = 8000
    # Anlamla eslestirme (124; gorev: python -m app.meaning.worker): kisi basina 24 saatte en cok kac kez aday okutulur.
    match_daily_llm_calls: int = 60
    meaning_dir: str = "~/.cache/n3-anlam"   # vektor modelinin dosyalari (550 MB)
    sitemap_seconds: int = 900            # site haritasi bu kadar saniyede bir yeniden kurulur; 0: her istekte

    # Hiz siniri. memory: surec ici (tek isci). db: sayac PostgreSQL'de (053), birden cok isci/sunucu icin ZORUNLU;
    # yoksa her isci kendi sayacini tutar ve sinirlar isci sayisi kadar gevser.
    rate_backend: Literal["memory", "db"] = "memory"
    rate_guest_per_min: int = 5
    rate_link_per_min: int = 20
    rate_place_per_min: int = 60          # onerilen isletmenin ayrintisi (kisi basina)
    rate_chat_per_min: int = 20
    rate_image_per_min: int = 20              # sayfa gorseli ve ilan resmi yukleme (086, 093)

    dev_allow_unverified_l2: bool = False

    # Telefon dogrulamasi (SMS OTP). Saglayici: none | console (gelistirme) | netgsm | twilio | twilio_verify
    sms_provider: str = "none"
    sms_brand: str = "cesitliilanlar.com"     # SMS metninin basi ve tarayici otomatik doldurma alani
    otp_ttl_s: int = 300                      # kod 5 dakika gecerli
    otp_resend_s: int = 60                    # ayni hesaba en erken 60 sn'de bir yeni kod
    otp_daily_per_owner: int = 5              # bir hesap 24 saatte en cok kac kod ister
    otp_max_attempts: int = 5                 # bir koda en cok kac deneme
    rate_otp_per_min: int = 3                 # IP basina dakikada kod istegi
    rate_otp_phone_per_hour: int = 3          # numara basina saatte kod (SMS pompalamaya karsi)
    sms_daily_max: int = 10000                # tum platformda 24 saatte en cok kac kod SMS'i (masraf tavani; 0 = sinirsiz)
    verified_session_days: int = 180          # dogrulanmis oturumun omru
    netgsm_base_url: str = "https://api.netgsm.com.tr"
    netgsm_usercode: str = ""
    netgsm_password: str = ""
    netgsm_msgheader: str = ""                # BTK onayli baslik (gonderici adi)
    netgsm_appname: str = ""
    twilio_base_url: str = "https://api.twilio.com"
    twilio_account_sid: str = ""              # AC...
    twilio_auth_token: str = ""
    twilio_messaging_service_sid: str = ""    # MG... (onerilen) ya da:
    twilio_verify_base_url: str = "https://verify.twilio.com"
    twilio_verify_service_sid: str = ""       # VA... (twilio_verify: kodu Twilio uretir ve dogrular)
    twilio_from: str = ""                     # kayitli alfanumerik baslik (Turkiye'de numara desteklenmez)

    # Hizmet kredisi ve odeme kurulusu (055). Yeni odemelerin kurulusu: off | paytr | iyzico | fake (yalniz gelistirme)
    # Kart bilgisi platforma hic ulasmaz: odeme kurulusunun kendi sayfasi kullanilir.
    psp: str = "off"
    # Odeme bildirimi baglantisi (n3_payments rolu: yalniz odeme sonucu, iade sonucu, fatura durumu).
    payments_database_url: str = ""
    # Isletme rehberi yukleyicisi (n3_places rolu; python -m app.places.load). Bos: yukleyici calismaz, site etkilenmez.
    places_database_url: str = ""
    psp_fake_secret: str = ""                 # fake: bildirimi imzalayan anahtar (en az 32 karakter)
    # true: kurulusun test modu (gercek para cekilmez). Canlida false; test bildirimi o zaman reddedilir.
    psp_test_mode: bool = False
    # Metinlerde (fiyatlar, alt bilgi, on bilgilendirme) anahtari henuz girilmemis kurulusun adi da yazilsin: basvuru
    # incelemesi suresince (ornek "iyzico"). Virgulle ayrilir; odeme yine yalniz anahtari girilmis kurulustan alinir.
    psp_shown: str = ""
    # PayTR (asil): Magaza paneli > Bilgi. Bildirim URL'si: https://<alan>/v1/payments/callback/paytr
    paytr_merchant_id: str = ""
    paytr_merchant_key: str = ""
    paytr_merchant_salt: str = ""
    paytr_base_url: str = "https://www.paytr.com"
    # iyzico (yedek): sandbox icin https://sandbox-api.iyzipay.com
    iyzico_api_key: str = ""
    iyzico_secret_key: str = ""
    iyzico_base_url: str = "https://api.iyzipay.com"
    iyzico_identity_number: str = "11111111111"   # platform TCKN toplamaz; iyzico ile teyit edilmeli

    # Fatura (059): off | birfatura | fake (yalniz gelistirme). off iken fatura isleri sirada bekler (kaybolmaz).
    invoice: str = "off"
    # BirFatura (E-Donustur) OutEBelgeV2: panel > API Bilgileri > "Kendim Kullanacagim", kapsam "EFaturaV2 Belge Islemleri"
    birfatura_api_key: str = ""
    birfatura_secret_key: str = ""
    birfatura_integration_key: str = ""
    birfatura_base_url: str = "https://uygulama.edonustur.com"
    # Fatura satiri: hizmetin adi ve kodu (muhasebeciyle birlikte belirlenir)
    invoice_item_name: str = "Hizmet kredisi (ön ödeme)"
    invoice_item_code: str = "N3-KREDI"
    # Bireysel alicida TCKN alinmaz: GIB'in nihai tuketici icin kabul ettigi genel numara
    invoice_person_tax_no: str = "11111111111"
    # KDV tevkifati (ticari reklam 625, 3/10): kurumsal alicida KDV dahil tutar bu sinirin ustundeyse fatura tevkifatli
    # kesilmeli. Otomatik fatura tevkifat yapmaz; bu yuzden kurumsal alici bu tutarin ustunde yukleyemez. Sinir her yil
    # VUK 232 fatura sinirina esittir (2026: 12.000 TL); yeni yil tutari Resmi Gazete'de yayimlaninca guncellenir.
    withholding_limit_kurus: int = 1_200_000


@lru_cache
def get_settings() -> Settings:
    return Settings()
