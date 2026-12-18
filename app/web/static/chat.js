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
    // Uygulamanın kendi hataları Türkçedir; "Not Found" gibi çerçeve iletileri kullanıcıya gösterilmez.
    if (body && typeof body.detail === "string" && !/^(Not Found|Method Not Allowed)$/.test(body.detail)) return body.detail;
    if (status === 404 || status === 405) return "Bu adım şu an açılamadı. Sayfayı yenileyip tekrar deneyin.";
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

  /* Adresler yol tabanlı: /is/<id> (iş veya yayındaki kayıt), /panelim, /. Eski #is-<id> adresleri çevrilir. */
  function go(path) {
    if (location.pathname + location.hash !== path) history.pushState(null, "", path);
    route();
  }

  function route() {
    const old = /^#is-([0-9a-fA-F-]{36})$/.exec(location.hash);
    if (old) history.replaceState(null, "", "/is/" + old[1]);
    else if (location.hash === "#panelim") history.replaceState(null, "", "/panelim");
    if (read(KEY_NOTICE) !== NOTICE_VERSION) return showNotice();
    const m = /^\/is\/([0-9a-fA-F-]{36})$/.exec(location.pathname);
    if (m) openJob(m[1]);
    else if (location.pathname === "/panelim") { show("panel"); loadPanel(); }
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
    const memCall = (method, m, body) => async (ev) => {
      ev.target.disabled = true;
      try { await api(method, "/v1/me/memories/" + encodeURIComponent(m.id), body); loadPanel(); }
      catch (e) { ev.target.disabled = false; }
    };
    // Öneri: aynı bilgiyi birkaç işte verdin. Onaylarsan sonraki işlerde tekrar sorulmaz.
    const mem = (p.memories || []).map((m) => el("li", { class: "mem" }, [
      el("span", {}, [el("span", { class: "tag" + (m.proposed ? "" : " shared"), text: m.proposed ? m.type + " · öneri" : m.type }),
        document.createTextNode(" " + m.content)]),
      m.proposed
        ? el("span", { class: "rbtns" }, [
            el("button", { type: "button", class: "chip", text: "Doğru, hatırla", onclick: memCall("POST", m, { accept: true }) }),
            el("button", { type: "button", class: "chip esc", text: "Hayır", onclick: memCall("POST", m, { accept: false }) })])
        : el("button", { type: "button", class: "chip esc", text: "Unut", onclick: memCall("DELETE", m) }),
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
      ...(p.guest_save ? [guestSave(p.guest_save, j)] : []),
      section("İşlerim", [
        el("div", { class: "counts four" }, [
          ["Seni bekleyen", j.need_you], ["Sırada", j.queued], ["Teklif bekleyen", j.waiting], ["Gelen teklif", j.quotes],
        ].map(([k, v]) => el("div", {}, [el("b", { text: String(v || 0) }), el("span", { text: k })]))),
        ...(p.recent || []).map((r) => el("a", { class: "plink", href: "/is/" + r.intent_id }, [
          el("span", { text: r.title }), el("span", { class: "muted small", text: r.status })])),
        j.archived ? archiveBox(j.archived) : null,
      ]),
      ...((p.interests || []).length ? [section("Kayıtlarına ilgi", p.interests.map((x) => el("a", {
        class: "plink", href: x.intent_id ? "/is/" + x.intent_id : "/panelim" }, [
        el("span", { text: x.listing_title || "Görünür kaydın" }),
        el("span", { class: "muted small", text: x.note ? "“" + x.note + "”" : "Biri ilgilendi" })])))] : []),
      section("Hatırladıklarım", mem.length ? [el("ul", { class: "mems" }, mem),
        el("p", { class: "muted small", text: "Onayladıklarını sonraki işlerinde tekrar sormam. İstediğini silebilirsin." })]
        : [el("p", { class: "muted small", text: "Henüz bir şey hatırlamıyorum. Aynı bilgiyi (ör. ilçen, evinin tipi) birkaç işte verirsen hatırlamayı önereceğim; yalnız sen onaylarsan hatırlarım." })]),
      section("Bugünkü kullanım", [
        bar(Math.round(100 * used / limit)),
        el("p", { class: "muted small", text: `Son 24 saatte ${used} / ${limit} yapay zekâ isteği.` }),
      ]),
    );
  }

  /* Misafir: işler yalnız bu tarayıcıda durur. Telefonla kayıt kalıcı yapar. */
  function guestSave(g, j) {
    const n = (j.open || 0) + (j.archived || 0);
    const btn = el("button", { type: "button", class: "btn primary", text: g.available ? "Telefonla kaydet" : "Telefonla kaydet · yakında",
      disabled: !g.available });
    return el("div", { class: "card group warn" }, [
      el("b", { text: "Misafir olarak devam ediyorsun" }),
      el("span", { class: "small", text: (n ? `${n} işin` : "İşlerin") + ` yalnız bu tarayıcıda duruyor ve ${g.days} gün sonra silinir. ` +
        "Telefonunla kaydedersen başka cihazdan da devam edersin, ustalar da sana güvenle döner." }),
      el("div", { class: "actions" }, [btn]),
    ]);
  }

  /* Arşiv: 48 saattir dokunulmayan, özeti onaylanmamış taslaklar. Silinmez; geri alınabilir. */
  function archiveBox(n) {
    const list = el("div", {});
    const open = el("button", { type: "button", class: "link-btn", text: `Arşiv (${n}): yarım kalan eski taslaklar`, onclick: async () => {
      open.disabled = true;
      try {
        const r = await api("GET", "/v1/jobs?archived=true");
        list.replaceChildren(...(r.jobs || []).map((x) => el("div", { class: "plink" }, [
          el("a", { href: "/is/" + x.intent_id, text: x.title }),
          el("button", { type: "button", class: "chip", text: "Geri al", onclick: async (ev) => {
            ev.target.disabled = true;
            try { await api("POST", `/v1/jobs/${encodeURIComponent(x.intent_id)}/restore`, {}); openHomeLists(); }
            catch (_) { ev.target.disabled = false; }
          } })])));
      } catch (_) { open.disabled = false; }
    } });
    return el("div", { class: "archive" }, [open, list]);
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
    return el("a", { class: "jobrow", href: "/is/" + j.intent_id }, [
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
        go("/is/" + r.intent_id); // route → openJob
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
      for (const it of items) card.append(el("a", { class: "plink", href: "/is/" + it.intent_id }, [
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
          box.replaceChildren(el("a", { class: "plink", href: "/is/" + r.intent_id }, [el("span", { text: r.title }),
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
      if (e.status === 404 && await openListing(id)) return;
      $("jobcard").replaceChildren();
      $("now").replaceChildren(say(e.status === 404 ? "Bu iş bulunamadı veya kapanmış." : e.message, "err"),
        el("a", { class: "btn", href: "/", text: "İşlerime dön" }));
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
    if (!card && (d.card_stale || (d.phase === "collect" && !(turn && turn.reply)))) {
      // Çok işli mesajdan doğan iş ya da süresi dolmuş / yedek kart: soruyu şimdi (yeniden) hazırla
      now.append(working(d.card_stale ? "Soruyu güncelliyorum…" : "İlk soruyu hazırlıyorum…"));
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
    if (d.phase === "pick_providers" || d.phase === "awaiting_quotes") loadMatch(d);
  }

  /* ---------- Yayındaki kayıt (paylaşılan /is/<id> bağlantısı) ---------- */
  async function openListing(id) {
    let x;
    try { x = (await api("GET", "/v1/listings/" + encodeURIComponent(id))).listing; } catch (_) { return false; }
    if (id !== current) return true;
    if (x.own_intent_id) { history.replaceState(null, "", "/is/" + x.own_intent_id); route(); return true; }
    $("add-form").hidden = true;
    const until = x.until ? new Date(x.until).toLocaleDateString("tr-TR", { day: "numeric", month: "long" }) : "";
    $("jobcard").replaceChildren(
      el("div", { class: "jc-head" }, [
        el("h1", { class: "jc-title", text: x.title }),
        el("span", { class: "jc-status", text: (x.side === "supply" ? "İlan" : "Talep") + (until ? ` · ${until} tarihine kadar yayında` : "") }),
      ]),
      el("span", { class: "muted small", text: [x.role_label, x.age_days ? x.age_days + " gün önce" : "bugün"].filter(Boolean).join(" · ") }),
      fieldList(x.fields) || el("p", { class: "muted", text: "Ayrıntı paylaşılmamış." }),
    );
    const box = el("div", { class: "card group" }, [el("h3", { text: "İlgileniyor musun?" }),
      el("p", { class: "muted small", text: "Numaranı ve kısa notunu yalnız kayıt sahibine bırakırsın. Sahibi isterse WhatsApp'tan sana döner." })]);
    const go = el("button", { type: "button", class: "btn primary", text: "İlgileniyorum", onclick: () => {
      go.remove(); box.append(interestForm(x, null, box));
    } });
    box.append(go);
    $("now").replaceChildren(box, el("a", { class: "btn", href: "/", text: "Ben de bir şey halletmek istiyorum" }));
    return true;
  }

  /* ---------- Kimlere soralım: platform önerileri + rızayla görünürlük + gelen ilgiler ---------- */
  async function loadMatch(d) {
    const id = d.intent_id;
    const slot = el("div", { class: "match" }, [working("Platformda uygun kişilere bakıyorum…")]);
    // Önce platform, sonra rehber (rehber isteğe bağlı)
    if (d.phase === "pick_providers") $("now").prepend(slot); else $("now").append(slot);
    let m;
    try { m = await api("GET", `/v1/jobs/${encodeURIComponent(id)}/match`); }
    catch (e) {
      // Platform önerileri isteğe bağlı: alınamazsa rehberden seçim yine çalışır, hata akışı kesmez.
      slot.replaceChildren(say("Platformdaki uygun kişiler şu an getirilemedi. Rehberinden seçerek devam edebilirsin."));
      return;
    }
    if (id !== current) return;
    slot.replaceChildren(...[interestsBox(m.interests), suggestBox(m.suggestions, id, m.local), visibilityBox(m.visibility, d)].filter(Boolean));
  }

  function fieldList(fields) {
    return (fields || []).length ? el("ul", { class: "flist" }, fields.map((f) => el("li", {}, [
      el("span", { class: "k", text: f.label }), el("span", { text: f.value })]))) : null;
  }

  function interestsBox(list) {
    if (!(list || []).length) return null;
    return el("div", { class: "card group hot" }, [
      el("h3", { text: list.length === 1 ? "Biri ilgilendi" : `${list.length} kişi ilgilendi` }),
      ...list.map((x) => {
        const wa = typeof x.phone === "string" && /^\+905\d{9}$/.test(x.phone) ? "https://wa.me/" + x.phone.slice(1) : null;
        return el("div", { class: "sugg" }, [
          x.from && x.from.title ? el("b", { text: x.from.title }) : el("b", { text: "Bir kullanıcı" }),
          x.from && x.from.role_label ? el("span", { class: "muted small", text: x.from.role_label }) : null,
          fieldList(x.from && x.from.fields),
          x.note ? el("span", { text: "“" + x.note + "”" }) : null,
          wa ? el("a", { class: "btn wa", href: wa, target: "_blank", rel: "noopener noreferrer", text: "WhatsApp'tan dön" }) : null,
        ]);
      }),
      el("p", { class: "muted small", text: "Numarayı ilgilenen kişi kendisi bıraktı. Dönmek senin kararın." }),
    ]);
  }

  function suggestBox(list, intentId, local) {
    const head = el("h3", { text: "Platformda uygun kişiler" });
    const rows = (list || []).map((x) => {
      const box = el("div", { class: "sugg" }, [
        el("span", { class: "rhead" }, [el("b", { text: x.title }),
          el("span", { class: "tag" + (x.match ? " shared" : ""), text: x.side === "supply" ? "Sunuyor" : "Arıyor" })]),
        el("span", { class: "muted small", text: [x.role_label, x.age_days ? x.age_days + " gün önce" : "bugün"].filter(Boolean).join(" · ") }),
        fieldList(x.fields),
      ]);
      if (x.interested) box.append(el("span", { class: "muted small", text: "İlgilendiğini bildirdin." }));
      else box.append(el("button", { type: "button", class: "btn", text: "İlgileniyorum", onclick: (ev) => {
        ev.target.remove(); box.append(interestForm(x, intentId, box));
      } }));
      return box;
    });
    const near = localBlock(local, intentId);
    if (!rows.length && !near) return el("div", { class: "card group" }, [head,
      el("p", { class: "muted small", text: "Şu an bu konuda yayında bir kayıt yok. Yayınlarsan ilgilenenler sana ulaşır." })]);
    return el("div", { class: "card group" }, [head, ...rows, near].filter(Boolean));
  }

  /* Türkçe bulunma eki: Terme'de, Samsun'da, 19 Mayıs'ta */
  function at(word) {
    const w = String(word || "").toLocaleLowerCase("tr");
    const v = (w.match(/[aıoueiöü](?=[^aıoueiöü]*$)/) || ["e"])[0];
    const hard = /[çfhkpsşt]$/.test(w) ? "t" : "d";
    return word + "'" + hard + ("aıou".includes(v) ? "a" : "e");
  }

  /* Yerel işletmeler (açık veri): platformda kayıt yokken ilk kullanıcıya boş ekran yerine gerçek esnaf. */
  function localBlock(local, intentId) {
    if (!local) return null;
    const box = el("div", { class: "local" });
    if (local.needs_place) {
      box.append(el("p", { class: "small", text: `Yakındaki ${local.trade} işletmelerini göstereyim. İş nerede?` }), placePicker(intentId));
      return box;
    }
    const p = local.place || {};
    const where = p.district ? `${p.district} / ${at(p.city)}` : at(p.city);
    const items = local.items || [];
    const change = el("button", { type: "button", class: "link-btn small", text: "Konumu değiştir", onclick: () => {
      change.replaceWith(placePicker(intentId, p.city));
    } });
    if (!items.length) {
      box.append(el("p", { class: "small", text: `${where} bu iş için kayıtlı ${local.trade} bulamadım.` }), change);
      return box;
    }
    // Hepsi doğrudan o işi yapıyorsa "5 boyacı", genel kategoriden gelen varsa "5 uygun işletme".
    const what = items.every((x) => x.label === local.trade) ? local.trade : "uygun işletme";
    let line;
    if (local.widened && !local.count_here) line = `${at(p.district)} ${local.trade} bulamadım; ${p.city} genelinde ${items.length} uygun işletme var.`;
    else if (local.widened) line = `${where} ${local.count_here} uygun işletme bulundu; ${p.city} genelinden de ekledim.`;
    else line = `${where} ${items.length} ${what} bulundu.`;
    box.append(el("p", { class: "small" }, [el("b", { text: line })]));

    const MAX = 5;
    const checks = [];
    let pre = 0;
    for (const x of items) {
      const can = !!x.reach && !x.asked;
      const cb = el("input", { type: "checkbox", "aria-label": x.name });
      cb.disabled = !can;
      if (can && pre < MAX) { cb.checked = true; pre++; }
      cb.addEventListener("change", () => {
        if (checks.filter((c) => c.cb.checked).length > MAX) { cb.checked = false; box.append(say(`En çok ${MAX} işletme seçebilirsin.`, "err")); }
      });
      checks.push({ cb, x });
      const how = x.asked ? "bağlantı hazırlandı" : x.reach === "whatsapp" ? "WhatsApp" : x.reach === "phone" ? "sabit hat" : "telefon yok";
      box.append(el("label", { class: "sugg check local-row" }, [cb, el("span", { class: "lr-text" }, [
        el("b", { text: x.name }),
        el("span", { class: "muted small", text: [x.label, x.district || x.city, how].filter(Boolean).join(" · ") }),
      ])]));
    }
    const go = el("button", { type: "button", class: "btn primary", text: "Bunlara teklif bağlantısı hazırla", onclick: async () => {
      const ids = checks.filter((c) => c.cb.checked).map((c) => c.x.node_id);
      if (!ids.length) return box.append(say("Önce en az bir işletme seç.", "err"));
      go.disabled = true;
      try { await pickProviders(intentId, { places: ids }); }
      catch (e) { go.disabled = false; box.append(say(e.message, "err")); }
    } });
    if (checks.some((c) => !c.cb.disabled)) box.append(el("div", { class: "actions" }, [go]));
    box.append(
      el("p", { class: "muted small", text: `Bu işletmeler platform üyesi değil; bilgiler açık veriden (${local.source.replace(/^Kaynak: /, "")}). Mesajı sen gönderirsin, ben kimseye kendiliğimden yazmam.` }),
      change);
    return box;
  }

  function placePicker(intentId, city) {
    const ilSel = el("select", { "aria-label": "İl" }, [el("option", { value: "", text: "İl seç" })]);
    const ilceSel = el("select", { "aria-label": "İlçe" }, [el("option", { value: "", text: "Tüm ilçeler" })]);
    const go = el("button", { type: "button", class: "btn", text: "Göster" });
    const box = el("div", { class: "iform place" }, [ilSel, ilceSel, go]);
    const fillDistricts = async () => {
      ilceSel.replaceChildren(el("option", { value: "", text: "Tüm ilçeler" }));
      if (!ilSel.value) return;
      try {
        const r = await api("GET", "/v1/places?city=" + encodeURIComponent(ilSel.value));
        for (const d of r.districts || []) ilceSel.append(el("option", { value: d.name, text: d.name }));
      } catch (_) { /* ilçesiz de çalışır */ }
    };
    ilSel.addEventListener("change", fillDistricts);
    go.addEventListener("click", async () => {
      if (!ilSel.value) return box.append(say("Önce il seç.", "err"));
      go.disabled = true;
      try {
        await api("POST", `/v1/jobs/${encodeURIComponent(intentId)}/place`, { city: ilSel.value, district: ilceSel.value || null });
        refresh();
      } catch (e) { go.disabled = false; box.append(say(e.message, "err")); }
    });
    api("GET", "/v1/places").then((r) => {
      for (const c of r.cities || []) ilSel.append(el("option", { value: c.name, text: c.name }));
      if (city) { ilSel.value = city; fillDistricts(); }
    }).catch(() => box.append(say("İl listesi şu an getirilemedi.", "err")));
    return box;
  }

  function interestForm(x, intentId, box) {
    const phone = el("input", { type: "tel", maxlength: 24, placeholder: "05xx xxx xx xx", "aria-label": "Telefonun", autocomplete: "tel" });
    const note = el("input", { type: "text", maxlength: 280, placeholder: "Kısa not (isteğe bağlı)", "aria-label": "Not" });
    const ok = el("input", { type: "checkbox" });
    const go = el("button", { type: "button", class: "btn primary", text: "Bildir", onclick: async () => {
      if (!ok.checked) return form.append(say("Numaranın paylaşılmasını onaylaman gerekiyor.", "err"));
      go.disabled = true;
      try {
        const r = await api("POST", `/v1/listings/${encodeURIComponent(x.listing_id)}/interest`,
          { phone: phone.value.trim(), note: note.value.trim(), intent_id: intentId, consent: true });
        box.replaceChildren(el("b", { text: x.title }), el("span", { class: "muted small",
          text: r.duplicate ? "Bunu daha önce bildirmiştin." : "Bildirdim. Kayıt sahibi isterse WhatsApp'tan sana döner." }));
      } catch (e) { go.disabled = false; form.append(say(e.message, "err")); }
    } });
    const form = el("div", { class: "iform" }, [phone, note,
      el("label", { class: "check small" }, [ok, document.createTextNode(" Numaram ve notum yalnız bu kaydın sahibine gösterilsin.")]),
      go]);
    return form;
  }

  function visibilityBox(v, d) {
    const supply = (v.preview || {}).side === "supply";
    // Yayındaysa "yayınla" çağrısı gösterilmez; başlık durumu söyler.
    const title = v.on ? (supply ? "İlanın yayında" : "Talebin yayında") : (supply ? "İlan olarak yayınla" : "Talebini yayınla");
    const box = el("div", { class: "card group" }, [el("h3", { text: title })]);
    if (v.blocked) { box.append(el("p", { class: "muted small", text: v.blocked })); return box; }
    const pv = v.preview || {};
    const shown = el("div", { class: "sugg preview" }, [
      el("span", { class: "rhead" }, [el("b", { text: pv.title }),
        el("span", { class: "tag", text: pv.side === "supply" ? "Sunuyor" : "Arıyor" })]),
      el("span", { class: "muted small", text: pv.role_label }),
      fieldList(pv.fields),
    ]);
    const post = async (body, btn) => {
      btn.disabled = true;
      try { await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/visibility`, body); refresh(); }
      catch (e) { btn.disabled = false; box.append(say(e.message, "err")); }
    };
    if (v.on) {
      const until = v.until ? new Date(v.until).toLocaleDateString("tr-TR", { day: "numeric", month: "long" }) : "";
      box.append(el("p", { class: "small", text: `${until ? until + " tarihine kadar yayında" : "Yayında"}. İlgilenenler buraya düşer.` }), shown);
      const off = el("button", { type: "button", class: "btn", text: "Yayından kaldır", onclick: () => post({ on: false }, off) });
      const acts = el("div", { class: "actions" });
      if (typeof v.url === "string" && /^https?:\/\//.test(v.url)) {
        // Paylaşılabilir adres: WhatsApp'ta başlık ve özetle önizlenir (adın/numaran görünmez)
        box.append(el("p", { class: "muted small share" }, [document.createTextNode("Bağlantı: "),
          el("a", { href: v.url, target: "_blank", rel: "noopener", text: v.url })]));
        acts.append(el("a", { class: "btn wa", target: "_blank", rel: "noopener noreferrer",
          href: "https://wa.me/?text=" + encodeURIComponent(pv.title + " " + v.url), text: "WhatsApp'ta paylaş" }));
        const copy = el("button", { type: "button", class: "btn", text: "Bağlantıyı kopyala", onclick: async () => {
          try { await navigator.clipboard.writeText(v.url); copy.textContent = "Kopyalandı"; } catch (_) { copy.textContent = v.url; }
        } });
        acts.append(copy);
      }
      acts.append(off);
      box.append(acts);
      return box;
    }
    box.append(el("p", { class: "small", text: "Aynı konuyla ilgilenen kullanıcılar şunu görür:" }), shown);
    if (v.terms_needed) {
      const ok = el("input", { type: "checkbox" });
      const go = el("button", { type: "button", class: "btn primary", text: "Yayınla", onclick: () => {
        if (!ok.checked) return box.append(say("Önce şartları onaylaman gerekiyor.", "err"));
        post({ on: true, accept_terms: true }, go);
      } });
      box.append(
        el("b", { class: "small", text: `“${v.role_label}” rolün için şartlar (bir kez onaylarsın)` }),
        el("ul", { class: "terms small" }, (v.terms || []).map((t) => el("li", { text: t }))),
        el("label", { class: "check small" }, [ok, document.createTextNode(" Şartları okudum, onaylıyorum.")]),
        el("div", { class: "actions" }, [go]));
    } else {
      const go = el("button", { type: "button", class: "btn primary", text: "Yayınla", onclick: () => post({ on: true }, go) });
      box.append(el("p", { class: "muted small", text: `“${v.role_label}” rolün için şartları daha önce onayladın.` }),
        el("div", { class: "actions" }, [go]));
    }
    return box;
  }

  function paintJobCard(d) {
    const known = (d.known || []).map((k) => el("li", {}, [
      el("span", { class: "k", text: k.label.charAt(0).toLocaleUpperCase("tr") + k.label.slice(1) }),
      el("span", { class: "v" }, [document.createTextNode(k.value),
        k.source === "understood" ? el("span", { class: "tag", text: "anladığım" })
          : k.shared ? el("span", { class: "tag shared", text: "karşı tarafa gider" }) : null]),
    ]));
    // Tik işareti CSS ile çizilir (metin değil): kopyalanınca / okuyucu modunda ayrı madde gibi düşmez.
    const STEP_STATE = { done: "tamamlandı", now: "şimdi", next: "sırada" };
    const steps = (d.plan || []).map((s) => el("li", { class: "step s-" + s.status }, [
      el("span", { class: "dot", "aria-hidden": "true" }),
      el("span", { class: "lbl", text: s.label }),
      el("span", { class: "sr", text: " (" + (STEP_STATE[s.status] || s.status) + ")" }),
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
        go("/");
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
    if (contacts) return pickProviders(card.intent_id, { contacts });
    const now = $("now");
    now.append(working());
    try {
      const r = await api("POST", "/v1/cards/answer", { card_id: card.card_id, answers, action: action.kind });
      await refresh(r);
    } catch (e) {
      now.lastChild && now.lastChild.remove();
      if (e.status === 410) return refresh({ notice: e.message }); // süresi dolan kart: yenisi gelir
      throw e;
    }
  }

  async function pickProviders(intentId, body) {
    const r = await api("POST", `/v1/intents/${encodeURIComponent(intentId)}/providers`, body);
    const rows = [];
    for (const l of r.links || []) {
      if (typeof l.wa_link === "string" && l.wa_link.startsWith("https://wa.me/")) {
        rows.push(el("a", { class: "btn wa", href: l.wa_link, target: "_blank", rel: "noopener noreferrer", text: `${l.name} · WhatsApp'ta gönder` }));
      } else if (typeof l.tel === "string" && /^tel:\+90\d{10}$/.test(l.tel) && typeof l.link === "string" && /^https?:\/\//.test(l.link)) {
        const copy = el("button", { type: "button", class: "btn", text: "Bağlantıyı kopyala", onclick: async () => {
          try { await navigator.clipboard.writeText(l.link); copy.textContent = "Kopyalandı"; }
          catch (_) { copy.replaceWith(el("input", { type: "text", value: l.link, readonly: "readonly", "aria-label": "Teklif bağlantısı" })); }
        } });
        rows.push(el("div", { class: "sugg" }, [el("b", { text: l.name }),
          el("span", { class: "muted small", text: "Sabit hat, WhatsApp yok: arayıp bağlantıyı SMS veya e-postayla iletebilirsin." }),
          el("div", { class: "actions" }, [el("a", { class: "btn", href: l.tel, text: "Ara" }), copy])]));
      }
    }
    await refresh();
    $("now").prepend(el("div", { class: "card approve" }, [
      el("h3", { text: "Tek bir onayın lazım" }),
      el("p", { class: "sub", text: "Her kişi için düğmeye bas, mesajı WhatsApp'ta sen gönder. Ben kimseye kendiliğimden mesaj atmam." }),
      el("div", { class: "links" }, rows),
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
      if (r.intent_id && r.intent_id !== current) { pending = r; go("/is/" + r.intent_id); return; }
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
  $("to-home").addEventListener("click", () => go("/"));
  $("to-panel").addEventListener("click", () => go("/panelim"));
  voice($("ask-mic"), $("ask-input"), ask);
  voice($("add-mic"), $("add-input"), addInfo);
  window.addEventListener("hashchange", route); // eski #is-... bağlantıları
  window.addEventListener("popstate", route);
  // Uygulama içi bağlantılar sayfayı yeniden yüklemeden açılır (/is/<id>, /panelim, /)
  document.addEventListener("click", (ev) => {
    const a = ev.target.closest && ev.target.closest("a[href]");
    if (!a || ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || a.target) return;
    const href = a.getAttribute("href");
    if (href === "/" || href === "/panelim" || /^\/is\/[0-9a-fA-F-]{36}$/.test(href)) { ev.preventDefault(); go(href); }
  });

  route();
})();
