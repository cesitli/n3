/* Esnafın teklif sayfası: /q/{token} tarayıcıda açılınca. Token adresin kendisindedir. */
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
    log.replaceChildren(render(data.card, { onAction: submit }));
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
