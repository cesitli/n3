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
    "Giresun","Gümüşhane","Hakkâri","Hatay","Iğdır","Isparta","İstanbul","İzmir","Kahramanmaraş","Karabük","Karaman",
    "Kars","Kastamonu","Kayseri","Kilis","Kırıkkale","Kırklareli","Kırşehir","Kocaeli","Konya","Kütahya","Malatya",
    "Manisa","Mardin","Mersin","Muğla","Muş","Nevşehir","Niğde","Ordu","Osmaniye","Rize","Sakarya","Samsun","Şanlıurfa",
    "Siirt","Sinop","Şırnak","Sivas","Tekirdağ","Tokat","Trabzon","Tunceli","Uşak","Van","Yalova","Yozgat","Zonguldak"];

  /* Kaçış seçenekleri: Diğer / Bilmiyorum / Geç (Sözleşmeler 1.4).
   * state: null (cevap bileşenin kendisinden) | "other" | "unknown" | "skipped" */
  function escapes(c, opts, onChange) {
    const box = el("div", { class: "chips" });
    const st = { state: null, otherText: "" };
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
    make("unknown", "Bilmiyorum");
    make("skipped", "Geç");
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

  function chips(options, multi, initial, max, onChange) {
    const box = el("div", { class: "chips", role: multi ? "group" : "radiogroup" });
    let sel = multi ? new Set(initial || []) : initial ?? null;
    const btns = options.map((o) => el("button", {
      type: "button", class: "chip", text: o.label, "aria-pressed": "false",
      onclick: () => {
        if (multi) {
          if (sel.has(o.id)) sel.delete(o.id);
          else if (!max || sel.size < max) sel.add(o.id);
        } else sel = sel === o.id ? null : o.id;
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
      const esc = ctx.escapes ? escapes(c, { other: c.allow_other !== false }, (st) => {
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
        const ch = chips(opts, false, null, null, () => esc && esc.clear());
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
      const inp = el("input", { type: "number", inputmode: "decimal", min: c.min, max: c.max, "aria-label": c.label,
        oninput: () => esc && esc.clear() });
      if (pre !== undefined && pre !== null) inp.value = pre;
      const row = el("div", { class: "row" }, [inp, c.unit ? el("span", { class: "unit", text: c.unit }) : null]);
      const esc = ctx.escapes ? escapes(c, { other: false }, () => { inp.value = ""; }) : null;
      return { nodes: [row, ...(esc ? esc.nodes : [])], answer: () => {
        const e = esc?.answer(); if (e) return e;
        if (inp.value === "") return undefined;
        const v = Number(inp.value);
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
      const sel = el("select", { "aria-label": c.label + " (il)", onchange: () => esc && esc.clear() },
        [el("option", { value: "", text: "İl seçin" }), ...CITIES.map((x) => el("option", { value: x, text: x }))]);
      // İlçe: yerel hizmette zorunlu (require_district); açık adres sorulmaz.
      const dist = el("input", { type: "text", maxlength: 80, autocomplete: "address-level2",
        placeholder: c.require_district ? "İlçe (zorunlu)" : "İlçe", "aria-label": c.label + " (ilçe)",
        oninput: () => esc && esc.clear() });
      const radii = (c.radius_options || [5, 10, 25]).map((r) => ({ id: String(r), label: r + " km" }));
      const ch = chips(radii, false, pre && pre.radius != null ? String(pre.radius) : radii[1]?.id ?? radii[0].id, null);
      if (pre && pre.area_id) {
        if (!CITIES.includes(pre.area_id)) sel.append(el("option", { value: pre.area_id, text: pre.area_id }));
        sel.value = pre.area_id;
      }
      if (pre && typeof pre.district === "string") dist.value = pre.district;
      // İl/ilçe zorunluysa "Bilmiyorum / Geç" gösterilmez
      const esc = ctx.escapes && !c.require_district ? escapes(c, { other: false }, () => { sel.value = ""; dist.value = ""; }) : null;
      return { nodes: [sel, dist, el("span", { class: "help", text: "Çevresinde ne kadar mesafe olsun?" }), ch.node, ...(esc ? esc.nodes : [])],
        answer: () => {
          const e = esc?.answer(); if (e) return e;
          if (!sel.value) return c.require_district ? { error: "İl seçin" } : undefined;
          const d = dist.value.trim();
          if (c.require_district && !d) return { error: "İlçe yazın" };
          if (!ch.get()) return { error: "Mesafe seçin" };
          return { value: { area_id: sel.value, radius: Number(ch.get()), ...(d ? { district: d } : {}) }, state: "answered" };
        } };
    },

    photo_upload(c, _pre, ctx) {
      // Dosya yükleme ucu henüz yok (README: bilinçli eksikler); şimdilik yalnız geçilebilir.
      const esc = ctx.escapes ? escapes(c, { other: false }) : null;
      return { nodes: [el("span", { class: "help", text: "Fotoğraf ekleme yakında." }), ...(esc ? esc.nodes : [])],
        answer: () => esc?.answer() };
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

    comparison(c) {
      const box = el("div", { class: "quotes" }, (c.quotes || []).map((q) => el("div", { class: "quote" }, [
        el("span", { text: q.provider }),
        el("span", { class: "p", text: q.price != null ? fmt(Number(q.price), "TL") : "-" }),
        el("span", { class: "w", text: "Başlama: " + (q.when || "-") }),
        el("span", {}, [el("span", { class: "tag unverified", text: q.label || "doğrulanmamış" })]),
      ])));
      return { nodes: [box], answer: () => undefined };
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

  /* card: CardEnvelope; ctx: { onAction(card, action, answers, contacts) -> Promise, escapes: bool } */
  function render(card, ctx) {
    ctx = Object.assign({ escapes: card.audience !== "provider" }, ctx);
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

  window.N3Cards = { render, el };
})();
