/* Esnafın sayfası: /q/{token} tarayıcıda açılınca. Token adresin kendisindedir.
   Bağlantı bir iş sohbeti açıyorsa (038) sayfa sohbettir: teklif kartı, adımlar ve mesajlar aynı akışta. */
(function () {
  "use strict";
  const { render, el } = window.N3Cards;
  const log = document.getElementById("log");
  const path = location.pathname;

  function msg(cls, text) { log.replaceChildren(el("div", { class: "bubble " + cls, text })); }

  async function load() {
    let r;
    try {
      r = await fetch(path, { headers: { Accept: "application/json" }, credentials: "omit", cache: "no-store" });
    } catch (_) { return msg("err", "Bağlantı kurulamadı. Biraz sonra tekrar deneyin."); }
    const data = await r.json().catch(() => null);
    if (!r.ok) return msg("err", (data && typeof data.detail === "string") ? data.detail : "Bağlantı geçersiz veya süresi dolmuş.");
    if (data.room && window.N3Room) return window.N3Room.mount(log, { side: "provider", base: path, initial: data });
    if (data.match) return showMatch(data.match);
    log.replaceChildren(render(data.card, { onAction: submit }));
  }

  /* Eşleşme bağlantısı (035): müşteri bu teklifle devam etmek istiyor. Adımlar sırayla; sıradaki adım
     senin onayını bekliyorsa onaylarsın. İlk adımı onaylamadan önce reddedebilirsin. */
  function showMatch(m) {
    const q = m.quote || {};
    const head = [el("h3", { text: m.title || "Teklifinle devam ediliyor" })];
    if (m.shared_text) head.push(el("p", { class: "sub", text: m.shared_text }));
    if (q.price != null) head.push(el("p", { text: "Teklifin: " + Number(q.price).toLocaleString("tr-TR") + " TL" }));
    if (m.closed) {
      log.replaceChildren(el("div", { class: "card" }, [...head,
        el("div", { class: "bubble sys", text: "İş iki tarafın onayıyla tamamlandı. Teşekkürler." })]));
      return;
    }
    const cur = (m.steps || []).find((s) => s.id === m.current);
    const mine = cur && (cur.confirm === "counterpart" || cur.confirm === "both") && !cur.provider;
    const list = el("ol", { class: "msteps" }, (m.steps || []).map((s) => {
      const wait = [];
      if (!s.done && (s.confirm === "counterpart" || s.confirm === "both") && !s.provider) wait.push("sen");
      if (!s.done && (s.confirm === "self" || s.confirm === "both") && !s.requester) wait.push("müşteri");
      return el("li", { class: s.done ? "done" : (s.id === m.current ? "now" : "next") }, [
        el("b", { text: s.label }),
        el("span", { class: "muted small", text: s.done ? "tamam" : (wait.length ? "onay: " + wait.join(", ") : "") })]);
    }));
    const err = el("div", { class: "bubble err", hidden: true });
    const acts = el("div", { class: "actions" });
    const send = async (decision, btn) => {
      for (const b of acts.querySelectorAll("button")) b.disabled = true;
      err.hidden = true;
      try {
        const r = await fetch(path + "/step", {
          method: "POST", credentials: "omit", cache: "no-store",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ step: cur.id, decision }),
        });
        const data = await r.json().catch(() => null);
        if (!r.ok) throw new Error((data && typeof data.detail === "string") ? data.detail : "İşlem yapılamadı.");
        if (data.room && window.N3Room) return window.N3Room.mount(log, { side: "provider", base: path, initial: data });
    if (data.match) return showMatch(data.match);
        log.replaceChildren(el("div", { class: "bubble sys", text: data.message || "İletildi." }));
      } catch (e) {
        err.textContent = e.message; err.hidden = false;
        for (const b of acts.querySelectorAll("button")) b.disabled = false;
      }
    };
    if (mine) acts.append(el("button", { type: "button", class: "btn primary", text: "Onaylıyorum: " + cur.label,
      onclick: (ev) => send("confirm", ev.target) }));
    if (m.can_decline) acts.append(el("button", { type: "button", class: "btn", text: "Bu işi alamıyorum",
      onclick: (ev) => send("decline", ev.target) }));
    const note = mine ? "Sıradaki adım senin onayını bekliyor."
      : "Sıradaki adım müşterinin onayını bekliyor. Bu sayfayı daha sonra yeniden açabilirsin.";
    log.replaceChildren(el("div", { class: "card" }, [...head,
      el("p", { class: "sub", text: "Müşteri teklifinle devam etmek istiyor. Adımlar iki tarafın onayıyla ilerler; son adım tamamlanınca iş kapanır." }),
      list, el("p", { class: "muted small", text: note }), err, acts]));
  }

  async function submit(card, _action, answers) {
    const r = await fetch(path, {
      method: "POST", credentials: "omit", cache: "no-store",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ card_id: card.card_id, answers }),
    });
    const data = await r.json().catch(() => null);
    if (!r.ok) throw new Error((data && typeof data.detail === "string") ? data.detail : "Teklif gönderilemedi.");
    log.append(el("div", { class: "bubble sys", text: data.message || "Teklifiniz iletildi. Teşekkürler." }));
  }

  load();
})();
