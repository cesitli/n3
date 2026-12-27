"""Tedarikcinin urun dosyasi (XML): guvenli okuma, alan esleme ve tek bicime cevirme (Anayasa 13.19 g, h, i).

Dosyanin icerigi veridir: metni temizlenir, hicbir satiri talimat sayilmaz ve modele gitmez. Bicim koda yazilmaz:
hangi etiketin ne oldugu db/seed/feed_fields.json'daki adlardan onerilir, satici ornek urunlerde gorup degistirir.
Baglanti yalniz https ile ve acik internetteki adrese gider: ic ag adresine, yonlendirmeyle bile, istek cikmaz.
"""
from __future__ import annotations

import asyncio
import html
import ipaddress
import json
import re
import socket
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from app.places.tr import fold
from app.supply import same

SEED = Path(__file__).resolve().parents[2] / "db/seed/feed_fields.json"
MAX_FILE = 80 * 1024 * 1024          # bir parcanin acilmis boyu
MAX_IMAGE = 12 * 1024 * 1024
MAX_PARTS, MAX_ITEMS = 12, 120_000
TEXT = 700                           # ilandaki aciklama
CAT = 160                            # kategori yolunun en uzun hali
NEED = ("name", "price", "stock")    # bunlar bulunmadan katalog kurulmaz
CHOICES = ("sku", "name", "price", "stock", "category")     # saticinin degistirebildigi eslemeler


class FeedError(Exception):
    """Dosya okunamadi; metni saticiya gosterilir (adres ve anahtar yazmaz)."""


@lru_cache(maxsize=1)
def words() -> dict:
    return json.loads(SEED.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Indirme
# ---------------------------------------------------------------------------
def clean_url(raw: str) -> str:
    u = raw.strip().rstrip(".,;)>\"'")
    try:
        p = urlsplit(u)
        port = p.port
    except ValueError as e:
        raise FeedError("Bağlantı okunamadı. Tedarikçinin verdiği adresi olduğu gibi yapıştır.") from e
    if p.scheme != "https":
        raise FeedError("Bağlantı https ile başlamalı.")
    if not p.hostname or "." not in p.hostname or p.username or p.password or port not in (None, 443) or len(u) > 1000:
        raise FeedError("Bağlantı okunamadı. Tedarikçinin verdiği adresi olduğu gibi yapıştır.")
    return u


async def _address(host: str) -> str:
    """Alan adinin acik internetteki adresi. Cozulen adrese baglanilir: sonradan ic aga cevrilemez."""
    try:
        got = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as e:
        raise FeedError("Bağlantının sitesi bulunamadı.") from e
    ips = [g[4][0] for g in got]
    if not ips or not all(ipaddress.ip_address(i).is_global for i in ips):
        raise FeedError("Bu bağlantı açılamıyor.")
    return next((i for i in ips if ":" not in i), ips[0])


async def fetch(url: str, limit: int = MAX_FILE, timeout: float = 90.0) -> bytes:
    """Dosyayi boyut siniriyla indirir. En cok 3 yonlendirme izlenir, her biri yeniden denetlenir."""
    for _ in range(4):
        url = clean_url(url)
        p = urlsplit(url)
        ip = await _address(p.hostname)
        at = f"https://{f'[{ip}]' if ':' in ip else ip}{p.path or '/'}{'?' + p.query if p.query else ''}"
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10), follow_redirects=False, trust_env=False) as cl, \
                    cl.stream("GET", at, headers={"Host": p.hostname, "User-Agent": "Mozilla/5.0 (compatible; katalog)"},
                              extensions={"sni_hostname": p.hostname}) as r:
                if r.is_redirect:
                    url = urljoin(url, r.headers.get("location", ""))
                    continue
                if r.status_code != 200:
                    raise FeedError(f"Tedarikçinin sitesi dosyayı vermedi ({r.status_code}).")
                out = bytearray()
                async for part in r.aiter_bytes():
                    out += part
                    if len(out) > limit:
                        raise FeedError("Dosya çok büyük.")
                return bytes(out)
        except httpx.HTTPError as e:
            raise FeedError("Tedarikçinin sitesi cevap vermedi.") from e
    raise FeedError("Bağlantı sürekli başka adrese yönleniyor.")


# ---------------------------------------------------------------------------
# Okuma
# ---------------------------------------------------------------------------
def _tag(el: ET.Element) -> str:
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def _key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", fold(name))


def _base(name: str) -> str:
    """image_1, resim2 -> image, resim."""
    k = _key(name)
    return k.rstrip("0123456789") or k


def _leaves(el: ET.Element) -> list[tuple[str, str]]:
    """Urunun duz alanlari, sirasiyla: (yol, metin). Bir alt duzey de okunur (<images><img>)."""
    out = [("@" + k, v.strip()) for k, v in el.attrib.items()]
    for c in el:
        kids = list(c)
        if not kids:
            out.append((_tag(c), (c.text or "").strip()))
        elif _key(_tag(c)) not in words()["variants"]:
            out += [(f"{_tag(c)}/{_tag(k)}", (k.text or "").strip()) for k in kids if not len(k)]
    return out


def parse(data: bytes) -> list[ET.Element]:
    """Dosyadaki urunler: en cok yinelenen, icinde alanlari olan etiket."""
    if b"<!ENTITY" in data.replace(b"\x00", b""):
        raise FeedError("Dosyanın biçimi kabul edilmiyor.")
    try:
        root = ET.fromstring(data.strip())
    except (ET.ParseError, ValueError, LookupError) as e:
        raise FeedError("Bağlantıdan gelen dosya XML değil ya da bozuk.") from e
    best: tuple[int, list[ET.Element]] = (0, [])
    level = [root]
    for _ in range(4):                       # urunler kokun en cok dort alt duzeyindedir; varyantlar daha derindedir
        for el in level:
            for tag, n in Counter(_tag(c) for c in el).most_common(2):
                group = [c for c in el if _tag(c) == tag]
                if len(group[0]) + len(group[0].attrib) >= 3 and n > best[0]:
                    best = (n, group)
        if best[0] > 1:
            break
        level = [c for el in level for c in el][:2000]
    if not best[1]:
        raise FeedError("Dosyada ürün bulunamadı.")
    return best[1][:MAX_ITEMS]


_HTTP = re.compile(r"^https?://\S+$", re.I)


def number(v: str) -> float | None:
    """1.234,56 · 1234.56 · 247 TL -> sayi."""
    t = re.sub(r"[^\d.,-]", "", v or "")
    if not re.search(r"\d", t) or "-" in t[1:]:
        return None
    if "," in t and "." in t:
        t = t.replace(".", "").replace(",", ".") if t.rfind(",") > t.rfind(".") else t.replace(",", "")
    elif "," in t:
        t = t.replace(",", ".") if t.count(",") == 1 else t.replace(",", "")
    elif t.count(".") > 1 or re.fullmatch(r"[1-9]\d{0,2}\.\d{3}", t):     # 1.234: binlik ayirici
        t = t.replace(".", "")
    try:
        return float(t)
    except ValueError:
        return None


def suggest(items: list[ET.Element]) -> tuple[dict[str, str], list[dict]]:
    """Alan eslemesi onerisi ve dosyadaki alanlar (ornek degeriyle). Ad listesinden bulunur, degeri tutmayan ad alinmaz."""
    seen: dict[str, list[str]] = {}
    for it in items[:60]:
        for k, v in _leaves(it):
            if v:
                seen.setdefault(k, []).append(v)
    out: dict[str, str] = {}
    for want, names in words()["fields"].items():
        if want == "image":
            continue
        for n in names:
            # "category/name" gibi yollarda ust etiketin adi da sayilir
            at = next((k for k in seen if k not in out.values() and n in (_key(k.lstrip("@")), _key(k.split("/")[-1]) if want != "name" else "", _key(k.split("/")[0]))), None)
            if at and (want not in ("price", "stock", "vat") or all(number(v) is not None for v in seen[at][:20])):
                out[want] = at
                break
    fields = [{"key": k, "sample": " ".join(re.sub(r"<[^>]+>", " ", v[0]).split())[:60]} for k, v in seen.items() if not _HTTP.match(v[0])][:80]
    return out, fields


# ---------------------------------------------------------------------------
# Tek bicim
# ---------------------------------------------------------------------------
@dataclass
class Item:
    sku: str
    name: str
    buy: float                    # TL, tedarikcinin yazdigi
    stock: int
    cat: str = ""
    brand: str = ""
    vat: float | None = None
    text: str = ""
    images: list[str] = field(default_factory=list)
    options: list[list] = field(default_factory=list)      # [[ad, stok, alis ya da None, sku ya da None], ...]
    odd: bool = False             # secenekleri var ama okunamadi: seceneksiz satilmaz
    gtin: str = ""                # gecerli barkod; firmanin ic kodu alinmaz (same.gtin)

    def row(self) -> dict:
        return {k: v for k, v in asdict(self).items() if k in ("buy", "stock") or v not in ("", None, [], False)}


def plain(v: str, limit: int) -> str:
    """HTML ve gizli karakterler atilir; uzunsa sozcuk sinirinda kesilir."""
    t = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", v)
    t = html.unescape(re.sub(r"<[^>]*>", " ", html.unescape(t)))
    t = re.sub(r"<[^>]*>", " ", t)
    t = " ".join("".join(c if c.isprintable() else " " for c in t).split())
    return t if len(t) <= limit else t[:limit + 1].rsplit(" ", 1)[0].rstrip(" ,;:-")


def path(v: str) -> str:
    """Kategori yolu tek bicimde: "Telefon >>> Kılıflar >>>" -> "Telefon > Kılıflar". Uzunsa sondaki ayrintilar kalir."""
    parts = [p.strip() for p in re.split(r"\s*(?:>+|»|\|)\s*", plain(v, 2000)) if p.strip()]
    while len(parts) > 1 and len(" > ".join(parts)) > CAT:
        parts.pop(0)
    return " > ".join(parts)[:CAT].strip()


def _options(el: ET.Element) -> tuple[list[list], bool]:
    """Secenekler: her biri kendi stoguyla. Adi, stok ve fiyat olmayan kisa degerlerinden kurulur ("Siyah / M")."""
    f = words()["fields"]
    known = {n for k in ("sku", "price", "stock", "currency", "vat", "image") for n in f[k]}
    group = next((list(c) for c in el if _key(_tag(c)) in words()["variants"] and len(c) and len(c[0])), None) \
        or [c for c in el if _key(_tag(c)) in words()["variants"] and len(c)]
    out = []
    for v in group[:60]:
        leaves = [("@" + k, t) for k, t in v.attrib.items()] + [(_tag(c), (c.text or "").strip()) for c in v.iter() if c is not v and not len(c)]
        pick = lambda want: next((t for n in f[want] for k, t in leaves if t and _key(k.lstrip("@")) == n), None)  # noqa: E731
        stock = number(pick("stock") or "")
        # <name1>Renk</name1><value1>Siyah</value1>: yalniz deger alinir
        pairs = any(_base(k) in ("value", "deger") for k, _ in leaves)
        vals = [t for k, t in leaves if t and not k.startswith("@") and len(t) <= 40 and not _HTTP.match(t) and _base(k) not in known
                and (not pairs or _base(k) in ("value", "deger"))]
        label = plain(" / ".join(dict.fromkeys(vals)), 40)
        if label and stock is not None:
            price = number(pick("price") or "")
            out.append([label, max(0, int(stock)), price if price and price > 0 else None, (pick("sku") or "")[:80] or None])
    good = len(out) == len(group[:60]) and len({o[0] for o in out}) == len(out)
    return (out, False) if good else ([], True)


def item(el: ET.Element, m: dict[str, str]) -> Item | None:
    """Tek urun; adi, fiyati ya da stogu okunamayan urun None doner."""
    got: dict[str, str] = {}
    leaves = _leaves(el)
    for k, v in leaves:
        got.setdefault(k, v)
    val = lambda k: got.get(m.get(k) or "", "")  # noqa: E731
    buy, stock = number(val("price")), number(val("stock"))
    name = plain(val("name"), 200)
    money = _key(val("currency")) if val("currency") != "₺" else ""
    if not name or not buy or buy <= 0 or stock is None or money not in words()["try"]:
        return None
    imgs = words()["fields"]["image"]
    urls = [v for k, v in leaves if _HTTP.match(v) and (_base(k.split("/")[-1].lstrip("@")) in imgs or _base(k.split("/")[0]) in imgs)]
    urls = [u for u in dict.fromkeys(urls) if not re.search(r"\.(html?|php|aspx)$", u, re.I)]
    opts, odd = _options(el)
    code = next((g for k, v in leaves if _key(k.split("/")[-1].lstrip("@")) in words()["gtin"] and (g := same.gtin(v))), "")
    brand = plain(val("brand"), 40)
    return Item(sku=(val("sku") or name)[:80], name=name, buy=round(buy, 2), stock=min(max(0, int(stock)), 100_000), cat=path(val("category")) or "Diğer",
                brand=brand, vat=number(val("vat")) if val("vat") else None, text=plain(val("text"), TEXT),
                images=[u.replace("http://", "https://", 1) for u in urls[:8]], options=opts, odd=odd, gtin=code)


def items(els: list[ET.Element], m: dict[str, str]) -> tuple[list[Item], int]:
    """Butun urunler ve okunamayan sayisi. Ayni stok kodu ikinci kez gelirse ilki kalir."""
    out: dict[str, Item] = {}
    bad = 0
    for el in els:
        if (it := item(el, m)) is None:
            bad += 1
        else:
            out.setdefault(it.sku, it)
    xs = list(out.values())
    # Marka alaninda cogu urunde ayni ad yaziyorsa o tedarikcinin adidir, marka degildir
    top = Counter(x.brand for x in xs if x.brand).most_common(1)
    if top and top[0][1] > max(5, len(xs) * 0.6):
        for x in xs:
            if x.brand == top[0][0]:
                x.brand = ""
    return xs, bad
