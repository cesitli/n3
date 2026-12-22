"""Yapay zeka asistanlari icin site metni (llmstxt.org): /llms.txt, /llms-full.txt ve /llms/<bolum>.txt.

Metin elle yazilmaz ve sabit degildir: her istekte (1 saat onbellekle) veritabanindaki sozluklerden ve canli
sayfalardan kurulur. Kaynaklar:

  denklem      aktor turleri, islemler ve sonuclari (equation.rows)
  turler       platform katalogu (kind='type'): turun islemleri, cumleleri, hazir hizmetleri, kalem alanlari
  meslekler    resmi meslek kollari ve NACE faaliyetleri (kind='sector', 'occupation'; 027)
  belgeler     MYK ulusal meslek yeterlilikleri (kind='qualification'; 049)
  urunler      acik urun ve hizmet siniflari (kind='product_class'; GS1 GPC, TUIK CPA; 049)
  aktorler     aktor turleri ve alt turleri (kooperatif turleri dahil; kind='actor_type')
  sayfalar     yayindaki, aramaya acik isletme sayfalari, ilanlar ve talepler (sitemap ile ayni kural)

Katalog bir kapi degildir (catalog.py): sozluklerdeki her meslek, urun ve hizmet icin is baslatilabilir; tur
katalogda yoksa model o anda kurar. Bu yuzden asistana yalniz katalog degil, sozluklerin tamami verilir.
Yalniz etkin ve herkese acik kayitlar yazilir (yoneticinin acmadigi onerilen kayitlar girmez). Kisisel veri yoktur:
sayfalar bolumu yalniz arama motoruna da acik olan sayfalarin basligini, yerini ve adresini yazar.
"""
from __future__ import annotations

import logging
import time
from collections import defaultdict

from psycopg import AsyncConnection

from app import catalog, seo

log = logging.getLogger(__name__)

TTL = 3600
MAX_PAGES = 5000
SECTIONS = ("turler", "meslekler", "belgeler", "urunler", "aktorler", "sayfalar")
TITLES = {"turler": "İş türleri ve işlemleri", "meslekler": "Meslekler ve faaliyetler (resmî meslek kolları, NACE)",
          "belgeler": "Meslek yeterlilik belgeleri (MYK)", "urunler": "Ürün ve hizmet sınıfları",
          "aktorler": "Aktörler (kim iş yapar)", "sayfalar": "Yayındaki sayfalar, ilanlar ve talepler"}
_cache: dict[str, tuple[float, str]] = {}


async def _nodes(conn: AsyncConnection, kind: str) -> list[dict]:
    cur = await conn.execute(
        """SELECT name, attributes FROM core.nodes
            WHERE owner_id IS NULL AND kind = %s AND status = 'active' AND visibility = 'public'
            ORDER BY coalesce(attributes ->> 'code', ''), name""", (kind,))
    return [{"key": r["name"], **(r["attributes"] or {})} for r in await cur.fetchall()]


def _start_line(d: dict) -> str:
    b = seo.base()
    return (f"Bir işi başlatmak: kullanıcıyı giriş sayfasına yönlendir ({b}/<il>/<iş-türü> ya da "
            f"{b}/<il>/<ilçe>/<iş-türü>; ör. {b}/samsun/ilkadim/elektrik). Türü katalogda olmayan bir iş için "
            f"kullanıcı {b}/ adresinde işini tek cümleyle yazar; türü model kurar. Bağlayıcı hiçbir adım "
            "kullanıcının kendi dokunuşu olmadan yapılmaz.")


def head(d: dict) -> str:
    """Ortak giris: denklem, islemler ve sonuclari."""
    who = ", ".join(x["label"] for x in d["actors"]) or "Kişi, işletme, yarı kurum, kurum, yapay zekâ vekili"
    acts = "\n".join(f"- {x['label']}" + (f" = {x['result']}" if x["result"] else "")
                     + (f" (karşı taraf: {x['counterpart']})" if x["counterpart"] else "") for x in d["journeys"])
    return f"""# Çeşitli İlanlar

> Her iş bir denklemdir: Kim × Rol × Ne × İşlem = Sonuç. {who} aynı ekrandan, aynı veri modeliyle iş yapar;
> işin türünü ve işlemini model önerir, kişi seçer, iş bir sonuçla kapanır. Fiyatı model tahmin etmez; tutarlar
> yalnız taraflardan gelir. Türkçe, Türkiye'nin 81 ili.

{_start_line(d)}

## İşlemler ve sonuçları

{acts}
"""


def turler() -> str:
    from app import directory

    b = seo.base()
    cat = catalog.current()
    page = {t.key for t in directory.page_types()}
    out = []
    # ozel nitelikli turler (saglik, siyasi gorev, dernek; search never) yazilmaz: giris sayfalari da yoktur
    open_ = [t for t in cat.types.values() if catalog.search_policy(t.key) != "never"]
    for top in [t for t in open_ if not t.parents]:
        kids = [t for t in open_ if top.key in t.parents]
        out.append(f"\n### {top.label}\n")
        for t in [top, *kids]:
            if t is top and not (t.routes or t.offerings or t.fields):  # ust baslik zaten yazildi
                continue
            bits = []
            if says := directory.sentences(t):
                bits.append("; ".join(says.values()))
            if t.offerings:
                bits.append("hazır hizmetler: " + ", ".join(o[0] for o in t.offerings[:12]))
            if fs := catalog.fields_for(t.key):   # ustten miras dahil
                bits.append("sorulanlar: " + ", ".join(f.label for f in fs[:10]))
            url = f" — {b}/<il>/{directory.part(t.key)}" if t.key in page else ""
            out.append(f"- {t.label}{url}" + (f": {'; '.join(bits)}" if bits else ""))
    return "\n".join(out).strip()


def meslekler(sectors: list[dict], jobs: list[dict]) -> str:
    by = defaultdict(list)
    for j in jobs:
        for p in j.get("parents") or ["?"]:
            by[p].append(j)
    out = []
    for s in sectors:
        out.append(f"\n### {s.get('label') or s['key']}\n")
        for j in by.get(s["key"], []):
            nace = j.get("nace") or {}
            out.append(f"- {j.get('label')}" + (": " + "; ".join(nace.values()) if nace else ""))
    return "\n".join(out).strip()


def belgeler(quals: list[dict]) -> str:
    by = defaultdict(list)
    for q in quals:
        by[q.get("sector") or "Diğer"].append(q)
    out = []
    for sec in sorted(by):
        out.append(f"\n### {sec}\n")
        out += [f"- {q.get('label')} ({q.get('level')}. seviye)" + (" — belge zorunlu" if q.get("mandatory") else "")
                for q in by[sec]]
    return "\n".join(out).strip()


def _tree(rows: list[dict], depth_max: int = 6) -> list[str]:
    """Ust bagiyla (parent ya da parents) girintili agac; ustu listede olmayan kok sayilir. Sira kaynaktaki kod."""
    keys = {r["key"] for r in rows}
    kids = defaultdict(list)
    for r in rows:
        ps = [p for p in ([r["parent"]] if r.get("parent") else r.get("parents") or []) if p in keys] or [None]
        for p in ps:
            kids[p].append(r)
    out: list[str] = []

    def walk(p: str | None, depth: int) -> None:
        for r in sorted(kids.get(p, []), key=lambda r: (int(r.get("order") or 0), str(r.get("code") or ""), r.get("label") or "")):
            out.append("  " * depth + f"- {r.get('label')}")
            if depth < depth_max:
                walk(r["key"], depth + 1)

    walk(None, 0)
    return out


def urunler(classes: list[dict]) -> str:
    """Sinif agaci, kaynak semasina gore ayri (GS1 GPC, TUIK CPA)."""
    out = []
    for scheme in sorted({c.get("scheme") or "" for c in classes}):
        out.append(f"\n### {scheme.upper() or 'Diğer'}\n")
        out += _tree([c for c in classes if (c.get("scheme") or "") == scheme])
    return "\n".join(out).strip()


def aktorler(acts: list[dict]) -> str:
    return "\n".join(_tree(acts, 4)).strip()


async def sayfalar(conn: AsyncConnection) -> str:
    from app import directory

    cur = await conn.execute(
        f"""SELECT id, name, city, district, attributes FROM core.nodes
             WHERE ({directory._LIVE}) OR ({directory._POSTS})
             ORDER BY updated_at DESC LIMIT %(n)s""", {"kind": seo.BUSINESS, "n": MAX_PAGES})
    biz, posts = [], []
    for r in await cur.fetchall():
        a = r["attributes"] or {}
        if not seo.indexable(a):
            continue
        t = catalog.get(a.get("type")) if a.get("type") else None
        if a.get("kind") == seo.BUSINESS:
            where = ", ".join(x for x in (r["district"], r["city"]) if x)
            biz.append(f"- [{r['name']}]({seo.url_for(r['id'], r['name'], a)})"
                       + (f" — {t.label}" if t else "") + (f", {where}" if where else ""))
        else:
            p = seo.place_of(a)
            where = ", ".join(x for x in (p.get("district"), p.get("city")) if x)
            posts.append(f"- [{r['name']}]({seo.url_for(r['id'], r['name'], a)})"
                         + (f" — {t.label}" if t else "") + (f", {where}" if where else ""))
    return (f"### İşletme sayfaları ({len(biz)})\n\n" + ("\n".join(biz) or "- henüz yok")
            + f"\n\n### İlanlar ve talepler ({len(posts)})\n\n" + ("\n".join(posts) or "- henüz yok"))


async def section(conn: AsyncConnection, name: str) -> str:
    if name == "turler":
        return turler()
    if name == "meslekler":
        return meslekler(await _nodes(conn, "sector"), await _nodes(conn, "occupation"))
    if name == "belgeler":
        return belgeler(await _nodes(conn, "qualification"))
    if name == "urunler":
        return urunler(await _nodes(conn, "product_class"))
    if name == "aktorler":
        return aktorler(await _nodes(conn, "actor_type"))
    if name == "sayfalar":
        return await sayfalar(conn)
    raise KeyError(name)


async def counts(conn: AsyncConnection) -> dict[str, int]:
    cur = await conn.execute(
        """SELECT kind, count(*) AS n FROM core.nodes
            WHERE owner_id IS NULL AND status = 'active' AND visibility = 'public'
              AND kind IN ('type', 'occupation', 'qualification', 'product_class', 'actor_type')
            GROUP BY kind""")
    return {r["kind"]: r["n"] for r in await cur.fetchall()}


def index(d: dict, n: dict[str, int]) -> str:
    """/llms.txt: kisa dizin (llmstxt.org), bolumlerin bagliliklariyla; sayilar canli."""
    b = seo.base()
    size = {"turler": n.get("type"), "meslekler": n.get("occupation"), "belgeler": n.get("qualification"),
            "urunler": n.get("product_class"), "aktorler": n.get("actor_type")}
    links = "\n".join(f"- [{TITLES[s]}]({b}/llms/{s}.txt)" + (f": {size[s]} kayıt" if size.get(s) else "")
                      for s in SECTIONS)
    return f"""{head(d)}
## Sözlükler (canlı, veritabanından)

{links}
- [Hepsi tek dosyada]({b}/llms-full.txt)

## Ajanlar için

- Platform ajan kartı (A2A): {b}/.well-known/agent-card.json
- İşletme sayfalarının kendi ajan kartları: {b}/a2a/is/<sayfa-id>/.well-known/agent-card.json
- Site haritası: {b}/sitemap.xml
"""


async def build(conn: AsyncConnection, d: dict, name: str) -> str:
    """name: 'index', 'full' ya da bir bolum. Onbellek 1 saat."""
    hit = _cache.get(name)
    if hit and time.monotonic() - hit[0] < TTL:
        return hit[1]
    if name == "index":
        text = index(d, await counts(conn))
    elif name == "full":
        parts = [head(d)] + [f"\n## {TITLES[s]}\n\n{await section(conn, s)}\n" for s in SECTIONS]
        text = "".join(parts)
    else:
        text = f"# {TITLES[name]} — Çeşitli İlanlar\n\n> {_start_line(d)}\n\n{await section(conn, name)}\n"
    _cache[name] = (time.monotonic(), text)
    return text


def fallback(d: dict) -> str:
    """Veritabani yoksa: denklem ve katalog (sozlukler sonra)."""
    return f"{head(d)}\n## {TITLES['turler']}\n\n{turler()}\n"
