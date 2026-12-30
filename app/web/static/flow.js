/* İşlem penceresi: bir işin sohbetinden başlayan başka işlem, sohbetten çıkmadan açılır pencerede ilerler.
 *
 * Pencerenin içi aynı kaynaktan aynı sayfadır (/is/<id>?pencere=1): kartlar, onaylar, aşamalar tek kodla çalışır.
 * Üstteki sayfa pencereyi, aşama göstergesini ve adresi (?islem=<id>) yönetir; pencere durumunu iletiyle bildirir.
 * İletiler yalnız aynı kaynaktan ve yalnız açık pencereden kabul edilir. İç içe pencere yoktur: pencerede başlayan
 * işlem üstteki sayfaya bildirilir, aynı pencerede öne gelir, geri düğmesiyle öncekine dönülür. */
(function () {
  "use strict";
  const { el } = window.N3Cards;
  const UUID = /^[0-9a-fA-F-]{36}$/;
  const query = new URLSearchParams(location.search);
  const embed = window.parent !== window && query.get("pencere") === "1";
  const from = UUID.test(query.get("ust") || "") ? query.get("ust") : null;   // yeni işlemi başlatan iş

  const send = (win, msg) => { if (win) win.postMessage({ n3: "flow", ...msg }, location.origin); };
  const listen = (source, on) => window.addEventListener("message", (ev) => {
    if (ev.origin !== location.origin || !ev.data || ev.data.n3 !== "flow" || !source(ev.source)) return;
    on(ev.data, ev.source);
  });

  /* ---------- Pencerenin içi ---------- */
  const tell = (type, data) => { if (embed) send(window.parent, { type, ...data }); };
  let inside = {};
  if (embed) {
    document.body.classList.add("pencere");
    listen((s) => s === window.parent, (m) => { if (Object.hasOwn(inside, m.type)) inside[m.type](m); });
  }

  /* ---------- Pencereyi açan sayfa ---------- */
  let opt = {};
  let wrap = null, ui = null, opener = null;
  let stack = [];         // [{ frame, id, info }]; sondaki öndedir
  let pushed = false;     // adres geçmişine bu pencere için kayıt eklendi mi
  let silent = 0;         // pencereyi kapatırken bizim çağırdığımız "geri" (sayfa yeniden kurulmaz)

  const top = () => stack[stack.length - 1];
  function address(value) {
    const u = new URL(location.href);
    if (value) u.searchParams.set("islem", value); else u.searchParams.delete("islem");
    return u.pathname + u.search + u.hash;
  }

  function build() {
    const icon = (label, text, onclick) => el("button", { type: "button", class: "icon-btn", "aria-label": label, title: label, text, onclick });
    ui = {
      back: icon("Önceki işleme dön", "‹", back),
      title: el("b", { class: "flow-t" }),
      pill: el("span", { class: "flow-pill" }),
      info: el("button", { type: "button", class: "link-btn", text: "Ayrıntılar", onclick: () => send(top().frame.contentWindow, { type: "info" }) }),
      full: el("button", { type: "button", class: "link-btn", text: "Tam sayfa", onclick: () => { const { id, talep } = top(); drop(); opt.go("/is/" + id + (talep ? "?talep=" + talep : "")); } }),
      steps: el("div", { class: "flow-steps" }),
      body: el("div", { class: "flow-body" }),
    };
    const box = el("section", { class: "flow-box", role: "dialog", "aria-modal": "true", "aria-label": "İşlem penceresi" }, [
      el("header", { class: "flow-head" }, [
        el("div", { class: "flow-bar" }, [ui.back, ui.title, ui.pill, ui.info, ui.full, icon("Pencereyi kapat", "×", () => close())]),
        ui.steps]),
      ui.body]);
    ui.box = box;
    // Arka plana dokunmak kapatmaz: yarım kalan seçim yanlış dokunuşla kaybolmasın
    wrap = el("div", { class: "flow-wrap" }, [box]);
    document.body.append(wrap);
    document.body.classList.add("flow-on");
    for (const n of document.querySelectorAll("body > .shell, body > .top")) n.inert = true;
  }

  function paint() {
    const t = top();
    if (!t) return;
    for (const x of stack) x.frame.hidden = x !== t;
    const d = t.info || {};
    ui.back.hidden = stack.length < 2;
    ui.title.textContent = d.title || (t.id ? "İşlem açılıyor…" : "Yeni işlem");
    ui.box.setAttribute("aria-label", "İşlem penceresi: " + ui.title.textContent);
    ui.pill.replaceChildren(...[d.intent_id && opt.pill ? opt.pill(d) : null].filter(Boolean));
    ui.info.hidden = ui.full.hidden = !d.intent_id;
    const steps = d.plan || [];
    const open = !!ui.steps.querySelector("details[open]");
    ui.steps.replaceChildren(...(steps.length && !d.closed ? [stages(steps, open)] : []));
  }

  /* Aşama göstergesi: her adım bir dilim; dokununca adımların adları açılır */
  function stages(steps, open) {
    const now = steps.findIndex((s) => s.status === "now");
    const done = steps.filter((s) => s.status === "done").length;
    const at = now >= 0 ? now + 1 : done;
    const box = el("details", { class: "flow-stage" }, [
      el("summary", {}, [
        el("span", { class: "flow-segs", "aria-hidden": "true" }, steps.map((s) => el("i", { class: "s-" + s.status }))),
        el("span", { class: "flow-now" }, [el("b", { text: `Aşama ${at}/${steps.length}` }),
          el("span", { text: now >= 0 ? steps[now].label : done === steps.length ? "Tamamlandı" : "" })])]),
      el("ol", { class: "plan" }, steps.map((s) => el("li", { class: "step s-" + s.status }, [
        el("span", { class: "dot", "aria-hidden": "true" }), el("span", { class: "lbl", text: s.label }),
        el("span", { class: "sr", text: " (" + ({ done: "tamamlandı", now: "şimdi", next: "sırada" }[s.status] || s.status) + ")" })]))),
    ]);
    box.open = open;
    return box;
  }

  /* id: süren iş ya da yayındaki kayıt (talep: kayda hangi iş için bakılıyor); null: yeni işlem (parent: onu başlatan iş). Her işlem kendi çerçevesinde açılır, böylece
     tarayıcı geçmişine çerçeve adımı eklenmez ve öncekine dönünce kaldığı yerde durur. */
  function open(id, o = {}) {
    if (embed) return tell("open", { id, parent: o.parent || null, talep: o.talep || null });
    if (id && !UUID.test(id)) return;
    const talep = id && UUID.test(o.talep || "") ? o.talep : null;
    const seen = id ? stack.findIndex((x) => x.id === id) : -1;
    if (!wrap) {
      opener = document.activeElement;
      build();
      pushed = o.push !== false;
      if (pushed) history.pushState(null, "", address(id || "yeni"));
    } else history.replaceState(null, "", address(id || "yeni"));
    if (seen >= 0) {   // zaten açık: üstündekiler kapanır, o öne gelir
      for (const x of stack.splice(seen + 1)) x.frame.remove();
      send(top().frame.contentWindow, { type: "kids" });
    } else {
      const q = new URLSearchParams({ pencere: "1", ...(!id && o.parent ? { ust: o.parent } : {}), ...(talep ? { talep } : {}) });
      const frame = el("iframe", { class: "flow-frame", title: "İşlem", src: (id ? "/is/" + id : "/") + "?" + q });
      ui.body.append(frame);
      stack.push({ frame, id, talep, info: null });
      frame.addEventListener("load", () => { if (top() && top().frame === frame) frame.focus(); });
    }
    paint();
  }

  function back() {
    if (stack.length < 2) return;
    stack.pop().frame.remove();
    history.replaceState(null, "", address(top().id || "yeni"));
    send(top().frame.contentWindow, { type: "kids" });
    paint();
    top().frame.focus();
  }

  function clear() {
    if (!wrap) return false;
    wrap.remove();
    wrap = ui = null; stack = [];
    document.body.classList.remove("flow-on");
    for (const n of document.querySelectorAll("body > .shell, body > .top")) n.inert = false;
    if (opener && opener.isConnected) opener.focus({ preventScroll: true });
    opener = null;
    return true;
  }
  /* Başka sayfaya geçerken: pencere kapanır, adresteki işaret silinir */
  function drop() { if (clear()) history.replaceState(null, "", address(null)); }
  function close(said) {
    if (!wrap) return;
    const viaHistory = pushed;
    clear();
    if (viaHistory) { silent++; history.back(); } else history.replaceState(null, "", address(null));
    opt.closed(said);
  }

  if (!embed) {
    listen((s) => stack.some((x) => x.frame.contentWindow === s), (m, source) => {
      const x = stack.find((y) => y.frame.contentWindow === source);
      if (m.type === "state") {
        x.id = m.job.intent_id; x.info = m.job;
        if (x === top()) { history.replaceState(null, "", address(x.id)); paint(); }
        return;
      }
      if (m.type === "done") {   // iş sonuçla kapandı: aşamalar biter, sonuç rozeti kalır
        if (x.info) x.info = { ...x.info, plan: [], closed: true, result: { label: String(m.label || "Sonuçlandı"), matched: true } };
        return paint();
      }
      if (x !== top()) return;
      if (m.type === "open") open(m.id || null, { parent: m.parent, talep: m.talep });
      else if (m.type === "close") { if (stack.length > 1) back(); else close(typeof m.say === "string" ? m.say : ""); }
      else if (m.type === "go" && typeof m.href === "string" && /^(\/(?!\/)|https:\/\/wa\.me\/)/.test(m.href)) { drop(); location.href = m.href; }
      else if (m.type === "reload") location.reload();   // adresteki ?islem ile pencere yeniden açılır
    });
    document.addEventListener("keydown", (ev) => { if (ev.key === "Escape" && wrap && !document.querySelector(".pv-wrap:not(.gw)")) close(); });
  }

  window.N3Flow = {
    embed, from, tell, open, drop,
    inside: (handlers) => { inside = handlers; },
    init: (o) => { opt = o; },
    isOpen: () => !!wrap,
    openId: () => (wrap && top() && top().id) || null,
    /* Adreste açık işlem varsa (yenileme, paylaşılan adres) pencere geri gelir */
    fromAddress: (parent) => {
      const v = new URLSearchParams(location.search).get("islem");
      if (embed || wrap || !v || (v !== "yeni" && !UUID.test(v)) || v === parent) return;
      open(v === "yeni" ? null : v, { push: false, parent });
    },
    /* Tarayıcının geri tuşu: true ise sayfa olduğu gibi kalır, yalnız pencere kapandı */
    popped: () => {
      if (silent) { silent--; return true; }
      if (!wrap || new URLSearchParams(location.search).has("islem")) return false;
      clear(); opt.closed("");
      return true;
    },
  };
})();
