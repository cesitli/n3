/* N3 kart çizici (CardEnvelope, Sözleşmeler v1 Bölüm 2-3).
 * Kart içeriği her zaman textContent ile basılır; HTML olarak yorumlanmaz.
 * Cevaplar sunucuda yeniden doğrulanır; buradaki kontroller yalnız kolaylık içindir. */
(function () {
  "use strict";

  function el(tag, attrs, children) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "class") n.className = v;
      else if (k === "text") n.textContent = v;
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? "" : String(v));
    }
    for (const c of [].concat(children || [])) if (c) n.append(c);
    return n;
  }

  const TL = new Intl.NumberFormat("tr-TR");
  const fmt = (v, unit) => (typeof v === "number" ? TL.format(v) : String(v)) + (unit ? " " + unit : "");

  const CITIES = ["Adana","Adıyaman","Afyonkarahisar","Ağrı","Aksaray","Amasya","Ankara","Antalya","Ardahan","Artvin",
    "Aydın","Balıkesir","Bartın","Batman","Bayburt","Bilecik","Bingöl","Bitlis","Bolu","Burdur","Bursa","Çanakkale",
    "Çankırı","Çorum","Denizli","Diyarbakır","Düzce","Edirne","Elazığ","Erzincan","Erzurum","Eskişehir","Gaziantep",
    "Giresun","Gümüşhane","Hakkari","Hatay","Iğdır","Isparta","İstanbul","İzmir","Kahramanmaraş","Karabük","Karaman",
    "Kars","Kastamonu","Kayseri","Kilis","Kırıkkale","Kırklareli","Kırşehir","Kocaeli","Konya","Kütahya","Malatya",
    "Manisa","Mardin","Mersin","Muğla","Muş","Nevşehir","Niğde","Ordu","Osmaniye","Rize","Sakarya","Samsun","Şanlıurfa",
    "Siirt","Sinop","Şırnak","Sivas","Tekirdağ","Tokat","Trabzon","Tunceli","Uşak","Van","Yalova","Yozgat","Zonguldak"];

  /* Kaçış seçenekleri: Diğer / Bilmiyorum / Geç (Sözleşmeler 1.4).
   * state: null (cevap bileşenin kendisinden) | "other" | "unknown" | "skipped" */
  function escapes(c, opts, onChange) {
    const box = el("div", { class: "chips" });
    const st = { state: null, otherText: "" };   // later: tek kaçış ("Fiyatı sonra konuşalım")
    const other = el("input", { type: "text", maxlength: 280, placeholder: "Kısaca yazın", hidden: true,
      "aria-label": c.label + " (diğer)", oninput: () => { st.otherText = other.value; } });
    const btns = {};
    const make = (state, label) => {
      btns[state] = el("button", { type: "button", class: "chip esc", text: label, onclick: () => {
        st.state = st.state === state ? null : state;
        for (const [s, b] of Object.entries(btns)) b.classList.toggle("on", s === st.state);
        other.hidden = st.state !== "other";
        if (!other.hidden) other.focus();
        onChange && onChange(st.state);
      } });
      box.append(btns[state]);
    };
    if (opts.other) make("other", "Diğer");
    // Akışı belirleyen soruda (decides) "Bilmiyorum" ve "Geç" yok: bir seçenek seçilir
    if (opts.later) make("skipped", opts.later);
    else if (!opts.decides) { make("unknown", "Bilmiyorum"); make("skipped", "Geç"); }
    if (!Object.keys(btns).length) return null;
    return {
      nodes: [box, other], st,
      clear() { st.state = null; for (const b of Object.values(btns)) b.classList.remove("on"); other.hidden = true; },
      answer() {
        if (st.state === "other") return { state: "other", value: null, other_text: st.otherText.trim() || null };
        if (st.state) return { state: st.state, value: null };
        return undefined;
      },
    };
  }

  /* Seçeneklerde zaten "Diğer" / "Başka bir şey" varsa kartın kendi "Diğer" kaçışı tekrarlanmaz */
  const fold = (t) => String(t || "").replace(/İ/g, "i").replace(/I/g, "ı").toLocaleLowerCase("tr")
    .replace(/ı/g, "i").replace(/ö/g, "o").replace(/ü/g, "u").replace(/ş/g, "s").replace(/ç/g, "c").replace(/ğ/g, "g")
    .replace(/[.…]/g, " ").replace(/\s+/g, " ").trim();
  const OTHER = new Set(["diger", "baska bir sey", "baska", "hicbiri", "baska bir sey yapmak"]);
  const hasOther = (options) => (options || []).some((o) => OTHER.has(fold(o.label)));

  // keep: tek seçimde seçili olana yeniden basınca seçim kalkmaz (ödeme şekli gibi hep biri seçili olmalı)
  function chips(options, multi, initial, max, onChange, keep) {
    const box = el("div", { class: "chips", role: multi ? "group" : "radiogroup" });
    let sel = multi ? new Set(initial || []) : initial ?? null;
    const btns = options.map((o) => el("button", {
      type: "button", class: "chip", text: o.label, "aria-pressed": "false",
      onclick: () => {
        if (multi) {
          if (sel.has(o.id)) sel.delete(o.id);
          else if (!max || sel.size < max) sel.add(o.id);
        } else sel = sel === o.id && !keep ? null : o.id;
        paint(); onChange && onChange();
      },
    }));
    function paint() {
      options.forEach((o, i) => {
        const on = multi ? sel.has(o.id) : sel === o.id;
        btns[i].classList.toggle("on", on);
        btns[i].setAttribute("aria-pressed", on ? "true" : "false");
      });
    }
    box.append(...btns); paint();
    return { node: box, get: () => (multi ? [...sel] : sel), clear() { sel = multi ? new Set() : null; paint(); } };
  }


  /* ---------- Konum: il → ilçe → mahalle (tüm Türkiye listesi) + "Konumumu bul" ----------
   * Liste sunucudan gelir (/v1/places). Liste alınamazsa ilçe yazılır (eski davranış).
   * Konumumu bul: tarayıcı izin verirse nokta sunucuda en yakın mahalleye çevrilir; koordinat saklanmaz. */
  async function getJSON(path, body) {
    const r = await fetch(path, body ? { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : { credentials: "same-origin" });
    const data = await r.json().catch(() => null);
    if (!r.ok) { const e = new Error((data && typeof data.detail === "string" && data.detail) || "Konum alınamadı."); e.status = r.status; throw e; }
    return data;
  }

  function placeFields(pre, opts) {
    const o = opts || {};
    pre = pre || {};
    const onChange = o.onChange || (() => {});
    const opt = (v, t) => el("option", { value: v, text: t });
    const il = el("select", { "aria-label": (o.label || "Konum") + " (il)" }, [opt("", "İl seçin"), ...CITIES.map((x) => opt(x, x))]);
    const ilce = el("select", { "aria-label": (o.label || "Konum") + " (ilçe)", disabled: true }, [opt("", o.requireDistrict ? "İlçe seçin" : "Tüm ilçeler")]);
    const ilceText = el("input", { type: "text", maxlength: 80, hidden: true, autocomplete: "address-level2",
      placeholder: o.requireDistrict ? "İlçe (zorunlu)" : "İlçe", "aria-label": (o.label || "Konum") + " (ilçe)" });
    const mah = el("select", { "aria-label": (o.label || "Konum") + " (mahalle)", hidden: true }, [opt("", "Mahalle (isteğe bağlı)")]);
    const status = el("span", { class: "help", text: "" });
    const find = el("button", { type: "button", class: "chip locate", text: "Konumumu bul" });
    let want = { district: pre.district || "", neighborhood: pre.neighborhood || "" };

    async function loadNeighborhoods() {
      mah.replaceChildren(opt("", o.requireNeighborhood ? "Mahalle seçin" : "Mahalle (isteğe bağlı)"));
      mah.hidden = true;
      if (!il.value || !ilce.value) return;
      try {
        const r = await getJSON("/v1/places?city=" + encodeURIComponent(il.value) + "&district=" + encodeURIComponent(ilce.value));
        const groups = {};
        for (const n of r.neighborhoods || []) (groups[n.kind] = groups[n.kind] || []).push(n.name);
        for (const [kind, names] of Object.entries(groups)) {
          mah.append(el("optgroup", { label: kind === "Mahalle" ? "Mahalleler" : kind === "Köy" ? "Köyler" : "Beldeler" }, names.map((x) => opt(x, x))));
        }
        mah.hidden = !(r.neighborhoods || []).length;
        if (want.neighborhood) { mah.value = want.neighborhood; want.neighborhood = ""; }
      } catch (_) { /* mahalle isteğe bağlı */ }
    }
    async function loadDistricts() {
      ilce.replaceChildren(opt("", o.requireDistrict ? "İlçe seçin" : "Tüm ilçeler"));
      ilce.disabled = true;
      mah.hidden = true;
      if (!il.value) return;
      try {
        const r = await getJSON("/v1/places?city=" + encodeURIComponent(il.value));
        for (const d of r.districts || []) ilce.append(opt(d.name, d.name));
        ilce.disabled = false; ilce.hidden = false; ilceText.hidden = true;
        if (want.district) {
          const hit = [...ilce.options].find((x) => x.value.toLocaleLowerCase("tr") === want.district.toLocaleLowerCase("tr"));
          if (hit) ilce.value = hit.value; else { ilce.hidden = true; ilceText.hidden = false; ilceText.value = want.district; }
          want.district = "";
          await loadNeighborhoods();
        }
      } catch (_) {
        ilce.hidden = true; ilceText.hidden = false;
        if (want.district) { ilceText.value = want.district; want.district = ""; }
      }
    }
    il.addEventListener("change", () => { onChange(); loadDistricts(); });
    ilce.addEventListener("change", () => { onChange(); loadNeighborhoods(); });
    mah.addEventListener("change", onChange);
    ilceText.addEventListener("input", onChange);

    find.addEventListener("click", () => {
      if (!navigator.geolocation) { status.textContent = "Tarayıcın konum vermiyor; listeden seçebilirsin."; return; }
      find.disabled = true; status.textContent = "Konumun alınıyor…";
      navigator.geolocation.getCurrentPosition(async (pos) => {
        try {
          const r = await getJSON("/v1/places/locate", { lat: pos.coords.latitude, lon: pos.coords.longitude });
          const p = r.place || {};
          want = { district: p.district || "", neighborhood: p.neighborhood || "" };
          if (!CITIES.includes(p.city)) il.append(opt(p.city, p.city));
          il.value = p.city;
          await loadDistricts();
          onChange();
          status.textContent = `Bulundu: ${[p.district, p.neighborhood].filter(Boolean).join(" / ")}. Konumun kaydedilmez; yalnız seçim yapılır.`;
        } catch (e) { status.textContent = e.message; }
        finally { find.disabled = false; }
      }, () => { find.disabled = false; status.textContent = "Konum izni verilmedi; listeden seçebilirsin."; },
      { enableHighAccuracy: false, timeout: 10000, maximumAge: 600000 });
    });

    if (pre.area_id || pre.city) {
      const c = pre.area_id || pre.city;
      if (!CITIES.includes(c)) il.append(opt(c, c));
      il.value = c;
      loadDistricts();
    }
    return {
      nodes: [el("div", { class: "row place-row" }, [il, ilce, ilceText]), mah, el("div", { class: "row" }, [find, status])],
      clear() { il.value = ""; loadDistricts(); },
      get() {
        const district = (ilce.hidden ? ilceText.value : ilce.value).trim();
        return { city: il.value, district, neighborhood: !mah.hidden && mah.value ? mah.value : "" };
      },
    };
  }

  /* Her bileşen: { node, answer() -> AnswerItem | undefined, error?: string } */
  const builders = {
    info(c) {
      return { node: el("div", { class: "info" }, [el("b", { text: c.label }), el("span", { text: c.text })]) };
    },

    market_signal(c) {
      const s = c.signal || {};
      const txt = s.insufficient_data || s.status === "insufficient_data"
        ? "Bu iş için yeterli fiyat verisi yok. En iyi yol gerçek teklif toplamak."
        : `Aralık: ${s.range ? fmt(s.range.from) + " - " + fmt(s.range.to) : "-"} · ${s.n ?? "?"} örnek`;
      return { node: el("div", { class: "info" }, [el("b", { text: c.label }), el("span", { text: txt })]) };
    },

    single_select(c, pre, ctx) {
      // Kartta tek soru varsa seçime dokunmak cevabı hemen gönderir (sohbet gibi); ctx.pick render'da bağlanır.
      const ch = chips(c.options, false, pre, null, () => { esc && esc.clear(); if (ch.get()) ctx.pick && ctx.pick(); });
      const esc = ctx.escapes ? escapes(c, { other: c.allow_other !== false && !hasOther(c.options), decides: !!c.decides }, (st) => {
        ch.clear(); if (st && st !== "other") ctx.pick && ctx.pick(); }) : null;
      return { nodes: [ch.node, ...(esc ? esc.nodes : [])],
        answer: () => esc?.answer() ?? (ch.get() ? { value: ch.get(), state: "answered" } : undefined) };
    },

    multi_select(c, pre, ctx) {
      const ch = chips(c.options, true, Array.isArray(pre) ? pre : [], c.max_select, () => esc && esc.clear());
      const esc = ctx.escapes ? escapes(c, { other: false }, () => ch.clear()) : null;
      const hint = c.max_select ? el("span", { class: "help", text: `En çok ${c.max_select} seçim` }) : null;
      return { nodes: [ch.node, hint, ...(esc ? esc.nodes : [])],
        answer: () => esc?.answer() ?? (ch.get().length ? { value: ch.get(), state: "answered" } : undefined) };
    },

    slot_picker(c, pre) {
      const ch = chips(c.slots || [], !!c.multi, c.multi ? pre || [] : (pre || [])[0], null);
      return { nodes: [ch.node], answer: () => {
        const v = ch.get(); const list = c.multi ? v : v ? [v] : [];
        return list.length ? { value: list, state: "answered" } : undefined;
      } };
    },

    range(c, pre, ctx) {
      if (c.buckets && c.buckets.length) {
        const opts = c.buckets.map((b, i) => ({ id: "b" + i, label: b.label || `${fmt(b.from)} - ${fmt(b.to, c.unit)}` }));
        const at = pre && typeof pre === "object" ? c.buckets.findIndex((b) => b.from === pre.from && b.to === pre.to) : -1;
        const ch = chips(opts, false, at < 0 ? null : "b" + at, null, () => esc && esc.clear());
        const esc = ctx.escapes ? escapes(c, { other: false }, () => ch.clear()) : null;
        return { nodes: [ch.node, ...(esc ? esc.nodes : [])], answer: () => {
          const e = esc?.answer(); if (e) return e;
          const id = ch.get(); if (!id) return undefined;
          const b = c.buckets[Number(id.slice(1))];
          return { value: { from: b.from, to: b.to }, state: "answered" };
        } };
      }
      let touched = !!(pre && typeof pre === "object");
      const a = el("input", { type: "range", min: c.min, max: c.max, step: c.step || 1, "aria-label": c.label + " en az" });
      const b = el("input", { type: "range", min: c.min, max: c.max, step: c.step || 1, "aria-label": c.label + " en çok" });
      a.value = touched ? pre.from : c.min; b.value = touched ? pre.to : c.max;
      const out = el("span", { class: "value" });
      const year = c.min >= 1900 && c.max <= 2100; // yıl ise binlik ayırıcı koyma (2.015 değil 2015)
      const f = (v, u) => (year ? String(v) + (u ? " " + u : "") : fmt(v, u));
      const paint = () => {
        out.textContent = touched ? `${f(Number(a.value))} - ${f(Number(b.value), c.unit)}` : "Kaydırarak seçin";
      };
      const on = (which) => () => {
        touched = true; esc && esc.clear();
        if (Number(a.value) > Number(b.value)) (which === a ? (b.value = a.value) : (a.value = b.value));
        paint();
      };
      a.addEventListener("input", on(a)); b.addEventListener("input", on(b));
      const esc = ctx.escapes ? escapes(c, { other: false }, () => { touched = false; a.value = c.min; b.value = c.max; paint(); }) : null;
      paint();
      return { nodes: [out, a, b, ...(esc ? esc.nodes : [])], answer: () => esc?.answer() ??
        (touched ? { value: { from: Number(a.value), to: Number(b.value) }, state: "answered" } : undefined) };
    },

    number(c, pre, ctx) {
      // Tutar: yazarken binlik ayrılır (3.500.000); tek kutu, tahmini değer önerilmez
      const money = /^(tl|₺)$/i.test(c.unit || "");
      const group = () => {
        const d = inp.value.replace(/\D/g, "").replace(/^0+(?=\d)/, "").slice(0, 12);
        inp.value = d ? TL.format(Number(d)) : "";
      };
      const inp = el("input", money
        ? { type: "text", inputmode: "numeric", autocomplete: "off", class: "money", placeholder: "Tutarı yazın", "aria-label": c.label + " (" + c.unit + ")",
          oninput: () => { group(); esc && esc.clear(); } }
        : { type: "number", inputmode: "decimal", min: c.min, max: c.max, "aria-label": c.label, oninput: () => esc && esc.clear() });
      if (pre !== undefined && pre !== null) { inp.value = money ? Math.round(Number(pre)) : pre; if (money) group(); }
      const row = el("div", { class: "row" }, [inp, c.unit ? el("span", { class: "unit", text: c.unit }) : null]);
      const esc = ctx.escapes ? escapes(c, { other: false, later: c.later_label }, () => { inp.value = ""; }) : null;
      return { nodes: [row, ...(esc ? esc.nodes : [])], answer: () => {
        const e = esc?.answer(); if (e) return e;
        if (inp.value === "") return undefined;
        const v = Number(money ? inp.value.replace(/\D/g, "") : inp.value);
        if (!Number.isFinite(v)) return { error: "Geçerli bir sayı girin" };
        if (c.min != null && v < c.min || c.max != null && v > c.max) return { error: "Değer sınır dışında" };
        return { value: v, state: "answered" };
      } };
    },

    capacity_picker(c, pre) {
      let v = pre ?? c.min ?? 1;
      const out = el("span", { class: "value", text: String(v) });
      const step = (d) => () => { v = Math.min(c.max, Math.max(c.min, v + d)); out.textContent = String(v); };
      const row = el("div", { class: "row" }, [
        el("button", { type: "button", class: "btn", text: "−", onclick: step(-1), "aria-label": "Azalt" }), out,
        el("button", { type: "button", class: "btn", text: "+", onclick: step(1), "aria-label": "Artır" })]);
      return { nodes: [row], answer: () => ({ value: v, state: "answered" }) };
    },

    date(c, pre, ctx) {
      const inp = el("input", { type: "date", min: c.min, max: c.max, "aria-label": c.label, oninput: () => esc && esc.clear() });
      if (pre) inp.value = pre;
      const esc = ctx.escapes ? escapes(c, { other: false }, () => { inp.value = ""; }) : null;
      return { nodes: [inp, ...(esc ? esc.nodes : [])],
        answer: () => esc?.answer() ?? (inp.value ? { value: inp.value, state: "answered" } : undefined) };
    },

    date_range(c, pre, ctx) {
      const a = el("input", { type: "date", min: c.min, max: c.max, "aria-label": c.label + " başlangıç", oninput: () => esc && esc.clear() });
      const b = el("input", { type: "date", min: c.min, max: c.max, "aria-label": c.label + " bitiş", oninput: () => esc && esc.clear() });
      if (pre && pre.from) { a.value = pre.from; b.value = pre.to; }
      const esc = ctx.escapes ? escapes(c, { other: false }, () => { a.value = b.value = ""; }) : null;
      return { nodes: [el("div", { class: "row" }, [a, b]), ...(esc ? esc.nodes : [])], answer: () => {
        const e = esc?.answer(); if (e) return e;
        if (!a.value && !b.value) return undefined;
        if (!a.value || !b.value) return { error: "İki tarihi de seçin" };
        if (a.value > b.value) return { error: "Başlangıç bitişten sonra olamaz" };
        return { value: { from: a.value, to: b.value }, state: "answered" };
      } };
    },

    location(c, pre, ctx) {
      // İl → ilçe → mahalle. İlçe yerel hizmette zorunlu (require_district); açık adres sorulmaz.
      const pf = placeFields(pre, { label: c.label, requireDistrict: c.require_district, onChange: () => esc && esc.clear() });
      // Satan / sunan tarafta yarıçap sorulmaz (boş liste): kaydın yeri bellidir
      const radii = (c.radius_options || [5, 10, 25]).map((r) => ({ id: String(r), label: r + " km" }));
      const ch = !radii.length ? null : chips(radii, false, pre && pre.radius != null ? String(pre.radius) : radii[1]?.id ?? radii[0].id, null);
      // İl/ilçe zorunluysa "Bilmiyorum / Geç" gösterilmez
      const esc = ctx.escapes && !c.require_district ? escapes(c, { other: false }, () => pf.clear()) : null;
      return { nodes: [...pf.nodes, ...(ch ? [el("span", { class: "help", text: "Çevresinde ne kadar mesafe olsun?" }), ch.node] : []), ...(esc ? esc.nodes : [])],
        answer: () => {
          const e = esc?.answer(); if (e) return e;
          const p = pf.get();
          if (!p.city) return c.require_district ? { error: "İl seçin" } : undefined;
          if (c.require_district && !p.district) return { error: "İlçe seçin" };
          if (ch && !ch.get()) return { error: "Mesafe seçin" };
          return { value: { area_id: p.city, ...(ch ? { radius: Number(ch.get()) } : {}), ...(p.district ? { district: p.district } : {}),
            ...(p.district && p.neighborhood ? { neighborhood: p.neighborhood } : {}) }, state: "answered" };
        } };
    },

    photo_upload(c, _pre, ctx) {
      // Resim işe eklenir (093); kart yalnız hangilerinin durduğunu bildirir
      const esc = ctx.escapes ? escapes(c, { other: false }) : null;
      let now = [];
      const slot = el("div");
      if (ctx.intentId) getJSON(photosUrl(ctx.intentId)).then((x) => {
        now = x.photos;
        slot.replaceChildren(x.blocked ? el("span", { class: "help", text: x.blocked })
          : photoField(ctx.intentId, now, (l) => { now = l; if (l.length && esc) esc.clear(); }));
      }).catch(() => slot.replaceChildren(el("span", { class: "help", text: "Resim ekleme şu an açılamadı; geçip sonra ekleyebilirsin." })));
      return { nodes: [slot, ...(esc ? esc.nodes : [])],
        answer: () => (now.length ? { value: now.slice(0, c.max_files || 4), state: "answered" } : esc?.answer()) };
    },

    text(c, pre) {
      const t = el("textarea", { maxlength: c.max_len || 280, placeholder: "İsteğe bağlı", "aria-label": c.label });
      if (typeof pre === "string") t.value = pre;
      return { nodes: [t], answer: () => (t.value.trim() ? { value: t.value.trim(), state: "answered" } : undefined) };
    },

    confirm(c) {
      const list = el("ul", { class: "summary" }, (c.summary_fields || []).map((f) =>
        el("li", {}, [el("span", { class: "k", text: f.label }),
          el("span", { class: "v" }, [document.createTextNode(String(f.value ?? "-")),
            f.shared ? el("span", { class: "tag shared", text: "paylaşılır" }) : el("span", { class: "tag", text: "paylaşılmaz" })])])));
      return { nodes: [list, el("p", { class: "consequence", text: c.consequence })],
        answer: (action) => (action.kind === "confirm" ? { value: true, state: "answered" } : undefined) };
    },

    /* Vekil tek bir öneriyle gelir (çekirdeğin açık kuralı, model değil); son söz kullanıcıda.
       Öneri seçili gelir; diğerleri "Hepsini göster" altında. Seçim işin sonucu olur (030). */
    comparison(c) {
      const name = "q-" + c.id;
      const qs = c.quotes || [];
      const rec = qs.find((q) => String(q.id) === String(c.highlight)) || null;
      let picked = rec ? String(rec.id) : null;
      const go = (q) => {
        const btn = box.closest("form") && box.closest("form").querySelector(".actions .btn.primary");
        if (!btn || !q) return;
        const t = (q.provider || "Seçtiğin") + " ile devam";
        btn.textContent = t.length <= 30 ? t : "Seçtiğinle devam";
      };
      const row = (q) => {
        const r = el("input", { type: "radio", name, value: String(q.id), "aria-label": q.provider });
        if (picked === String(q.id)) r.checked = true;
        r.addEventListener("change", () => { if (r.checked) { picked = String(q.id); go(q); } });
        return el("label", { class: "quote pick" + (rec && q === rec ? " rec" : "") }, [
          el("span", {}, [r, document.createTextNode(" " + q.provider)]),
          el("span", { class: "p", text: q.price != null ? fmt(Number(q.price), "TL") : "-" }),
          el("span", { class: "w", text: "Başlama: " + (q.when || "-") }),
          el("span", {}, [el("span", { class: "tag" + (q.verified ? "" : " unverified"), text: q.label || "doğrulanmamış" }),
            rec && q === rec ? el("span", { class: "tag rec", text: "önerim" }) : null]),
        ]);
      };
      const box = el("div", { class: "quotes", role: "radiogroup" }, qs.map(row));
      if (!rec) return { nodes: [box], answer: () => (picked ? { value: picked, state: "answered" } : undefined) };
      const head = el("div", { class: "rec-head" }, [
        el("b", { text: rec.provider }),
        el("span", { class: "p", text: rec.price != null ? fmt(Number(rec.price), "TL") : "Tutar yazılmadı" }),
        el("span", { class: "w", text: "Başlama: " + (rec.when || "-") }),
        el("span", { class: "tag" + (rec.verified ? "" : " unverified"), text: rec.label || "doğrulanmamış" }),
      ]);
      const why = c.reason ? el("p", { class: "rec-why", text: c.reason }) : null;
      const nodes = [head, why];
      if (qs.length > 1) {
        const all = el("details", { class: "rec-all" }, [el("summary", { text: `Hepsini göster (${qs.length} teklif)` }), box]);
        nodes.push(all);
      }
      return { nodes, answer: () => (picked ? { value: picked, state: "answered" } : undefined) };
    },
  };

  /* contact_pick ayrı uç noktadan gider; ctx.onContacts(contacts) çağrılır. */
  builders.contact_pick = function (c) {
    const rows = el("div", { class: "contacts" });
    const add = (name, phone) => {
      if (rows.children.length >= c.max_contacts) return;
      const n = el("input", { type: "text", maxlength: 80, placeholder: "Ad", "aria-label": "Ad", autocomplete: "off" });
      const p = el("input", { type: "tel", maxlength: 24, placeholder: "05xx xxx xx xx", "aria-label": "Telefon", autocomplete: "off" });
      n.value = name || ""; p.value = phone || "";
      const row = el("div", { class: "contact" }, [n, p,
        el("button", { type: "button", class: "chip esc", text: "Sil", onclick: () => { row.remove(); if (!rows.children.length) add(); } })]);
      rows.append(row);
    };
    add();
    const nodes = [rows];
    if ("contacts" in navigator && navigator.contacts && navigator.contacts.select) {
      nodes.unshift(el("button", { type: "button", class: "btn", text: "Rehberden seç", onclick: async () => {
        try {
          const picked = await navigator.contacts.select(["name", "tel"], { multiple: true });
          for (const r of [...rows.children]) if (!r.querySelector("input").value) r.remove();
          for (const x of picked) add((x.name || [""])[0], (x.tel || [""])[0]);
          if (!rows.children.length) add();
        } catch (_) { /* kullanıcı vazgeçti */ }
      } }));
    }
    nodes.push(el("button", { type: "button", class: "chip esc", text: "+ Kişi ekle", onclick: () => add() }));
    nodes.push(el("span", { class: "help", text: `En çok ${c.max_contacts} kişi. Numaralar saklanmaz.` }));
    return { nodes, contacts: () => [...rows.children].map((r) => {
      const [n, p] = r.querySelectorAll("input");
      return { name: n.value.trim(), phone: p.value.trim() };
    }).filter((x) => x.name || x.phone) };
  };

  /* ---------- Resimler (086, 093) ----------
     Tarayıcı küçültür ve JPEG'e çevirir: fotoğrafın konum, cihaz ve tarih bilgisi telefondan hiç çıkmaz; sunucu da ayrıca atar. */
  const picUrl = (id) => `/gorsel/${encodeURIComponent(id)}.jpg`;
  const photosUrl = (intentId) => `/v1/jobs/${encodeURIComponent(intentId)}/photos`;
  const PHOTO_SIDE = 1600, MAX_PHOTOS = 8, JPEG_MAX = 380 * 1024;

  /* frames(genişlik, yükseklik): denenecek çerçeveler [{ w, h, k }]; tuval w × h, resim k oranında ortalanır. */
  async function toJpeg(file, frames) {
    let img;
    try { img = await createImageBitmap(file); } catch (_) { throw new Error("Bu görsel açılamadı. JPEG, PNG ya da WebP bir görsel seç."); }
    try {
      for (const { w, h, k } of frames(img.width, img.height)) {
        const cv = el("canvas", { width: w, height: h }), g = cv.getContext("2d");
        g.fillStyle = "#fff"; g.fillRect(0, 0, w, h);
        g.imageSmoothingQuality = "high";
        g.drawImage(img, (w - img.width * k) / 2, (h - img.height * k) / 2, img.width * k, img.height * k);
        for (const q of [0.85, 0.7, 0.5]) {
          const b = await new Promise((r) => cv.toBlob(r, "image/jpeg", q));
          if (b && b.size <= JPEG_MAX) return b;
        }
      }
    } finally { if (img.close) img.close(); }
    throw new Error("Görsel çok ayrıntılı, küçültülemedi. Başka bir görsel dene.");
  }
  /* İlan resmi kırpılmaz: uzun kenarı sınıra iner; dosya yine büyük kalırsa daha küçüğü denenir. */
  const photoFrames = (w, h) => [PHOTO_SIDE, 1200, 900].map((side) => {
    const k = Math.min(1, side / Math.max(w, h));
    return { w: Math.max(32, Math.round(w * k)), h: Math.max(32, Math.round(h * k)), k };
  });

  async function photosCall(method, intentId, body, type) {
    const r = await fetch(photosUrl(intentId), { method, credentials: "same-origin", headers: { "Content-Type": type, Accept: "application/json" }, body });
    const x = await r.json().catch(() => null);
    if (!r.ok) throw new Error(x && typeof x.detail === "string" ? x.detail : r.status === 429 ? "Çok hızlı yüklüyorsun; bir dakika sonra yeniden dene." : "Resim kaydedilemedi, yeniden dene.");
    return x.photos;
  }

  /* İşin resimleri: ekle, kaldır, kapak yap. Her değişiklik hemen kaydedilir; onChange(kimlikler). */
  function photoField(intentId, now, onChange) {
    let list = [...(now || [])], busy = "";
    const file = el("input", { type: "file", accept: "image/*", multiple: true, hidden: true, "aria-label": "Resim seç" });
    const box = el("div", { class: "photos" });
    const msg = el("div", { "aria-live": "polite" });
    const paint = () => {
      const item = (id, n) => el("li", {}, [
        el("img", { src: picUrl(id), alt: `${n + 1}. resim` }),
        n ? el("button", { type: "button", class: "chip small", disabled: !!busy, text: "Kapak yap", "aria-label": `${n + 1}. resmi kapak yap`,
          onclick: () => save([id, ...list.filter((x) => x !== id)]) }) : el("span", { class: "tag shared", text: "Kapak" }),
        el("button", { type: "button", class: "chip esc small", disabled: !!busy, text: "Kaldır", "aria-label": `${n + 1}. resmi kaldır`,
          onclick: () => save(list.filter((x) => x !== id)) }),
      ]);
      box.replaceChildren(...[
        list.length ? el("ul", { class: "photo-list" }, list.map(item)) : null,
        list.length < MAX_PHOTOS ? el("button", { type: "button", class: "btn" + (list.length ? "" : " photo-add"), disabled: !!busy, text: busy || (list.length ? "Resim ekle" : "+ Resim ekle"), onclick: () => file.click() }) : null,
        el("span", { class: "muted small", text: `${list.length} / ${MAX_PHOTOS} resim. Yayınlanınca herkes görür. Yüz, plaka, belge ya da kapı numarası görünmesin; konum bilgisini biz sileriz.` }),
        file, msg].filter(Boolean));
    };
    const set = (l) => { list = l; onChange && onChange(l); };
    const run = async (text, work) => {
      msg.replaceChildren(); busy = text; paint();
      try { await work(); } catch (e) { msg.replaceChildren(el("div", { class: "bubble err", text: e.message })); }
      busy = ""; paint();
    };
    const save = (ids) => run("Kaydediliyor…", async () => set(await photosCall("PUT", intentId, JSON.stringify({ ids }), "application/json")));
    file.addEventListener("change", () => {
      const all = [...file.files], files = all.slice(0, MAX_PHOTOS - list.length);
      file.value = "";
      if (!files.length) return;
      run("Yükleniyor…", async () => {
        for (const [n, f] of files.entries()) {
          busy = files.length > 1 ? `Yükleniyor ${n + 1} / ${files.length}…` : "Yükleniyor…"; paint();
          set(await photosCall("POST", intentId, await toJpeg(f, photoFrames), "image/jpeg"));
        }
        if (all.length > files.length) throw new Error(`En çok ${MAX_PHOTOS} resim eklenir; ilk ${files.length} tanesi eklendi.`);
      });
    });
    paint();
    return box;
  }

  /* card: CardEnvelope; ctx: { onAction(card, action, answers, contacts) -> Promise, escapes: bool } */
  function render(card, ctx) {
    ctx = Object.assign({ escapes: card.audience !== "provider", intentId: card.audience !== "provider" ? card.intent_id : null }, ctx);
    const root = el("form", { class: "card", novalidate: true });
    root.append(el("h3", { text: card.title }));
    if (card.subtitle) root.append(el("p", { class: "sub", text: card.subtitle }));

    const parts = [];
    for (const c of card.components) {
      const b = builders[c.type];
      if (!b) continue;
      const pre = (card.prefill || {})[c.id];
      const part = b(c, pre, ctx);
      part.c = c;
      parts.push(part);
      if (part.node) { root.append(part.node); continue; }
      const fs = el("fieldset", { class: "comp" }, [
        el("legend", { class: "label" }, [document.createTextNode(c.label), c.required ? el("span", { class: "req", text: " *" }) : null]),
        c.help ? el("span", { class: "help", text: c.help }) : null,
        ...part.nodes.filter(Boolean)]);
      root.append(fs);
    }

    const errBox = el("div", { class: "bubble err", hidden: true });
    const actions = el("div", { class: "actions" });
    let busy = false;
    for (const a of card.actions) {
      const primary = a.kind === "submit" || a.kind === "confirm";
      actions.append(el("button", { type: "button", class: "btn" + (primary ? " primary" : ""), text: a.label,
        onclick: async () => {
          if (busy) return;
          errBox.hidden = true;
          const answers = {};
          let contacts = null;
          for (const p of parts) {
            if (p.contacts) { contacts = p.contacts(); continue; }
            if (!p.answer) continue;
            const v = p.answer(a);
            if (v && v.error) return fail(`${p.c.label}: ${v.error}`);
            if (v) answers[p.c.id] = v;
            else if (primary && p.c.required) return fail(`"${p.c.label}" için bir seçim yapın (ya da Bilmiyorum / Geç).`);
          }
          if (contacts !== null && primary) {
            if (!contacts.length) return fail("Rehberden kimseyi eklemedin. İstersen yukarıdan yayınla ya da platformdaki önerileri kullan.");
            if (contacts.some((x) => !x.name || !x.phone)) return fail("Her kişi için ad ve telefon gerekli.");
          }
          busy = true;
          for (const btn of actions.querySelectorAll("button")) btn.disabled = true;
          try {
            await ctx.onAction(card, a, answers, contacts);
            root.classList.add("done");
            for (const n of root.querySelectorAll("input,select,textarea,button")) n.disabled = true;
          } catch (e) {
            fail(e && e.message ? e.message : "Bir sorun oluştu, tekrar deneyin.");
            for (const btn of actions.querySelectorAll("button")) btn.disabled = false;
          } finally { busy = false; }
        } }));
    }
    const asked = parts.filter((p) => p.answer || p.contacts);
    const primaryBtn = [...actions.querySelectorAll("button")].find((b, i) => card.actions[i].kind === "submit");
    if (asked.length === 1 && asked[0].c.type === "single_select" && primaryBtn) {
      ctx.pick = () => setTimeout(() => primaryBtn.click(), 180);
    }
    function fail(msg) { errBox.textContent = msg; errBox.hidden = false; }
    root.addEventListener("submit", (e) => e.preventDefault());
    if (ctx.hideActions) actions.hidden = true;
    root.append(errBox, actions);
    return root;
  }

  window.N3Cards = { render, el, chips, placeFields, getJSON, CITIES, picUrl, toJpeg, photoField };
})();
