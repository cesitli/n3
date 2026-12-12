/* N3 sohbet sayfası: misafir oturumu → mesaj → kart → onay → kişi seçimi → wa.me → teklifler. */
(function () {
  "use strict";
  const { render, el } = window.N3Cards;
  const NOTICE_VERSION = "v1";
  const KEY_NOTICE = "n3_notice", KEY_INTENT = "n3_last_intent";
  const $ = (id) => document.getElementById(id);
  const log = $("log");
  // Soru aşamasındaki talep: kullanıcı kart yerine yazarsa mesaj bu talebe ek bilgi olarak gider.
  let active = null; // { intentId, node }

  const STARTERS = ["Mutfak musluğum damlatıyor", "Evimi boyatmak istiyorum", "Klimam soğutmuyor", "Ev taşıyacağım"];

  function store(k, v) { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch (_) {} }
  function read(k) { try { return localStorage.getItem(k); } catch (_) { return null; } }

  function add(node) { log.append(node); node.scrollIntoView({ behavior: "smooth", block: "start" }); return node; }
  const bubble = (cls, text) => add(el("div", { class: "bubble " + cls, text }));

  function errorText(status, body) {
    if (body && typeof body.detail === "string") return body.detail;
    if (status === 429) return "Çok hızlı gidiyoruz. Biraz bekleyip tekrar deneyin.";
    if (status === 422) return "Gönderilen bilgi kabul edilmedi. Seçimlerinizi kontrol edin.";
    return "Bir sorun oluştu. Biraz sonra tekrar deneyin.";
  }

  async function startGuest() {
    const r = await fetch("/v1/session/guest", {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ privacy_notice_ack: true, notice_version: NOTICE_VERSION }),
    });
    if (!r.ok) throw new Error(errorText(r.status, await r.json().catch(() => null)));
  }

  /* Oturum yoksa (401) ve aydınlatma metni okunduysa yeni misafir oturumu açıp bir kez tekrar dener. */
  async function api(method, path, body, retried) {
    const r = await fetch(path, {
      method, credentials: "same-origin", headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    if (r.status === 401 && !retried && read(KEY_NOTICE) === NOTICE_VERSION) {
      await startGuest();
      return api(method, path, body, true);
    }
    const data = await r.json().catch(() => null);
    if (!r.ok) {
      if (r.status === 401) showNotice();
      throw new Error(errorText(r.status, data));
    }
    return data;
  }

  function showCard(card, opts) {
    return add(render(card, Object.assign({ onAction }, opts)));
  }

  function retire(node) {
    if (!node || node.classList.contains("done")) return;
    node.classList.add("done");
    for (const n of node.querySelectorAll("input,select,textarea,button")) n.disabled = true;
  }

  /* Sunucu yanıtı: önce asistanın kısa cevabı, sonra (varsa) kart ve öneriler. */
  function showTurn(r) {
    if (r.notice) bubble("sys", r.notice);
    if (r.reply) bubble("sys", r.reply);
    if (Array.isArray(r.suggestions) && r.suggestions.length) {
      add(el("div", { class: "chips inline" }, r.suggestions.slice(0, 4).map((t) =>
        el("button", { type: "button", class: "chip", text: t, onclick: () => send(t) }))));
    }
    if (!r.card) return;
    if (active && active.node) retire(active.node);
    const node = showCard(r.card);
    const src = r.card.provenance && r.card.provenance.source;
    active = (src === "model" || src === "fallback") ? { intentId: r.card.intent_id, node } : null;
  }

  async function onAction(card, action, answers, contacts) {
    if (contacts) return pickProviders(card.intent_id, contacts);
    const wait = bubble("sys typing", "…");
    try {
      const r = await api("POST", "/v1/cards/answer", { card_id: card.card_id, answers, action: action.kind });
      wait.remove();
      if (active && active.intentId === card.intent_id) active.node = null; // bu kart zaten cevaplandı
      showTurn(r);
    } catch (e) {
      wait.remove();
      throw e;
    }
  }

  async function pickProviders(intentId, contacts) {
    const r = await api("POST", `/v1/intents/${encodeURIComponent(intentId)}/providers`, { contacts });
    const items = (r.links || []).filter((l) => typeof l.wa_link === "string" && l.wa_link.startsWith("https://wa.me/"));
    add(el("div", { class: "card" }, [
      el("h3", { text: "Bağlantılar hazır" }),
      el("p", { class: "sub", text: "Her kişi için WhatsApp düğmesine basın. Mesajı siz gönderirsiniz; biz kimseye otomatik mesaj atmayız." }),
      el("div", { class: "links" }, items.map((l) => el("a", {
        class: "btn wa", href: l.wa_link, target: "_blank", rel: "noopener noreferrer", text: `${l.name} · WhatsApp'ta gönder`,
      }))),
      el("div", { class: "info" }, [el("b", { text: "Sonra" }),
        el("span", { text: "Esnaf teklif verince burada görürsünüz. Ara ara \"Teklifleri gör\" düğmesine basın." })]),
      el("div", { class: "actions" }, [quotesButton(intentId)]),
    ]));
  }

  function quotesButton(intentId) {
    return el("button", { type: "button", class: "btn primary", text: "Teklifleri gör", onclick: () => showQuotes(intentId) });
  }

  async function showQuotes(intentId) {
    const wait = bubble("sys typing", "Teklifler getiriliyor…");
    try {
      const r = await api("GET", `/v1/intents/${encodeURIComponent(intentId)}/quotes`);
      wait.remove();
      const node = showCard(r.card, { hideActions: true });
      node.append(el("div", { class: "actions" }, [el("button", {
        type: "button", class: "btn", text: "Yenile", onclick: () => { node.remove(); showQuotes(intentId); } })]));
    } catch (e) {
      wait.remove();
      bubble("err", e.message);
    }
  }

  async function send(text) {
    text = text.trim();
    if (!text) return;
    bubble("me", text);
    const wait = bubble("sys typing", "Yazıyor…");
    $("chat-send").disabled = true;
    try {
      const body = { message: text };
      if (active && active.intentId) body.intent_id = active.intentId;
      const r = await api("POST", "/v1/chat", body);
      wait.remove();
      if (r.intent_id) store(KEY_INTENT, r.intent_id);
      showTurn(r);
      paintStarters();
    } catch (e) {
      wait.remove();
      bubble("err", e.message);
    } finally {
      $("chat-send").disabled = false;
    }
  }

  function paintStarters() {
    const box = $("starters");
    box.replaceChildren(...STARTERS.map((s) => el("button", { type: "button", class: "chip", text: s, onclick: () => send(s) })));
    const last = read(KEY_INTENT);
    if (last) box.append(el("button", { type: "button", class: "chip esc", text: "Son talebimin teklifleri", onclick: () => showQuotes(last) }));
  }

  function welcome() {
    log.replaceChildren();
    active = null;
    bubble("sys", "Merhaba! Size nasıl yardımcı olabilirim? Derdinizi tek cümleyle yazın; gerisini birkaç dokunuşla birlikte hallederiz.");
  }

  function showNotice() {
    $("notice").hidden = false;
    $("composer").hidden = true;
  }

  function ready() {
    $("notice").hidden = true;
    $("composer").hidden = false;
    paintStarters();
    $("chat-input").focus();
  }

  $("notice-ok").addEventListener("change", (e) => { $("notice-go").disabled = !e.target.checked; });
  $("notice-go").addEventListener("click", async () => {
    $("notice-go").disabled = true;
    try {
      await startGuest();
      store(KEY_NOTICE, NOTICE_VERSION);
      ready();
    } catch (e) {
      bubble("err", e.message);
      $("notice-go").disabled = false;
    }
  });
  $("chat-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const v = $("chat-input").value;
    $("chat-input").value = "";
    send(v);
  });
  $("new-chat").addEventListener("click", welcome);

  welcome();
  if (read(KEY_NOTICE) === NOTICE_VERSION) ready(); else showNotice();
})();
