"""Tek mesajda cok is: yerel bolme ve hassas parca ayiklama (veritabani gerekmez)."""
from app.agent.split import _parts, is_multi, sensitive_category

SCENARIO = (
    "hafta sonu eşimle birlikte vakit geçirmek istiyorum, ancak kızımın dişleri ile ilgili çözmem gereken bir "
    "durum var, ayrıca personel eksiğimiz var işe alım yapmalıyım, kargo ve teslimatta çözüm arayışlarımız da var, "
    "bunların yanında bu akşam iş yemeği, yarın akşam arkadaşlarla takılacağız, oğluma bir telefon alacağım, "
    "ayrıca arabamı satıp yeni bir araba almak istiyorum.\n\n"
    "ayrıca belediyede meclis üyesi olarak bazı belgeleri incelemem, yapılacak yol için etüd çalışmalarını almam "
    "gerekecek, atlamadan belirteyim yönetiminde bulunduğum dernek için yardım organizasyonunu planlamam da gerekecek."
)


def test_scenario_is_split():
    parts = [p for p, _ in _parts(SCENARIO)]
    assert is_multi(SCENARIO) and len(parts) >= 10
    assert any("telefon" in p for p in parts) and any("iş yemeği" in p for p in parts)


def test_single_request_is_not_multi():
    assert not is_multi("Evimi boyatmak istiyorum, Kadıköy, 3 oda bir salon")
    assert not is_multi("Arabamı satmak istiyorum")


def test_details_of_one_request_are_not_separate_jobs():
    """Virgul ve nokta is sayisi degildir: ayrintilar istege eklenir, uzun is listesi bolunmeye devam eder."""
    from app.agent.split import _grouped, asks, is_list

    assert is_list(SCENARIO) and len(_grouped(SCENARIO)) == len(_parts(SCENARIO))
    for t in ("Atakum'da ev var, 2 oda boyatacağım. Usta arıyorum, ne kadar tutar?",
              "Kedim kayboldu, ilan vermek istiyorum. Sarı, erkek, 2 yaşında. Mahalle: 19 Mayıs Mahallesi.",
              "Lokantamıza bulaşıkçı eleman arıyoruz. Sadece bayan olsun. Maaş sonra konuşulur."):
        assert asks(t) < 3 and not is_list(t), t
    assert asks("Evimi boyatacağım. Arabamı satacağım. Kızıma matematik hocası arıyorum.") == 3
    # hassas tek istek tek onay ister; hassas parca siradan ise karismaz
    d = _grouped("Dernek genel kurul toplantısı duyurusu yapacağım, 40 üyeye ulaşmam lazım. Toplantı ayın sonuna doğru.")
    assert [c for _, c in d] == ["association"]
    d = _grouped("Kızımın dişleri ağrıyor, iyi bir diş kliniği lazım. Arabamı da satacağım, 2015 model, dizel.")
    assert [c for _, c in d] == ["health", None] and "diş" not in d[1][0] and "dizel" in d[1][0]


def test_detail_after_a_sensitive_part_never_reaches_the_model():
    from app.agent.split import _grouped

    d = _grouped("Arabamı satmak istiyorum bugün, annemin kanser tedavisi var. İkinci evresinde şu an diyorlar.")
    assert [c for _, c in d] == [None, "health"] and "evresinde" in d[1][0]


def test_sensitive_categories_without_false_positives():
    assert sensitive_category("kızımın dişleri ile ilgili bir durum") == "health"
    assert sensitive_category("meclis üyesi olarak belgeleri incelemem") == "council"
    assert sensitive_category("dernek için yardım organizasyonu") == "association"
    # 'ılac' / 'ilaç' karışmaz; sıradan işler hassas sayılmaz
    for t in ["yarın akşam arkadaşlarla takılacağız", "yapılacak yol için etüd", "oğluma bir telefon alacağım",
              "personel eksiğimiz var"]:
        assert sensitive_category(t) is None, t


def test_health_business_owner_is_not_a_patient():
    """Saglik isletmesinin sahibi kendi isini sunuyorsa cumle saglik bilgisi degildir; hastaninki riza ister."""
    from app.agent.split import own_practice

    for t in ("Diş kliniğim var, hastalarıma randevu vermek istiyorum", "Diş hekimiyim, hasta kabul ediyorum",
              "Ağız ve diş polikliniğimiz için sayfa açmak istiyorum", "Psikoloğum, danışanlarıma randevu vereceğim",
              "DİŞ KLİNİĞİM VAR, HASTALARIM ONLİNE RANDEVU ALABİLSİN", "Özel hastanemiz için sayfa oluşturalım"):
        assert own_practice(t), t
    for t in ("Diş kliniğinden randevu almak istiyorum", "Dişçim randevu vermiyor, başka dişçi arıyorum",
              "Hasta kabul eden diş hekimi arıyorum", "annem dişçiden randevu alsın",
              "Diş tedavim için sayfa açmak istiyorum", "Kuaförüm, randevu vermek istiyorum",
              "Diş kliniğim var ama kanser hastalığım için doktor arıyorum, randevu vermek istiyorum",
              "Derneğimizin sayfasını açalım"):
        assert not own_practice(t), t


def test_local_cards_for_sensitive_topics():
    from app.agent.local_cards import local_draft
    d = local_draft("kızımın dişleri ile ilgili bir durum var")
    assert d.title.startswith("Diş kliniği")
    labels = [o.label for c in d.components if c.id == "need" for o in c.options]
    assert "Tel (ortodonti)" in labels
    assert local_draft("meclis üyesi olarak belgeleri incelemem").title == "Bu iş için birkaç soru"
    assert local_draft("dernek için yardım organizasyonu").title.startswith("Organizasyon")
    assert local_draft("başım ağrıyor").title.startswith("Doğru yere")


def test_rule_role_names_are_suggestions_not_a_list():
    from app.agent.split import family_role, rule_role
    assert family_role("oğluma bir telefon alacağım") == "Ebeveyn"
    assert family_role("hafta sonu eşimle vakit geçirmek") == "Eş"
    assert family_role("arabamı satmak istiyorum") is None
    assert rule_role("personel eksiğimiz var") == "İşletme"
    assert rule_role("belgeleri incelemem", "council") == "Meclis üyeliği"
    assert rule_role("arabamı satmak") == "Kişisel"


def test_slugify_dynamic_roles():
    from app.agent.roles import display, slugify
    assert slugify("Meclis üyeliği") == "meclis_uyeligi"
    assert slugify("Ev sahibi") == "ev_sahibi"
    assert slugify("Kişisel") == "personal"
    assert slugify("İşletme sahibi") == "isletme_sahibi"
    assert slugify("3D yazıcı ustası").startswith("r_3d")
    assert slugify("") == "personal"
    assert display("personal", "Kisisel") == "Kişisel" and display("ev_sahibi", "Ev sahibi") == "Ev sahibi"


def test_clean_title_never_cuts_mid_word():
    from app.agent.split import clean_title
    t = clean_title("pazarlama ve reklam için neler yapabileceğimi de merak ediyorum")
    assert t.startswith("Pazarlama") and t.endswith("…") and "ediyo…" not in t and len(t) <= 60
    assert clean_title("ılık su") == "Ilık su" and clean_title("içme suyu") == "İçme suyu"


def test_halves_and_reply_show_everything():
    from app.agent.split import halves, multi_reply
    assert halves("arabamı satıp yeni bir araba almak istiyorum") == ["Arabamı satmak", "Yeni bir araba almak istiyorum"]
    assert halves("Hammadde tedariki ve üretim sorunlarını çözmeliyim")[0] == "Hammadde tedariki"
    assert halves("Kargo ve teslimatta çözüm arıyoruz") is None      # tek sozcuk + ve: ayni is
    assert halves("Oğluma bir telefon alacağım") is None
    out = {"items": [{"title": "A", "role": "isletme"}, {"title": "Hammadde tedariki ve üretim", "role": "isletme", "merged": True},
                     {"title": "C", "role": "personal"}],
           "roles": [{"key": "isletme", "label": "İşletme"}, {"key": "personal", "label": "Kişisel"}],
           "pending": [{"category": "council"}, {"category": "health"}]}
    r = multi_reply(out)
    assert r.startswith("5 iş çıkardım.") and "İşletme 2, Kişisel 1" in r and "meclis görevi 1" in r
    assert "birleşmiş olabilir" in r
