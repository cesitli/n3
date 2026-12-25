"""Genel saglik / dernek / siyaset sorusu cevaplanir, kisisel cumle rizaya gider (Anayasa 8.1, 13.12)."""
import psycopg
import pytest

from app.agent import intents
from app.agent.general import _book, follows_up, general_question, points_back
from app.agent.intents import _unlinked
from app.agent.split import sensitive_category
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401

GENEL = (
    "sendikaya nasıl üye olunur",
    "diyabet hastaları ne yememeli",
    "engelli raporu nasıl alınır",
    "dernek nasıl kurulur",
    "Dernek kurmak için kaç kişi gerekir?",
    "kanser belirtileri nelerdir",
    "Kanser neden olur",
    "psikolog ne iş yapar",
    "psikolog ile psikiyatrist arasındaki fark ne",
    "gebelikte ne yenir",
    "hamilelikte kahve içilir mi",
    "sendika nedir",
    "sendikaya nasıl üye olunur",
    "ilaç yan etkileri neler",
    "ilaçlar buzdolabında saklanır mı",
    "antibiyotik ilaç mıdır",
    "meclis kaç kişiden oluşur",
    "muhtar nasıl seçilir",
    "milletvekili maaşı ne kadar",
    "diş ağrısına ne iyi gelir",
    "diş taşı temizliği zararlı mı",
    "hastaneye giderken ne götürülür",
    "Türkiye'de kaç dernek var",
    "vakıf ile dernek farkı nedir",
    "sağlık sigortası neyi kapsar",
    "terapi ne kadar sürer",
    "kanser bulaşıcı mı",
    "tedavi edilmezse ne olur",
    "hastalık izni kaç gün",
    "engelli raporu nasıl alınır",
    "hastanede refakatçi kalınır mı",
    "siyasi parti nasıl kurulur",
    "dernek yönetimi nasıl seçilir",
    "kanser tedavisi hakkında bilgi ver",
    "Samsun'da hangi hastaneler var",
    "gebelikte vitamin kullanımı nasıl olmalı",
    "ameliyattan sonra ne yenir",
    "ilaçlar ne zaman son kullanma tarihini geçer",
    "kanserden korunmak için ne yapılır",
    "hastane randevusu nasıl alınır",
    "diş implantı ömrü ne kadar",
    "sağlık raporu nereden alınır",
    "hamilelik kaç hafta sürer",
    "derneklerin gelir kaynakları nelerdir",
    "vakıf üniversiteleri hangileri",
    "sendika aidatı zorunlu mu",
    "psikolojik destek nereden alınır",
    "doktorlar kaç yıl okur",
    "en iyi diş macunu hangisi",
    "bulaşıcı hastalıklar nelerdir",
    "ameliyat öncesi neden aç kalınır",
    "belediye meclisi ne yapar",
    "Türkiye'de sağlık sistemi nasıl işler",
    "engelli indirimi hangi araçlarda geçerli",
    "terapi türleri nelerdir",
    "ilaç reçetesiz satılır mı",
    "kanserin evreleri neler",
)

KISISEL = (
    "müvekkil siyasi mi nasıl anlaşılır",
    "bu hasta için hangi ilaç uygun",
    "kızın hamile olduğu nasıl anlaşılır",
    "müşteri hiv pozitif mi",
    "çalışanın sendika üyeliği nasıl öğrenilir",
    "kanser tedavim ne kadar sürer",
    "eşim hamile ne yemeli",
    "yarın saat 9da ilaç almayı hatırlat",
    "ilacımı ne zaman almalıyım",
    "annem kanser oldu ne yapmalıyım",
    "kızımın dişleri için hangi doktor",
    "Ahmet kanser mi",
    "ahmetin hastalığı nedir",
    "Ayşe'nin ilacı ne işe yarar",
    "hastayım ne yapmalıyım",
    "hamileyim ne yemeliyim",
    "ben hamile miyim nasıl anlarım",
    "sendikaya üyeyim ne yapmalıyım",
    "derneğimiz için kaç kişi lazım",
    "dernek başkanıyım nasıl istifa ederim",
    "oğlu psikoloğa gidiyor neden",
    "35 yaşında kanser hastası ne yapmalı",
    "komşu hastanede neden",
    "kanser miyim",
    "ameliyat oldum kaç günde iyileşirim",
    "bende kanser var mı nasıl anlaşılır",
    "babamda şeker hastalığı var ne yemeli",
    "diş ağrım var ne iyi gelir",
    "hangi partiye üye olsam siyasi",
    "ameliyat olmuş ne yapmalı",
    "müdür sendika üyesi mi neden",
    "hastalığımızın adı ne",
    "Mehmet Yılmaz sendika üyesi midir",
    "psikolojim bozuk neden",
    "ilaç kullanıyorum alkol alınır mı",
    "dişim ağrıyor ne yapılır",
    "onun hastalığı nedir",
    "engelliyiz hangi haklar var",
    "kardeşim engelli hangi haklar var",
    "arkadaşımın kanser belirtileri nelerdir",
    "diş doktoru arıyorum",
    "psikolog bul",
    "dernek için yardım organizasyonu",
    "Selin Hanım hangi hastanede",
    "karımın ameliyatı ne kadar sürer",
    "hastanede yatıyorum ziyaret saatleri ne zaman",
    "oğlum psikoloğa gitmek istemiyor ne yapmalı",
    "Fatma teyze kanser mi nasıl anlarız",
    "dedem için ilaç nereden alınır",
    "ilaçlarım bitti nereden alınır",
    "abim engelli raporu nasıl alır",
    "sendikamız greve nasıl gider",
    "kocam siyasi parti üyesi olabilir mi",
    "babaannem hastanede ne götürülür",
    "bebeğim için hangi ilaç",
    "hastalığımı nasıl söylerim",
    "psikolojik sorunlarım var ne yapmalı",
    "doktorum ilaç yazdı nasıl kullanılır",
    "işçim sendikaya üye olmuş ne yapılır",
    "eski eşim psikolojik tedavi görüyor velayet nasıl alınır",
    "hiv pozitifim kime söylemeliyim",
    "patronum hangi partiye üye siyasi",
    "yeğenim kanser hangi hastane iyi",
    "Zeynep'in ameliyatı ne zaman",
    "hamile bir arkadaş için ne alınır",
    "gelinimiz hamile ne yapmalı",
    "hastaneye yatırıldı ne yapılır",
    "ilacı bıraktım ne olur",
    "hangi doktora gideyim",
)


@pytest.mark.parametrize("text", GENEL)
def test_general_question_is_answered(text):
    assert sensitive_category(text) and general_question(text)


@pytest.mark.parametrize("text", KISISEL)
def test_personal_sentence_never_counts_as_general(text):
    assert not general_question(text)


def test_every_follow_up_word_keeps_the_context():
    for w in _book()["follow"].pattern.removeprefix("^(?:").removesuffix(r")\b").split("|"):
        assert follows_up(w), w


def test_only_a_sentence_tied_to_the_topic_points_back():
    for t in ("bende bunların hepsi var", "annemde de var", "ben de aynısını yaşıyorum", "bende de oldu"):
        assert points_back(t), t
    for t in ("evimi boyatmak istiyorum", "elektrikçi lazım", "telefonumu satmak istiyorum", "peki bunlar geçer mi"):
        assert not points_back(t), t


def test_health_question_does_not_become_context_for_a_personal_sentence():
    prior = [{"kim": "kullanici", "metin": "merhaba"}, {"kim": "asistan", "metin": "Merhaba!"},
             {"kim": "kullanici", "metin": "kanser belirtileri nelerdir"}, {"kim": "asistan", "metin": "Belirtiler ..."}]
    assert follows_up("peki nasıl anlaşılır") and _unlinked(prior, "peki nasıl anlaşılır") == prior
    for t in ("bende bunların hepsi var", "elektrikçi lazım", "annemde de var ne yapmalı"):
        assert _unlinked(prior, t) == prior[:2], t
    # devam sorusu ve yaniti da ayni konudur; ilk soru pencereden cikmis olsa bile
    more = prior + [{"kim": "kullanici", "metin": "peki ne kadar sürer"}, {"kim": "asistan", "metin": "Kanser tedavisi ..."}]
    assert _unlinked(more, "bende de var") == prior[:2] and _unlinked(more[4:], "bende de var") == []


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_general_question_answered_personal_one_asks_consent(client):  # noqa: F811
    cl = await _guest(client)
    r = (await cl.post("/v1/chat", json={"message": "Nasıl dernek kurulur?"})).json()
    assert r["reply"] and r["multi"] is None and r["intent_id"] is None
    with psycopg.connect(ADMIN) as c:
        def calls():
            return c.execute("SELECT count(*) FROM core.llm_calls").fetchone()[0]
        before = calls()
        r = (await cl.post("/v1/chat", json={"message": "Kanser tedavim nasıl ilerler?", "talk": 1})).json()
        assert r["multi"]["pending"][0]["category"] == "health" and calls() == before      # modele gitmedi
    # genel soru gibi yazilmis is istegi: is acilmaz, riza sorulur
    r = (await cl.post("/v1/chat", json={"message": "Diş tamiri nasıl yapılır usta"})).json()
    assert r["intent_id"] is None and r["multi"]["pending"]
    assert (await cl.get("/v1/jobs")).json()["jobs"] == []


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
async def test_model_never_sees_the_health_question_next_to_a_personal_sentence(client, monkeypatch):  # noqa: F811
    sent, real = [], intents.call_json

    async def spy(conn, **kw):
        sent.append(kw["user"])
        return await real(conn, **kw)

    monkeypatch.setattr(intents, "call_json", spy)
    cl = await _guest(client)
    for n, m in enumerate(("Nasıl anlaşılır kanser?", "peki nasıl tedavi edilir", "bende bunların hepsi var")):
        r = (await cl.post("/v1/chat", json={"message": m, "talk": n})).json()
    peki = [s for s in sent if "peki nasıl" in s]
    assert peki and all("kanser" in s for s in peki)      # devam sorusu baglami gorur
    assert r["multi"]["pending"][0]["category"] == "health" and not any("bende bunların" in s for s in sent)
    # onceki konuya baglanmayan istek modele gider, ama saglik sorusu yaninda gitmez
    r = (await cl.post("/v1/chat", json={"message": "evimi boyatmak istiyorum", "talk": 2})).json()
    boya = [s for s in sent if "evimi boyatmak" in s]
    assert r["intent_id"] and boya and not any("kanser" in s.lower() for s in boya)
