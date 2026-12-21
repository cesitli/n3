"""Ana ekran onerileri: suren islere uyan yayindaki kayitlar; is yoksa bos. Sponsorlu en cok bir ve basta (066)."""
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
    for i, x in enumerate(items):
        assert x["for"] and x["for_id"]
        assert x.get("sponsored") in (None, True) and (i == 0 or not x.get("sponsored"))   # etiketli, yalniz basta
