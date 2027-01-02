/* İş sohbeti (038): talep eden ile karşı tarafın aynı işteki konuşması. Tek çizici, iki yüz:
 *  - talep eden (oturumlu): /v1/jobs/<iş>/rooms/<oda>
 *  - karşı taraf (hesapsız, bağlantıyla): /q/<token>
 *  - kaydın iki tarafı da hesaplı (account; 115): /v1/talks/<order|booking|deal|interest>/<kayıt>, iki tarafa da aynı çizim
 *    deal (147): iş konuşmanın içinde yürür; koşul önerisi, cevabı ve adım onayı kartta durur
 * Akışı sunucu kurar (mesaj, teklif kartı, adımlar, numara paylaşımı, kapanış); burada yalnız çizilir.
 * Kartlardaki tutar ve adımlar çekirdekten gelir; mesaj metni düz metindir (bağlantı tıklanmaz). */
(function () {
  "use strict";
  const { el } = window.N3Cards;
  const POLL_MS = 8000;
  const TIME = new Intl.DateTimeFormat("tr-TR", { hour: "2-digit", minute: "2-digit" });
  const DAY = new Intl.DateTimeFormat("tr-TR", { day: "numeric", month: "short" });

  function when(at) {
    const d = new Date(at);
    const today = new Date().toDateString() === d.toDateString();
    return (today ? "" : DAY.format(d) + " ") + TIME.format(d);
  }

  async function call(opts, method, path, body) {
    const r = await fetch(path, {
      method, credentials: opts.side === "provider" && !opts.account ? "omit" : "same-origin", cache: "no-store",
      headers: Object.assign({ Accept: "application/json" }, body ? { "Content-Type": "application/json" } : {}),
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await r.json().catch(() => null);
    if (!r.ok) {
      const d = data && data.detail;
      const e = new Error(typeof d === "string" ? d : (d && d.message) || (r.status === 429
        ? "Çok hızlı gidiyoruz. Biraz bekleyip tekrar deneyin." : "İşlem yapılamadı. Biraz sonra tekrar deneyin."));
      e.status = r.status;
      e.warn = d && d.warn;
      throw e;
    }
    return data;
  }

  /* Bir olayın tek satırlık anlatımı (kimin gözünden olduğuna göre). */
  function eventText(it, side, who) {
    const mine = it.side === side;
    const other = side === "requester" ? who : "Müşteri";
    switch (it.kind) {
      case "match_selected": return side === "requester" ? "Bu teklifle devam etmeye karar verdin." : "Müşteri teklifinle devam etmek istiyor.";
      case "step_confirmed": return `${it.label || "Adım"}: ${mine ? "sen onayladın" : other + " onayladı"}.`;
      case "match_declined": return side === "requester" ? `${who} bu işi alamayacağını bildirdi.` : "İşi alamayacağını ilettin.";
      case "match_released": return side === "requester" ? "Bu tekliften vazgeçtin." : "Müşteri başka bir seçenekle devam ediyor.";
      case "room_blocked": return it.side === "admin" ? "Konuşma şikâyet üzerine kapatıldı." : mine ? "Konuşmayı kapattın." : "Konuşma kapatıldı.";
      case "intent_closed": return it.matched ? "İş iki tarafın onayıyla tamamlandı." : "İş kapandı.";
      default: return "";
    }
  }

  function mount(host, opts) {
    let side = opts.side;
    const who = opts.counterpart || "Karşı taraf";
    let state = null;
    let timer = null;
    let busy = false;
    let pendingWarn = null;

    const head = el("div", { class: "room-head" });
    const feed = el("div", { class: "room-feed", role: "log", "aria-live": "polite" });
    const extra = el("div", { class: "room-extra" });
    const forms = el("div", { class: "room-extra" });      // açık form: akış yenilenince silinmez
    const chipsRow = el("div", { class: "room-chips" });
    const warnBox = el("div", { class: "room-warn", hidden: true });
    const err = el("div", { class: "bubble err", hidden: true });
    const input = el("textarea", { class: "room-input", rows: "1", maxlength: "1000", placeholder: "Mesaj yaz…",
                                   "aria-label": "Mesaj" });
    const send = el("button", { type: "button", class: "room-send", "aria-label": "Gönder", text: "→" });
    const composer = el("div", { class: "room-composer" }, [input, send]);
    const foot = el("div", { class: "room-foot" }, [warnBox, err, chipsRow, composer]);
    host.replaceChildren(el("div", { class: "room" }, [head, feed, extra, forms, foot]));

    const fail = (e) => { err.textContent = e.message; err.hidden = false; const f = forms.querySelector(".actions"); if (f && foot.hidden) f.before(err); else warnBox.after(err); };
    const clearErr = () => { err.hidden = true; };

    async function load(quiet) {
      try {
        const data = await call(opts, "GET", opts.base);
        apply(data);
      } catch (e) {
        if (!quiet) { feed.replaceChildren(el("div", { class: "bubble err", text: e.message })); composer.hidden = true; }
        if (e.status === 404) stop();
      }
    }

    function apply(data) {
      const room = data.room || data;
      const chips = data.chips || room.chips || [];
      const card = "card" in data ? data.card : (state && state.card) || null;
      state = { room, card };
      if (opts.account) side = room.side;       // hangi taraf olduğunu kayıt söyler
      drawHead(room);
      drawFeed(room);
      drawExtra(room, card);
      chipsRow.replaceChildren(...chips.map((c) => el("button", {
        type: "button", class: "room-chip" + (c.by === "vekil" ? " vekil" : ""), text: c.text,
        title: c.by === "vekil" ? "Vekilinin önerisi" : null,
        onclick: () => { input.value = c.text; input.focus(); },
      })));
      const unpaid = !!(room.deal && room.deal.share);      // payını ayırmadan yazılmaz
      composer.hidden = !room.open || unpaid;
      chipsRow.hidden = !room.open || unpaid || !chips.length;
      if (opts.onChange) opts.onChange(room);
    }

    function drawHead(room) {
      const status = room.blocked ? "Kapatıldı" : room.closed ? "İş kapandı" : room.open ? "Açık" : "";
      const title = side === "requester" || opts.account ? (room.counterpart || who) : "Müşteri";
      const sub = opts.account ? room.about || "" : side === "requester"
        ? (room.opened ? "Bağlantını açtı · numara gizli" : "Bağlantını henüz açmadı · numara gizli")
        : "Numaran gizli. Müşteriyle buradan yazışabilirsin.";
      const acts = el("div", { class: "room-acts" });
      if (room.open && !opts.account) {
        if (side === "requester") {
          acts.append(linkBtn("Özetle", summarize));
          acts.append(linkBtn("Haber ver", nudge));
        }
        if (!(room.contact && room.contact.mine)) acts.append(linkBtn("Numaramı paylaş", shareContact));
      }
      if (!room.blocked) {
        acts.append(linkBtn("Şikâyet et", report));
        if (!opts.account) acts.append(linkBtn("Engelle", block));
      }
      head.replaceChildren(
        el("div", { class: "room-who" }, [
          el("div", { class: "room-av", text: (title || "?").slice(0, 1).toUpperCase() }),
          el("div", {}, [el("b", { text: title }), el("div", { class: "muted small", text: sub })]),
          status ? el("span", { class: "room-pill" + (room.open ? " on" : ""), text: status }) : null,
        ]),
        acts);
    }

    function linkBtn(text, fn) {
      return el("button", { type: "button", class: "link-btn small", text, onclick: (ev) => fn(ev.currentTarget) });
    }

    function drawFeed(room) {
      const atBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 40;
      const nodes = [];
      if (side === "provider" && room.shared_text) {
        nodes.push(el("div", { class: "rcard" }, [el("div", { class: "rk", text: "İş" }), el("div", { text: room.shared_text })]));
      }
      for (const it of room.items || []) {
        if (it.type === "msg") {
          const mine = it.side === side;
          const meta = when(it.at) + (mine && (side === "requester" || opts.account) && it.seen ? " · görüldü" : "");
          nodes.push(el("div", { class: "rmsg " + (mine ? "mine" : "theirs") }, [
            el("div", { class: "rtext", text: it.text }), el("div", { class: "rmeta", text: meta })]));
          if (it.warn) nodes.push(el("div", { class: "room-warn inline", text: it.warn }));
        } else if (it.type === "quote") {
          const mine = side === "provider";
          nodes.push(el("div", { class: "rcard " + (mine ? "mine" : "theirs") }, [
            el("div", { class: "rk", text: mine ? "Teklifin" : "Teklif" }),
            el("div", { class: "ramt", text: it.price || "Tutar yok" }),
            it.when ? el("div", { class: "muted small", text: "Başlama: " + it.when }) : null,
            !it.verified ? el("span", { class: "tag", text: "doğrulanmamış" }) : null,
            el("div", { class: "rmeta", text: when(it.at) }),
          ]));
        } else if (it.type === "contact") {
          nodes.push(el("div", { class: "rsys", text: "Numaranı paylaştın. Karşı taraf da paylaşınca iki numara da görünür." }));
        } else {
          const t = it.type === "record" ? `${it.text} ${when(it.at)}` : eventText(it, side, room.counterpart || who);
          if (t) nodes.push(el("div", { class: "rsys", text: t }));
        }
      }
      if (!nodes.length) nodes.push(el("div", { class: "rsys", text: side === "requester"
        ? "Henüz mesaj yok. İlk mesajı sen yazabilirsin" + (opts.account ? "." : "; karşı taraf bağlantısından görür.")
        : "Henüz mesaj yok. " + (opts.account ? "İlk mesajı sen yazabilirsin." : "Müşteriye buradan yazabilirsin.") }));
      feed.replaceChildren(...nodes);
      if (atBottom || !feed.dataset.drawn) feed.scrollTop = feed.scrollHeight;
      feed.dataset.drawn = "1";
    }

    function drawExtra(room, card) {
      const out = [];
      const c = room.contact || {};
      if (c.theirs) {
        out.push(el("div", { class: "rcard ok" }, [
          el("div", { class: "rk", text: "Numaralar paylaşıldı" }),
          el("div", {}, [el("span", { text: (side === "requester" ? room.counterpart || who : "Müşteri") + ": " }),
                         el("a", { href: "tel:" + c.theirs, text: c.theirs })]),
          el("div", { class: "muted small", text: "Senin numaran: " + c.mine }),
        ]));
      }
      if (room.deal && (room.open || room.deal.paid)) out.push(dealCard(room.deal));
      const m = room.match;
      if (m && room.open) {
        const cur = (m.steps || []).find((s) => s.id === m.current);
        const meSide = side === "requester" ? "requester" : "provider";
        const needMe = cur && (side === "requester" ? ["self", "both"] : ["counterpart", "both"]).includes(cur.confirm) && !cur[meSide];
        const idx = (m.steps || []).indexOf(cur) + 1;
        if (cur) {
          const acts = el("div", { class: "actions" });
          if (needMe) acts.append(el("button", { type: "button", class: "btn primary", text: "Onaylıyorum",
            onclick: (ev) => step(ev.currentTarget, cur.id, "confirm") }));
          if (side === "provider" && m.steps[0] && !m.steps[0].provider) acts.append(el("button", { type: "button", class: "btn",
            text: "Bu işi alamıyorum", onclick: (ev) => step(ev.currentTarget, cur.id, "decline") }));
          const price = m.quote && m.quote.price != null ? Number(m.quote.price).toLocaleString("tr-TR") + " TL" : null;
          out.push(el("div", { class: "rcard step" + (needMe ? " now" : "") }, [
            el("div", { class: "rk", text: `Adım ${idx}/${m.steps.length} · ${cur.label}` }),
            price ? el("div", { text: price }) : null,
            el("div", { class: "muted small", text: needMe ? "Senin onayın bekleniyor."
              : (side === "requester" ? who : "Müşteri") + " tarafının onayı bekleniyor." }),
            acts,
          ]));
        }
      }
      if (side === "provider" && card && room.open) {
        out.push(window.N3Cards.render(card, { onAction: quote }));
      }
      extra.replaceChildren(...out);
    }

    /* Anlaşma kartı: sıradaki adım, iki onaylı koşullar, bekleyen öneri. Koşulların adı ve türü sunucudan gelir. */
    const termList = (lines) => el("ul", { class: "flist" }, lines.map((x) => el("li", {}, [el("span", { class: "k", text: x.label }), el("span", { text: x.value })])));
    function dealCard(d) {
      const acts = el("div", { class: "actions" });
      const go = (text, path, body, cls) => el("button", { type: "button", class: "btn" + (cls ? " " + cls : ""), text, onclick: async (ev) => {
        ev.currentTarget.disabled = true; clearErr();
        try { apply(await call(opts, "POST", opts.base + path, body)); closeForm(); } catch (e) { await load(true); fail(e); }
      } });
      const ask = d.offer && !d.offer.mine;
      if (ask) acts.append(go(d.offer.claim ? "Doğru" : "Kabul ediyorum", "/answer", { offer: d.offer.id, yes: true }, "primary"), go(d.offer.claim ? "Öyle değil" : "Olmaz", "/answer", { offer: d.offer.id, yes: false }));
      if (d.step && !(d.offer && d.offer.claim)) acts.append(go("Onayla: " + d.step.label, "/step", { step: d.step.id }, d.step.now && !ask ? "primary" : ""));
      if ((d.fields || []).length) acts.append(el("button", { type: "button", class: "btn" + (d.offer || d.agreed.length || (d.step && d.step.now) ? "" : " primary"), text: d.offer && !d.offer.claim ? "Başka öneri yap" : "Gün, yer ya da tutar öner", onclick: () => offerForm(d.fields) }));
      if (d.split) acts.append(go("Anlaşmazlıkla kapat", "/part", {}));
      else if ((d.fails || []).length) acts.append(el("button", { type: "button", class: "btn", text: "Olmadı", onclick: () => failForm(d.fails) }));
      if (d.share) return shareCard(d, go);
      if (!d.say && !d.paid && !d.agreed.length && !acts.childNodes.length) return el("span", { hidden: true });
      return el("div", { class: "rcard step deal" + (ask ? " now" : "") }, [
        d.agreed.length ? el("div", { class: "rk", text: "Anlaştığınız" }) : null, d.agreed.length ? termList(d.agreed) : null,
        d.offer ? el("div", { class: "rk", text: (d.offer.claim ? `“${d.offer.claim}”` : d.offer.mine ? "Önerin, cevap bekliyor" : "Yeni öneri") }) : null, d.offer && d.offer.lines.length ? termList(d.offer.lines) : null,
        d.say ? el("div", { class: "small", text: d.say }) : null, d.paid ? el("div", { class: "muted small", text: d.paid }) : null, acts]);
    }
    /* İşlem ücreti: iki taraf da ilk sözünden önce eşit payını ayırır. Tutarı ve koşulları sunucu söyler. */
    function shareCard(d, go) {
      const s = d.share, ask = d.offer && !d.offer.mine && d.offer.claim;
      return el("div", { class: "rcard step deal now" }, [el("div", { class: "rk", text: `İşlem ücreti ${s.amount}` }),
        d.say ? el("div", { class: "small", text: d.say }) : null, el("div", { class: "small", text: s.say }),
        el("ul", { class: "muted small" }, s.terms.map((t) => el("li", { class: "small", text: t }))),
        s.enough ? null : el("div", { class: "small warn", text: `Kredin ${s.available}. Önce kredi yükle, sonra buraya dön.` }),
        el("div", { class: "actions" }, [s.enough ? go(`${s.amount} ayır ve yaz`, "/share", { kurus: s.amount_kurus }, "primary")
          : el("a", { class: "btn primary", href: "/kredim", target: "_blank", rel: "noopener", text: "Kredi yükle" }),
          ...(ask ? [go("Doğru", "/answer", { offer: d.offer.id, yes: true }), go("Öyle değil", "/answer", { offer: d.offer.id, yes: false })] : [])])]);
    }
    /* "Olmadı": neden olmadığı seçilir, ötekine sorulur. Sebepler işlem kaydından gelir. */
    function failForm(fails) {
      let pick = null;
      const btns = fails.map((f) => el("button", { type: "button", class: "room-chip", text: f.label, onclick: (ev) => {
        pick = f.id; for (const b of btns) b.classList.toggle("on", b === ev.currentTarget);
      } }));
      const send2 = el("button", { type: "button", class: "btn primary", text: "Karşı tarafa sor", onclick: async () => {
        if (!pick) return fail(new Error("Bir sebep seç."));
        send2.disabled = true; clearErr();
        try { apply(await call(opts, "POST", opts.base + "/fail", { why: pick })); closeForm(); } catch (e) { send2.disabled = false; fail(e); }
      } });
      inlineForm([el("div", { class: "rk", text: "Ne oldu?" }), el("div", { class: "muted small", text: "Karşı tarafa sorulur: doğrularsa iş bu sebeple kapanır. Gün değişecekse onun yerine yeni gün öner." }),
        el("div", { class: "room-chips" }, btns),
        el("div", { class: "actions" }, [send2, el("button", { type: "button", class: "btn", text: "Vazgeç", onclick: closeForm })])]);
    }
    function offerForm(fields) {
      const pad = (n) => String(n).padStart(2, "0");
      const soon = new Date(Date.now() + 36e5), min = `${soon.getFullYear()}-${pad(soon.getMonth() + 1)}-${pad(soon.getDate())}T${pad(soon.getHours())}:00`;
      const rows = fields.map((f) => [f, el("input", { class: "room-phone", "aria-label": f.label, ...(f.input === "time" ? { type: "datetime-local", min }
        : f.input === "money" ? { type: "text", inputmode: "numeric", maxlength: "13", placeholder: "TL" } : { type: "text", maxlength: "300" }) })]);
      const go = el("button", { type: "button", class: "btn primary", text: "Öner", onclick: async () => {
        const terms = {}; clearErr();
        for (const [f, i] of rows) {
          const v = i.value.trim();
          if (!v) continue;
          if (f.input === "time") terms[f.id] = new Date(v).toISOString();
          else if (f.input === "money") { const n = Number(v.replace(/[^\d]/g, "")); if (!n) return fail(new Error("Tutarı rakamla yaz.")); terms[f.id] = n; }
          else terms[f.id] = v;
        }
        if (!Object.keys(terms).length) return fail(new Error("En az birini yaz."));
        go.disabled = true;
        try { apply(await call(opts, "POST", opts.base + "/offer", { terms })); closeForm(); } catch (e) { go.disabled = false; fail(e); }
      } });
      inlineForm([el("div", { class: "rk", text: "Önerin" }), el("div", { class: "muted small", text: "Yalnız değişeni yaz. Karşı taraf kabul edince ikinizin anlaşması olur." }),
        ...rows.map(([f, i]) => el("label", { class: "room-term" }, [el("span", { class: "small", text: f.label }), i])),
        el("div", { class: "actions" }, [go, el("button", { type: "button", class: "btn", text: "Vazgeç", onclick: closeForm })])]);
      rows[0][1].focus();
    }

    async function postMessage(text, confirm) {
      if (busy || !text.trim()) return;
      busy = true; send.disabled = true; clearErr();
      try {
        const data = await call(opts, "POST", opts.base + "/messages", { text: text.trim(), confirm_contact: !!confirm });
        input.value = ""; warnBox.hidden = true; pendingWarn = null;
        apply(data);
        feed.scrollTop = feed.scrollHeight;
      } catch (e) {
        if (e.status === 409 && e.warn) {
          pendingWarn = text;
          warnBox.replaceChildren(el("div", { text: e.warn.text }), el("div", { class: "actions" }, [
            el("button", { type: "button", class: "btn primary", text: "Yine de gönder", onclick: () => postMessage(pendingWarn, true) }),
            el("button", { type: "button", class: "btn", text: "Vazgeç", onclick: () => { warnBox.hidden = true; pendingWarn = null; } }),
          ]));
          warnBox.hidden = false;
        } else fail(e);
      } finally { busy = false; send.disabled = false; }
    }

    async function step(btn, id, decision) {
      btn.disabled = true; clearErr();
      try {
        if (opts.onStep) { await opts.onStep(id, decision); await load(); }
        else {
          const data = await call(opts, "POST", opts.base + "/step", { step: id, decision });
          if (data.room) apply({ room: data.room, card: state.card }); else await load();
        }
      } catch (e) { btn.disabled = false; fail(e); }
    }

    async function quote(card, _action, answers) {
      const data = await call(opts, "POST", opts.base, { card_id: card.card_id, answers });
      if (data.room) apply({ room: data.room, card: null }); else await load();
    }

    function closeForm() { forms.replaceChildren(); foot.hidden = false; }
    function inlineForm(nodes) {
      forms.replaceChildren(el("div", { class: "rcard form" }, nodes));
      foot.hidden = !!opts.account;      // form açıkken yazma kutusu üstüne binmez
    }

    function shareContact() {
      const box = el("input", { type: "tel", class: "room-phone", placeholder: "05xx xxx xx xx", autocomplete: "tel" });
      const go = el("button", { type: "button", class: "btn primary", text: "Paylaş", onclick: async () => {
        go.disabled = true; clearErr();
        try { apply(await call(opts, "POST", opts.base + "/contact", { phone: box.value })); closeForm(); }
        catch (e) { go.disabled = false; fail(e); }
      } });
      inlineForm([el("div", { class: "rk", text: "Numaramı paylaş" }),
        el("div", { class: "muted small", text: "Numaran karşı tarafa ancak o da kendi numarasını paylaşınca görünür." }),
        box, el("div", { class: "actions" }, [go])]);
      box.focus();
    }

    function report() {
      const reasons = [["inappropriate", "Uygunsuz"], ["fraud", "Dolandırıcılık"], ["misleading", "Yanıltıcı"], ["other", "Diğer"]];
      let pick = null;
      const btns = reasons.map(([k, label]) => el("button", { type: "button", class: "room-chip", text: label, onclick: (ev) => {
        pick = k; for (const b of btns) b.classList.toggle("on", b === ev.currentTarget);
      } }));
      const note = el("input", { type: "text", class: "room-phone", maxlength: "300", placeholder: "Kısa not (isteğe bağlı)" });
      const go = el("button", { type: "button", class: "btn primary", text: "Şikâyet et", onclick: async () => {
        if (!pick) return fail(new Error("Bir sebep seç."));
        go.disabled = true; clearErr();
        try {
          await call(opts, "POST", opts.base + "/report", Object.assign({ reason: pick }, note.value.trim() ? { note: note.value.trim() } : {}));
          foot.hidden = false;
          go.closest(".rcard").replaceWith(el("div", { class: "rcard ok", text:
            "Şikâyetin alındı. Yalnız karşı tarafın son mesajlarının kopyası incelenir; kimliğin ona gösterilmez." }));
        } catch (e) { go.disabled = false; fail(e); }
      } });
      inlineForm([el("div", { class: "rk", text: "Şikâyet et" }), el("div", { class: "room-chips" }, btns), note,
                  el("div", { class: "actions" }, [go])]);
    }

    let blockArmed = false;
    async function block(btn) {
      if (!blockArmed) { blockArmed = true; btn.textContent = "Konuşma kapanır. Emin misin? Tekrar dokun"; return; }
      btn.disabled = true; clearErr();
      try {
        const data = await call(opts, "POST", opts.base + "/block");
        if (data.room || data.items) apply(data);
        else { feed.replaceChildren(el("div", { class: "rsys", text: data.message || "Konuşma kapatıldı." })); composer.hidden = true; stop(); }
      } catch (e) { btn.disabled = false; fail(e); }
    }

    async function nudge(btn) {
      btn.disabled = true; clearErr();
      try {
        const r = await call(opts, "POST", opts.base + "/nudge");
        btn.replaceWith(el("a", { class: "btn small primary", href: r.wa, target: "_blank", rel: "noopener",
                                  text: "WhatsApp'tan haber ver" }));
      } catch (e) { btn.disabled = false; fail(e); }
    }

    async function summarize(btn) {
      btn.disabled = true; clearErr();
      try {
        const s = await call(opts, "POST", opts.base + "/summary");
        const box = el("div", { class: "whisper" }, [
          el("div", { class: "wk", text: "Vekilin · yalnız sana görünür" }),
          el("div", { text: s.summary }),
          s.questions && s.questions.length ? el("div", { class: "muted small", text: "Cevapsız: " + s.questions.join(" · ") }) : null,
        ]);
        extra.prepend(box);
      } catch (e) { fail(e); }
      btn.disabled = false;
    }

    send.addEventListener("click", () => postMessage(input.value));
    input.addEventListener("input", clearErr);
    input.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); postMessage(input.value); }
    });

    function stop() { if (timer) clearInterval(timer); timer = null; }
    timer = setInterval(() => {
      if (!host.isConnected) return stop();
      if (document.visibilityState === "visible" && !busy) load(true);
    }, POLL_MS);
    if (opts.initial) apply(opts.initial); else load();
    return { reload: load, stop };
  }

  window.N3Room = { mount };
})();
