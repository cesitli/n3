/* N3 vekil arayüzü.
 * Ana ekran: "Ne halletmemi istersin?" → tek cümle (yazı veya ses) → iş açılır.
 * İş ekranı: yaşayan iş kartı (bilinenler + çekirdeğin kurduğu plan) ve "şimdi" alanı
 * (bekleyen kart, bağlantılar veya teklifler). Kart içeriği her zaman metin olarak basılır. */
(function () {
  "use strict";
  const { render, el } = window.N3Cards;
  const NOTICE_VERSION = "v1";
  const KEY_NOTICE = "n3_notice";
  const POLL_MS = 45000;
  const $ = (id) => document.getElementById(id);

  const STARTERS = ["Evimi boyatmak istiyorum", "Mutfak musluğum damlatıyor", "Klimam soğutmuyor", "Arabamı satmak istiyorum"];

  let current = null; // açık işin kimliği
  let poll = null;

  function store(k, v) { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch (_) {} }
  function read(k) { try { return localStorage.getItem(k); } catch (_) { return null; } }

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
      const e = new Error(errorText(r.status, data));
      e.status = r.status;
      throw e;
    }
    return data;
  }

  const say = (text, cls) => el("div", { class: "bubble " + (cls || "sys"), text });
  const working = (text) => el("div", { class: "bubble sys typing", text: text || "Üzerinde çalışıyorum…" });

  /* ---------- Ses girişi (tarayıcı destekliyorsa) ---------- */
  function voice(button, input, onDone) {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) return;
    button.hidden = false;
    let rec = null;
    const label = button.textContent;
    button.addEventListener("click", () => {
      if (rec) { rec.stop(); return; }
      rec = new SR();
      rec.lang = "tr-TR";
      rec.interimResults = true;
      const before = input.value ? input.value.trim() + " " : "";
      rec.onresult = (ev) => {
        let t = "";
        for (const r of ev.results) t += r[0].transcript;
        input.value = (before + t).slice(0, 1000);
      };
      rec.onend = () => {
        rec = null; button.textContent = label; button.classList.remove("on");
        if (onDone && input.value.trim()) onDone();
      };
      rec.onerror = () => {};
      button.textContent = "Dinliyorum… bitir";
      button.classList.add("on");
      try { rec.start(); } catch (_) { rec = null; button.textContent = label; button.classList.remove("on"); }
    });
  }

  /* ---------- Görünümler ---------- */
  function show(view) {
    $("home").hidden = view !== "home";
    $("job").hidden = view !== "job";
    document.body.classList.toggle("panel-only", view === "panel");
    $("panel").hidden = false;
    $("to-home").hidden = view === "home";
    $("to-panel").hidden = view === "panel";
    if (view !== "job") stopPoll();
    window.scrollTo(0, 0);
  }

  function route() {
    if (read(KEY_NOTICE) !== NOTICE_VERSION) return showNotice();
    const m = /^#is-([0-9a-fA-F-]{36})$/.exec(location.hash);
    if (m) openJob(m[1]);
    else if (location.hash === "#panelim") { show("panel"); loadPanel(); }
    else openHome();
  }

  /* ---------- Panelim: kullanıcının kendi verisi (yalnız kendisi görür) ---------- */
  function section(title, kids) {
    return el("section", { class: "psec" }, [el("h2", { text: title }), ...kids]);
  }

  async function loadPanel() {
    let p;
    try { p = await api("GET", "/v1/me"); } catch (_) { return; }
    const j = p.jobs || {};
    const used = Number(p.usage && p.usage.used) || 0, limit = Number(p.usage && p.usage.limit) || 1;
    const mem = (p.memories || []).map((m) => el("li", { class: "mem" }, [
      el("span", {}, [el("span", { class: "tag" + (m.proposed ? "" : " shared"), text: m.proposed ? m.type + " · öneri" : m.type }),
        document.createTextNode(" " + m.content)]),
      el("button", { type: "button", class: "chip esc", text: "Unut", onclick: async (ev) => {
        ev.target.disabled = true;
        try { await api("DELETE", "/v1/me/memories/" + encodeURIComponent(m.id)); loadPanel(); }
        catch (e) { ev.target.disabled = false; }
      } }),
    ]));
    $("panel").replaceChildren(
      el("div", { class: "phead" }, [el("h1", { text: "Panelim" }),
        el("span", { class: "tag" + (p.verified ? " shared" : ""), text: p.level })]),
      section("Rollerim", [
        ...(p.roles || []).map((r) => el("div", { class: "role" }, [
          el("span", { class: "rhead" }, [
            el("span", { class: "chip" + (r.active ? " on" : ""), text: r.label + (r.active ? " · etkin" : r.proposed ? " · öneri" : "") }),
            r.proposed ? roleButtons(r.key, () => loadPanel()) : null]),
          (r.actions || []).length
            ? el("ul", { class: "acts" }, r.actions.map((a) => el("li", {}, [
                el("span", { text: a.label }),
                el("span", { class: "muted small", text: `${a.count} iş` + (a.open ? ` · ${a.open} açık` : "") })])))
            : el("p", { class: "muted small", text: "Bu rolde henüz bir işin yok." }),
        ])),
        el("p", { class: "muted small", text: "Her rolün bilgisi ayrı tutulur; biri ötekine sen izin vermeden geçmez." }),
      ]),
      section("İşlerim", [
        el("div", { class: "counts four" }, [
          ["Seni bekleyen", j.need_you], ["Sırada", j.queued], ["Teklif bekleyen", j.waiting], ["Gelen teklif", j.quotes],
        ].map(([k, v]) => el("div", {}, [el("b", { text: String(v || 0) }), el("span", { text: k })]))),
        ...(p.recent || []).map((r) => el("a", { class: "plink", href: "#is-" + r.intent_id }, [
          el("span", { text: r.title }), el("span", { class: "muted small", text: r.status })])),
      ]),
      section("Hatırladıklarım", mem.length ? [el("ul", { class: "mems" }, mem)]
        : [el("p", { class: "muted small", text: "Henüz bir şey hatırlamıyorum. Hatırladığım her şey burada görünür; istediğini silebilirsin." })]),
      section("Bugünkü kullanım", [
        bar(Math.round(100 * used / limit)),
        el("p", { class: "muted small", text: `Son 24 saatte ${used} / ${limit} yapay zekâ isteği.` }),
      ]),
    );
  }

  /* ---------- Ana ekran ---------- */
  function paintStarters() {
    $("starters").replaceChildren(...STARTERS.map((s) =>
      el("button", { type: "button", class: "chip", text: s, onclick: () => { $("ask-input").value = s; ask(); } })));
  }

  async function openHome() {
    current = null;
    show("home");
    paintStarters();
    await openHomeLists();
  }

  async function openHomeLists() {
    try {
      const r = await api("GET", "/v1/jobs");
      const jobs = (r && r.jobs) || [];
      $("jobs-box").hidden = !jobs.length;
      $("jobs").replaceChildren(...jobs.map(jobRow));
      loadPanel();
    } catch (_) {
      $("jobs-box").hidden = true;
    }
  }

  function bar(pct) {
    const p = Math.max(0, Math.min(100, Number(pct) || 0));
    return el("div", { class: "bar", role: "progressbar", "aria-valuenow": p, "aria-valuemin": 0, "aria-valuemax": 100 },
      [el("span", { class: "fill w" + Math.round(p / 10) * 10 })]);
  }

  function jobRow(j) {
    return el("a", { class: "jobrow", href: "#is-" + j.intent_id }, [
      el("span", { class: "meta" }, [el("span", { class: "tag", text: j.role || "Kişisel" }),
        j.when ? el("span", { class: "tag when", text: j.when }) : null]),
      el("span", { class: "t", text: j.title }),
      el("span", { class: "s" + (j.quotes ? " hot" : ""), text: j.status }),
      bar(j.progress),
    ]);
  }

  async function ask() {
    const text = $("ask-input").value.trim();
    if (!text) return;
    const box = $("home-say");
    box.replaceChildren(say(text, "me"), working("Anlamaya çalışıyorum…"));
    $("ask-go").disabled = true;
    try {
      const r = await api("POST", "/v1/chat", { message: text });
      $("ask-input").value = "";
      if (r.intent_id) {
        box.replaceChildren();
        pending = r;
        location.hash = "is-" + r.intent_id; // route → openJob
        return;
      }
      if (r.multi) {
        box.replaceChildren(say(text, "me"));
        if (r.reply) box.append(say(r.reply));
        box.append(multiView(r.multi));
        openHomeLists();
        return;
      }
      // Selamlaşma / sohbet: talep açılmaz, yalnız yanıt
      box.replaceChildren(say(text, "me"));
      if (r.notice) box.append(say(r.notice));
      if (r.reply) box.append(say(r.reply));
      if (Array.isArray(r.suggestions) && r.suggestions.length) {
        box.append(el("div", { class: "chips" }, r.suggestions.slice(0, 4).map((t) =>
          el("button", { type: "button", class: "chip", text: t, onclick: () => { $("ask-input").value = t; ask(); } }))));
      }
    } catch (e) {
      box.replaceChildren(say(e.message, "err"));
    } finally {
      $("ask-go").disabled = false;
    }
  }

  /* ---------- Tek mesajda çok iş ---------- */
  function roleButtons(key, onDone) {
    const box = el("span", { class: "rbtns" });
    const go = (accept) => async () => {
      for (const b of box.querySelectorAll("button")) b.disabled = true;
      try {
        await api("POST", "/v1/roles/" + encodeURIComponent(key), { accept });
        box.replaceChildren(el("span", { class: "tag " + (accept ? "shared" : ""), text: accept ? "rol eklendi" : "kaldırıldı" }));
        onDone && onDone(accept);
        openHomeLists();
      } catch (e) { for (const b of box.querySelectorAll("button")) b.disabled = false; }
    };
    box.append(el("button", { type: "button", class: "chip", text: "Bu rol benim", onclick: go(true) }),
      el("button", { type: "button", class: "chip esc", text: "Değil", onclick: go(false) }));
    return box;
  }

  function multiView(m) {
    const wrap = el("div", { class: "multi" });
    const soon = (m.items || []).filter((i) => i.when);
    if (soon.length) wrap.append(el("div", { class: "card soon" }, [el("b", { text: "Önce bunlar" }),
      el("span", { text: soon.slice(0, 4).map((i) => `${i.title} (${i.when})`).join(" · ") })]));
    for (const role of m.roles || []) {
      const items = (m.items || []).filter((i) => i.role === role.key);
      const pend = (m.pending || []).filter((p) => p.role_key === role.key);
      const head = el("div", { class: "rhead" }, [el("h3", { text: role.label })]);
      const card = el("div", { class: "card group" }, [head]);
      if (role.status === "proposed") head.append(roleButtons(role.key, (ok) => { if (!ok) card.classList.add("done"); }));
      for (const it of items) card.append(el("a", { class: "plink", href: "#is-" + it.intent_id }, [
        el("span", { text: it.title }), it.when ? el("span", { class: "muted small", text: it.when }) : null]));
      for (const p of pend) card.append(consentBox(p));
      wrap.append(card);
    }
    const loose = (m.pending || []).filter((p) => !(m.roles || []).some((r) => r.key === p.role_key));
    if (loose.length) wrap.append(el("div", { class: "card group" }, loose.map(consentBox)));
    return wrap;
  }

  /* Hassas parça: kaydedilmedi, modele gitmedi. Açık rıza verilirse iş olarak kaydedilir (Anayasa 8.2):
     aktarım dayanağı varsa (p.ai) yapay zekâyla, yoksa yerel seçeneklerle ilerler. */
  function consentBox(p) {
    const box = el("div", { class: "consent" }, [
      el("b", { text: p.label }),
      el("span", { text: "“" + p.text + "”" }),
      el("span", { class: "small", text: p.ai
        ? "Bu bilgi özel nitelikli olabilir; henüz kaydedilmedi. Açık rıza verirsen bu iş kaydedilir ve sana uygun seçenekleri hazırlamak için yapay zekâ ile işlenir. Yapay zekâ hizmeti yurt dışında olabilir; aktarım KVKK'ya uygun sözleşmeyle yapılır. Kimlik ve iletişim bilgin gönderilmez. İstediğin an işi kapatabilirsin."
        : "Bu bilgi özel nitelikli olabilir; henüz kaydedilmedi. Açık rıza verirsen bu iş kaydedilir ve seçeneklerle (yapay zekâya gönderilmeden) ilerler. İstediğin an işi kapatabilirsin." }),
    ]);
    const acts = el("div", { class: "actions" });
    acts.append(
      el("button", { type: "button", class: "btn", text: "Açık rıza ver", onclick: async () => {
        for (const b of acts.querySelectorAll("button")) b.disabled = true;
        try {
          const r = await api("POST", "/v1/consents", { category: p.category, role: p.role, text: p.text, consent: true });
          box.replaceChildren(el("a", { class: "plink", href: "#is-" + r.intent_id }, [el("span", { text: r.title }),
            el("span", { class: "muted small", text: "rızayla kaydedildi" })]));
          openHomeLists();
        } catch (e) { for (const b of acts.querySelectorAll("button")) b.disabled = false; box.append(say(e.message, "err")); }
      } }),
      el("button", { type: "button", class: "btn", text: "Şimdilik geç", onclick: () => {
        box.replaceChildren(el("span", { class: "muted small", text: "Geçildi. Bu bilgi saklanmadı." }));
      } }),
    );
    box.append(acts);
    return box;
  }

  /* ---------- İş ekranı ---------- */
  let pending = null; // ana ekrandan gelen ilk tur (yanıt + kart)

  async function openJob(id) {
    show("job");
    current = id;
    const first = pending && pending.intent_id === id ? pending : null;
    pending = null;
    $("now").replaceChildren(working());
    await refresh(first);
  }

  /* İş kartını sunucudan yeniden çizer; turn verilirse (yanıt + kart) onu gösterir, yoksa bekleyen kartı. */
  async function refresh(turn) {
    const id = current;
    let d;
    try {
      d = await api("GET", "/v1/jobs/" + encodeURIComponent(id));
    } catch (e) {
      if (id !== current) return;
      $("jobcard").replaceChildren();
      $("now").replaceChildren(say(e.status === 404 ? "Bu iş bulunamadı veya kapanmış." : e.message, "err"),
        el("a", { class: "btn", href: "#", text: "İşlerime dön" }));
      $("add-form").hidden = true;
      return;
    }
    if (id !== current) return;
    paintJobCard(d);
    loadPanel();
    $("add-form").hidden = d.phase !== "collect";
    const now = $("now");
    now.replaceChildren();
    if (turn && turn.notice) now.append(say(turn.notice));
    if (turn && turn.reply) now.append(say(turn.reply));
    const card = (turn && turn.card) || d.card;
    if (!card && d.phase === "collect" && !(turn && turn.reply)) {
      // Çok işli mesajdan doğan iş: ilk soruyu şimdi hazırla
      now.append(working("İlk soruyu hazırlıyorum…"));
      try {
        const r = await api("POST", "/v1/jobs/" + encodeURIComponent(id) + "/next", {});
        if (id === current) return refresh(r);
      } catch (e) { now.replaceChildren(say(e.message, "err")); }
      return;
    }
    if (card) {
      now.append(render(card, { onAction }));
    } else if (d.phase === "awaiting_quotes") {
      now.append(trackPanel(d));
      startPoll(d);
    }
  }

  function paintJobCard(d) {
    const known = (d.known || []).map((k) => el("li", {}, [
      el("span", { class: "k", text: k.label.charAt(0).toLocaleUpperCase("tr") + k.label.slice(1) }),
      el("span", { class: "v" }, [document.createTextNode(k.value),
        k.source === "understood" ? el("span", { class: "tag", text: "anladığım" })
          : k.shared ? el("span", { class: "tag shared", text: "karşı tarafa gider" }) : null]),
    ]));
    const steps = (d.plan || []).map((s) => el("li", { class: "step s-" + s.status }, [
      el("span", { class: "dot", "aria-hidden": "true", text: s.status === "done" ? "✓" : "" }),
      el("span", { text: s.label }),
    ]));
    $("jobcard").replaceChildren(
      el("div", { class: "jc-head" }, [
        el("h1", { class: "jc-title", text: d.title }),
        el("span", { class: "jc-status", text: d.status }),
      ]),
      bar(d.progress),
      known.length ? el("ul", { class: "summary" }, known)
        : el("p", { class: "muted", text: "Söylediklerin burada birikecek." }),
      el("h2", { class: "plan-h", text: "Planım" }),
      el("ol", { class: "plan" }, steps),
      closeButton(d.intent_id),
    );
  }

  /* İki adımlı kapatma: ilk dokunuş sorar, ikincisi kapatır. */
  function closeButton(id) {
    let armed = false;
    const b = el("button", { type: "button", class: "link-btn close", text: "Bu işi kapat", onclick: async () => {
      if (!armed) { armed = true; b.textContent = "Emin misin? Kapatmak için tekrar dokun"; return; }
      b.disabled = true;
      try {
        await api("POST", `/v1/jobs/${encodeURIComponent(id)}/close`, {});
        location.hash = "";
      } catch (e) {
        b.disabled = false;
        $("now").prepend(say(e.message, "err"));
      }
    } });
    return b;
  }

  function trackPanel(d) {
    const box = el("div", { class: "card" }, [
      el("h3", { text: d.quotes ? "Teklifler geliyor" : "Gerisini ben takip ediyorum" }),
      el("p", { class: "sub", text: "Sayfayı kapatabilirsin. Teklif geldikçe bu kart güncellenir." }),
      el("div", { class: "counts" }, [
        el("div", {}, [el("b", { text: String(d.links) }), el("span", { text: "bağlantı hazırlandı" })]),
        el("div", {}, [el("b", { text: String(d.quotes) }), el("span", { text: "teklif geldi" })]),
      ]),
    ]);
    const acts = el("div", { class: "actions" });
    if (d.quotes) acts.append(el("button", { type: "button", class: "btn primary", text: "Teklifleri karşılaştır", onclick: () => showQuotes(d.intent_id) }));
    else acts.append(el("button", { type: "button", class: "btn", text: "Şimdi kontrol et", onclick: () => refresh() }));
    box.append(acts);
    return box;
  }

  async function showQuotes(intentId) {
    const now = $("now");
    now.replaceChildren(working("Teklifler getiriliyor…"));
    try {
      const r = await api("GET", `/v1/intents/${encodeURIComponent(intentId)}/quotes`);
      now.replaceChildren(render(r.card, { hideActions: true }),
        el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: "Yenile", onclick: () => showQuotes(intentId) })]));
    } catch (e) {
      now.replaceChildren(say(e.message, "err"));
    }
  }

  function startPoll(d) {
    stopPoll();
    const seen = d.quotes;
    poll = setInterval(async () => {
      if (document.visibilityState !== "visible" || current !== d.intent_id) return;
      try {
        const n = await api("GET", "/v1/jobs/" + encodeURIComponent(d.intent_id));
        if (n.quotes !== seen) refresh();
      } catch (_) { /* sessizce tekrar dener */ }
    }, POLL_MS);
  }
  function stopPoll() { if (poll) clearInterval(poll); poll = null; }

  async function onAction(card, action, answers, contacts) {
    if (contacts) return pickProviders(card.intent_id, contacts);
    const now = $("now");
    now.append(working());
    try {
      const r = await api("POST", "/v1/cards/answer", { card_id: card.card_id, answers, action: action.kind });
      await refresh(r);
    } catch (e) {
      now.lastChild && now.lastChild.remove();
      throw e;
    }
  }

  async function pickProviders(intentId, contacts) {
    const r = await api("POST", `/v1/intents/${encodeURIComponent(intentId)}/providers`, { contacts });
    const items = (r.links || []).filter((l) => typeof l.wa_link === "string" && l.wa_link.startsWith("https://wa.me/"));
    await refresh();
    $("now").prepend(el("div", { class: "card approve" }, [
      el("h3", { text: "Tek bir onayın lazım" }),
      el("p", { class: "sub", text: "Her kişi için düğmeye bas, mesajı WhatsApp'ta sen gönder. Ben kimseye kendiliğimden mesaj atmam." }),
      el("div", { class: "links" }, items.map((l) => el("a", {
        class: "btn wa", href: l.wa_link, target: "_blank", rel: "noopener noreferrer", text: `${l.name} · WhatsApp'ta gönder`,
      }))),
    ]));
  }

  async function addInfo() {
    const text = $("add-input").value.trim();
    if (!text || !current) return;
    $("add-input").value = "";
    const now = $("now");
    now.prepend(say(text, "me"), working());
    try {
      const r = await api("POST", "/v1/chat", { message: text, intent_id: current });
      if (r.intent_id && r.intent_id !== current) { pending = r; location.hash = "is-" + r.intent_id; return; }
      if (r.card) return refresh(r);
      // Kart değişmedi (konu dışı söz): yanıtı göster, bekleyen kart yerinde kalır
      await refresh();
      if (r.notice) $("now").prepend(say(r.notice));
      if (r.reply) $("now").prepend(say(r.reply));
    } catch (e) {
      now.prepend(say(e.message, "err"));
    }
  }

  /* ---------- Aydınlatma metni ---------- */
  function showNotice() {
    $("notice").hidden = false;
    $("home").hidden = true;
    $("job").hidden = true;
    $("panel").hidden = true;
  }

  $("notice-ok").addEventListener("change", (e) => { $("notice-go").disabled = !e.target.checked; });
  $("notice-go").addEventListener("click", async () => {
    $("notice-go").disabled = true;
    try {
      await startGuest();
      store(KEY_NOTICE, NOTICE_VERSION);
      $("notice").hidden = true;
      route();
    } catch (e) {
      $("notice").append(say(e.message, "err"));
      $("notice-go").disabled = false;
    }
  });
  $("ask-form").addEventListener("submit", (e) => { e.preventDefault(); ask(); });
  $("ask-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); ask(); }
  });
  $("add-form").addEventListener("submit", (e) => { e.preventDefault(); addInfo(); });
  $("to-home").addEventListener("click", () => { location.hash = ""; });
  $("to-panel").addEventListener("click", () => { location.hash = "panelim"; });
  voice($("ask-mic"), $("ask-input"), ask);
  voice($("add-mic"), $("add-input"), addInfo);
  window.addEventListener("hashchange", route);

  route();
})();
