"""Ekrani kuran katman: kaydin turune, sahibinin actigi modullere ve bakana gore bloklari secer ve siralar.

Kurallar (model yok; ileride model yalniz bu listeden sira/vurgu onerebilir, karar burada kalir):
- Olmayan bolum hic gorunmez (bos liste, kapali yetenek, yorum yoksa yorum blogu yok).
- Yapilabilecekler sahibinin yetenek sirasiyla gelir; ilk etkilesimli blok "primary" vurgulanir.
- Mesaj blogu diger yapilabileceklerden sonra gelir; yorumlar ve diger kayitlar en altta.
- Katalog disi ya da gecersiz blok ekrana girmez (tek blok duser, ekran kalir).
"""
from __future__ import annotations

import logging
from zoneinfo import ZoneInfo

from pydantic import TypeAdapter, ValidationError

from app import actions, catalog, modules, seo
from app.promos import MONTHS
from app.screens.blocks import Block, Screen

log = logging.getLogger(__name__)
TZ = ZoneInfo("Europe/Istanbul")
_BLOCK = TypeAdapter(Block)


def _valid(raw: list[dict]) -> list:
    out = []
    for b in raw:
        try:
            out.append(_BLOCK.validate_python(b))
        except ValidationError as e:
            log.warning("ekran blogu dustu (%s): %s", b.get("type"), str(e.errors()[:2])[:300])
    return out


def _place(p: dict | None) -> str:
    p = p or {}
    return " / ".join(x for x in (p.get("city"), p.get("district"), p.get("neighborhood")) if x)


def _hours(biz: dict) -> str | None:
    if not biz.get("open"):
        return None
    br = biz.get("break")
    return f"{biz['open']} - {biz['close']}" + (f" (ara {br['from']}-{br['to']})" if isinstance(br, dict) else "")


def listing_screen(x: dict, *, own: bool = False) -> dict:
    """Kayit sayfasi (/is/<kayit>): isletme sayfasi ya da tekil ilan/talep. x: match.public_listing ciktisi."""
    biz = x.get("business")
    if biz is None and x.get("booking"):   # eski randevu sayfasi: yalniz randevu vardi
        b = x["booking"]
        biz = {"offerings": b.get("services", []), "capabilities": ["booking"], "days_text": b.get("days_text"),
               "open": b.get("open"), "close": b.get("close"), "break": b.get("break"),
               "type_label": b.get("type_label"), "place": b.get("place")}
    return (_business(x, biz, own) if biz is not None else _single(x, own)).model_dump(exclude_none=True)


def starters(caps: set[str]) -> list[str]:
    """Ana ekrandaki dokunulacak cumleler: isletmesi olana acik modullerinin eylemleri, digerine islemlerin kaydindaki
    ornek cumleler (081)."""
    acts = [a for a in modules.actions_for(caps) if a.say] if caps else []
    if not acts:
        return actions.examples()
    # once sayfanin durumu, sonra acik yeteneklerin isleri (randevu, siparis), sonra isletme araclari
    keys = set(modules.page_keys())
    rank = {a.name: (0 if a.name.startswith("page.") else 1 if a.name.split(".")[0] in keys else 2) for a in acts}
    own = [a.say for a in sorted(acts, key=lambda a: rank[a.name])]
    return (own + actions.examples())[:4]


def tools_of(p: dict) -> list[dict]:
    """Isletme araclari (panel ozetinden): yalniz verisi olan arac. badge: bekleyen sayisi (az kalan, izin istegi,
    geciken is, deftere yazilmayi bekleyen, yenilemesi yaklasan); yoksa 0."""
    tools = {
        "calendar": ("Randevu takvimi", "/takvim",
                     f"Bugün {p['calendar']['today']} randevu" if p["calendar"].get("today") else "Bugün randevu yok",
                     "Gün, hafta ve ay; elle randevu yaz, saat değiştir, takvimine bağla") if p.get("calendar") else None,
        "workorders": ("İş emirleri", "/is-emirleri", f"{p['workorders']['open']} açık iş",
                       (f"{p['workorders']['done']} iş teslim bekliyor · " if p["workorders"].get("done") else "")
                       + "Kalemler, tutar, müşteri onayı; teslim edilen iş deftere") if p.get("workorders") else None,
        "packages": ("Abonelik ve paket", "/paketler", f"{p['packages']['active']} geçerli paket",
                     (f"{p['packages']['low']} müşterinin son hakkı · " if p["packages"].get("low") else "")
                     + "Sat, kullanım düş, yenile; satış deftere") if p.get("packages") else None,
        "crm": ("Müşteri defteri", "/musteriler", f"{p['crm']['count']} müşteri",
                "Randevu ve siparişlerden kendiliğinden oluşur; not ve takip ekle") if p.get("crm") else None,
        "hrm": ("İzin ve çalışma planı", "/izinler", "Bu hafta kim çalışıyor",
                (f"Bugün {p['hrm']['off_today']} kişi izinli · " if p["hrm"].get("off_today") else "")
                + "İzin ekle, kapalı gün koy; o günler müşteriye kapanır") if p.get("hrm") else None,
        "stock": ("Stok ve depolar", "/stok", f"{p['stock']['tracked']} kalemin stoğu tutuluyor",
                  "Mal geldi, fire, sayım, transfer; depolar ve tedarikçilerin") if p.get("stock") else None,
        "documents": ("Belgelerim", "/belgeler", f"{p['documents']['count']} belge",
                      "Kesilen belgeler; yazdır, bağlantıyla paylaş, iptal et") if p.get("documents") else None,
        "promos": ("Kampanyalar", "/kampanyalar",
                   f"{p['promos']['live']} kampanya yayında" if (p.get("promos") or {}).get("live") else "Yayında kampanya yok",
                   "Sayfandaki fiyatlara süreli indirim; kaç sipariş getirdiğini gör") if p.get("promos") else None,
        "sponsor": ("Öne çıkar", "/one-cikar",
                    f"{p['sponsor']['live']} sponsorlu yer yayında" if (p.get("sponsor") or {}).get("live")
                    else "Sponsorlu yer yok",
                    "Kaydın, işine uyan kişilere “Sponsorlu” etiketiyle görünür; gün başına kredi") if p.get("sponsor") else None,
        "cashbook": ("Gelir-gider defteri", "/gelir-gider",
                     f"{p['cashbook']['month_label']}: net {p['cashbook']['net']}",
                     f"Gelir {p['cashbook']['income']} · gider {p['cashbook']['expense']}") if p.get("cashbook") else None,
    }
    badge = {
        "calendar": (p.get("calendar") or {}).get("pending", 0),
        "workorders": (p.get("workorders") or {}).get("overdue", 0) + (p.get("workorders") or {}).get("due_today", 0),
        "packages": (p.get("packages") or {}).get("renew_soon", 0),
        "hrm": (p.get("hrm") or {}).get("pending", 0),
        "stock": len((p.get("stock") or {}).get("low_items") or []) if (p.get("stock") or {}).get("low") else 0,
        "cashbook": (p.get("cashbook") or {}).get("pending", 0),
        "promos": (p.get("promos") or {}).get("ending", 0),
        "sponsor": (p.get("sponsor") or {}).get("ending", 0),
    }
    return [{"id": k, "title": t, "href": h, "label": lb, "sub": sb, "badge": int(badge.get(k) or 0)}
            for k, v in tools.items() if v for (t, h, lb, sb) in (v,)]


# Henuz kaydi olmayan arac da bulunur: (ad, adres, ne yapar, gereken sayfa yetenekleri; bos: her isletme sayfasi, kapaliysa gizleyen kisit)
_START: dict[str, tuple[str, str, str, frozenset[str], str | None]] = {
    "calendar": ("Randevu takvimi", "/takvim", "Gün, hafta ve ay; elle randevu yaz, takvimine bağla", frozenset({"booking"}), None),
    "crm": ("Müşteri defteri", "/musteriler", "Randevu ve siparişlerden kendiliğinden dolar", frozenset(), None),
    "workorders": ("İş emirleri", "/is-emirleri", "Aldığın işi kalemleriyle yaz, müşteri tutarı bağlantıdan onaylasın", frozenset(), None),
    "packages": ("Abonelik ve paket", "/paketler", "Seans paketi ya da aylık abonelik sat, kullanımı düş", frozenset(), None),
    "stock": ("Stok ve depolar", "/stok", "Mal gelişi, fire, sayım, az kalan uyarısı", frozenset({"order"}), None),
    "hrm": ("İzin ve çalışma planı", "/izinler", "Kapalı gün ve izin ekle; o günler müşteriye kapanır", frozenset({"booking"}), None),
    "promos": ("Kampanyalar", "/kampanyalar", "Sayfandaki fiyatlara süreli indirim koy", frozenset({"booking", "order", "rental"}), "price"),
    "sponsor": ("Öne çıkar", "/one-cikar", "Kaydın, işine uyan kişilere “Sponsorlu” etiketiyle görünsün", frozenset(), "sponsor"),
    "cashbook": ("Gelir-gider defteri", "/gelir-gider", "Geliri gideri yaz, ayın netini gör, mali müşavirine döküm ver", frozenset(), None),
    "documents": ("Belgelerim", "/belgeler", "Sohbette hazırladığın fatura, makbuz, sözleşme", frozenset(), None),
}


def more_tools(ready: set[str], caps: set[str], closed: set[str]) -> list[dict]:
    """Isletme sayfasi olanin henuz kullanmadigi araclar: ici bos diye gizlenmez, ne ise yaradigi ve adresi yazar. Sayfanin
    yetenegine uymayan (siparis almayana stok) ve mesleginde kapali olan arac cikmaz."""
    return [{"id": k, "title": t, "href": h, "sub": sub} for k, (t, h, sub, need, shut) in _START.items()
            if k not in ready and (not need or need & caps) and shut not in closed]


def panel_screen(p: dict) -> dict:
    """Panelim: yalniz icerigi olan bolumler; seni bekleyenler en ustte; etkin rol isletmeyse isletme
    bolumleri, degilse kendi islerin once gelir. p: panel.panel ciktisi."""
    j = p.get("jobs") or {}
    alerts = []
    if p.get("booking_requests"):
        alerts.append({"type": "alert", "id": "a_booking", "emphasis": "primary",
                       "text": f"{p['booking_requests']} randevu / kiralama isteği onayını bekliyor.",
                       "ask": "Bekleyen randevularım", "label": "Göster"})
    for i, x in enumerate(p.get("talks") or []):
        alerts.append({"type": "alert", "id": f"a_talk_{i}", "emphasis": "primary", "text": f"{x['name'][:40]} yazdı: “{x['last_text']}”",
                       "href": f"/panelim?konusma={x['kind']}-{x['ref']}", "label": "Cevapla"})
    if rp := p.get("results_pending"):
        alerts.append({"type": "results_pending", "id": "results_pending", "title": "Gerçekleşti mi?",
                       "emphasis": "primary", "data": rp})
    for i, pg in enumerate(p.get("page_renew") or []):
        alerts.append({"type": "alert", "id": f"a_page_{i}", "emphasis": "primary",
                       "text": f"“{(pg.get('name') or pg['title'])[:60]}” sayfanın " + ("süresi doldu: iletişim bilgilerin ve formların kapalı." if pg["ended"]
                               else f"süresi {pg['days_left']} gün sonra bitiyor." if pg["days_left"] else "süresi bugün bitiyor."),
                       "href": f"/is/{pg['intent_id']}", "label": "Yenile"})
    for i, pg in enumerate(p.get("search_off") or []):
        alerts.append({"type": "alert", "id": f"a_search_{i}",
                       "text": f"“{(pg.get('name') or 'Sayfan')[:60]}” Google'da görünmüyor. Müşteriler seni aramada bulsun mu?",
                       "href": f"/is/{pg['intent_id']}", "label": "Aç"})
    if p.get("order_requests"):
        alerts.append({"type": "alert", "id": "a_order", "emphasis": "primary",
                       "text": f"{p['order_requests']} sipariş isteği onayını bekliyor.",
                       "ask": "Siparişler geldi mi?", "label": "Göster"})
    for i, x in enumerate(p.get("order_jobs") or []):
        what = " ve ".join(t for t in (f"{x['new']} yeni sipariş" if x["new"] else "", f"{x['back']} iade" if x["back"] else "") if t)
        alerts.append({"type": "alert", "id": f"a_order_{i}", "emphasis": "primary",
                       "text": f"“{x['item'][:60]}” ilanında {what} seni bekliyor.", "href": f"/is/{x['intent_id']}", "label": "Aç"})
    if j.get("quotes"):
        alerts.append({"type": "alert", "id": "a_quotes", "text": f"İşlerine {j['quotes']} teklif geldi.",
                       "href": "/", "label": "İşlerim"})
    if j.get("need_you"):
        alerts.append({"type": "alert", "id": "a_need", "text": f"{j['need_you']} iş senden bir cevap bekliyor.",
                       "href": "/", "label": "İşlerim"})
    if (cr := p.get("crm")) and cr.get("due"):
        alerts.append({"type": "alert", "id": "a_crm", "emphasis": "primary",
                       "text": f"Bugün {cr['due']} müşteriyi araman gerekiyor.", "ask": "Bugün kimi aramalıyım?",
                       "label": "Göster"})
    if (hr := p.get("hrm")) and hr.get("pending"):
        alerts.append({"type": "alert", "id": "a_hrm", "emphasis": "primary",
                       "text": f"{hr['pending']} izin isteği onayını bekliyor.", "href": "/izinler", "label": "İzinler"})
    if (sk := p.get("stock")) and sk.get("low"):
        alerts.append({"type": "alert", "id": "a_stock", "emphasis": "primary",
                       "text": f"Az kalan: {', '.join(sk.get('low_items') or [])}"[:200] + ".", "href": "/stok", "label": "Stok"})
    if (wo := p.get("workorders")) and (wo.get("overdue") or wo.get("due_today")):
        alerts.append({"type": "alert", "id": "a_workorders", "emphasis": "primary",
                       "text": "İş emirleri: " + ", ".join(x for x in (f"{wo['overdue']} geciken" if wo.get("overdue") else "",
                                                                     f"{wo['due_today']} bugün teslim" if wo.get("due_today") else "") if x) + ".",
                       "href": "/is-emirleri", "label": "İşler"})
    if (pk := p.get("packages")) and pk.get("renew_soon"):
        alerts.append({"type": "alert", "id": "a_packages",
                       "text": f"{pk['renew_soon']} aboneliğin yenileme günü yaklaşıyor.", "href": "/paketler", "label": "Paketler"})
    if (cb := p.get("cashbook")) and cb.get("pending"):
        alerts.append({"type": "alert", "id": "a_cashbook",
                       "text": f"{cb['pending']} iş gelir-gider defterine yazılmayı bekliyor.", "href": "/gelir-gider",
                       "label": "Defter"})
    if ad := p.get("admin"):
        n, q, w = ad.get("reports_open") or 0, ad.get("requests_pending") or 0, ad.get("settings_waiting") or 0
        alerts.append({"type": "alert", "id": "a_admin", "emphasis": "primary" if n or q or w else "normal",
                       "text": "Yönetim: " + (", ".join(x for x in (f"{n} açık şikayet" if n else "",
                                                                     f"{q} onay bekleyen toplu iş" if q else "",
                                                                     f"{w} fiyat önerisi onayını bekliyor" if w else "") if x)
                                              or "bekleyen iş yok") + ".",
                       "href": "/yonetim/ayarlar" if w and not (n or q) else "/yonetim", "label": "Yönetim"})
    roles = [dict(r) for r in p.get("roles") or []]
    # Isletme araclari (izin ve calisma plani, musteri defteri, stok ...) yalniz isletme rolunun akordeonunda
    # durur: sayfasi olan rol (etkinse o, degilse ilki). Sayfali rol yoksa Rollerim sekmesinde ayri bloklardir.
    tools = {t["id"]: (t["title"], t["href"], t["label"], t["sub"]) for t in tools_of(p)}
    biz = next((r for r in roles if r.get("page") and r.get("active")), None) or \
        next((r for r in roles if r.get("page")), None)
    business = any(r.get("active") and r.get("page") for r in roles)
    if biz is not None and tools:
        biz["tools"] = [{"id": k, "title": t, "href": h, "label": lb, "sub": sb} for k, (t, h, lb, sb) in tools.items()]
    if biz is not None and p.get("more_tools"):
        biz["more"] = p["more_tools"]
    loose = [] if biz is not None else [
        {"type": "links", "id": k, "title": t, "items": [{"href": h, "label": lb, "sub": sb}]}
        for k, (t, h, lb, sb) in tools.items()]
    acting = p.get("acting")
    raw = [{"type": "header", "id": "head", "text": acting["name"] if acting else "Panelim",
            "subtitle": f"{acting.get('type_label') or 'Kurum'} · {acting.get('role_label') or ''} olarak" if acting
            else p.get("level")},
           # Kurum adina calisirken: kim adina calistigin ve kendi hesabina donus her zaman ustte (039)
           *([{"type": "acting", "id": "acting", "data": acting}] if acting else []), *alerts]
    if p.get("unavailable"):   # bir bolum okunamadi (agent/panel.py `_part`): panel yine gelir, eksik oldugu soylenir
        raw.append({"type": "notice", "id": "unavailable", "emphasis": "quiet",
                    "text": "Panelin bazı bölümleri şu an gösterilemiyor. Biraz sonra sayfayı yenileyip tekrar bak."})
    if p.get("guest_save"):   # misafir: kisa hatirlatma sekmelerin ustunde; kaydetme Bilgilerim & Guvenlik'te
        raw.append({"type": "alert", "id": "a_guest", "emphasis": "primary",
                    "text": f"Misafirsin: işlerin yalnız bu tarayıcıda duruyor ve {p['guest_save'].get('days', 30)} gün "
                            "sonra silinir. Telefonunla kaydetmek için “Bilgilerim & Güvenlik” sekmesine bak."})
    mine = [
        *([{"type": "workspaces", "id": "workspaces", "title": "Çalıştığın işletmeler", "data": p["workspaces"]}]
          if p.get("workspaces") else []),
        # Kurumlarim (039): uyesi oldugum isletme, kooperatif, dernek ve kurumlar; "X adina calis" ve "Kurum kur"
        *([{"type": "orgs", "id": "orgs", "title": "Kurumlarım", "data": p["orgs"]}] if p.get("orgs") else []),
        # Rollerim: her rol bir akordeon satiri; yalniz etkin ya da tiklanan rol acilir
        *([{"type": "roles", "id": "roles", "title": "Rollerim", "data": roles}] if roles else []),
        *loose,
        *([{"type": "my_bookings", "id": "my_bookings", "title": "Randevularım", "data": p["bookings"]}]
          if p.get("bookings") else []),
        *([{"type": "my_waits", "id": "my_waits", "title": "Beklediğin günler", "data": p["waits"]}] if p.get("waits") else []),   # bekleme listesi (105)
        *([{"type": "my_orders", "id": "my_orders", "title": "Siparişlerim", "data": p["orders"]}]
          if p.get("orders") else []),
        *([{"type": "my_bids", "id": "my_bids", "title": "Tekliflerim", "data": p["bids"]}] if p.get("bids") else []),   # sureli ilanlar (140)
        *([{"type": "links", "id": "interests", "title": "Kayıtlarına ilgi", "items": [
            {"href": "/is/" + x["intent_id"] if x.get("intent_id") else "/panelim",
             "label": (x.get("listing_title") or "Görünür kaydın")[:200],
             "sub": ("“" + x["note"] + "”")[:200] if x.get("note") else "Biri ilgilendi"} for x in p["interests"]]}]
          if p.get("interests") else []),
    ]
    me = [
        *([{"type": "guest_save", "id": "guest_save", "emphasis": "primary",
            "data": {**p["guest_save"], "jobs": j}}] if p.get("guest_save") else []),
        *([{"type": "profile", "id": "profile", "title": "Bilgilerim",
            "emphasis": "primary" if not p["profile"].get("name") else "normal", "data": p["profile"]}]
          if p.get("profile") is not None else []),
        *([{"type": "links", "id": "credit", "title": "Hizmet kredisi", "items": [
            {"href": "/kredim", "label": f"Bakiye {p['credit']['available']}" if p["credit"].get("available") else "Kredi yükle",
             "sub": (f"{p['credit']['held']} ayrıldı · " if p["credit"].get("held") else "")
             + "İlan, sponsorlu yer ve tanıtım için; yükle, hareketler, fatura, iade"}]}]
          if p.get("credit") else []),
        *([{"type": "account", "id": "account", "title": "Giriş ve güvenlik",
            "emphasis": "primary" if not p["account"].get("has_password") else "normal", "data": p["account"]}]
          if p.get("account") else []),
        *([{"type": "push", "id": "push", "title": "Bildirimler", "data": p["push"]}] if p.get("push") else []),      # site kapaliyken (142)
    ]
    remember = [{"type": "memories", "id": "memories", "title": "Hatırladıklarım", "data": p.get("memories") or []}]
    if p.get("privacy"):   # sohbet silme ve veri seti tercihi (034)
        remember.append({"type": "privacy", "id": "privacy", "title": "Sohbetlerim", "data": p["privacy"]})
    usage = [{"type": "usage", "id": "usage", "title": "Bugünkü kullanım", "emphasis": "quiet",
              "data": p.get("usage") or {}}]
    # Isler (sayilar, son isler, arsiv) ana ekranin akisinda ve sagdaki Isler listesinde; burada tekrarlanmaz.
    blocks = _valid(raw + mine + remember + usage + me)
    have = {b.id for b in blocks}
    tabs = [{"id": tid, "title": title, "blocks": [b["id"] for b in part if b["id"] in have]}
            for tid, title, part in (("rollerim", "Rollerim", mine), ("hatirladiklarim", "Hatırladıklarım & Sohbetlerim", remember),
                                     ("kullanim", "Kullanım", usage), ("bilgilerim", "Bilgilerim & Güvenlik", me))]
    business = business or bool(p.get("workspaces")) or bool(acting)
    return Screen(screen="panel.business" if business else "panel.personal", place="panel",
                  blocks=blocks, tabs=tabs).model_dump(exclude_none=True)


def chat_screen(raw: list[dict]) -> dict | None:
    """Asistanin sohbete koydugu bloklar (modul eylemlerinin sonucu)."""
    blocks = _valid(raw)
    return Screen(screen="chat.assistant", place="chat", blocks=blocks).model_dump(exclude_none=True) if blocks else None


def _business(x: dict, biz: dict, own: bool) -> Screen:
    p = biz.get("place") or {}
    where = " / ".join(v for v in (p.get("district"), p.get("neighborhood")) if v) or p.get("city")
    rv = x.get("reviews") or {}
    bd = biz.get("badges") or []
    br = biz.get("branch")
    dl = biz.get("dealers") or {}
    seal = ("Doğrulanmış kurum" if any(b["official"] for b in bd)
            else "Doğrulanmış işletme" if any(b["reviewed"] for b in bd) else "Belgesi kontrol edildi" if biz.get("documents") else None)
    priced = any(y.get("price_try") is not None for o in biz.get("offerings") or [] for y in (o, *(o.get("variants") or [])))
    note = " ".join(s for s in ("Fiyatları sayfanın sahibi kendisi yazdı." if priced else None,
                                None if x.get("ended") else "İstekleri o yanıtlar." if priced else "İstekleri sayfanın sahibi yanıtlar.") if s)
    mods = [m for c in biz.get("capabilities", []) if (m := modules.get(c)) and m.public]
    mods = [m for m in mods if not m.last] + [m for m in mods if m.last]   # mesaj her zaman sona yakin
    acts, calls, serves = [], [], []
    for m in mods:
        if not (made := m.public(x)):
            continue
        acts += made
        if m.call:
            calls.append({"label": m.call, "to": made[0]["type"]})
            serves.append((m.serves(x) if m.serves else set(), {"label": m.item_call or m.call, "to": made[0]["type"]}))
    for b in acts:   # ilk yapilabilecek one cikar; mesaj tek basinaysa o
        b["emphasis"] = "primary"
        break
    if (tel := (biz.get("contact") or {}).get("phone")):
        calls.append({"label": "Ara", "tel": tel})
    # Her kalemin yaninda onu isteyebilecegi ilk islem: randevu, siparis, kiralama; hicbiri yoksa mesaj
    lic, no_price = biz.get("license"), "price" in (biz.get("closed") or [])      # meslek kisiti (107)
    offers = [{**o, **({"photo_src": pic["src"], "photo_alt": pic["alt"]} if (pic := seo.offer_picture(x["title"], biz, o)) else {}),
               **({"no_price": True} if no_price else {}), **({"call": c} if (c := next((c for names, c in serves if o.get("name") in names), None)) else {})}
              for o in biz.get("offerings") or []]
    head = [
        # Sahibi musterinin gordugunu gorur; yonetime tek dokunusla doner
        *([{"type": "links", "id": "own", "items": [{"href": "/is/" + x["own_intent_id"], "label": "Sayfanı yönet",
                                                     "sub": "Bu senin sayfan; müşterilerin böyle görüyor.", "button": True}]}]
          if own and x.get("own_intent_id") else []),
        {"type": "header", "id": "head", "text": x["title"],
         "subtitle": " · ".join(v for v in (biz.get("type_label"), f"{br['name']} şubesi" if br else None, where)
                                if v) or None,
         **({"meta": "✓ " + seal} if seal else {}), **(biz.get("images") or {}),
         **{f"{k}_{f}": pic[f] for k, pic in seo.pictures(x["title"], biz).items() for f in ("src", "alt")}},
        *([{"type": "rating", "id": "rating", "avg": rv["avg"], "count": rv["count"]}] if rv.get("count") else []),
        *([{"type": "text", "id": "intro", "text": biz["intro"]}] if biz.get("intro") else []),
        # Kampanya (063): isletmenin kendi indirimi; fiyatlar zaten kampanyali yazilir, liste fiyati yaninda
        *([{"type": "notice", "id": "promo", "emphasis": "primary",
            "text": "Kampanya · " + " | ".join(f"{p['title']}: {p['text']}, {p['until']} tarihine kadar"
                                               for p in x["promos"][:3])}] if x.get("promos") else []),
        *([{"type": "calls", "id": "calls", "items": calls}] if calls else []),
        *([{"type": "offerings", "id": "offerings", "items": offers}] if offers else []),
        {"type": "facts", "id": "facts", "rows": [r for r in (
            {"k": "Çalışma günleri", "v": biz.get("days_text")}, {"k": "Saatler", "v": _hours(biz)},
            {"k": "Konum", "v": _place(p)},
            {"k": lic["label"] if lic else "", "v": lic["no"] if lic else None},
            {"k": "Doğrulama", "v": ", ".join(b["label"] + (f" ({b['shown']})" if b.get("shown") else "") for b in bd)},
            {"k": "Kontrol edilen belge", "v": ", ".join(f"{d['label']} ({d['issuer']}, {d['on']})" for d in biz.get("documents") or [])},
            {"k": "Yetkili bayisi", "v": ", ".join(dl.get("brands") or [])})
            if r["v"]]},
        *([{"type": "notice", "id": "price_note", "emphasis": "quiet", "text": note}] if note else []),
    ]
    ask = []
    if ag := biz.get("agent"):
        ask.append({"type": "ask", "id": "ask", "title": "Sorunuz mu var?", "agent": ag["name"],
                    "topics": ag.get("topics") or [],
                    "help": "Yapay zekâ vekili. Yalnız bu sayfada yazılı bilgiyle cevap verir; söz vermez, pazarlık yapmaz."})
    # Musteri isletmeye ulassin: iletisim, yapilabileceklerin ustunde; sure bitince yerinde nedeni yazar
    reach = [{"type": "contact", "id": "contact", **biz["contact"]}] if biz.get("contact") else []
    if x.get("ended"):
        reach = [{"type": "notice", "id": "ended", "emphasis": "primary",
                  "text": "Bu sayfanın yayın süresi doldu. İletişim bilgileri ve istek formları şu an kapalı."}]
    tail = []
    if rv.get("count"):
        tail.append({"type": "reviews", "id": "reviews", "title": "Yorumlar", "data": rv})
    if dl.get("dealers"):
        tail.append({"type": "links", "id": "dealers", "title": "Bayileri", "items": [
            {"href": "/is/" + d["listing_id"], "label": d["name"],
             "sub": " · ".join(v for v in (d["title"] if d["title"] != d["name"] else None, d.get("where")) if v) or None}
            for d in dl["dealers"]]})
    if br and br.get("others"):
        tail.append({"type": "links", "id": "branches", "title": "Diğer şubeleri", "items": [
            {"href": "/is/" + o["listing_id"], "label": f"{o['branch']} şubesi",
             "sub": " · ".join(v for v in (o["title"], o.get("where")) if v)} for o in br["others"]]})
    if biz.get("listings"):
        tail.append({"type": "links", "id": "listings", "title": "İlanları", "items": [
            {"href": "/is/" + li["listing_id"], "label": li["title"]} for li in biz["listings"]]})
    tail.append({"type": "action", "id": "home", "label": "Ben de bir şey halletmek istiyorum", "href": "/"})
    return Screen(screen="listing.business", head=_valid(head), blocks=_valid(reach + ask + acts + tail))


def _crumbs(x: dict) -> list[dict]:
    """Urunun turunun giris sayfalari, genisten dara ("Giyim" ilde, "Elbise" ilcede). Sayfasi olmayan tur yazilmaz."""
    from app import directory

    p = x.get("area") or {}
    if not p.get("city") or not x.get("type"):
        return []
    pages = {t.key: t for t in directory.page_types()}
    line = [pages[k] for k in catalog.path(x["type"]) if k in pages][:3]
    return [{"label": t.label, "href": directory.path(p["city"], p.get("district") if i == 0 else None, t.key)}
            for i, t in enumerate(line)][::-1]


def _product(x: dict, own: bool, until_t: str, who: list) -> Screen:
    """Urun ilani (13.16): resimler, ad, fiyat, secenekler ve satici tek kartta; bilgiler ve soru kutusu altinda.
    Saticinin adi ve numarasi gorunmez (13.11), alici not birakir. Satici siparis almayi actiysa unvani yazar ve ana dugme
    siparistir (7.21); soru kutusu yine altta durur."""
    pr, area = x["product"], x.get("area") or {}
    price = pr.get("price") or {}
    where = "/".join(p for p in (area.get("district"), area.get("city")) if p)
    ask = "Satıcıya yaz" if price.get("amount") else "Fiyat sor"
    shop = x.get("order")
    sold_out = bool(shop) and all(i.get("available") == 0 for i in shop["items"])
    rows = [{"k": f.get("label", ""), "v": str(f.get("value", ""))} for f in pr.get("facts") or [] if f.get("label")]
    head = [
        *([{"type": "photos", "id": "photos", "items": x["photos"], "alt": x["title"]}] if x.get("photos") else []),
        {"type": "product", "id": "product", "text": x["title"], "tag": pr["tag"], "price": price.get("value"),
         "amount": bool(price.get("amount")), "options": pr.get("options") or [], "pick": not own, "button": None if own else "Satın al" if shop and not sold_out else ask,
         "opens": "order" if shop and not sold_out else "message",
         "crumbs": _crumbs(x),
         "seller": {"title": "Satıcı: " + shop["seller"]["title"], "sub": where or None,
                    "note": "Satıcı bilgisi doğrulandı. Adresini, telefonunu ve iade koşulunu sipariş adımında görürsün."
                            + (" Şu an tükendi." if sold_out else "")}
         if shop else {"title": "Satıcı", "sub": " · ".join(v for v in (x.get("role_label"), where) if v) or None,
                    "note": "Adı ve numarası burada görünmez. Yazarsan numaranı yalnız o görür, isterse sana döner."},
         "meta": " · ".join(v for v in (*who[1:], until_t) if v)},
    ]
    blocks = [
        *([{"type": "order", "id": "order", "title": None, "data": shop}] if shop and not own else []),
        *([{"type": "details", "id": "details", "title": "Ürün bilgileri", "text": x.get("text") or None, "rows": rows}]
          if rows or x.get("text") else []),
        *([] if own else [{
            "type": "message", "id": "message", "title": "Sormak istediğin bir şey mi var?",
            "help": ("Seçimin nota yazılı gelir. " if pr.get("options") else "")
            + "Numaranı ve notunu yalnız satıcı görür. İsterse WhatsApp'tan sana döner.", "button": ask}]),
        {"type": "action", "id": "home", "label": "Ben de bir şey halletmek istiyorum", "href": "/"},
    ]
    return Screen(screen="listing.single", head=_valid([*_own_link(x, own), *head]), blocks=_valid(blocks))


def _supplier(s: dict) -> str:
    """Tedarikci satiri: satan bu mu, stok, alis, stok kodu, son okunma. Yalniz sahibine."""
    buy = f"alış {s['buy']:,.2f} TL".replace(",", "_").replace(".", ",").replace("_", ".") if s["buy"] else None
    read = f"{s['read_at'].astimezone(TZ):%d.%m %H:%M} okundu" if s["read_at"] else None
    return " · ".join(v for v in ("şu an bundan satılıyor" if s["sells"] and s["stock"] else None, f"stok {s['stock']}" if s["stock"] else "satılabilir stok yok",
                                  buy, f"stok kodu {s['sku']}", read) if v)


def _own_link(x: dict, own: bool) -> list[dict]:
    """Sahibi de ilanini herkesin gordugu gibi gorur; isine tek dokunusla doner."""
    if not own or not x.get("own_intent_id"):
        return []
    xs = x.get("suppliers") or []               # tedarikci katalogundan gelen urun (116, 118)
    mine = [{"type": "details", "id": "suppliers", "title": "Tedarikçileri (yalnız sen görürsün)", "stacked": True, "rows": [{"k": s["host"], "v": _supplier(s)} for s in xs[:20]]}] if xs else []
    return [{"type": "links", "id": "own", "items": [{"href": "/is/" + x["own_intent_id"],
                                                      "label": ("İlanını" if x.get("side") == "supply" else "Talebini") + " yönet",
                                                      "sub": "Bu senin kaydın; başkaları böyle görüyor.", "button": True}]}, *mine]


def _single(x: dict, own: bool) -> Screen:
    until = (x.get("until") or "")[:10]
    pics = x.get("photos") or []
    rows = x.get("fields") or []
    bid = x.get("bidding")
    if bid:      # baslangic fiyati ve sure teklif bolumunde yazar (140)
        from app.agent.bidding import tl
        from app.agent.bidding import words as bid_words
        rows = [f for f in rows if f.get("value") != tl(bid["start"])]
    until_t = ""
    if until and not bid:
        until_t = f"{int(until[8:])} {MONTHS[int(until[5:7]) - 1]} tarihine kadar yayında"
    who = [x.get("role_label"), f"{x['age_days']} gün önce" if x.get("age_days") else "bugün"]
    if x.get("product"):
        return _product(x, own, until_t, who)
    head = [
        *_own_link(x, own),
        # Sahibinin resmi varsa cizilen sahnenin yerini alir: gercek urun, turun genel ciziminden cok sey anlatir
        *([{"type": "photos", "id": "photos", "items": pics, "alt": x["title"]}] if pics else []),
        {"type": "header", "id": "head", "text": x["title"], "sign": True, "scene": None if pics else x.get("scene"),
         "subtitle": " · ".join(v for v in ("İlan" if x.get("side") == "supply" else "Talep", until_t) if v),
         "meta": " · ".join(v for v in who if v)},
        *([{"type": "text", "id": "text", "text": x["text"]}] if x.get("text") else []),   # sahibinin onayladigi metin
        {"type": "facts", "id": "fields", "rows": [{"k": f.get("label", ""), "v": str(f.get("value", ""))}
                                                     for f in rows if f.get("label")]}
        if rows else {"type": "notice", "id": "fields", "text": "Ayrıntı paylaşılmamış."},
    ]
    if bid:
        head.insert(next(i for i, b in enumerate(head) if b["type"] == "header") + 1, {"type": "bidding", "id": "bidding", "data": bid})
        acts = [] if own or bid["status"] != "open" else [{"type": "message", "id": "message", "title": "Sormak istediğin bir şey mi var?",
                                                            "help": f"Numaranı ve kısa notunu yalnız {bid_words(bid)['owner']} görür. İsterse WhatsApp'tan sana döner.",
                                                            "button": f"{bid_words(bid)['Owner']}ya yaz"}]
    else:
        acts = [] if own else [{"type": "message", "id": "message", "title": "İlgileniyor musun?", "emphasis": "primary",
                            "help": "Numaranı ve kısa notunu yalnız kayıt sahibine bırakırsın. Sahibi isterse WhatsApp'tan sana döner.",
                            "button": "İlgileniyorum"}]
    acts.append({"type": "action", "id": "home", "label": "Ben de bir şey halletmek istiyorum", "href": "/"})
    return Screen(screen="listing.single", head=_valid(head), blocks=_valid(acts))
