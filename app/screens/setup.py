"""Isletme/rol sayfasinin kurulumu: tek buyuk form yerine kisa kart adimlari.

Adimlar modul kaydindan gelir (app/modules: Module.setup), sirasi sayfa kurma isleminin kaydindan (081). Ortak adimlar her sayfada; modul adimi
(calisma saatleri ve randevu, kiralik adetleri, teslim) yalniz o yetenek acikken gorunur. Her adimin tek satirlik
ozeti vardir: yayindaki sayfayi duzenlerken kullanici ozetleri gorur, yalniz degistirmek istedigi adimi acar.

Bu dosya saf veridir (veritabani yok): booking.owner_view verir, tarayici adim kartlarini cizer.
"""
from __future__ import annotations

from app import actions, modules

DAY_SHORT = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"]
NOTICE = {0: "hemen", 30: "30 dk önce", 60: "1 saat önce", 120: "2 saat önce", 1440: "1 gün önce"}


def days_short(days: list[int]) -> str:
    ds = sorted({d for d in days if 1 <= d <= 7})
    if not ds:
        return ""
    if ds == list(range(ds[0], ds[-1] + 1)) and len(ds) > 2:
        return f"{DAY_SHORT[ds[0] - 1]}–{DAY_SHORT[ds[-1] - 1]}"
    return ", ".join(DAY_SHORT[d - 1] for d in ds)


def _names(xs: list[str], n: int = 3) -> str:
    return ", ".join(xs[:n]) + (f" +{len(xs) - n}" if len(xs) > n else "")


def _titles(p: dict) -> dict[str, str]:
    return {
        "page": "Sayfa", "caps": f"{p.get('audience') or 'Müşterilerin'} ne yapabilsin?",
        "offer": p.get("offer_title") or "Sundukların", "hours": p.get("hours_title") or "Çalışma günleri ve saatleri",
        "rental": "Kiralık adetleri", "delivery": "Sipariş ve teslim",
        "place": "Konum ve iletişim", "publish": "Yayınla",
    }


def _summary(step: str, s: dict, p: dict, type_label: str | None, delivery_labels: dict[str, str],
             published: bool) -> tuple[str, bool]:
    """(ozet, tamam mi). Tamam olmayan adim kurulumda one cikar."""
    caps = s.get("capabilities") or []
    svcs = s.get("services") or []
    if step == "page":
        name = (s.get("business_name") or "").strip()
        return (" · ".join(x for x in (name, type_label) if x) or "Ad henüz yok", len(name) >= 2)
    if step == "caps":
        labels = {o["id"]: o["label"] for o in (p.get("modules") or modules.form_options(role=bool(p.get("role"))))}
        return (_names([labels.get(c, c) for c in caps], 4) or "Seçilmedi", bool(caps))
    if step == "offer":
        names = [x.get("name", "") for x in svcs]
        priced = sum(1 for x in svcs if x.get("price_try") is not None or x.get("variants"))
        extra = f" · {priced} fiyatlı" if priced and not p.get("role") else ""
        return ((f"{len(names)}: {_names(names)}{extra}") if names else "Henüz yok", bool(names))
    if step == "hours":
        h = actions.page_setup().hours
        br = s.get("break") or None
        team = [r.get("name", "") for r in (s.get("resources") or [])]
        parts = [f"{days_short(s.get('days') or [])} {s.get('open') or h['open']}–{s.get('close') or h['close']}",
                 f"ara {br['from']}–{br['to']}" if br else "",
                 f"{s.get('step') or h['step']} dk aralık", f"{s.get('horizon_days') or h['horizon_days']} gün ileri",
                 NOTICE.get(s.get("min_notice", h["min_notice"]), ""),
                 f"ekip: {_names(team)}" if team else f"aynı anda {s.get('capacity') or 1}",
                 "kendiliğinden onay" if s.get("auto") else "", f"{len(s['questions'])} soru" if s.get("questions") else "",
                 "çevrim içi görüşme" if s.get("online") else "",
                 f"{len(s['extras'])} ek hizmet" if s.get("extras") else "", "grup hizmeti" if any((x.get("seats") or 1) > 1 for x in svcs) else "",
                 "düzenli randevu" if s.get("repeat_max") else "", "bekleme listesi" if s.get("waitlist") else "", "kapora" if s.get("deposit") else ""]
        return (" · ".join(x for x in parts if x), bool(s.get("days")))
    if step == "rental":
        rs = [f"{x.get('name', '')} ({x['rent_units']})" for x in svcs if x.get("rent_units")]
        return (_names(rs) or "Henüz yok", bool(rs))
    if step == "delivery":
        ds = [delivery_labels.get(d.get("kind"), d.get("kind")) for d in (s.get("delivery") or [{"kind": "pickup"}])]
        return (_names(ds), True)
    if step == "place":
        pl = s.get("place") or {}
        txt = " / ".join(x for x in (pl.get("neighborhood"), pl.get("district"), pl.get("city")) if x)
        ct = s.get("contact") or {}
        shown = [w for k, w in (("phone", "telefon"), ("address", "açık adres")) if ct.get(k) and ct.get(f"show_{k}", True)]
        return ((f"{txt} · {' ve '.join(shown)} görünür" if shown and txt else txt) or "Seçilmedi", bool(pl.get("city") and pl.get("district")))
    if step == "publish":
        return ("Yayında" if published else "Henüz yayında değil", published)
    return ("", True)


def setup_steps(setup: dict, profile: dict, *, type_label: str | None, delivery_labels: dict[str, str],
                published: bool) -> list[dict]:
    """Kurulum adimlari (tum adimlar, kosullariyla). needs: bu adim hangi yeteneklerden biri acikken gorunur
    (bos: her zaman). on: su anki yeteneklerle gorunuyor mu."""
    needs = modules.step_needs()
    caps = set(setup.get("capabilities") or [])
    titles = _titles(profile)
    out = []
    for st in modules.setup_steps(None):
        n = needs.get(st, []) if st not in modules.BASE_STEPS else []
        summary, done = _summary(st, setup, profile, type_label, delivery_labels, published)
        out.append({"id": st, "title": titles.get(st, st), "needs": n, "on": not n or bool(caps & set(n)),
                    "summary": summary, "done": done})
    return out
