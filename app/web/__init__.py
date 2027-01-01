"""Basit web arayuzu: sohbet sayfasi (/) ve esnafin teklif sayfasi (/q/{token}, tarayicidan acilinca).

Derleme adimi yok: duz HTML/CSS/JS, ayni kaynaktan sunulur. Sayfa yalniz mevcut API uclarini kullanir;
kart icerigi her zaman metin olarak (textContent) basilir, HTML olarak degil (dis icerik veridir).
"""
from __future__ import annotations

import asyncio
import html
import json
import re
from contextvars import ContextVar
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from app import images, legal, scenes, seo
from app.config import get_settings
from app.version import RUNNING_COMMIT

STATIC_DIR = Path(__file__).parent / "static"

# Satir ici betik/stil yok; yalniz ayni kaynak.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
# Is sayfasi ve ana ekran, acilir islem penceresinde (static/flow.js) yalniz kendi sayfalarimizin icinde acilabilir;
# baska site cerceveleyemez. Odeme, panel ve jetonlu sayfalar hicbir cercevede acilmaz.
IN_WINDOW = {"Content-Security-Policy": CSP.replace("frame-ancestors 'none'", "frame-ancestors 'self'")}
PAGE_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}

router = APIRouter()
class _Static(StaticFiles):
    """Surumlu dosya (?v=commit) hic degismez: tarayici bir yil tutar, her sayfada yeniden sormaz (sayfa hizi).
    Surumsuz istek her seferinde dogrulanir."""

    async def get_response(self, path, scope):
        r = await super().get_response(path, scope)
        if r.status_code == 200:
            r.headers["Cache-Control"] = ("public, max-age=31536000, immutable" if b"v=" in (scope.get("query_string") or b"")
                                          else "no-cache")
        return r


static = _Static(directory=STATIC_DIR)


# Sol taraftaki is listesi sayfayla birlikte istenir: tarayici betigin inip calismasini beklemez (sayfa hizi).
# Adres chat.js route() icindeki ilk istekle ayni olmali; sonraki istekler /v1/jobs'tur, eski cevap kullanilmaz.
FIRST_JOBS = '<link rel="preload" as="fetch" crossorigin="anonymous" href="/v1/jobs?ilk=1">'
_with_session: ContextVar[bool] = ContextVar("n3_page_session", default=False)
_NO_RAIL = ("/v1/", "/static/", "/ie/", "/pk/", "/oy/", "/b/")   # jetonlu sayfalarda sol taraf yok


class FirstJobsMiddleware:
    """Oturum cerezi olan ziyaretcinin sayfasina is listesi on istegini yazdirir (`page`). Cerez yalniz var mi diye
    bakilir; yetkiyi /v1/jobs kendisi denetler."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            has = False
            if scope["method"] == "GET" and not scope.get("path", "").startswith(_NO_RAIL):
                name = get_settings().session_cookie.encode() + b"="
                has = any(c.strip().startswith(name) for k, v in scope.get("headers", []) if k == b"cookie" for c in v.split(b";"))
            _with_session.set(has)
        await self.app(scope, receive, send)


_ASSET = re.compile(r'((?:src|srcset|href)="/static/[\w.-]+\.(?:js|css|svg|png))"')


SITE = "Çeşitli İlanlar"
DEFAULT_META = {
    "title": SITE,
    "description": seo.SITE_SUMMARY,
}


def _meta_tags(meta: dict) -> str:
    """Baglanti onizlemesi (WhatsApp, Telegram, X): Open Graph etiketleri. Degerler metin olarak kacislanir."""
    def e(v: object) -> str:
        return html.escape(str(v)[:300], quote=True)

    tags = [f'<meta property="og:site_name" content="{e(SITE)}">',
            '<meta property="og:type" content="website">',
            '<meta property="og:locale" content="tr_TR">',
            f'<meta property="og:title" content="{e(meta["title"])}">',
            f'<meta property="og:description" content="{e(meta["description"])}">',
            f'<meta name="description" content="{e(meta["description"])}">',
            f'<meta property="og:image" content="{e(meta.get("image") or seo.base() + "/static/paylasim.png")}">',
            *([] if meta.get("image") else ['<meta property="og:image:width" content="1200">', '<meta property="og:image:height" content="630">']),
            *([f'<meta property="og:image:alt" content="{e(meta["image_alt"])}">'] if meta.get("image_alt") else []),
            '<meta name="twitter:card" content="summary_large_image">']
    if meta.get("url"):
        tags.append(f'<meta property="og:url" content="{e(meta["url"])}">')
        tags.append(f'<link rel="canonical" href="{e(meta["url"])}">')
    return "\n".join(tags)


def page(name: str, extra: dict | None = None, meta: dict | None = None, *, robots: str = "noindex",
         head: str = "", body: str = "", status: int = 200, marks: dict[str, str] | None = None) -> HTMLResponse:
    """Sayfadaki JS/CSS/logo adreslerine surum eklenir (?v=commit): guncellemeden sonra tarayici eski dosyayi kullanmaz.
    meta verilirse (yalniz index.html) baslik ve Open Graph etiketleri sayfaya sunucuda yazilir.
    robots: varsayilan noindex; yalniz ana sayfa ve sahibinin onay verdigi isletme sayfasi dizine acilir.
    head/body: sunucuda kurulmus, kacislanmis ek HTML (JSON-LD, sayfanin duz metin hali)."""
    doc = _ASSET.sub(rf'\1?v={RUNNING_COMMIT}"', (STATIC_DIR / name).read_text(encoding="utf-8"))
    doc = doc.replace('<meta name="robots" content="noindex">', f'<meta name="robots" content="{html.escape(robots)}">', 1)
    if meta is not None:
        m = {**DEFAULT_META, **meta}
        title = m["title"] if m["title"] == SITE else f"{m['title']} · {SITE}"
        doc = doc.replace(f"<title>{SITE}</title>",
                          f"<title>{html.escape(title)}</title>\n{_meta_tags(m)}" + (f"\n{head}" if head else ""), 1)
    if name == "index.html" and _with_session.get():
        doc = doc.replace("<head>", "<head>\n" + FIRST_JOBS, 1)
    if body:
        doc = doc.replace(_SSR_MARK, body, 1)
    for mark, frag in (marks or {}).items():   # sunucuda kurulmus sabit parcalar (ana sayfa tanitimi)
        doc = doc.replace(mark, frag, 1)
    if "<h1" in body or any("<h1" in f for f in (marks or {}).values()):   # sayfanin kendi basligi var: tek h1 kalsin
        doc = _HERO_H1.sub(r"<p\1</p>", doc, 1)
    doc = doc.replace(_FOOT_MARK, legal.footer_html(), 1)   # kurumsal ve yasal sayfa baglantilari, unvan
    doc = doc.replace(_CONTROLLER_MARK, f'Veri sorumlusu: {_e(legal.company()["unvan"])}', 1)   # aydinlatma ozetinde kimlik
    hdr = {**PAGE_HEADERS, **(extra or {})}
    if name == "index.html":      # odeme formu sohbetin, ilanin ve Kredim'in icinde acilir (kurulus, 3D Secure'da banka sayfasi)
        hdr["Content-Security-Policy"] += "; frame-src 'self' https:"
    if robots.startswith("noindex"):
        hdr.setdefault("X-Robots-Tag", "noindex")
    return HTMLResponse(doc, status_code=status, headers=hdr)


_SSR_MARK = "<!--ssr-->"
_HERO_H1 = re.compile(r'<h1( class="hero"[^>]*>.*?)</h1>', re.DOTALL)
_FOOT_MARK = "<!--site-foot-->"
_CONTROLLER_MARK = "<!--veri-sorumlusu-->"


def _e(v: object) -> str:
    return html.escape(str(v), quote=True)


def _offer_line(o: dict) -> str:
    bits = [f"{o['minutes']} dk" if o.get("minutes") else None,
            f"{o['price_try']} TL" + (f" / {o['unit']}" if o.get("unit") else "")
            + (f" ({o['list_price_try']} TL yerine)" if o.get("list_price_try") is not None else "")   # kampanya (063)
            if o.get("price_try") is not None else None]
    tail = " · ".join(b for b in bits if b)
    vs = ", ".join(v["name"] for v in o.get("variants") or [] if v.get("name"))
    sp = " · ".join(spec_text(x) for x in o.get("specs") or [] if isinstance(x, dict) and x.get("label"))
    pic = (f'<img class="of-photo" src="{_e(o.get("photo_src") or images.path(o["photo"]))}" alt="{_e(o.get("photo_alt") or o.get("name", ""))}"'
           ' loading="lazy">') if o.get("photo") else ""
    return (pic + _e(o.get("name", "")) + (f" <small>{_e(tail)}</small>" if tail else "") + (f" <small>({_e(vs)})</small>" if vs else "")
            + (f"<br><small>{_e(sp)}</small>" if sp else ""))


def spec_text(x: dict) -> str:
    """Kalem ozelligi tek satir: "Oda sayısı: 3+1", "Beden: S, M", "Brüt alan: 120 m²" (045)."""
    v = x.get("v")
    val = ", ".join(str(i) for i in v) if isinstance(v, list) else str(v or "")
    return f"{x['label']}: {val}" + (f" {x['unit']}" if x.get("unit") else "")


def render_ssr(screen: dict) -> str:
    """Kayit ekraninin duz HTML hali: arama motorlari ve JS calistirmayan onizleyiciler icin. Tarayicidaki
    betik sayfayi kurunca bu bolumu kaldirir. Tum metin kacislanir (dis icerik veridir); yalniz site ici baglanti."""
    out: list[str] = []
    blocks = [*(screen.get("head") or []), *(screen.get("blocks") or [])]
    # Randevu, siparis, mesaj formlari yalniz betikle calisir: burada altlari bos basliklar degil, tek liste
    acts = [b["title"] for b in blocks if b.get("type") in ("booking", "order", "rental", "message") and b.get("title")]
    for b in blocks:
        t = b.get("type")
        if t == "header":
            if b.get("scene"):
                out.append(f'<img class="sahne" src="{scenes.path(_e(b["scene"]))}" alt="">')
            out += [f'<img class="biz-{k}" src="{_e(b.get(k + "_src") or images.path(b[k]))}" alt="{_e(b.get(k + "_alt") or "")}">' for k in ("cover", "logo") if b.get(k)]
            out.append(f"<h1>{_e(b['text'])}</h1>")
            if b.get("subtitle"):
                out.append(f"<p class=\"muted\">{_e(b['subtitle'])}</p>")
            if b.get("meta"):
                out.append(f"<p class=\"muted\">{_e(b['meta'])}</p>")
        elif t == "product":
            if b.get("crumbs"):
                out.append('<p class="crumb">' + " › ".join(f'<a href="{_e(c["href"])}">{_e(c["label"])}</a>' for c in b["crumbs"]) + "</p>")
            out.append(f"<p class=\"muted\">{_e(b['tag'])}</p><h1>{_e(b['text'])}</h1><p>{_e(b.get('price') or 'Fiyat yazılmamış')}</p>")
            if b.get("options"):
                out.append("<dl>" + "".join(f"<dt>{_e(o['label'])}</dt><dd>{_e(', '.join(o['values']))}</dd>" for o in b["options"]) + "</dl>")
            if b.get("meta"):
                out.append(f"<p class=\"muted\">{_e(b['meta'])}</p>")
            if s := b.get("seller"):
                out.append("<p>" + "<br>".join(_e(v) for v in (s["title"], s.get("sub"), s.get("note")) if v) + "</p>")
        elif t == "details":
            out.append(f"<h2>{_e(b['title'])}</h2>" + (f"<p>{_e(b['text'])}</p>" if b.get("text") else "")
                       + ("<dl>" + "".join(f"<dt>{_e(r['k'])}</dt><dd>{_e(r['v'])}</dd>" for r in b["rows"]) + "</dl>" if b.get("rows") else ""))
        elif t == "photos":
            out += [f'<img class="ilan-foto" src="{images.path(_e(i))}" alt="{_e(b["alt"])}">' for i in b["items"]]
        elif t == "rating":
            out.append(f"<p>Puan: {_e(round(float(b['avg']), 1))} / 5 ({_e(b['count'])} doğrulanmış yorum)</p>")
        elif t in ("text", "notice"):
            out.append(f"<p>{_e(b['text'])}</p>")
        elif t == "offerings" and b.get("items"):
            out.append("<h2>Sunulanlar</h2><ul>" + "".join(f"<li>{_offer_line(o)}</li>" for o in b["items"]) + "</ul>")
        elif t == "facts" and b.get("rows"):
            out.append("<dl>" + "".join(f"<dt>{_e(r['k'])}</dt><dd>{_e(r['v'])}</dd>" for r in b["rows"]) + "</dl>")
        elif t == "contact":   # "calls" burada yok: dugmeler betikle calisir, numara asagida zaten baglantidir
            tel = f'<dt>Telefon</dt><dd><a href="tel:{_e(b["phone"])}">{_e(b.get("phone_text") or b["phone"])}</a></dd>' if b.get("phone") else ""
            out.append(f"<h2>{_e(b['title'])}</h2><dl>{tel}" + (f"<dt>Adres</dt><dd>{_e(b['address'])}</dd>" if b.get("address") else "") + "</dl>")
        elif t == "reviews":
            items = (b.get("data") or {}).get("items") or []
            if items:
                out.append("<h2>Yorumlar</h2><ul>" + "".join(
                    f"<li>{_e(r.get('rating'))}/5" + (f" · {_e(r['note'])}" if r.get("note") else "") + "</li>"
                    for r in items) + "</ul>")
        elif t == "links" and b.get("items"):
            out.append(f"<h2>{_e(b.get('title') or 'Bağlantılar')}</h2><ul>" + "".join(
                f"<li><a href=\"{_e(i['href'])}\">{_e(i['label'])}</a></li>" for i in b["items"]
                if str(i.get("href", "")).startswith("/")) + "</ul>")
        elif acts and b.get("title") == acts[0]:
            out.append("<h2>Bu sayfadan yapabileceklerin</h2><ul>" + "".join(f"<li>{_e(a)}</li>" for a in acts) + "</ul>")
    if not out:
        return ""
    return '<article id="ssr" class="ssr">' + "".join(out) + "</article>"


def not_found() -> HTMLResponse:
    """Olmayan adres: site kabugunda kisa aciklama ve cikis yollari."""
    return page("legal.html", meta={"title": "Sayfa bulunamadı"}, status=404, body=(
        '<article id="legal" class="legal-doc"><h1>Sayfa bulunamadı</h1>'
        "<p>Bu adreste bir sayfa yok. Adres yanlış yazılmış ya da sayfa kaldırılmış olabilir.</p>"
        '<p><a class="btn dark" href="/">Ana sayfaya dön</a></p></article>'))


@router.get("/favicon.ico", include_in_schema=False)
async def favicon() -> FileResponse:
    return FileResponse(STATIC_DIR / "favicon.ico", headers={"Cache-Control": "public, max-age=86400"})


@router.get("/sw.js", include_in_schema=False)
async def service_worker() -> FileResponse:
    """Site kapaliyken bildirimi gosteren betik (142). Kokten sunulur: butun siteye o bakar."""
    return FileResponse(STATIC_DIR / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})


@router.get("/manifest.webmanifest", include_in_schema=False)
async def manifest() -> Response:
    """Telefonun ana ekranina eklenince uygulama gibi acilir; iPhone bildirime yalniz boyle izin verir."""
    d = {"name": "çeşitli ilanlar", "short_name": "çeşitli", "lang": "tr", "start_url": "/", "scope": "/", "display": "standalone",
         "background_color": "#FAF9F6", "theme_color": "#FAF9F6", "icons": [{"src": "/static/simge-180.png", "sizes": "180x180", "type": "image/png"},
                                                                           {"src": "/static/simge.svg", "sizes": "any", "type": "image/svg+xml"}]}
    return Response(json.dumps(d, ensure_ascii=False), media_type="application/manifest+json", headers={"Cache-Control": "public, max-age=3600"})


def wants_html(accept: str | None) -> bool:
    """Tarayici gezinmesi (text/html) ise sayfa, fetch/curl ise JSON."""
    a = (accept or "").lower()
    return "text/html" in a and "application/json" not in a


async def _equation() -> dict:
    """Ana ekranin denklem satirlari (sozlukten); veritabani yoksa aktor ve sonuc satirlari bos."""
    from app import equation
    from app.db.pool import anon_tx

    async def read() -> dict:
        async with anon_tx() as conn:
            return await equation.rows(conn)

    try:   # ana sayfa veritabanini beklemez: 2 sn icinde gelmezse satirlar katalogdan (aktor ve sonuc bos)
        return await asyncio.wait_for(read(), 2)
    except Exception:   # noqa: BLE001
        return await equation.rows(None, cache=False)


def home_json_ld() -> str:
    base = seo.base()
    data = [{"@context": "https://schema.org", "@type": "WebSite", "name": SITE, "url": base + "/", "inLanguage": "tr-TR"},
            {"@context": "https://schema.org", "@type": "Organization", "name": SITE, "url": base + "/",
             "logo": base + "/static/paylasim.png"}]
    return '<script type="application/ld+json">' + json.dumps(data, ensure_ascii=False).replace("<", "\\u003c") + "</script>"


@router.get("/", include_in_schema=False)
async def index() -> HTMLResponse:
    """Ana sayfa: baslik ve aciklama sitenin tek tanimi (seo.py), duz HTML hali N3 denkleminden (equation.py)."""
    from app import equation

    d = await _equation()
    meta = {"title": equation.title(), "description": equation.description(), "url": seo.base() + "/"}
    return page("index.html", IN_WINDOW, meta=meta, robots="index, follow",
                head=home_json_ld(), marks={"<!--home-intro-->": equation.render(d)})


# Kurumsal ve yasal sayfalar (oturum gerekmez, dizine acik): odeme kuruluslarinin incelemesi bunlari gorur.
# Sunucuda kurulur, betik yok; satis kosullari yururlukteki kredi politikasindan (067), sirket bilgisi sirket.json.
def _legal_route(slug: str):
    async def handler() -> HTMLResponse:
        o = await legal.offer()
        p = legal.PAGES[slug]
        return page("legal.html", meta={"title": p["title"], "description": p["description"],
                                        "url": f"{seo.base()}/{slug}"},
                    robots="index, follow", body=legal.render(slug, o),
                    head=legal.offers_json_ld(o) if slug == "fiyatlar" else "")
    handler.__name__ = "legal_" + slug.replace("-", "_")
    return handler


@router.get("/kanun/{madde}", include_in_schema=False)
async def law_article(madde: str) -> HTMLResponse:
    """Cevabin dayandigi madde: resmi metin, okundugu gun ve asil kaynagi (app/law)."""
    from app import law

    a = law.by_path(f"/kanun/{madde}")
    if a is None:
        return not_found()
    text = "".join(f"<p>{_e(x)}</p>" for x in a.text.split("\n") if x.strip())
    day = ".".join(reversed(a.read.split("-")))
    return page("legal.html", meta={"title": f"{a.ref} {a.title}".strip()}, body=(
        f'<article id="legal" class="legal-doc"><h1>{_e(a.ref)}{" · " + _e(a.title) if a.title else ""}</h1><p class="muted">{_e(a.name)}</p>{text}'
        f'<p class="legal-meta">Metin mevzuat.gov.tr adresinden {_e(day)} günü alındı. Güncel hali: <a href="{_e(a.url)}" rel="noopener" target="_blank">resmî kaynak</a></p></article>'))


for _slug in legal.PAGES:
    router.add_api_route(f"/{_slug}", _legal_route(_slug), methods=["GET"], include_in_schema=False,
                         response_class=HTMLResponse)


@router.get("/panelim", include_in_schema=False)
async def panel_page() -> HTMLResponse:
    return page("index.html", meta={})


ROBOTS_TXT = """User-agent: *
Allow: /$
Allow: /is/
Allow: /static/
Disallow: /v1/
Disallow: /q/
Disallow: /davet/
Disallow: /kurum-davet/
Disallow: /bayi-davet/
Disallow: /ekip/
Disallow: /panelim
Disallow: /musteriler
Disallow: /stok
Disallow: /kampanyalar
Disallow: /one-cikar
Disallow: /gelir-gider
Disallow: /is-emirleri
Disallow: /ie/
Disallow: /oy/
Disallow: /paketler
Disallow: /pk/
Disallow: /b/
Disallow: /belgeler
Disallow: /izinler
Disallow: /takvim
Disallow: /yonetim
Disallow: /a2a

Sitemap: {base}/sitemap.xml
"""


async def _llms(name: str) -> str:
    """Canli llms metni (app/llms.py): sozlukler ve sayfalar veritabanindan; yoksa denklem ve katalog."""
    from app import llms
    from app.db.pool import anon_tx

    d = await _equation()

    async def read() -> str:
        async with anon_tx() as conn:
            return await llms.build(conn, d, name)

    try:
        return await asyncio.wait_for(read(), 10)
    except Exception:   # noqa: BLE001
        return llms.fallback(d)


_LLMS_HEADERS = {"Cache-Control": "public, max-age=3600"}


@router.get("/llms.txt", include_in_schema=False)
async def llms() -> PlainTextResponse:
    return PlainTextResponse(await _llms("index"), headers=_LLMS_HEADERS)


@router.get("/llms-full.txt", include_in_schema=False)
async def llms_full() -> PlainTextResponse:
    return PlainTextResponse(await _llms("full"), headers=_LLMS_HEADERS)


@router.get("/llms/{name}.txt", include_in_schema=False)
async def llms_part(name: str) -> PlainTextResponse:
    from app import llms as mod

    if name not in mod.SECTIONS:
        raise HTTPException(404)
    return PlainTextResponse(await _llms(name), headers=_LLMS_HEADERS)


@router.get("/robots.txt", include_in_schema=False)
async def robots_txt() -> PlainTextResponse:
    return PlainTextResponse(ROBOTS_TXT.format(base=seo.base()), headers={"Cache-Control": "public, max-age=3600"})


@router.get("/{name}.txt", include_in_schema=False)
async def indexnow_key(name: str) -> PlainTextResponse:
    """IndexNow anahtar dosyasi: arama motoru bildirimin bu siteden geldigini dogrular (app/indexnow.py)."""
    from app import indexnow

    if (k := indexnow.key()) is None or name != k:
        raise HTTPException(404)
    return PlainTextResponse(k, headers={"Cache-Control": "public, max-age=86400"})


@router.get("/musteriler", include_in_schema=False)
@router.get("/musteriler/{customer_id}", include_in_schema=False)
async def customers_page(customer_id: str | None = None) -> HTMLResponse:
    """Musteri defteri (yalniz sahibi gorur; veri JSON ile gelir)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/stok", include_in_schema=False)
async def stock_page() -> HTMLResponse:
    """Stok ve tedarik (yalniz sahibi gorur; veri JSON ile gelir)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/takvim", include_in_schema=False)
async def calendar_page() -> HTMLResponse:
    """Randevu takvimi (yalniz sahibi gorur; veri JSON ile gelir)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/kampanyalar", include_in_schema=False)
async def promos_page() -> HTMLResponse:
    """Kampanyalar (yalniz sahibi gorur; veri JSON ile gelir)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/one-cikar", include_in_schema=False)
async def sponsor_page() -> HTMLResponse:
    """Sponsorlu yer (yalniz sahibi gorur; veri JSON ile gelir)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/is-emirleri", include_in_schema=False)
async def workorders_page() -> HTMLResponse:
    """Is emirleri (sahibi ve izinli uye gorur; veri JSON ile gelir)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/ie/{token}", include_in_schema=False)
async def workorder_public_page(token: str) -> HTMLResponse:
    """Musterinin is durumu sayfasi (oturumsuz; veri /v1/ie/{token} ile gelir, dizine eklenmez)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/oy/{token}", include_in_schema=False)
async def plan_poll_page(token: str) -> HTMLResponse:
    """Plan katilim / oylama sayfasi (oturumsuz; veri /v1/oy/{token} ile gelir, dizine eklenmez)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/belgeler", include_in_schema=False)
@router.get("/belgeler/{doc_id}", include_in_schema=False)
async def documents_page(doc_id: str | None = None) -> HTMLResponse:
    """Belgelerim (yalniz sahibi gorur; veri JSON ile gelir)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/b/{token}", include_in_schema=False)
async def document_public_page(token: str) -> HTMLResponse:
    """Belgenin okuma sayfasi (oturumsuz; veri /v1/b/{token} ile gelir, dizine eklenmez)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/paketler", include_in_schema=False)
async def packages_page() -> HTMLResponse:
    """Abonelik ve paket (sahibi ve izinli uye gorur; veri JSON ile gelir)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/pk/{token}", include_in_schema=False)
async def package_public_page(token: str) -> HTMLResponse:
    """Musterinin paket durumu (oturumsuz; veri /v1/pk/{token} ile gelir, dizine eklenmez)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/gelir-gider", include_in_schema=False)
async def cashbook_page() -> HTMLResponse:
    """Gelir-gider defteri (sahibi ve izinli uye gorur; veri JSON ile gelir)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/kredim", include_in_schema=False)
async def credit_page() -> HTMLResponse:
    """Hizmet kredisi: bakiye, yukleme, hareketler, fatura ve iade (yalniz sahibi; veri JSON ile gelir).
    Odeme kurulusunun formu bu sayfada cerceve (iframe) icinde acilir. Kart dogrulamasinda (3D Secure) cerceve
    kartin bankasinin adresine gider; bankalar onceden bilinemez, bu yuzden odeme cercevesi her https adresine acik (sohbet ve ilan sayfasinda da)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/odeme-sonuc/{ref}", include_in_schema=False)
async def payment_return(ref: str = PathParam(pattern=r"^[A-Za-z0-9]{8,64}$")) -> HTMLResponse:
    """Odeme formundan donus: cercevenin icindeyse ustteki odeme adimina haber verir, degilse Kredim'e gider
    (static/odeme.js). Oturum istemez ve hicbir sey yazmaz: cercevede oturum cerezi gelmeyebilir; durum Kredim'de okunur."""
    return page("odeme.html", {**NO_STORE_PAGE, **IN_WINDOW},
                body=f'<a class="btn" id="don" target="_top" href="/kredim?odeme={ref}">Kredim\'e dön</a>')


@router.get("/izinler", include_in_schema=False)
async def leaves_page() -> HTMLResponse:
    """Izin ve calisma plani (yalniz sahibi gorur; veri JSON ile gelir)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/yonetim", include_in_schema=False)
@router.get("/yonetim/ayarlar", include_in_schema=False)
@router.get("/yonetim/sablonlar", include_in_schema=False)
async def admin_page() -> HTMLResponse:
    """Platform yonetimi (yetkiyi sunucu denetler; sayfa yalniz kabuk)."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/ekip/{member_id}", include_in_schema=False)
async def member_page(member_id: str) -> HTMLResponse:
    return page("index.html", meta={})


@router.get("/bayi-davet/{token}", include_in_schema=False)
async def dealer_invite_page(token: str) -> HTMLResponse:
    """Bayi daveti (044): adreste token var; onbellege alinmaz, aranmaz."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/kurum-davet/{token}", include_in_schema=False)
async def org_invite_page(token: str) -> HTMLResponse:
    """Kurum daveti (039): adreste token var; onbellege alinmaz, aranmaz."""
    return page("index.html", NO_STORE_PAGE, meta={})


@router.get("/davet/{token}", include_in_schema=False)
async def invite_page(token: str) -> HTMLResponse:
    """Ekip daveti: adreste token var; onbellege alinmaz, aranmaz (sayfa token'i JSON ile sorar)."""
    return page("index.html", NO_STORE_PAGE, meta={})

# Esnaf sayfasi: adreste token var; onbellege alinmaz, aranmaz, yonlendiren bilgisi gitmez.
NO_STORE_PAGE = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex"}
