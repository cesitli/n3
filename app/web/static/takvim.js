/* Randevu takvimi (104): işletmenin gün / hafta / ay / liste görünümü, elle randevu, saat değiştirme, süzme, CSV, yazdırma,
 * takvim bağlantısı; müşterinin "Randevularım"daki saat değiştirme ve takvime ekleme parçaları.
 * Saatler Türkiye saatidir (sunucu +03:00 yazar); günler "YYYY-AA-GG" metniyle hesaplanır, tarayıcının saat dilimi karışmaz.
 * Renk yalnız yardımcıdır: her kutuda hizmetin adı ve durumu da yazar. */
(function () {
  "use strict";
  const { el, chips } = window.N3Cards;
  const DAYS = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"];
  const MONTHS = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"];
  const STATUS = { pending: "Onay bekliyor", confirmed: "Onaylandı", declined: "Reddedildi", cancelled: "İptal edildi", expired: "Süresi doldu" };
  const TL = new Intl.NumberFormat("tr-TR");
  const HOUR = 52;                                  // bir saatin yüksekliği (px)
  const COLORS = 8;                                 // style.css .cal-c0 … .cal-c7; cx: listede olmayan iş
  const say = (text, cls) => el("div", { class: "bubble " + (cls || "sys"), text });
  const section = (title, kids) => el("section", { class: "psec" }, [el("h2", { text: title }), ...kids]);

  /* ---------- Gün ve saat ---------- */
  const at = (d) => new Date(d + "T12:00:00Z");
  const iso = (x) => x.toISOString().slice(0, 10);
  const plus = (d, n) => { const x = at(d); x.setUTCDate(x.getUTCDate() + n); return iso(x); };
  const wday = (d) => (at(d).getUTCDay() + 6) % 7;   // 0: Pazartesi
  const monthStart = (d) => d.slice(0, 8) + "01";
  const addMonth = (d, n) => { const x = at(monthStart(d)); x.setUTCMonth(x.getUTCMonth() + n); return iso(x); };
  const dayNo = (d) => Number(d.slice(8));
  const dayName = (d) => `${dayNo(d)} ${MONTHS[Number(d.slice(5, 7)) - 1]}`;
  const mins = (t) => Number(t.slice(0, 2)) * 60 + Number(t.slice(3, 5));
  const hhmm = (m) => String(Math.floor(m / 60)).padStart(2, "0") + ":" + String(m % 60).padStart(2, "0");
  const dayOf = (b) => b.starts_at.slice(0, 10);
  const timeOf = (b) => b.starts_at.slice(11, 16);
  const endOf = (b) => hhmm(Math.min(24 * 60, mins(timeOf(b)) + b.minutes));
  const lastDay = (b) => (b.kind === "rental" ? plus(b.ends_at.slice(0, 10), -1) : dayOf(b));
  const whenText = (b) => (b.kind === "rental" ? (b.days > 1 ? `${dayName(dayOf(b))} – ${dayName(lastDay(b))}` : dayName(dayOf(b)))
    : `${dayName(dayOf(b))} ${DAYS[wday(dayOf(b))]} ${timeOf(b)}`);
  const stamp = (s) => `${dayName(s.slice(0, 10))} ${s.slice(11, 16)}`;
  const phoneText = (p) => (/^\+90\d{10}$/.test(p || "") ? `0${p.slice(3, 6)} ${p.slice(6, 9)} ${p.slice(9, 11)} ${p.slice(11)}` : p || "");
  const partyText = (b) => (b.party > 1 ? `${b.party} kişi` : "");
  const priceText = (b) => (b.price_try != null ? `${TL.format(b.price_try)} TL` : "");
  const fold = (s) => String(s || "").toLocaleLowerCase("tr-TR").normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/ı/g, "i");
  const wa = (phone, text) => "https://wa.me/" + phone.slice(1) + "?text=" + encodeURIComponent(text);
  const isMobile = (p) => typeof p === "string" && /^\+905\d{9}$/.test(p);

  /* ---------- Pencere: randevunun ayrıntısı, elle ekleme, saat değiştirme ---------- */
  function dialog(title, kids) {
    const close = el("button", { type: "button", class: "chip esc", text: "Kapat", onclick: () => d.close() });
    const d = el("dialog", { class: "cal-dlg", "aria-label": title }, [el("div", { class: "phead" }, [el("h2", { text: title }), close]), ...kids]);
    d.addEventListener("close", () => d.remove());
    d.addEventListener("click", (ev) => { if (ev.target === d) d.close(); });
    document.body.append(d);
    d.showModal();
    return d;
  }
  // Düğme topluluğu etiket içine konmaz: etikete dokunmak ilk düğmeye basmış sayılırdı
  const field = (label, node) => el(/^(INPUT|SELECT)$/.test(node.tagName) ? "label" : "div", { class: "cal-f" }, [el("span", { class: "help", text: label }), node]);
  function timeInput(value) {
    const s = el("select", { "aria-label": "Saat" }, Array.from({ length: 96 }, (_, i) => hhmm(i * 15)).map((t) => el("option", { value: t, text: t })));
    if (value && ![...s.options].some((o) => o.value === value)) s.prepend(el("option", { value, text: value }));
    s.value = value || "09:00";
    return s;
  }
  function run(btn, msg, fn) {
    return async () => {
      msg.replaceChildren(); btn.disabled = true;
      try { await fn(); } catch (e) { btn.disabled = false; msg.append(say(e.message, "err")); }
    };
  }

  /* ---------- Takvim ekranı ---------- */
  async function open(root, api) {
    const ask = new URLSearchParams(location.search), wanted = ask.get("sayfa"), at = ask.get("gun");      // haberdeki "Bak" o günü açar
    const S = { view: window.matchMedia("(max-width: 640px)").matches ? "day" : "week", day: /^\d{4}-\d\d-\d\d$/.test(at || "") ? at : null, page: /^[0-9a-f-]{36}$/i.test(wanted || "") ? wanted : null,
      q: "", who: null, svc: null, status: null };
    let V = null, no = 0;

    const range = () => {
      if (S.view === "day") return [S.day, S.day];
      if (S.view === "week") { const a = plus(S.day, -wday(S.day)); return [a, plus(a, 6)]; }
      const a = monthStart(S.day), b = plus(addMonth(S.day, 1), -1);
      return S.view === "month" ? [plus(a, -wday(a)), plus(b, 6 - wday(b))] : [a, b];
    };
    const title = () => {
      if (S.view === "day") return `${dayName(S.day)} ${S.day.slice(0, 4)} ${DAYS[wday(S.day)]}`;
      const [a, b] = range();
      if (S.view === "week") return a.slice(0, 7) === b.slice(0, 7) ? `${dayNo(a)} – ${dayName(b)} ${b.slice(0, 4)}` : `${dayName(a)} – ${dayName(b)} ${b.slice(0, 4)}`;
      return `${MONTHS[Number(S.day.slice(5, 7)) - 1]} ${S.day.slice(0, 4)}`;
    };
    const go = (n) => { S.day = S.view === "day" ? plus(S.day, n) : S.view === "week" ? plus(S.day, 7 * n) : addMonth(S.day, n); load(); };

    async function load() {
      const mine = ++no;
      if (!S.day) S.day = iso(new Date(Date.now() + 3 * 3600e3));   // Türkiye günü
      const [a, b] = range();
      try {
        const v = await api("GET", `/v1/calendar?start=${a}&end=${b}` + (S.page ? `&listing_id=${encodeURIComponent(S.page)}` : ""));
        if (mine !== no || !root.isConnected) return;
        V = v; if (v.page) S.page = v.page.listing_id;
        paint();
      } catch (e) { if (mine === no) root.replaceChildren(el("div", { class: "card" }, [say(e.message, "err")])); }
    }

    /* Hizmetin rengi sayfadaki sırasından gelir: her görünümde aynı kalır */
    const base = (n) => n.split(" · ")[0];
    const names = () => [...new Set([...V.page.services.map((s) => base(s.name)), ...V.page.rentals])];
    const color = (b) => { const i = names().indexOf(base(b.services[0] || "")); return i < 0 ? "cal-cx" : "cal-c" + (i % COLORS); };
    const what = (b) => b.services.join(" + ");
    const who = (b) => (b.contact && b.contact.name) || "";
    const shown = () => V.rows.filter((b) => (!S.who || b.resource_key === S.who) && (!S.svc || b.services.some((n) => base(n) === S.svc))
      && (!S.status || b.status === S.status)
      && (!S.q || fold([who(b), b.contact && b.contact.phone, phoneText(b.contact && b.contact.phone), (b.contact && b.contact.note), what(b), b.resource].join(" ")).includes(fold(S.q))));
    const isSpecial = (d) => V.page.special.some((x) => x.date === d);   // o güne özel saat: haftalık kapalı günde de açık
    const active = (b) => b.status === "confirmed" || b.status === "pending";

    function paint() {
      const head = [el("div", { class: "phead" }, [el("h1", { text: "Randevu takvimi" }),
        V.summary && V.summary.pending ? el("span", { class: "tag unverified", text: `${V.summary.pending} istek bekliyor` }) : null])];
      if (!V.page) {
        root.replaceChildren(...head, el("div", { class: "card" }, [el("p", { class: "small", text: "Takvim için randevu alan bir sayfan olmalı. Birkaç adımda kurarsın; istekler buraya düşer." }),
          el("a", { class: "btn primary", href: "/", text: "Sayfa kur" })]));
        return;
      }
      if (V.pages.length > 1) {
        const pages = chips(V.pages.map((p) => ({ id: p.listing_id, label: p.name })), false, S.page, null, () => { S.page = pages.get(); S.who = S.svc = null; load(); }, true);
        head.push(pages.node);
      }
      const views = chips([["day", "Gün"], ["week", "Hafta"], ["month", "Ay"], ["list", "Liste"]].map(([id, label]) => ({ id, label })), false, S.view, null,
        () => { S.view = views.get(); load(); }, true);
      const nav = el("div", { class: "cal-nav" }, [
        el("button", { type: "button", class: "chip", text: "‹", "aria-label": "Önceki", onclick: () => go(-1) }),
        el("button", { type: "button", class: "chip", text: "Bugün", onclick: () => { S.day = V.today; load(); } }),
        el("button", { type: "button", class: "chip", text: "›", "aria-label": "Sonraki", onclick: () => go(1) }),
        el("b", { class: "cal-title", text: title(), "aria-live": "polite" })]);
      const body = el("div", { class: "cal-body" }), sum = el("div"), print = el("div", { class: "cal-print" });
      const fill = () => {
        const rows = shown();
        body.replaceChildren(S.view === "month" ? month(rows) : S.view === "list" ? list(rows) : timeline(rows));
        sum.replaceChildren(summary(V.summary));
        print.replaceChildren(el("h2", { text: `${V.page.name} · ${title()}` }), table(rows.filter((b) => S.view === "list" || active(b))));
      };
      const add = V.page.slots ? el("button", { type: "button", class: "btn primary", text: "+ Randevu yaz", onclick: () => addForm(S.day, null, null) }) : null;
      root.replaceChildren(...[...head, el("div", { class: "cal-bar" }, [nav, views.node, add]), filters(fill), legend(), body, waiting(), sum, link(), print].filter(Boolean));
      fill();
    }

    function filters(fill) {
      const q = el("input", { type: "search", placeholder: "Ad, telefon ya da iş ara", "aria-label": "Randevularda ara", maxlength: 60 });
      q.value = S.q;
      q.addEventListener("input", () => { S.q = q.value.trim(); fill(); });
      const pick = (label, key, opts) => {
        const s = el("select", { "aria-label": label }, [el("option", { value: "", text: label }), ...opts.map(([v, t]) => el("option", { value: v, text: t }))]);
        s.value = S[key] || "";
        s.addEventListener("change", () => { S[key] = s.value || null; fill(); });
        return s;
      };
      return el("div", { class: "cal-filters" }, [q,
        V.page.resources.length ? pick("Herkes", "who", V.page.resources.map((r) => [r.key, r.name])) : null,
        names().length > 1 ? pick("Bütün işler", "svc", names().map((n) => [n, n])) : null,
        pick("Bütün durumlar", "status", Object.entries(STATUS)),
        el("button", { type: "button", class: "chip", text: "CSV indir", onclick: () => csv(shown()) }),
        el("button", { type: "button", class: "chip", text: "Yazdır", onclick: () => window.print() })]);
    }

    const legend = () => (names().length > 1 ? el("div", { class: "cal-legend", "aria-hidden": "true" },
      names().slice(0, 16).map((n, i) => el("span", {}, [el("i", { class: "cal-c" + (i % COLORS) }), document.createTextNode(n)]))) : null);

    function pill(b, text) {
      return el("button", { type: "button", class: `cal-ev ${color(b)}` + (b.status === "pending" ? " wait" : ""),
        "aria-label": `${whenText(b)}, ${what(b)}, ${who(b)}, ${STATUS[b.status]}`, onclick: (ev) => { ev.stopPropagation(); detail(b); } }, text);
    }

    /* Gün ve hafta: saat çizelgesi. Günde ekip varsa her kişiye bir sütun; telefonda hafta, gün gün liste olur (CSS). */
    function timeline(rows) {
      const live = rows.filter(active), p = V.page;
      const team = S.view === "day" && p.resources.length ? p.resources.filter((r) => !S.who || r.key === S.who) : null;
      const [a] = range();
      const cols = team ? team.map((r) => ({ day: S.day, res: r, name: r.name }))
        : S.view === "day" ? [{ day: S.day, name: "" }] : Array.from({ length: 7 }, (_, i) => ({ day: plus(a, i), name: `${DAYS[i]} ${dayNo(plus(a, i))}` }));
      if (team && live.some((b) => b.kind !== "rental" && !team.some((r) => r.key === b.resource_key))) cols.push({ day: S.day, other: true, name: "Diğer" });
      const slots = live.filter((b) => b.kind !== "rental");
      const lo = Math.min(...[p.open, ...p.resources.map((r) => r.open)].filter(Boolean).map(mins), 24 * 60, ...slots.map((b) => mins(timeOf(b))));
      const hi = Math.max(...[p.close, ...p.resources.map((r) => r.close)].filter(Boolean).map(mins), 0, ...slots.map((b) => mins(timeOf(b)) + b.minutes));
      const from = lo >= hi ? 9 * 60 : Math.floor(lo / 60) * 60, to = lo >= hi ? 18 * 60 : Math.min(24 * 60, Math.ceil(hi / 60) * 60);
      const grid = el("div", { class: "cal-grid" + (S.view === "week" ? " week" : "") });
      grid.style.setProperty("--cols", String(cols.length));
      const axis = el("div", { class: "cal-axis" }, [el("div", { class: "cal-h" }), el("div", { class: "cal-allday" })]);
      const hours = el("div", { class: "cal-hours" });
      hours.style.height = (to - from) / 60 * HOUR + "px";
      for (let m = from; m < to; m += 60) { const t = el("span", { text: hhmm(m) }); t.style.top = (m - from) / 60 * HOUR + "px"; hours.append(t); }
      axis.append(hours);
      grid.append(axis);
      const anyDay = live.some((b) => b.kind === "rental");
      for (const c of cols) {
        const r = c.res || {};
        const days = r.days || p.days, shut = !(days.includes(wday(c.day) + 1) || isSpecial(c.day)) || p.off.includes(c.day) || (r.off || []).includes(c.day);
        const mine = slots.filter((b) => dayOf(b) === c.day && (!team || (c.other ? !team.some((x) => x.key === b.resource_key) : b.resource_key === r.key)));
        const all = live.filter((b) => b.kind === "rental" && dayOf(b) <= c.day && lastDay(b) >= c.day);
        const box = el("div", { class: "cal-slots" + (shut ? " shut" : "") });
        box.style.height = (to - from) / 60 * HOUR + "px";
        if (p.slots) box.addEventListener("click", (ev) => {
          const m = from + Math.floor((ev.clientY - box.getBoundingClientRect().top) / HOUR * 2) * 30;
          addForm(c.day, hhmm(Math.max(0, Math.min(to - 15, m))), c.res ? c.res.key : null);
        });
        for (const [b, lane, of] of lanes(mine)) {
          const h = Math.max(24, b.minutes / 60 * HOUR - 2);
          const x = pill(b, [el("b", {}, [el("i", { class: "cal-t", text: timeOf(b) + " " }), document.createTextNode(who(b))]), el("span", { text: [what(b), partyText(b), team ? "" : b.resource].filter(Boolean).join(" · ") })]);
          if (h <= 34) x.classList.add("short");               // kısa kutuda tek satır, dar şeritte yalnız ad (geniş ekran; telefonda liste hepsini yazar)
          if (of > 1 && S.view === "week") x.classList.add("tight");
          x.style.top = (mins(timeOf(b)) - from) / 60 * HOUR + "px"; x.style.height = h + "px";
          x.style.left = lane / of * 100 + "%"; x.style.width = `calc(${100 / of}% - 3px)`;
          box.append(x);
        }
        grid.append(el("div", { class: "cal-col" + (c.day === V.today ? " today" : "") + (mine.length || all.length ? "" : " empty") }, [
          el("div", { class: "cal-h" }, [S.view === "week"
            ? el("button", { type: "button", class: "link-btn", text: c.name, "aria-label": dayName(c.day) + " gününü aç", onclick: () => { S.view = "day"; S.day = c.day; load(); } })
            : el("b", { text: c.name }), shut ? el("span", { class: "muted small", text: "kapalı" }) : null]),
          el("div", { class: "cal-allday" + (anyDay ? "" : " none") }, (!team || c === cols[0] ? all : []).map((b) => pill(b, [el("span", { text: `${what(b)} · ${who(b)}` })]))), box]));
      }
      const parts = [grid];
      if (!live.length) parts.push(el("p", { class: "muted small", text: S.q || S.who || S.svc || S.status ? "Süzgece uyan randevu yok." : "Bu aralıkta randevu yok. Boş bir saate dokunup kendin de yazabilirsin." }));
      return el("div", { class: "cal-scroll" }, parts);
    }

    /* Aynı saate denk gelenler yan yana: [randevu, şerit, şerit sayısı] */
    function lanes(rows) {
      const out = [];
      let group = [], ends = [], until = -1;
      const flush = () => { for (const g of group) out.push([g[0], g[1], ends.length]); group = []; ends = []; };
      for (const b of [...rows].sort((x, y) => x.starts_at.localeCompare(y.starts_at))) {
        const s = mins(timeOf(b)), e = s + Math.max(b.minutes, 27);
        if (s >= until) flush();
        let i = ends.findIndex((x) => x <= s);
        if (i < 0) i = ends.length;
        ends[i] = e; until = Math.max(until, e); group.push([b, i]);
      }
      flush();
      return out;
    }

    function month(rows) {
      const [a, b] = range(), live = rows.filter(active), cells = [];
      for (let d = a; d <= b; d = plus(d, 1)) {
        const list = live.filter((x) => dayOf(x) <= d && lastDay(x) >= d).sort((x, y) => x.starts_at.localeCompare(y.starts_at)), day = d;
        const shut = !(V.page.days.includes(wday(d) + 1) || isSpecial(d)) || V.page.off.includes(d);
        cells.push(el("div", { class: "cal-cell" + (d.slice(0, 7) !== S.day.slice(0, 7) ? " out" : "") + (d === V.today ? " today" : "") + (V.page.slots && shut ? " shut" : "") }, [
          el("button", { type: "button", class: "cal-no", text: String(dayNo(d)), "aria-label": `${dayName(d)}, ${list.length} randevu`, onclick: () => { S.view = "day"; S.day = day; load(); } }),
          ...list.slice(0, 3).map((x) => pill(x, [el("span", { text: (x.kind === "rental" ? "" : timeOf(x) + " ") + (who(x) || what(x)) })])),
          list.length > 3 ? el("span", { class: "cal-more", text: `+${list.length - 3}` }) : null]));
      }
      return el("div", { class: "cal-month" }, [...DAYS.map((d) => el("div", { class: "cal-h", text: d })), ...cells]);
    }

    function list(rows) {
      if (!rows.length) return el("p", { class: "muted small", text: "Bu ayda, bu süzgece uyan randevu yok." });
      return el("div", { class: "cal-list" }, rows.map((b) => el("button", { type: "button", class: "cal-row", onclick: () => detail(b) }, [
        el("i", { class: color(b), "aria-hidden": "true" }), el("b", { text: whenText(b) }),
        el("span", { text: [who(b), what(b), partyText(b), b.resource].filter(Boolean).join(" · ") }),
        el("span", { class: "tag" + (b.status === "confirmed" ? " shared" : b.status === "pending" ? " unverified" : ""), text: STATUS[b.status] })])));
    }

    const COLS = [["Gün", (b) => (b.kind === "rental" ? whenText(b) : `${dayOf(b).split("-").reverse().join(".")} ${DAYS[wday(dayOf(b))]}`)],
      ["Saat", (b) => (b.kind === "rental" ? "" : `${timeOf(b)}-${endOf(b)}`)], ["İş", (b) => [what(b), partyText(b)].filter(Boolean).join(" · ")], ["Kimde", (b) => b.resource || ""], ["Müşteri", who],
      ["Telefon", (b) => phoneText(b.contact && b.contact.phone)], ["Tutar (TL)", (b) => (b.price_try != null ? String(b.price_try) : "")],
      ["Durum", (b) => STATUS[b.status] + (b.deposit ? ` · kapora ${b.deposit.paid ? "geldi" : "bekleniyor"}` : "")],
      ["Not", (b) => [(b.contact && b.contact.note) || "", ...((b.contact && b.contact.answers) || []).map((x) => `${x.q} ${x.a}`)].filter(Boolean).join(" | ")]];
    const table = (rows) => el("table", {}, [el("thead", {}, [el("tr", {}, COLS.map(([h]) => el("th", { text: h })))]),
      el("tbody", {}, rows.map((b) => el("tr", {}, COLS.map(([, f]) => el("td", { text: f(b) })))))]);

    function csv(rows) {
      // Formül gibi başlayan hücre (= + - @) tabloda çalışmasın: başına kesme konur
      const cell = (v) => '"' + (/^[=+\-@\t\r]/.test(v) ? "'" + v : v).replace(/"/g, '""') + '"';
      const text = "\ufeff" + [COLS.map(([h]) => cell(h)), ...rows.map((b) => COLS.map(([, f]) => cell(f(b))))].map((r) => r.join(";")).join("\r\n");
      const a = el("a", { href: URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" })), download: `randevular-${range()[0]}.csv` });
      document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    }

    /* Bekleme listesi: sıradaki kişiler; yer açılınca işletme haber verir */
    function waiting() {
      if (!(V.waits || []).length) return null;
      const box = section("Sırada bekleyenler", [...V.waits.map((w) => el("div", { class: "cal-wait" }, [el("div", { class: "rhead" }, [el("b", { text: w.contact.name }), waitTag(w)]), el("span", { class: "small", text: waitText(w) }),
        el("div", { class: "actions" }, [isMobile(w.contact.phone) ? el("a", { class: w.open ? "btn wa" : "chip", target: "_blank", rel: "noopener noreferrer", text: w.open ? "WhatsApp'tan haber ver" : "WhatsApp'tan yaz",
          href: wa(w.contact.phone, w.open ? `Merhaba ${w.contact.name}, beklediğiniz ${w.label} günü için yer açıldı: ${w.services.join(" + ")}. ${V.page.name}` : `Merhaba ${w.contact.name}, ${w.label} için bekleme listemizdesiniz. ${V.page.name}`) }) : null, waitOff(w, api, load, "Listeden çıkar")])]))]);
      box.classList.add("cal-noprint");
      return box;
    }

    function summary(s) {
      const n = (v, label) => el("div", { class: "cal-n" }, [el("b", { text: v }), el("span", { class: "muted small", text: label })]);
      const more = [s.top.length ? "En çok: " + s.top.map((t) => `${t.name} (${t.count})`).join(", ") + "." : null,
        s.busy_day && s.confirmed > 2 ? `En yoğun gün ${s.busy_day}.` : null, s.team.length > 1 ? "Kişilere göre: " + s.team.map((t) => `${t.name} ${t.count}`).join(", ") + "." : null,
        s.unpriced && s.confirmed ? `${s.unpriced} randevunun fiyatı yazılı değil, tutara girmedi.` : null].filter(Boolean);
      return section("Bu aralığın özeti", [el("div", { class: "cal-ns" }, [n(String(s.confirmed), "onaylı randevu"), n(String(s.pending), "onay bekleyen"),
        n(`${TL.format(Math.round(s.minutes / 6) / 10)} sa`, "dolu saat"), n(`${TL.format(s.income_try)} TL`, "onaylı randevuların tutarı"), n(String(s.cancelled), "iptal")]),
        more.length ? el("p", { class: "muted small", text: more.join(" ") }) : null]);
    }

    /* ---------- Randevunun ayrıntısı ---------- */
    function detail(b) {
      const msg = el("div", { class: "say", "aria-live": "polite" }), acts = el("div", { class: "actions" }), c = b.contact || {};
      const act = (label, path, body, cls) => { const x = el("button", { type: "button", class: "btn" + (cls ? " " + cls : ""), text: label }); x.addEventListener("click", run(x, msg, async () => { await api("POST", path, body); d.close(); load(); })); return x; };
      const id = encodeURIComponent(b.id), future = new Date(b.starts_at) > new Date();
      if (b.status === "pending") acts.append(act("Onayla", `/v1/bookings/${id}/decide`, { accept: true }, "primary"), act("Reddet", `/v1/bookings/${id}/decide`, { accept: false }));
      if (b.series && b.status === "pending") acts.append(act("Hepsini onayla", `/v1/bookings/${id}/decide?series=true`, { accept: true }));
      if (b.deposit) acts.append(act(b.deposit.paid ? "Kapora işaretini geri al" : "Kapora geldi", `/v1/bookings/${id}/deposit`, { paid: !b.deposit.paid }, b.deposit.paid ? "" : "primary"));
      if (b.can_move && b.status === "confirmed") acts.append(el("button", { type: "button", class: "btn", text: "Saatini değiştir", onclick: () => { d.close(); moveForm(b); } }));
      if (isMobile(c.phone)) acts.append(el("a", { class: "btn wa", target: "_blank", rel: "noopener noreferrer", text: b.status === "confirmed" && future ? "WhatsApp'tan hatırlat" : "WhatsApp'tan yaz",
        href: wa(c.phone, b.status === "confirmed" && future
          ? `Merhaba ${c.name}, ${whenText(b)} için ${what(b)} randevunuzu hatırlatmak istedim.` + (b.meet_url ? ` Görüşme bağlantısı: ${b.meet_url}` : "") + ` ${V.page.name}`
          : `Merhaba ${c.name}, ${whenText(b)} ${what(b)} randevunuz hakkında yazıyorum. ${V.page.name}`) }));
      if (b.status === "confirmed" && b.can_cancel) {
        const x = el("button", { type: "button", class: "btn", text: "İptal et" });
        x.addEventListener("click", () => { if (x.dataset.sure) return run(x, msg, async () => { await api("POST", `/v1/bookings/${id}/cancel`, {}); d.close(); load(); })();
          x.dataset.sure = "1"; x.textContent = "Eminim, iptal et"; });
        acts.append(x);
        if (b.series) {
          const all = el("button", { type: "button", class: "btn", text: "Kalanların hepsini iptal et" });
          all.addEventListener("click", () => { if (all.dataset.sure) return run(all, msg, async () => { await api("POST", `/v1/bookings/${id}/cancel?series=true`, {}); d.close(); load(); })();
            all.dataset.sure = "1"; all.textContent = "Eminim, hepsini iptal et"; });
          acts.append(all);
        }
      }
      const line = (k, v) => (v ? el("div", { class: "cal-line" }, [el("span", { class: "muted small", text: k }), typeof v === "string" ? el("span", { text: v }) : v]) : null);
      const d = dialog(who(b) || what(b), [
        el("div", {}, [el("span", { class: "tag" + (b.status === "confirmed" ? " shared" : b.status === "pending" ? " unverified" : ""), text: STATUS[b.status] }),
          b.manual ? el("span", { class: "tag", text: "Elle yazıldı" }) : null, b.auto ? el("span", { class: "tag", text: "Kendiliğinden onaylandı" }) : null]),
        line("Ne zaman", whenText(b) + (b.kind === "rental" ? "" : ` – ${endOf(b)}`)),
        line(b.moves_at ? "Saat değişikliği istiyor" : "Önceki saati", b.moves_at ? `Şimdiki saati ${stamp(b.moves_at)}. Onaylarsan o saat boşa çıkar, onaylamazsan eskisi durur.` : b.moved_from ? stamp(b.moved_from) : null),
        line("İş", [what(b), partyText(b), priceText(b)].filter(Boolean).join(" · ")), line("Kimde", b.resource),
        line("Kapora", b.deposit ? `${TL.format(b.deposit.amount_try)} TL · ${b.deposit.paid ? "geldi" : "bekleniyor"}` : null),
        line("Düzenli", b.series ? "Birlikte alınan randevulardan biri" : null), line("Telefon", c.phone ? el("a", { href: "tel:" + c.phone, text: phoneText(c.phone) }) : null),
        line("Not", c.note), ...(c.answers || []).map((x) => line(x.q, x.a)),
        line("Görüşme", b.meet_url && /^https:\/\//.test(b.meet_url) ? el("a", { href: b.meet_url, target: "_blank", rel: "noopener noreferrer", text: "Bağlantıyı aç" }) : null), acts, msg]);
    }

    const teamPick = (key, others) => (V.page.resources.length ? chips(V.page.resources.filter(others || (() => true)).map((r) => ({ id: r.key, label: r.name })), false, key || null, null, null, true) : null);

    /* Elle randevu: listeden hizmet ya da kendi yazdığı iş; süreler toplanır */
    function addForm(day, time, key) {
      const msg = el("div", { class: "say", "aria-live": "polite" }), p = V.page;
      const pick = chips(p.services.map((s) => ({ id: s.name, label: `${s.name} · ${s.minutes} dk` })), true, [], 5, () => { paintOther(); paintParty(); });
      const other = el("input", { type: "text", maxlength: 80, placeholder: "Listede yoksa yaz (örn: toplantı)", "aria-label": "Başka bir iş" });
      const dur = el("select", { "aria-label": "Süresi" }, [15, 30, 45, 60, 90, 120, 180, 240].map((m) => el("option", { value: m, text: `${m} dk` })));
      dur.value = "30";
      const paintOther = () => { dur.hidden = !other.value.trim(); };
      other.addEventListener("input", paintOther); paintOther();
      const pn = el("input", { type: "number", min: 1, max: 50, step: 1, inputmode: "numeric", "aria-label": "Kaç kişi" }), party = field("Kaç kişi?", pn); pn.value = "1";
      const group = () => { const l = pick.get(), g = l.length === 1 && !other.value.trim() && p.services.find((s) => s.name === l[0]); return g && g.seats > 1 ? g : null; };   // grup hizmeti tek başına yazılır
      const paintParty = () => { const g = group(); party.hidden = !g; if (g) pn.max = g.seats; };
      other.addEventListener("input", paintParty); paintParty();
      const dt = el("input", { type: "date", "aria-label": "Gün" }); dt.value = day;
      const tm = timeInput(time || p.open), team = teamPick(key || (p.resources[0] || {}).key);
      const nm = el("input", { type: "text", maxlength: 60, placeholder: "Kime / kimin için", "aria-label": "Ad" });
      const ph = el("input", { type: "tel", maxlength: 24, placeholder: "05xx xxx xx xx (isteğe bağlı)", "aria-label": "Telefon" });
      const nt = el("input", { type: "text", maxlength: 280, placeholder: "Not (isteğe bağlı)", "aria-label": "Not" });
      const save = el("button", { type: "button", class: "btn primary", text: "Takvime yaz" });
      save.addEventListener("click", run(save, msg, async () => {
        const own = other.value.trim().replace(/\s+/g, " ");
        const r = team && p.resources.find((x) => x.key === team.get());
        const services = [...p.services.filter((s) => pick.get().includes(s.name)).map(({ seats, ...s }) => ({ ...s, ...(r && r.prices && r.prices[s.name] != null ? { price_try: r.prices[s.name] } : {}) })),
          ...(own ? [{ name: own, minutes: Number(dur.value) }] : [])];
        if (!services.length) throw new Error("Bir iş seç ya da yaz.");
        if (nm.value.trim().length < 2) throw new Error("Kimin için olduğunu yaz.");
        if (!dt.value) throw new Error("Bir gün seç.");
        await api("POST", "/v1/calendar", { listing_id: p.listing_id, services, day: dt.value, time: tm.value, name: nm.value.trim(), phone: ph.value.trim(), note: nt.value.trim(),
          ...(team ? { resource: team.get() } : {}), ...(group() && Number(pn.value) > 1 ? { party: Number(pn.value) } : {}) });
        d.close(); S.day = dt.value; load();
      }));
      const d = dialog("Randevu yaz", [el("p", { class: "muted small", text: "Telefonla ya da yüz yüze aldığın randevu. O saat sayfanda dolu görünür." }),
        field("Ne için?", el("div", { class: "cal-f" }, [pick.node, el("div", { class: "row" }, [other, dur])])), party, el("div", { class: "row" }, [field("Gün", dt), field("Saat", tm)]),
        team ? field("Kimin takvimine?", team.node) : null, field("Kim?", nm), field("Telefon", ph), field("Not", nt), msg, el("div", { class: "actions" }, [save])]);
    }

    function moveForm(b) {
      const msg = el("div", { class: "say", "aria-live": "polite" });
      const dt = el("input", { type: "date", "aria-label": "Yeni gün", min: V.today }); dt.value = dayOf(b);
      const tm = timeInput(timeOf(b)), team = teamPick(b.resource_key);
      const save = el("button", { type: "button", class: "btn primary", text: "Saatini değiştir" });
      save.addEventListener("click", run(save, msg, async () => {
        if (!dt.value) throw new Error("Bir gün seç.");
        await api("POST", `/v1/bookings/${encodeURIComponent(b.id)}/move`, { day: dt.value, time: tm.value, ...(team && team.get() ? { resource: team.get() } : {}) });
        d.close(); S.day = dt.value; load();
      }));
      const d = dialog(`${who(b)}: saatini değiştir`, [el("p", { class: "muted small", text: b.manual ? `Şimdi: ${whenText(b)}.`
        : `Şimdi: ${whenText(b)}. Müşteri yeni saati “Randevularım”da eskisiyle birlikte görür, uymazsa iptal edebilir. İstersen WhatsApp'tan da haber ver.` }),
        el("div", { class: "row" }, [field("Yeni gün", dt), field("Yeni saat", tm)]), team ? field("Kimde?", team.node) : null, msg, el("div", { class: "actions" }, [save])]);
    }

    /* ---------- Google, Apple, Outlook ---------- */
    function link() {
      const box = el("div", { class: "cal-link" }), msg = el("div", { class: "say", "aria-live": "polite" }), L = V.link;
      const names = el("input", { type: "checkbox" }); names.checked = !!(L && L.names);
      const make = el("button", { type: "button", class: L ? "btn" : "btn primary", text: L ? "Yeni bağlantı oluştur" : "Bağlantı oluştur" });
      make.addEventListener("click", run(make, msg, async () => {
        const r = await api("POST", "/v1/calendar/link", { listing_id: V.page.listing_id, names: names.checked });
        V.link = r.link;
        const copy = el("button", { type: "button", class: "btn", text: "Kopyala", onclick: async () => { try { await navigator.clipboard.writeText(r.url); copy.textContent = "Kopyalandı"; } catch (_) { addr.select(); } } });
        const addr = el("input", { type: "text", readonly: true, "aria-label": "Takvim bağlantısı" }); addr.value = r.url;
        const web = r.url.replace(/^https?:/, "webcal:");
        box.replaceChildren(el("p", { class: "small", text: "Bağlantın hazır. Yalnız şimdi gösteriyorum; kimseyle paylaşma, bilen herkes randevu saatlerini görür." }), el("div", { class: "row cal-url" }, [addr, copy]),
          el("div", { class: "actions" }, [
            el("a", { class: "btn", target: "_blank", rel: "noopener noreferrer", href: "https://calendar.google.com/calendar/r?cid=" + encodeURIComponent(web), text: "Google Takvim'e ekle" }),
            el("a", { class: "btn", href: web, text: "Apple Takvim'e ekle" }),
            el("a", { class: "btn", target: "_blank", rel: "noopener noreferrer", href: "https://outlook.live.com/calendar/0/addfromweb?url=" + encodeURIComponent(r.url) + "&name=" + encodeURIComponent(V.page.name), text: "Outlook'a ekle" })]),
          el("p", { class: "muted small", text: "Takvim uygulaması yeni randevuları kendi aralığıyla alır; Google'da birkaç saat sürebilir. Oradaki değişiklik buraya gelmez." }));
      }));
      const off = L ? el("button", { type: "button", class: "btn", text: "Bağlantıyı kapat" }) : null;
      if (off) off.addEventListener("click", run(off, msg, async () => { await api("POST", "/v1/calendar/link", { listing_id: V.page.listing_id, on: false }); V.link = null; wrap.replaceWith(link()); }));
      box.append(el("p", { class: "small", text: L ? "Takvimin bağlı. Yeni bağlantı oluşturursan eskisi çalışmaz." : "Onayladığın randevular telefonundaki ya da bilgisayarındaki takvimde de görünsün." }),
        el("label", { class: "check small" }, [names, document.createTextNode(" Müşterinin adı da görünsün. Kapalıyken yalnız iş ve saat gider; telefon numarası hiçbir zaman gitmez.")]),
        el("div", { class: "actions" }, [make, off]), msg);
      const wrap = section("Google, Apple ya da Outlook takvimine bağla", [box]);
      wrap.classList.add("cal-noprint");
      return wrap;
    }

    await load();
  }

  /* ---------- Müşteri: Randevularım'daki satırın ek düğmeleri ---------- */
  const zulu = (s, add) => new Date(new Date(s).getTime() + (add || 0) * 60e3).toISOString().replace(/[-:]/g, "").replace(/\.\d{3}/, "");
  function mine(b, api, done) {
    const kids = [], acts = el("div", { class: "actions" }), slot = el("div");
    const note = (t) => kids.push(el("span", { class: "muted small", text: t }));
    if (b.moves_at && b.status === "pending") note(`İşletme onaylayana kadar ${stamp(b.moves_at)} randevun durur.`);
    if (b.moved_from && b.status === "confirmed") note(`İşletme saati değiştirdi. Eskisi ${stamp(b.moved_from)} idi; uymuyorsa iptal edebilirsin.`);
    if (b.cancel_until) note(b.can_cancel ? `${stamp(b.cancel_until)} saatine kadar iptal edebilir ya da değiştirebilirsin.` : "İptal ve değişiklik süresi geçti; işletmeyle konuş.");
    if (b.deposit) kids.push(depositBox(b));
    if (b.series && b.can_cancel) {
      const all = el("button", { type: "button", class: "chip", text: "Düzenli randevumu bitir" });
      all.addEventListener("click", async () => {
        if (!all.dataset.sure) { all.dataset.sure = "1"; all.textContent = "Eminim, kalanların hepsini iptal et"; return; }
        all.disabled = true;
        try { await api("POST", `/v1/bookings/${encodeURIComponent(b.id)}/cancel?series=true`, {}); done(); } catch (e) { all.disabled = false; slot.replaceChildren(say(e.message, "err")); }
      });
      acts.append(all);
    }
    if (b.meet_url && /^https:\/\//.test(b.meet_url)) acts.append(el("a", { class: "chip", href: b.meet_url, target: "_blank", rel: "noopener noreferrer", text: "Görüşmeye katıl" }));
    if (b.can_move) acts.append(el("button", { type: "button", class: "chip", text: "Saatini değiştir", onclick: () => { slot.childNodes.length ? slot.replaceChildren() : slot.replaceChildren(mover(b, api, done)); } }));
    if (b.status === "confirmed" && b.kind === "slot" && new Date(b.starts_at) > new Date()) {
      const q = new URLSearchParams({ action: "TEMPLATE", text: `${b.services.join(" + ")} · ${b.business || "Randevu"}`, dates: `${zulu(b.starts_at)}/${zulu(b.starts_at, b.minutes)}`,
        ...(b.meet_url ? { location: b.meet_url } : {}) });
      acts.append(el("a", { class: "chip", href: `/v1/bookings/${encodeURIComponent(b.id)}/takvim.ics`, download: "randevu.ics", text: "Takvime ekle" }),
        el("a", { class: "chip", href: "https://calendar.google.com/calendar/render?" + q, target: "_blank", rel: "noopener noreferrer", text: "Google Takvim" }));
    }
    if (acts.childNodes.length) kids.push(acts, slot);
    return kids;
  }

  /* Kapora: hesap yalnız onaylı randevunun müşterisine görünür; "geldi" işaretini parayı alan işletme koyar */
  function depositBox(b) {
    const d = b.deposit, money = `${TL.format(d.amount_try)} TL`;
    if (d.paid || !d.iban) return el("span", { class: "small", text: `Kapora: ${money} · ${d.paid ? "işletme aldı" : "bekleniyor"}` });
    const copy = (text, value) => { const x = el("button", { type: "button", class: "chip", text, onclick: async () => { try { await navigator.clipboard.writeText(value); x.textContent = "Kopyalandı"; } catch (_) { x.textContent = value; } } }); return x; };
    const line = (k, v) => el("div", { class: "cal-line" }, [el("span", { class: "muted small", text: k }), el("span", { text: v })]);
    return el("div", { class: "bk-dep" }, [el("b", { text: `Kapora: ${money}` }), line("Alıcı", d.holder), line("IBAN", d.iban), line("Açıklama", `${whenText(b)} randevu`),
      el("div", { class: "actions" }, [copy("IBAN'ı kopyala", d.iban.replace(/ /g, "")), copy("Açıklamayı kopyala", `${whenText(b)} randevu`)]),
      el("span", { class: "muted small", text: "Para doğrudan işletmenin hesabına gider; site parayı tutmaz. Bankanın gösterdiği alıcı adı buradakiyle aynı değilse gönderme, işletmeyi ara. İadesini işletmeyle konuşursun." })]);
  }

  function mover(b, api, done) {
    const days = el("div", { class: "chips days" }), slots = el("div", { class: "slots" }), msg = el("div", { class: "say", "aria-live": "polite" });
    let day = null, time = null;
    const send = el("button", { type: "button", class: "btn primary", text: "Bu saati iste", disabled: true });
    const load = async () => {
      time = null; send.disabled = true;
      try {
        const r = await api("GET", `/v1/bookings/${encodeURIComponent(b.id)}/slots?` + new URLSearchParams({ ...(day ? { day } : {}), ...(b.resource_key ? { resource: b.resource_key } : {}) }));
        day = r.date;
        days.replaceChildren(...r.days.map((d) => el("button", { type: "button", class: "chip" + (d.date === day ? " on" : ""), text: d.label, disabled: !d.free, onclick: () => { day = d.date; load(); } })));
        slots.replaceChildren(...r.slots.map((t) => { const now = day === dayOf(b) && t.time === timeOf(b);
          const x = el("button", { type: "button", class: "slot", text: t.time, disabled: !t.free || now, title: now ? "Şimdiki saatin" : "", onclick: () => {
            time = t.time; send.disabled = false; for (const o of slots.children) o.classList.toggle("on", o === x); } });
          return x; }));
        if (!r.slots.length) slots.replaceChildren(el("p", { class: "muted small", text: "Yakın günlerde boş saat yok." }));
      } catch (e) { slots.replaceChildren(say(e.message, "err")); }
    };
    send.addEventListener("click", run(send, msg, async () => {
      const r = await api("POST", `/v1/bookings/${encodeURIComponent(b.id)}/move`, { day, time, ...(b.resource_key ? { resource: b.resource_key } : {}) });
      msg.replaceChildren(say(r.asked ? "İsteğin iletildi. İşletme onaylayana kadar eski randevun durur." : "Randevunun saati değişti."));
      setTimeout(done, 1200);
    }));
    load();
    return el("div", { class: "cal-move" }, [el("span", { class: "help", text: "Yeni gün ve saati seç." }), days, slots, msg, el("div", { class: "actions" }, [send])]);
  }

  /* İşletmenin istek satırında: cevaplar, saat değişikliği, nereden geldiği */
  function extras(b) {
    const c = b.contact || {}, out = [];
    if (b.moves_at) out.push(el("span", { class: "small", text: `Saat değişikliği istiyor. Şimdiki saati ${stamp(b.moves_at)}; onaylarsan o saat boşa çıkar.` }));
    if (b.moved_from) out.push(el("span", { class: "muted small", text: `Önceki saati ${stamp(b.moved_from)}` }));
    if (b.series) out.push(el("span", { class: "muted small", text: "Düzenli randevu: birlikte alınanlardan biri" }));
    if (b.deposit) out.push(el("span", { class: "small", text: `Kapora ${TL.format(b.deposit.amount_try)} TL · ${b.deposit.paid ? "geldi" : "bekleniyor"}` }));
    for (const a of c.answers || []) out.push(el("span", { class: "muted small", text: `${a.q} ${a.a}` }));
    if (b.manual || b.auto) out.push(el("span", { class: "muted small", text: b.manual ? "Elle yazdın" : "Kendiliğinden onaylandı" }));
    return out;
  }

  /* ---------- İşletmenin randevu ayarlarının eklenenleri (105) ----------
   * o: { names(): randevuyla verilen hizmetler, svc(ad): kalemin kaydı, open, close } */
  const HALF = Array.from({ length: 48 }, (_, i) => hhmm(i * 30));
  const half = (label, value) => { const x = el("select", { "aria-label": label }, [...new Set([...HALF, value])].sort().map((t) => el("option", { value: t, text: t }))); x.value = value; return x; };
  const intOf = (v) => (v === "" ? null : Math.max(0, Math.round(Number(v))));
  const dayPick = (days, done) => chips(DAYS.map((l, i) => ({ id: i + 1, label: l })), true, days || [], null, done);
  function setup(s, o) {
    const nodes = [];
    const more = (title, help, kids, open) => { const d = el("details", { class: "bk-more", open: !!open }, [el("summary", { text: title }), el("span", { class: "help", text: help }), el("div", { class: "cal-f" }, kids)]); nodes.push(d); return d; };
    /* Satır satır eklenen ayar: her satırda × ile çıkar, altta "+ …" */
    const rows = (list, max, add, blank, row) => {
      const box = el("div");
      const btn = el("button", { type: "button", class: "chip", text: add, onclick: () => { list.push(blank()); paint(); const i = box.lastChild.querySelector("input, select"); if (i) i.focus(); } });
      const paint = () => { box.replaceChildren(...list.map((x, i) => el("div", { class: "bk-q" }, row(x, el("button", { type: "button", class: "chip esc", text: "×", "aria-label": "Çıkar", onclick: () => { list.splice(i, 1); paint(); } })))));
        btn.hidden = list.length >= max; };
      paint();
      return { kids: [box, btn], paint };
    };
    const input = (attrs, value, set) => { const i = el("input", attrs); if (value != null) i.value = String(value); i.addEventListener("input", () => set(i.value)); return i; };

    const gap = chips([[0, "Yok"], [5, "5 dk"], [10, "10 dk"], [15, "15 dk"], [30, "30 dk"], [60, "1 saat"]].map(([id, label]) => ({ id, label })), false, s.gap || 0, null, null, true);
    const rep = chips([[0, "Kapalı"], [4, "En çok 4"], [8, "En çok 8"], [12, "En çok 12"]].map(([id, label]) => ({ id, label })), false, s.repeat_max || 0, null, null, true);
    const wait = el("input", { type: "checkbox" }); wait.checked = !!s.waitlist;
    const base = [el("span", { class: "help", text: "İki randevu arasında hazırlık için ne kadar boşluk kalsın?" }), gap.node,
      el("span", { class: "help", text: "Müşteri her hafta aynı saate birden çok randevuyu birlikte isteyebilsin mi?" }), rep.node,
      el("label", { class: "check small" }, [wait, document.createTextNode(" Dolu güne bekleme listesi olsun. Sıraya giren kişiyi takviminde görürsün.")])];

    // Ek hizmetler: randevuya eklenen küçük iş; hangi hizmetlerle alınacağı seçilebilir
    const ex = (s.extras || []).map((x) => ({ ...x, only: [...(x.only || [])] }));
    const exRows = rows(ex, 12, "+ Ek hizmet ekle", () => ({ name: "", price_try: null, minutes: 0, only: [] }), (x, off) => {
      const names = o.names();
      x.only = x.only.filter((n) => names.includes(n));
      const min = el("select", { "aria-label": "Ek süre" }, [0, 5, 10, 15, 20, 30, 45, 60, 90, 120].map((m) => el("option", { value: m, text: m ? `+${m} dk` : "Süre eklemez" }))); min.value = String(x.minutes || 0);
      min.addEventListener("change", () => { x.minutes = Number(min.value); });
      const only = names.length > 1 ? chips(names.map((n) => ({ id: n, label: n })), true, x.only, null, () => { x.only = only.get(); }) : null;
      return [el("div", { class: "row" }, [input({ type: "text", maxlength: 40, placeholder: "Ad (örn: bakım maskesi)", "aria-label": "Ek hizmetin adı" }, x.name, (v) => { x.name = v.trim().replace(/\s+/g, " "); }), off]),
        el("div", { class: "row" }, [input({ type: "number", min: 0, max: 1000000, step: 1, inputmode: "numeric", class: "pr", placeholder: "TL", "aria-label": "Ek hizmetin fiyatı" }, x.price_try, (v) => { x.price_try = intOf(v); }), min]),
        only ? el("span", { class: "help", text: "Hangi hizmetle alınsın? (seçmezsen hepsiyle)" }) : null, only && only.node];
    });
    const exSec = more("Ek hizmetler (isteğe bağlı)", "Müşteri randevu alırken yanına ekler; süresi ve fiyatı randevuya eklenir. Ücretsizse 0 yaz.", exRows.kids, ex.length);

    // Grup hizmeti ve hizmete özel gün/saat: kalemin kendi kaydında durur
    const grp = el("div");
    const paintGrp = () => grp.replaceChildren(...o.names().map((n) => {
      const x = o.svc(n), own = el("input", { type: "checkbox" }), w = x.when || {};
      own.checked = !!x.when;
      const from = half("Başlangıç", w.from || o.open()), to = half("Bitiş", w.to || o.close());
      // kalemin o anki kaydına yazılır: hizmetler adımında fiyatı değişince kayıt yenilenir, eskisine yazılan kaybolurdu
      const keep = () => { o.svc(n).when = own.checked ? { days: d.get().sort(), from: from.value, to: to.value } : null; box.hidden = !own.checked; };
      const d = dayPick(w.days, () => keep());
      const box = el("div", { class: "cal-f" }, [d.node, el("div", { class: "row" }, [from, el("span", { class: "unit", text: "–" }), to])]);
      for (const i of [own, from, to]) i.addEventListener("change", keep);
      box.hidden = !own.checked;
      return el("div", { class: "bk-q" }, [el("label", { class: "bk-price" }, [input({ type: "number", min: 1, max: 50, step: 1, inputmode: "numeric", placeholder: "1", "aria-label": `${n}: aynı saatte en çok kaç kişi` }, x.seats > 1 ? x.seats : null, (v) => { o.svc(n).seats = intOf(v) || null; }),
        el("span", { text: `kişi · ${n}` })]), el("label", { class: "check small" }, [own, document.createTextNode(" Yalnız bazı gün ve saatlerde")]), box]);
    }));
    const grpSec = more("Grup ve özel saatli hizmetler (isteğe bağlı)", "Aynı saatte birden çok kişi alıyorsan (ders, tur, atölye) kişi sayısını yaz. Müşteri kaç kişi geleceğini seçer, dolana kadar aynı saate yazılırlar.", [grp],
      o.names().some((n) => o.svc(n).seats > 1 || o.svc(n).when));

    const sp = (s.special || []).map((x) => ({ ...x }));
    const spRows = rows(sp, 30, "+ Özel gün ekle", () => ({ date: "", open: o.open(), close: o.close() }), (x, off) => {
      const a = half("Açılış", x.open), b = half("Kapanış", x.close);
      a.addEventListener("change", () => { x.open = a.value; }); b.addEventListener("change", () => { x.close = b.value; });
      return [el("div", { class: "row" }, [input({ type: "date", min: iso(new Date(Date.now() + 3 * 3600e3)), "aria-label": "Özel gün" }, x.date, (v) => { x.date = v; }), off]), el("div", { class: "row" }, [a, el("span", { class: "unit", text: "–" }), b])];
    });
    more("Özel günler (isteğe bağlı)", "O gün saatlerin farklıysa yaz: bayram arifesi, açık olduğun bir pazar. O gün öğle arası uygulanmaz.", spRows.kids, sp.length);

    const rt = (s.rates || []).map((x) => ({ ...x, days: [...(x.days || [])] }));
    const rtRows = rows(rt, 5, "+ Saat aralığı ekle", () => ({ days: [], from: "18:00", to: o.close() > "18:00" ? o.close() : "22:00", percent: 20 }), (x, off) => {
      const a = half("Başlangıç", x.from), b = half("Bitiş", x.to), d = dayPick(x.days, () => { x.days = d.get().sort(); });
      const kind = el("select", { "aria-label": "Fark" }, [el("option", { value: "1", text: "daha pahalı" }), el("option", { value: "-1", text: "daha ucuz" })]); kind.value = x.percent < 0 ? "-1" : "1";
      const n = input({ type: "number", min: 1, max: 200, step: 1, inputmode: "numeric", "aria-label": "Yüzde" }, Math.abs(x.percent), () => keep());
      const keep = () => { x.from = a.value; x.to = b.value; x.percent = (intOf(n.value) || 0) * Number(kind.value); };
      for (const i of [a, b, kind]) i.addEventListener("change", keep);
      return [el("div", { class: "row" }, [a, el("span", { class: "unit", text: "–" }), b, off]), el("div", { class: "row" }, [el("span", { class: "unit", text: "%" }), n, kind]), el("span", { class: "help", text: "Hangi günler? (seçmezsen her gün)" }), d.node];
    });
    more("Saate göre fiyat (isteğe bağlı)", "Yoğun saat daha pahalı, sakin saat daha ucuz olabilir. Müşteri farkı saati seçerken görür.", rtRows.kids, rt.length).classList.add("pr");

    const dep = s.deposit || {}, acc = s.deposit_account || {};
    const depN = el("input", { type: "number", min: 1, max: 100000, step: 1, inputmode: "numeric", placeholder: "Tutar", "aria-label": "Kapora tutarı" }); if (dep.value) depN.value = String(dep.value);
    const iban = el("input", { type: "text", maxlength: 40, placeholder: "TR.. .... .... .... .... .... ..", "aria-label": "IBAN", autocomplete: "off" }); iban.value = (acc.iban || "").replace(/(.{4})(?=.)/g, "$1 ");
    const holder = el("input", { type: "text", maxlength: 80, placeholder: "Hesap sahibi, bankadaki gibi", "aria-label": "Alıcı adı", autocomplete: "off" }); holder.value = acc.holder || "";
    const depBox = el("div", { class: "cal-f" }, [el("div", { class: "row" }, [depN]), field("IBAN", iban), field("Alıcı adı", holder)]);
    const kind = chips([["", "Yok"], ["try", "Sabit tutar (TL)"], ["percent", "Bedelin yüzdesi"]].map(([id, label]) => ({ id, label })), false, dep.kind || "", null, () => paintDep(), true);
    const paintDep = () => { depBox.hidden = !kind.get(); depN.placeholder = kind.get() === "percent" ? "% kaç?" : "Kaç TL?"; };
    paintDep();
    more("Kapora (isteğe bağlı)", "Para doğrudan senin hesabına gelir; site parayı tutmaz ve ödemeyi görmez. IBAN'ın sayfanda görünmez, yalnız randevusunu onayladığın müşteri görür. Gelince takvimde işaretlersin.", [kind.node, depBox], dep.kind).classList.add("pr");

    // bölüm açılınca hizmet adları tazelenir; kişi içine yazmaya başladıysa alan elinden alınmaz
    const fresh = (sec, paint) => sec.addEventListener("toggle", () => { if (!sec.querySelector(".cal-f").contains(document.activeElement)) paint(); });
    fresh(exSec, exRows.paint); fresh(grpSec, paintGrp); paintGrp();
    return { base, nodes, paint: () => { exRows.paint(); paintGrp(); },
      get: (noPrice) => ({ gap: gap.get(), repeat_max: rep.get(), waitlist: wait.checked,
        extras: ex.filter((x) => x.name).map((x) => ({ name: x.name, minutes: x.minutes || 0, only: x.only, ...(x.price_try != null && !noPrice ? { price_try: x.price_try } : {}) })),
        special: sp.filter((x) => x.date), rates: noPrice ? [] : rt.filter((x) => x.percent),
        ...(kind.get() && !noPrice ? { deposit: { kind: kind.get(), value: intOf(depN.value) || 0 } } : {}),
        ...(iban.value.trim() && !noPrice ? { deposit_account: { iban: iban.value.trim(), holder: holder.value.trim() } } : {}) }) };
  }

  /* ---------- Bekleme listesi ---------- */
  const waitText = (w) => [w.label, w.services.join(" + "), w.resource, w.party > 1 ? `${w.party} kişi` : ""].filter(Boolean).join(" · ");
  const waitTag = (w) => el("span", { class: "tag" + (w.open ? " shared" : ""), text: w.open ? "Yer açıldı" : "Dolu" });
  function waitOff(w, api, done, text) {
    const x = el("button", { type: "button", class: "chip esc", text, onclick: async () => { x.disabled = true; try { await api("DELETE", "/v1/waits/" + encodeURIComponent(w.id)); done(); } catch (e) { x.disabled = false; x.after(say(e.message, "err")); } } });
    return x;
  }
  /* Müşteri: beklediği günler */
  function waits(list, api, done) {
    if (!(list || []).length) return null;
    return section("Beklediğin günler", [...list.map((w) => el("div", { class: "plink" }, [el("span", { text: w.business || "İşletme" }), el("span", { class: "muted small", text: waitText(w) }), el("div", {}, [waitTag(w)]),
      el("div", { class: "actions" }, [w.open ? el("a", { class: "btn primary", href: "/is/" + encodeURIComponent(w.listing_id), text: "Randevu al" }) : null, waitOff(w, api, done, "Sıradan çık")])])),
    el("p", { class: "muted small", text: "Sırada olmak saati senin için tutmaz; yer açılınca ilk alanındır." })]);
  }

  window.N3Calendar = { open, mine, extras, setup, waits };
})();
