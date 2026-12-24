"""Ana ekran onerileri: suren islere uyan yayindaki kayitlar; is yoksa bos. Sponsorlu en cok uc ve basta (066, Anayasa 17.4 v1.30)."""
from tests.test_flow_db import _guest, client, pytestmark  # noqa: F401


async def test_home_suggestions_follow_open_jobs(client):  # noqa: F811
    cl = await _guest(client)
    r = await cl.get("/v1/home/suggestions")
    assert r.status_code == 200 and r.json() == {"items": []}      # is yok: oneri yok
    await cl.post("/v1/chat", json={"message": "Kadıköy'de saç kesimi yaptırmak istiyorum"})
    items = (await cl.get("/v1/home/suggestions")).json()["items"]
    assert len(items) <= 6
    assert len({x["listing_id"] for x in items}) == len(items)
    assert len({x["title"].lower() for x in items}) == len(items)
    ads = [bool(x.get("sponsored")) for x in items]
    assert ads == sorted(ads, reverse=True) and sum(ads) <= 3              # etiketli, basta
    for x in items:
        assert x["for"] and x["for_id"]
        assert x.get("sponsored") in (None, True)


async def test_home_suggestions_of_one_role(client):  # noqa: F811
    cl = await _guest(client)
    mine = (await cl.post("/v1/chat", json={"message": "Kadıköy'de saç kesimi yaptırmak istiyorum", "new": True})).json()["intent_id"]
    other = (await cl.post("/v1/chat", json={"message": "İşletmem için sayfa kurmak istiyorum", "new": True})).json()["intent_id"]
    roles = {j["intent_id"]: j["role_key"] for j in (await cl.get("/v1/jobs")).json()["jobs"]}
    assert roles[mine] != roles[other]

    async def ids(q: str = "") -> set[str]:
        r = await cl.get("/v1/home/suggestions" + q)
        assert r.status_code == 200, r.text
        return {g["for_id"] for g in r.json().get("groups", [])}

    assert await ids() == {mine, other}
    assert await ids(f"?rol={roles[mine]}") == {mine}
    assert await ids(f"?rol={roles[other]}") == {other}
    assert await ids("?rol=baska_rol") == set()
    assert (await cl.get("/v1/home/suggestions?rol=A%27--")).status_code == 422
