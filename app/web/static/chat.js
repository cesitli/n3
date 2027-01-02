/* N3 vekil arayüzü.
 * Ana ekran: "Ne halletmemi istersin?" → tek cümle (yazı veya ses) → iş açılır.
 * İş ekranı: yaşayan iş kartı (bilinenler + çekirdeğin kurduğu plan) ve "şimdi" alanı
 * (bekleyen kart, bağlantılar veya teklifler). Kart içeriği her zaman metin olarak basılır. */
(function () {
  "use strict";
  const { render, el, chips, placeFields, picUrl, toJpeg, photoField } = window.N3Cards;
  const NOTICE_VERSION = "v5";     // v5: sohbet kişisel bilgisi çıkarılarak hemen öğrenmede kullanılır; işleme değiştiği için herkese bir kez yeniden sorulur
  const KEY_NOTICE = "n3_notice";
  const KEY_MEMBER = "n3_uye";     // bu tarayıcıda bir hesap açıktı (yalnız "1"; numara ya da ad tutulmaz)
  const POLL_MS = 45000;
  const PANEL = document.getElementById("panel");      // araç ekranı: sohbetin içine taşınır (seatPanel), o an sayfada olmasa da aynı öğedir
  const $ = (id) => (id === "panel" ? PANEL : document.getElementById(id));
  const Flow = window.N3Flow;      // işlem penceresi; Flow.embed: bu sayfa bir pencerenin içinde
  const HOME_LABEL = Flow.embed ? "Pencereyi kapat" : "İşlerime dön";
  /* Tam sayfa geçiş ve yenileme: pencerenin içindeysek üstteki sayfa yapar */
  const leave = (href) => { if (Flow.embed) Flow.tell("go", { href }); else location.href = href; };
  const reload = () => { if (Flow.embed) Flow.tell("reload"); else location.reload(); };

  const BLOCKS_EXTRA = {};   // panel blokları (aşağıda doldurulur)

  let current = null; // açık işin kimliği
  let poll = null;

  function store(k, v) { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch (_) {} }
  function read(k) { try { return localStorage.getItem(k); } catch (_) { return null; } }

  function errorText(status, body) {
    // Uygulamanın kendi hataları Türkçedir; "Not Found" gibi çerçeve iletileri kullanıcıya gösterilmez.
    if (body && typeof body.detail === "string" && !/^(Not Found|Method Not Allowed)$/.test(body.detail)) return body.detail;
    if (status === 404 || status === 405) return "Bu adım şu an açılamadı. Sayfayı yenileyip tekrar deneyin.";
    if (status === 429) return "Çok hızlı gidiyoruz. Biraz bekleyip tekrar deneyin.";
    if (status === 422 && body && Array.isArray(body.detail)) {
      // Sunucunun tanımadığı alan: ekran dosyaları yenilenmiş, sunucu eski sürümle çalışıyor (yarım kalan güncelleme)
      if (body.detail.some((x) => x && x.type === "extra_forbidden")) return "Site güncellemesi yarım kalmış: ekran yeni, sunucu eski sürümde. Yazdıkların bu ekranda duruyor; sunucu yeniden başlayınca tekrar dene.";
      const at = body.detail.map((x) => ((x && x.loc) || []).filter((p) => p !== "body").join(" › ")).filter(Boolean);
      if (at.length) return "Şu bilgi kabul edilmedi: " + [...new Set(at)].slice(0, 3).join(", ") + ". Kontrol edip tekrar deneyin.";
    }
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

  /* Oturumun süresi dolunca aynı anda düşen istekler tek misafir oturumu açar; geç gelen 401 yenisini ezmez. */
  let sessionNo = 0, renewing = null;
  function renewSession() {
    if (!renewing) renewing = startGuest().then(() => { sessionNo++; nameCache = null; }).finally(() => { renewing = null; });
    return renewing;
  }

  /* Hesabı olan kişinin oturumu kapandıysa sessizce misafire dönmez: şifresiyle girmesi önerilir, telefonu yeniden
     doğrulatılmaz. Vazgeçerse misafir sürer ve bir daha sorulmaz. true: hesabına girdi. */
  let memberAsk = null;
  function askMember() {
    if (!memberAsk && read(KEY_MEMBER)) {
      memberAsk = loginDialog({ title: "Oturumun kapanmış", stay: true,
        intro: "Hesabın ve işlerin duruyor. Numaran ve şifrenle gir; telefonunu yeniden doğrulaman gerekmez. Vazgeçersen misafir olarak devam edersin." })
        .then((v) => { memberAsk = null; if (!v) store(KEY_MEMBER, null); return v; });
    }
    return memberAsk;
  }
  let sending = 0;   // giriş penceresini bekleyen gönderim: girince sayfa yenilenmez, gönderim hesapla sürer

  /* Oturum yoksa (401) ve aydınlatma metni okunduysa yeni misafir oturumu açıp bir kez tekrar dener. */
  async function api(method, path, body, retried, share) {
    const no = sessionNo;
    const r = await fetch(path, {
      method, credentials: "same-origin", headers: { ...(body ? { "Content-Type": "application/json" } : {}), ...(share ? { "X-N3-Share": String(share) } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (r.status === 401 && !retried && read(KEY_NOTICE) === NOTICE_VERSION) {
      if (no === sessionNo) await renewSession();
      if (method === "GET") return api(method, path, body, true);
      sending++;
      try {
        const back = await askMember();
        const out = await api(method, path, body, true);
        if (back) loadRail();
        return out;
      } finally { sending--; }
    }
    const data = await r.json().catch(() => null);
    // Paylaşılan sayfaya ilk kez gelen: sayfayı görür; aydınlatma metni ilk isteğini gönderirken sorulur, yazdıkları durur
    if (r.status === 401 && visiting()) {
      if (method !== "GET" && await noticeDialog()) return api(method, path, body);
      const e = new Error("Göndermek için önce kısa bilgilendirmeyi geçmen gerekiyor.");
      e.status = 401;
      throw e;
    }
    // Telefon doğrulaması gereken adım (L2): kayıt son onay anında istenir; doğrulanınca istek yinelenir.
    if (r.status === 403 && r.headers.get("X-N3-Need") === "phone" && !retried) {
      if (await verifyPhone()) {
        const out = await api(method, path, body, true);
        loadRail();   // sol şerit ve üst çubuk artık misafir göstermez
        return out;
      }
    }
    // İşlem ücreti olan adım (150): tutar gösterilir, kişi onaylarsa aynı istek onayıyla yinelenir. Hangi işlem olduğu önemli değildir.
    if (r.status === 402 && r.headers.get("X-N3-Need") === "share" && data && data.share && data.share.kurus !== share) {
      if (await askShare(data.share)) return api(method, path, body, retried, data.share.kurus);
    }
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
    const icon = button.classList.contains("cbtn"); // ikonlu düğme: yazı yerine durum sınıfı
    const text = button.querySelector(".lbl") || button;
    const label = icon ? button.getAttribute("aria-label") : text.textContent;
    const setLabel = (t) => { if (icon) button.setAttribute("aria-label", t); else text.textContent = t; };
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
        rec = null; setLabel(label); button.classList.remove("on");
        if (onDone && input.value.trim()) onDone();
      };
      rec.onerror = () => {};
      setLabel("Dinliyorum… bitir");
      button.classList.add("on");
      try { rec.start(); } catch (_) { rec = null; setLabel(label); button.classList.remove("on"); }
    });
  }

  /* ---------- Görünümler ---------- */
  // Sekme başlığı: sunucunun yazdığı başlık yalnız ilk açılan adresindir; gezinince ekranınki yazılır
  const SITE = "Çeşitli İlanlar", FIRST = { path: location.pathname, title: document.title };
  let newsCount = 0;      // görülmemiş haber: sekme adının başında "(2)"
  const setTitle = (t) => { document.title = (newsCount ? `(${newsCount}) ` : "") + (t ? `${t} · ${SITE}` : location.pathname === FIRST.path ? FIRST.title : SITE); };

  function show(view) {
    setTitle(null);
    $("home").hidden = view !== "home";
    document.body.classList.toggle("on-home", view === "home");
    $("job").hidden = view !== "job";
    document.body.classList.toggle("panel-only", view === "panel");
    $("panel").hidden = view !== "panel";
    // Kredim, Stok, Takvim ... ayrı sayfa değildir: istenen, sohbette vekilin cevabı olarak açılır, yazma kutusu altta durur.
    // Yalnız bağlantıyla açılan, oturum istemeyen sayfalarda (iş durumu, paket, oylama, belge) yoktur.
    const talkHere = view === "panel" && !/^\/(ie|pk|oy|b)\//.test(location.pathname);
    $("panel-ask").hidden = !talkHere;
    if (!talkHere && PANEL.parentElement === $("home-say")) $("panel-ask").before(PANEL);
    if (talkHere && $("ask-form").parentElement !== $("panel-ask")) {
      if (!$("home").classList.contains("talking")) {      // ana ekranda süren konuşma, açılan ekranın altında devam eder
        $("home-say").replaceChildren();
        delete $("home-say").dataset.chat; delete $("home-say").dataset.turns;
      }
      $("panel-ask").append($("home-say"), $("ask-form"));
    } else if (!talkHere && $("ask-form").parentElement !== $("home")) {
      $("jobs-box").before($("home-say"));
      $("jobs-box").after($("ask-form"));
    }
    document.body.classList.remove("on-kayit");
    const stay = talkHere && seatPanel();
    talkFace();
    $("to-home").hidden = false;
    $("to-panel").hidden = view === "panel";
    if (view !== "job") { stopPoll(); current = null; boardReset(); setAccent(null); }
    railOpen(false);
    if (!stay) window.scrollTo(0, 0);
  }

  /* Açılan araç konuşmanın sonuna gelir: dokunularak açıldıysa adı kişinin sözü gibi üstünde durur. Önceki aracın yerinde
     onu yeniden açan küçük bir düğme kalır. Aynı ekran yenilenirse yeri değişmez. */
  let seat = null, toolAsked = false;
  function seatPanel() {
    const box = $("home-say"), path = location.pathname, here = PANEL.parentElement === box, asked = toolAsked;
    toolAsked = false;
    if (here && seat === path && !asked) return;
    if (here && seat && seat !== path && PANEL.previousElementSibling && PANEL.previousElementSibling.matches(".bubble.me")) {
      const old = seat, h = PANEL.querySelector("h1");
      PANEL.before(el("button", { type: "button", class: "chip eski-arac", text: `${(TOOLS[old] || [])[0] || (h && h.textContent) || "Önceki ekran"} · yeniden aç`, onclick: () => go(old) }));
    }
    if (seat !== path) PANEL.replaceChildren();
    seat = path;
    answered(box, false);
    if (asked && TOOLS[path]) box.append(say(TOOLS[path][0], "me"));
    box.append(PANEL);
    box.dataset.chat = "1";
    (asked && TOOLS[path] ? PANEL.previousElementSibling : PANEL).dataset.asked = "1";      // ekran oraya bakar (follow)
    if (asked) followNow();
    return asked;      // konuşma varken ekran başa atlamaz, yeni gelene iner
  }

  /* Sohbet yüzü: konuşma başlayınca ekranda yalnız konuşma ve altta yazma kutusu kalır. Tür listesi ve alt bilgi silinmez,
     ekranın altında durur. Konuşma alanı, üstündekiler ve kutu düşülünce ekranı tam dolduracak kadar yüksektir (--ust). */
  const ASK_HINT = $("ask-input").placeholder;
  function talkFace() {
    const panel = !$("panel-ask").hidden, talking = !$("home").hidden && $("home").classList.contains("talking");
    document.body.classList.toggle("talking", talking);
    const hint = onRecord() ? (isPhone() ? "Bunu sor ya da iste…" : "Bu sayfayla ilgili sor ya da ne istediğini yaz…")
      : !panel && !talking ? ASK_HINT : isPhone() ? "Vekiline yaz…" : "Vekiline yaz: iş başlat, soru sor, işini takip et…";
    if ($("ask-input").placeholder !== hint) $("ask-input").placeholder = hint;
    if (!talking && !panel) return;
    const over = talking ? $("home-say").getBoundingClientRect().top + scrollY : talkTop() + 16;
    $("home-say").style.setProperty("--ust", Math.round(over + 16 + $("ask-form").offsetHeight + 16) + "px");
  }
  // Sayfa kayarken üstte sabit duran çubuğun yüksekliği (telefonda logo, bilgisayarda üyelik düğmeleri)
  const talkTop = () => Math.max(...[...document.querySelectorAll(".top, .topline")].map((x) => (getComputedStyle(x).position === "sticky" ? x.offsetHeight : 0)));
  // Konuşmanın bittiği yer (yazma kutusunun altı); sayfanın sonu değil, onun altında alt bilgi vardır
  const talkEnd = () => $("home-say").getBoundingClientRect().bottom + scrollY + 16 + $("ask-form").offsetHeight + 16;
  new MutationObserver(talkFace).observe($("home"), { attributes: true, attributeFilter: ["class"] });
  const faces = new ResizeObserver(talkFace);
  for (const x of [$("ask-form"), ...document.querySelectorAll(".top, .topline")]) faces.observe(x);

  /* ---------- Sol şerit: roller ve o roldeki açık işler (Claude/ChatGPT'deki proje listesi gibi) ---------- */
  const KEY_RAIL = "n3_rail_off";
  const ACCENTS = ["#D08A2E", "#8B6FD6", "#3B8FCF", "#D4664A", "#2F9E6B", "#C45C9E"];
  function accentFor(role) {
    const r = (role || "Kişisel").trim();
    if (r === "Kişisel") return "#7A9A2E";
    let h = 0;
    for (const ch of r) h = (h * 31 + ch.codePointAt(0)) >>> 0;
    return ACCENTS[h % ACCENTS.length];
  }
  function setAccent(role) { document.documentElement.style.setProperty("--accent", accentFor(role)); }

  function railOpen(on) {
    document.body.classList.toggle("rail-open", on);
    $("rail-scrim").hidden = !on;
    $("rail-toggle").setAttribute("aria-expanded", on ? "true" : "false");
  }
  function railHide(off) {
    document.body.classList.toggle("rail-off", off);
    $("rail-show").hidden = !off;
    store(KEY_RAIL, off ? "1" : null);
  }

  let railJobs = [];
  let railDone = [];   // son sonuçlananlar (denklemin "= Sonuç" tarafı)
  /* İşin durumu tek bakışta: seni bekliyor / çalışıyor / teklif geldi / yayında */
  const WAITS_YOU = ["collect", "confirm", "pick_providers", "setup", "supply_ready", "doc_draft"];
  function jobState(j) {
    if (j.closed) return { cls: j.result && j.result.matched ? "ok" : "no", label: (j.result && j.result.label) || "Sonuçlandı" };
    if (j.phase === "fulfil") return { cls: "live", label: "Devam ediyor" };
    if (j.phase === "steps") return j.your_turn ? { cls: "you", label: "Sıra sende" } : { cls: "run", label: "Adım adım ilerliyor" };
    if (j.quotes) return { cls: "ready", label: j.quotes + " teklif geldi" };
    if (j.running && j.phase !== "supply_live") return { cls: "run", label: "Arkada çalışıyor" };      // toplu yükleme sürüyor: beklenen kişi değil, iştir
    if (j.listed && ["pick_providers", "awaiting_quotes"].includes(j.phase)) return { cls: "live", label: j.bids ? `${j.bids} teklif · ${bidTl(j.best_bid)}` : j.supply ? "İlan yayında" : "Talep yayında" };
    if (j.planning && j.phase === "gathering") return { cls: "live", label: "Yanıt bekleniyor" };
    if (j.undecided && j.phase === "collect") return { cls: "you", label: "Seçimini bekliyor" };
    if (WAITS_YOU.includes(j.phase)) return { cls: "you", label: "Seni bekliyor" };
    if (j.page_renew && j.page_renew.ended) return { cls: "you", label: "Süresi doldu" };
    if (j.phase === "supply_live") return { cls: "live", label: "Yayında" };
    if (j.phase === "booking_live") return { cls: "live", label: "Yayında" };
    return { cls: "run", label: "Çalışıyor" };
  }
  const stateDot = (st) => el("span", { class: "sdot " + st.cls, "aria-hidden": "true" });
  const statePill = (st) => el("span", { class: "spill " + st.cls }, [stateDot(st), el("span", { text: st.label })]);

  /* Kaç zaman önce: 5 dk, 3 sa, 2 g */
  function ago(iso) {
    const t = Date.parse(iso || "");
    if (!t) return "";
    const m = Math.max(0, Math.round((Date.now() - t) / 60000));
    return m < 1 ? "şimdi" : m < 60 ? m + " dk" : m < 1440 ? Math.round(m / 60) + " sa" : Math.round(m / 1440) + " g";
  }

  /* Sol şerit: sade gezinme. Rollerim (dokununca ortadaki akış, son işler ve sağdaki liste o role süzülür) ve son işler. */
  /* Etkin rol (A4): anahtarla tutulur ("personal", "ebeveyn" ...). "*" = Tümü, yalnız açıkça seçilince.
     Seçili rol adreste de durur (?rol=). Orta akış, sağdaki İşler ve yeni iş bağlamı yalnız o rolündür. */
  const KEY_ROLE = "n3_role_key";
  const ALL = "*";
  const urlRole = new URLSearchParams(location.search).get("rol");
  let roleFilter = (urlRole && /^(\*|[a-z][a-z0-9_]{1,39})$/.test(urlRole) ? urlRole : null) || read(KEY_ROLE) || "personal";
  let roleChosen = !!(urlRole || read(KEY_ROLE));   // kullanıcı rolü açıkça seçti: yeni iş o role açılır
  const roleOf = (j) => j.role_key || "personal";
  const inRole = (j) => roleFilter === ALL || roleOf(j) === roleFilter;
  const roleNames = new Map([["personal", "Kişisel"]]);
  const roleName = (k) => (k === ALL ? "Tümü" : roleNames.get(k) || "Kişisel");
  function roleUrl() {
    if (current || location.pathname !== "/") return;
    const q = new URLSearchParams(location.search);
    if (roleFilter === "personal") q.delete("rol"); else q.set("rol", roleFilter);
    const qs = q.toString();
    history.replaceState(null, "", "/" + (qs ? "?" + qs : "") + location.hash);
  }
  /* Yazma kutusunda kişinin hangi rolüyle yazdığı durur; oradan da değişir (tek rolü olana gösterilmez) */
  function paintAskRole() {
    const box = $("ask-role");
    box.hidden = roleNames.size < 2;
    box.replaceChildren(...[...roleNames.entries()].map(([k, label]) => el("option", { value: k, text: label + " olarak" })), el("option", { value: ALL, text: "Bütün rollerimle" }));
    box.value = roleFilter;
  }
  $("ask-role").addEventListener("change", (ev) => setRole(ev.target.value));
  function setRole(key) {
    roleFilter = key || "personal";
    roleChosen = true;
    store(KEY_ROLE, roleFilter);
    roleUrl();
    Eq.role(true);
    paintStarters();
    rolePane = null;
    paintRail();
    if (boardTab === "role" && !$("board").hidden) loadRolePane();
  }
  /* Sağ panelde seçili rolün ayrıntıları (Rol sekmesi): sayfası, bu roldeki işler, hızlı işler, araçlar, mesleği ve
     belgeleri, o rolde hatırlananlar. Ortadaki ekran değişmez; "Tümü"nde tek bir rol olmadığı için sekme gizlidir. */
  const KEY_ROLEPANE = "n3_role_off";      // kişi Rol sekmesini kapattı: rol seçince kendiliğinden açılmaz, düğmesiyle açılır
  let roleSeq = 0, rolePane = null;
  async function loadRolePane() {
    const key = roleFilter, seq = ++roleSeq;
    rolePaneHead();
    if (key === ALL || Flow.embed) return;
    let r = null;
    try { r = (await api("GET", "/v1/roles/" + encodeURIComponent(key))).role; } catch (_) { /* işler ve ad yine görünür */ }
    if (seq !== roleSeq) return;
    rolePane = r;
    paintRolePane(r || { key, label: roleName(key) }, false);
  }
  /* Bilgi sunucudan sekme açılınca gelir; sekmenin kendisi ve işler hemen hazırdır */
  function rolePaneHead() {
    $("btab-role").textContent = roleFilter === ALL ? "Rol" : roleName(roleFilter);
    if (roleFilter === ALL || Flow.embed) { rolePane = null; $("board-role").replaceChildren(); boardSync(); }
    else if (rolePane && rolePane.key === roleFilter) paintRolePane(rolePane, false);
    else paintRolePane({ key: roleFilter, label: roleName(roleFilter) }, true);
  }
  function paintRolePane(r, waiting) {
    const jobs = railJobs.filter((j) => roleOf(j) === r.key);
    const wait = jobs.filter((j) => ["you", "ready"].includes(jobState(j).cls));
    const part = (title, kids) => { const xs = kids.filter(Boolean); return xs.length ? el("section", { class: "rp-sec" }, [title ? el("h3", { class: "rsec", text: title }) : null, ...xs].filter(Boolean)) : null; };
    const jobRow = (j) => { const st = jobState(j); return el("a", { class: "rjob", href: "/is/" + j.intent_id }, [
      el("span", { class: "t" }, [stateDot(st), el("span", { text: j.title })]), el("span", { class: "s " + st.cls, text: st.label })]); };
    const dot = el("span", { class: "rdot" }); dot.style.background = accentFor(r.label);
    $("board-role").replaceChildren(...[
      el("div", { class: "rp-head" }, [dot, el("h2", { text: r.label }), el("span", { class: "muted small", text: jobs.length ? `${jobs.length} süren iş` + (wait.length ? ` · ${wait.length} seni bekliyor` : "") : "Süren iş yok" })]),
      waiting ? el("p", { class: "muted small", text: "Rolün bilgileri geliyor…" }) : null,
      r.proposed ? part("Bu rol senin mi?", [roleButtons(r.key, () => { loadRail(); loadRolePane(); })]) : null,
      !waiting && (r.page || !r.proposed) ? part("Sayfan", [el("div", { class: "rbtns-row" }, [rolePageButton(r)]),
        r.page ? null : el("p", { class: "muted small", text: "Sayfanı kurunca randevu, sipariş ya da teklif alırsın; müşteri defteri, iş emirleri, paketler ve gelir-gider defteri de burada açılır." })]) : null,
      part("Bu roldeki işler", [...(wait.length ? wait : jobs).slice(0, 4).map(jobRow),
        jobs.length > (wait.length ? wait : jobs).slice(0, 4).length ? el("button", { type: "button", class: "link-btn small", text: `Hepsini gör (${jobs.length})`, onclick: () => { setTab("jobs"); boardSync(); } }) : null]),
      part("Hızlı işler", (r.starters || []).length ? [el("div", { class: "chips" }, r.starters.map((t) => el("button", { type: "button", class: "chip", text: t,
        onclick: () => { document.body.classList.remove("board-full"); boardSync(); if ($("home").hidden) go("/"); $("ask-input").value = t; ask(); } })))] : []),
      part("Araçlar", (r.tools || []).map((t) => el("a", { class: "rtool", href: t.href, title: t.sub || "" }, [el("span", {}, [el("b", { text: t.title }), el("span", { class: "muted small rp-sub", text: t.label })]),
        t.badge ? el("span", { class: "rbadge", text: String(t.badge), "aria-label": t.badge + " bekleyen" }) : null].filter(Boolean)))),
      part("Henüz kullanmadıkların", (r.more || []).map(moreTool)),
      r.can_occupation && !r.proposed ? part("Mesleğin ve belgelerin", [occupationRow(r), qualificationRow(r)]) : null,
      part("Bu rolde yaptıkların", (r.actions || []).length ? [el("ul", { class: "acts" }, r.actions.map((a) => el("li", {}, [el("span", { text: a.label }),
        el("span", { class: "muted small", text: `${a.count} iş` + (a.open ? ` · ${a.open} açık` : "") })])))] : []),
      (r.memories || []).length ? part("Bu rolde hatırladıklarım", [memoryList(r.memories)].flat()) : null,
      waiting ? null : el("p", { class: "muted small", text: "Her rolün bilgisi ayrı tutulur; biri ötekine sen izin vermeden geçmez." })].filter(Boolean));
    boardSync();
  }
  /* İçinde henüz kayıt olmayan araç: adı, ne işe yaradığı ve kendi sayfası */
  const moreTool = (t) => el("a", { class: "rtool more", href: t.href }, [el("span", {}, [el("b", { text: t.title }), el("span", { class: "muted small rp-sub", text: t.sub })])]);
  /* Rolün bilgisi değişti (meslek, belge, hafıza): açık olan yer yenilenir */
  function roleChanged() { if (!$("panel").hidden) loadPanel(); if (rolePane) loadRolePane(); }
  function showRolePane(asked) {
    if (roleFilter === ALL || Flow.embed) return;
    if (asked) store(KEY_ROLEPANE, null);
    if (!asked && (isPhone() || read(KEY_ROLEPANE) === "1")) return;      // telefonda ana ekranın üstünü kapatmaz
    boardOpen("role");
  }
  function paintRail() {
    const counts = new Map([["personal", 0]]);
    for (const j of railJobs) {
      const k = roleOf(j);
      roleNames.set(k, j.role || "Kişisel");
      counts.set(k, (counts.get(k) || 0) + 1);
    }
    if (roleFilter !== ALL && !counts.has(roleFilter) && railLoaded) counts.set(roleFilter, 0);
    const btn = (key, label, n) => {
      const on = roleFilter === key;
      const dot = el("span", { class: "rdot" + (key === ALL ? " all" : "") });
      if (key !== ALL) dot.style.background = accentFor(label);
      // Ortadaki akış o role süzülür, sağda o rolün ayrıntıları açılır; bir işin içindeyken Tümü sağdaki İşler listesini açar.
      return el("button", { type: "button", class: "rrole" + (on ? " on" : ""), "aria-pressed": String(on),
        onclick: () => {
          const other = key !== ALL && key !== roleFilter;
          setRole(key);
          // Başka role geçince ortada eski rolün kaydı kalmaz: o rolün ana ekranı açılır (geri tuşu kayda döner)
          if (other && $("home").hidden) { railOpen(false); go("/"); }
          else if (current && key === ALL) boardOpen("jobs");
          else railOpen(false);
          showRolePane(false);
        } },
        [dot, el("span", { text: label }), n ? el("span", { class: "n", text: String(n) }) : null]);
    };
    // Seçili rolün altında ayrıntılarını açan satır (telefonda da)
    const about = (k) => (k === roleFilter && !Flow.embed ? [el("button", { type: "button", class: "rrole-more", text: "Rolün ayrıntıları", "aria-label": `Rolün ayrıntıları: ${roleName(k)}`,
      onclick: () => { railOpen(false); showRolePane(true); } })] : []);
    $("rail-roles").replaceChildren(...[...counts.entries()].flatMap(([k, n]) => [btn(k, roleName(k), n), ...about(k)]),
      btn(ALL, "Tümü", railJobs.length));
    rolePaneHead();      // işler değişti: ayrıntıda da güncel
    $("rail-list").replaceChildren(...railGroups());
    paintAskRole();
    paintSuggestions();   // rol değiştiyse loadSuggestions o rolünkini getirir (paintHomeFeed)
    Eq.role();
    if (lastTools) paintTools(lastTools);   // açık aracın işareti adresle güncel kalır
    paintJobsPanel();
    paintHomeFeed();
  }
  /* Sol kenarda işler üç grupta: Sende bekleyen (onayın, seçimin) · Sürüyor (karşı taraf ya da vekil çalışıyor) ·
     Sonuçlandı (iş bir sonuçla kapandı). Her iş bir sonuçla kapanır; açık uçlu liste yoktur. */
  function railGroups() {
    const mine = railJobs.filter(inRole).sort((a, b) => String(b.updated_at || "").localeCompare(String(a.updated_at || "")));
    const wait = [], run = [];
    for (const j of mine) (["you", "ready"].includes(jobState(j).cls) ? wait : run).push(j);
    const row = (j) => {
      const st = jobState(j);
      return el("a", { class: "rjob" + (j.intent_id === current ? " on" : ""), href: "/is/" + j.intent_id,
        "aria-current": j.intent_id === current ? "page" : null }, [
        el("span", { class: "t" }, [stateDot(st), el("span", { text: j.title })]),
        el("span", { class: "s " + st.cls, text: st.label })]);
    };
    const doneRow = (d) => el("a", { class: "rjob done" + (d.intent_id === current ? " on" : ""), href: "/is/" + d.intent_id,
      title: d.label, "aria-current": d.intent_id === current ? "page" : null }, [
      el("span", { class: "t" }, [el("span", { class: "sdot " + (d.matched ? "ok" : "no"), "aria-hidden": "true" }), el("span", { text: d.title })]),
      el("span", { class: "s", text: d.label + (d.at ? " · " + ago(d.at) : "") })]);
    const group = (title, items, paint, more) => items.length ? el("section", { class: "rgrp" }, [
      el("h3", { class: "rsec" }, [el("span", { text: title }), el("span", { class: "n", text: String(items.length) })]),
      ...items.slice(0, more).map(paint)]) : null;
    const out = [group("Sende bekleyen", wait, row, 8), group("Sürüyor", run, row, 6), group("Sonuçlandı", railDone, doneRow, 5)].filter(Boolean);
    return out.length ? out : [el("p", { class: "rail-empty", text: roleFilter !== ALL && railJobs.length ? "Bu rolde süren iş yok." : "Henüz işin yok." })];
  }

  /* Misafir: giriş ve kayıt her ekranda görünür (sağ üst ve sol alt). Üye: sol altta kimlik ve Panelim. */
  let viewerPainted = null;
  function paintViewer(v) {
    const guest = !!v && v.verified === false;
    $("authbar").hidden = !guest;
    document.body.classList.toggle("guest", guest);
    if (v && !guest) store(KEY_MEMBER, "1");
    else if (guest && read(KEY_MEMBER) && !memberAsk) askMember().then((ok) => { if (ok && !sending) reload(); });
    if (viewerPainted === guest) return;
    viewerPainted = guest;
    if (!guest) return paintIdentity();
    $("rail-foot").replaceChildren(el("div", { class: "guestcard" }, [
      el("span", { class: "gc-h" }, [el("span", { class: "ava guest", "aria-hidden": "true", text: "?" }),
        el("span", {}, [el("b", { text: "Misafirsin" }), el("span", { class: "s", text: "İşlerin yalnız bu cihazda" })])]),
      el("button", { type: "button", class: "btn dark", text: "Kayıt ol", onclick: signup }),
      el("button", { type: "button", class: "btn", text: "Giriş yap", onclick: () => loginDialog() }),
      el("span", { class: "s", text: "Kayıt olunca buradaki işlerin hesabına taşınır." }),
    ]));
  }
  /* Araçlar: yalnız verisi olan işletme araçları (sunucu: /v1/me/tools); bekleyen varsa sayısı. Yeni bir araç
     modül olarak eklenince burada kendiliğinden görünür. */
  let toolsAsked = false;   // sayfa başına bir kez (araç listesi seyrek değişir)
  let lastTools = null, toolsOpen = false;
  function paintTools(r) {
    lastTools = r;
    const list = (r && r.tools) || [], more = (r && r.more) || [];
    const box = $("rail-tools");
    box.hidden = !list.length && !more.length;
    // Henüz kullanılmayan araçlar da bulunur: kapalı bir satırda, ne işe yaradıklarıyla
    const rest = more.length ? el("details", { class: "rtools-more" }, [el("summary", { class: "rtool", text: `Diğer araçlar · ${more.length}` }), ...more.map(moreTool)]) : null;
    if (rest) { rest.open = toolsOpen || more.some((t) => t.href === location.pathname); rest.addEventListener("toggle", () => { toolsOpen = rest.open; }); }
    box.replaceChildren(...(list.length || rest ? [el("h3", { class: "rsec" }, [el("span", { text: "Araçlar" })]),
      ...list.map((t) => el("a", { class: "rtool" + (location.pathname === t.href ? " on" : ""), href: t.href, title: t.label },
        [el("span", { text: t.title }), t.badge ? el("span", { class: "rbadge", text: String(t.badge), "aria-label": t.badge + " bekleyen" }) : null])), rest].filter(Boolean) : []));
  }

  /* Kimlik menüsü (sol alt): kim olarak çalıştığın (kendin ya da adına çalışabildiğin kurumlar) ve hesabın. */
  function paintIdentity() {
    const name = actingName || "Sen";
    const btn = el("button", { type: "button", class: "idbtn", "aria-haspopup": "menu", "aria-expanded": "false" }, [
      el("span", { class: "ava", "aria-hidden": "true", text: name.charAt(0).toLocaleUpperCase("tr") }),
      el("span", { class: "idname" }, [el("b", { text: name }), el("span", { class: "s", text: actingName ? "kurum adına" : "kişisel" })]),
      el("span", { class: "idmore", "aria-hidden": "true", text: "▾" })]);
    const menu = el("div", { class: "idmenu", role: "menu", hidden: true });
    btn.onclick = async () => {
      const open = menu.hidden;
      menu.hidden = !open;
      btn.setAttribute("aria-expanded", String(open));
      if (!open) return;
      let o = null;
      try { o = await api("GET", "/v1/orgs"); } catch (_) {}
      const orgsList = ((o && o.orgs) || []).filter((x) => x.act_as);
      const who = (label, sub, on, click) => el("button", { type: "button", role: "menuitemradio", "aria-checked": String(on),
        class: "iditem" + (on ? " on" : ""), onclick: click }, [el("span", {}, [el("b", { text: label }), el("span", { class: "s", text: sub })]),
        on ? el("span", { class: "idok", "aria-hidden": "true", text: "✓" }) : null]);
      const link = (label, href) => el("a", { role: "menuitem", class: "iditem link", href, text: label });
      menu.replaceChildren(
        el("span", { class: "idsec", text: "Kim olarak?" }),
        who("Sen", "kişisel", !actingName, (e) => (actingName ? orgSelf(e.currentTarget) : (menu.hidden = true))),
        ...orgsList.map((x) => who(x.name, [x.type_label, x.role_label].filter(Boolean).join(" · ") || "kurum",
          o && o.acting === x.id, (e) => (o.acting === x.id ? (menu.hidden = true) : orgAct(x.id, e.currentTarget)))),
        el("hr", {}),
        link("Panelim", "/panelim"), link("Kredim", "/kredim"),
        el("button", { type: "button", role: "menuitem", class: "iditem link", text: "Çıkış yap", onclick: logout }));
    };
    $("rail-foot").replaceChildren(el("div", { class: "idbox" }, [menu, btn]));
  }
  // Kimlik menüsü dışına dokununca ya da Esc ile kapanır (dinleyiciler bir kez kurulur)
  function idClose(focus) {
    const menu = document.querySelector(".idmenu"), btn = document.querySelector(".idbtn");
    if (!menu || menu.hidden) return;
    menu.hidden = true;
    btn.setAttribute("aria-expanded", "false");
    if (focus) btn.focus();
  }
  document.addEventListener("click", (e) => { if (!e.target.closest(".idbox")) idClose(false); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") idClose(true); });

  /* Başka sekmede kayıt olduysa ya da girdiyse bu sekme eski kalmıştır: numara sorulmaz, sayfa yenilenir. */
  const memberNow = () => api("GET", "/v1/me/profile").then((r) => r.verified === true, () => false);
  addEventListener("storage", (e) => { if (e.key === KEY_MEMBER && e.newValue && viewerPainted) loadRail(); });
  async function signup() { if (await memberNow() || await verifyPhone("Telefonunla kayıt ol")) reload(); }
  function addBusiness() {
    // İşletme sayfası kurmak da sözlükteki bir işlem: sohbetten açılır, ekran kodda sabit değil.
    if (location.pathname !== "/") go("/");
    ask({ text: "İşletmem için sayfa kurmak istiyorum" });
  }

  /* Bir işi açınca etkin rol o işin rolü olur (Tümü seçiliyse dokunulmaz): listeler işle uyumlu kalır */
  function followJobRole(d) {
    if (roleFilter === ALL || !d || Flow.embed) return;   // pencere, alttaki sayfanın rolünü değiştirmez
    const k = d.role_key || "personal";
    if (k !== roleFilter) { roleNames.set(k, d.role || "Kişisel"); roleFilter = k; store(KEY_ROLE, k); paintRail(); }
  }
  /* Sağ paneldeki İşler: duruma göre gruplar (Seni bekleyenler, İncelemeye hazır, Çalışıyor, Yayında) */
  const FIND_SAYS = [["you", "Beni bekleyen işler"], ["ready", "Teklif gelen işlerim"], ["live", "Yayındaki işlerim"]];
  const GROUPS = [["you", "Seni bekleyenler"], ["ready", "İncelemeye hazır"], ["run", "Çalışıyor"], ["live", "Yayında"]];
  const groupOpen = {};
  function stateIcon(st) {
    const ic = el("span", { class: "sicon " + st.cls, "aria-hidden": "true" });
    return ic;
  }
  function jobItem(j) {
    const st = jobState(j);
    const a = el("a", { class: "bjob" + (j.intent_id === current ? " on" : ""), href: "/is/" + j.intent_id }, [
      stateIcon(st),
      el("span", { class: "bj-main" }, [
        el("span", { class: "bj-top" }, [el("span", { class: "bj-t", text: j.title }), el("span", { class: "bj-ago", text: ago(j.updated_at) })]),
        el("span", { class: "bj-s", text: j.status || st.label }),
        el("span", { class: "bj-chips" }, [roleChip(j.role), j.quotes ? el("span", { class: "bchip", text: j.quotes + " teklif" }) : null,
          outBadge(j)]),
      ]),
    ]);
    hoverable(a, j);
    if (!j.outputs) return a;
    // Genişleyen kart: özet bağlantı, küçük önizlemeler, tıklanınca durum rozetli liste
    const wrap = el("div", { class: "bjob-wrap" + (expanded[j.intent_id] ? " open" : "") });
    const more = el("div", { class: "bj-more" });
    const caret = el("button", { type: "button", class: "bj-caret", "aria-expanded": String(!!expanded[j.intent_id]),
      "aria-label": "Ürettiklerini göster" });
    caret.addEventListener("click", () => {
      expanded[j.intent_id] = !expanded[j.intent_id];
      wrap.classList.toggle("open", expanded[j.intent_id]);
      caret.setAttribute("aria-expanded", String(expanded[j.intent_id]));
      if (expanded[j.intent_id]) fillMore(more, j);
    });
    wrap.append(a, caret, more);
    if (expanded[j.intent_id]) fillMore(more, j);
    return wrap;
  }
  const expanded = {};
  const outCache = {};
  function summaryOf(items) {
    const n = (k) => items.filter((x) => x.kind === k).length;
    const parts = [];
    if (n("quote")) parts.push(n("quote") + " teklif");
    const links = items.filter((x) => x.kind === "link");
    if (links.length) parts.push(`${links.length} bağlantı` + (links.some((x) => x.tone === "wait") ? ` · ${links.filter((x) => x.tone === "wait").length} bekliyor` : ""));
    if (n("listing")) parts.push("ilan yayında");
    if (n("interest")) parts.push(n("interest") + " ilgilenen");
    if (n("document")) parts.push("belge kesildi");
    return parts.slice(0, 2).join(" · ") + (parts.length > 2 ? ` +${parts.length - 2}` : "");
  }
  async function fillMore(box, j) {
    let items = outCache[j.intent_id];
    if (!items) {
      box.replaceChildren(el("span", { class: "muted small", text: "Getiriliyor…" }));
      try { items = outCache[j.intent_id] = (await api("GET", `/v1/jobs/${encodeURIComponent(j.intent_id)}/outputs`)).items || []; }
      catch (e) { box.replaceChildren(el("span", { class: "muted small", text: e.message })); return; }
    }
    const list = el("div", { class: "bj-list", hidden: true }, items.map((x) => el("a", { class: "bj-row", href: x.href || "/is/" + j.intent_id,
      onclick: (ev) => { if (x.href) return; ev.preventDefault(); const then = () => { if (x.kind === "quote") showQuotes(j.intent_id); else boardOpen("pano"); };
        if (current === j.intent_id) then(); else { go("/is/" + j.intent_id); setTimeout(then, 700); } } }, [
      el("span", { class: "bjr-t", text: x.title }),
      el("span", { class: "bjr-m" }, [outIcon(x.kind), el("span", { class: "opill " + (x.tone || ""), text: x.status || "" }),
        x.source ? el("span", { text: "· " + x.source }) : null, x.amount ? el("b", { class: "bjr-n", text: x.amount }) : null]),
    ])));
    const sum = el("button", { type: "button", class: "bj-sum", "aria-expanded": "false" }, [outIcon(items[0] ? items[0].kind : "quote"),
      el("span", { text: summaryOf(items) || "Henüz bir şey yok" })]);
    sum.addEventListener("click", () => { list.hidden = !list.hidden; sum.setAttribute("aria-expanded", String(!list.hidden)); });
    box.replaceChildren(sum, thumbs(items, j), list);
  }
  /* Küçük önizlemeler: teklif tablosu ve yayındaki ilan (gerçek veriden çizilir, görsel değil) */
  function thumbs(items, j) {
    const quotes = items.filter((x) => x.kind === "quote");
    const listing = items.find((x) => x.kind === "listing");
    const out = [];
    if (quotes.length) out.push(el("button", { type: "button", class: "thumb", "aria-label": "Teklifleri karşılaştır", onclick: () => {
      if (current === j.intent_id) showQuotes(j.intent_id); else { go("/is/" + j.intent_id); setTimeout(() => showQuotes(j.intent_id), 700); } } }, [
      el("span", { class: "th-h", text: "Teklifler" }),
      ...quotes.slice(0, 3).map((q) => el("span", { class: "th-r" }, [el("span", { text: q.title.replace(/^Teklif · /, "") }), el("b", { text: q.amount || "—" })])),
    ]));
    if (listing) out.push(el("a", { class: "thumb", href: listing.href }, [
      el("span", { class: "th-h", text: "İlan" }), el("span", { class: "th-big", text: listing.title.replace(/^İlan · /, "") }),
      el("span", { class: "opill " + listing.tone, text: listing.status })]));
    const doc = items.find((x) => x.kind === "document");
    if (doc) out.push(el("a", { class: "thumb", href: doc.href }, [
      el("span", { class: "th-h", text: "Belge" }), el("span", { class: "th-big", text: doc.title }),
      doc.sub ? el("b", { text: doc.sub }) : null, el("span", { class: "opill " + doc.tone, text: doc.status })].filter(Boolean)));
    return out.length ? el("div", { class: "thumbs" }, out) : el("span");
  }
  /* "+N" rozeti: işin ürettikleri (teklif, bağlantı, ilan, ilgilenen). Dokununca simgeli liste açılır. */
  const OUT_ICON = {
    quote: '<path d="M4 7h16v10H4z"/><path d="M8 12h8"/>',
    link: '<path d="M10 14a4 4 0 005.7 0l3-3a4 4 0 00-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 00-5.7 0l-3 3a4 4 0 005.7 5.7l1-1"/>',
    listing: '<path d="M4 10v4h3l6 4V6L7 10z"/><path d="M17 9a4 4 0 010 6"/>',
    interest: '<circle cx="12" cy="8" r="3.5"/><path d="M5 20a7 7 0 0114 0"/>',
    document: '<path d="M6 3h9l3 3v15H6z"/><path d="M9 10h6M9 14h6M9 18h4"/>',
  };
  function outIcon(kind) {
    const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("width", "16"); s.setAttribute("height", "16"); s.setAttribute("viewBox", "0 0 24 24");
    s.setAttribute("fill", "none"); s.setAttribute("stroke", "currentColor"); s.setAttribute("stroke-width", "1.8");
    s.setAttribute("aria-hidden", "true");
    s.innerHTML = OUT_ICON[kind] || OUT_ICON.quote; // sabit simge, kullanıcı verisi değil
    return s;
  }
  function outBadge(j) {
    if (!j.outputs) return null;
    const b = el("span", { class: "bchip obadge", role: "button", tabindex: "0", "aria-haspopup": "menu",
      "aria-label": `Bu işin ürettikleri: ${j.outputs}`, text: "+" + j.outputs });
    const open = (ev) => { ev.preventDefault(); ev.stopPropagation(); openOutputs(b, j); };
    b.addEventListener("click", open);
    b.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") open(ev); });
    return b;
  }
  let outFor = null;
  function closeOutputs() { $("outmenu").hidden = true; outFor = null; }
  async function openOutputs(anchor, j) {
    const m = $("outmenu");
    if (outFor === anchor && !m.hidden) return closeOutputs();
    hideHover();
    outFor = anchor;
    m.replaceChildren(el("div", { class: "om-wait", text: "Getiriliyor…" }));
    m.hidden = false;
    place(m, anchor);
    let items = [];
    try { items = (await api("GET", `/v1/jobs/${encodeURIComponent(j.intent_id)}/outputs`)).items || []; }
    catch (e) { m.replaceChildren(el("div", { class: "om-wait", text: e.message })); return; }
    if (outFor !== anchor) return;
    if (!items.length) { m.replaceChildren(el("div", { class: "om-wait", text: "Henüz bir şey yok." })); return; }
    m.replaceChildren(...items.map((x) => {
      const row = el("a", { class: "om-row", role: "menuitem", href: x.href || "/is/" + j.intent_id }, [
        outIcon(x.kind), el("span", { class: "om-t", text: x.title }), x.sub ? el("span", { class: "om-s", text: x.sub }) : null]);
      row.addEventListener("click", (ev) => {
        if (x.href) { closeOutputs(); return; } // ilan sayfası: normal bağlantı
        ev.preventDefault(); closeOutputs();
        const then = () => { if (x.kind === "quote") showQuotes(j.intent_id); else boardOpen("pano"); };
        if (current === j.intent_id) then(); else { go("/is/" + j.intent_id); setTimeout(then, 700); }
      });
      return row;
    }));
    place(m, anchor);
  }
  function place(m, anchor) {
    const r = anchor.getBoundingClientRect();
    const w = m.offsetWidth, h = m.offsetHeight;
    let x = r.right - w, y = r.bottom + 6;
    if (y + h > innerHeight - 8) y = Math.max(8, r.top - h - 6);
    x = Math.max(8, Math.min(x, innerWidth - w - 8));
    m.style.left = x + "px"; m.style.top = y + "px";
  }

  function roleChip(role) {
    const dot = el("span", { class: "rdot" });
    dot.style.background = accentFor(role);
    return el("span", { class: "bchip" }, [dot, el("span", { text: role || "Kişisel" })]);
  }
  function paintJobsPanel() {
    if (current && expanded[current] === undefined) expanded[current] = true;
    const list = railJobs.filter(inRole);
    $("btab-n").textContent = list.length ? String(list.length) : "";
    if (!list.length) {
      $("board-jobs").replaceChildren(el("p", { class: "rail-empty", text: roleFilter !== ALL && railJobs.length ? `${roleName(roleFilter)} rolünde süren iş yok.` : "Henüz işin yok. Ortadaki kutuya bir cümle yaz." }),
        ...(archivedCount ? [archiveBox(archivedCount)] : []));
      return;
    }
    // Taslakta kalanlar: burada açılır ve geri alınır (Panelim'e gitmeye gerek yok)
    const arch = archivedCount ? el("details", { class: "bgroup closed-g" }, [el("summary", {}, [el("span", { text: `Taslakta kalan · ${archivedCount}` })]),
      el("div", { class: "bj-arch" }, [el("span", { class: "muted small", text: "Hiç ilerlemeyen ya da uzun süredir dokunulmayan taslaklar. Silinmez; geri alabilirsin." }),
        archiveBox(archivedCount)])]) : null;
    $("board-jobs").replaceChildren(...GROUPS.map(([cls, label]) => {
      const items = list.filter((j) => jobState(j).cls === cls);
      if (!items.length) return null;
      const d = el("details", { class: "bgroup" }, [el("summary", {}, [el("span", { text: `${label} · ${items.length}` })]), ...items.map(jobItem)]);
      d.open = groupOpen[cls] !== false;
      d.addEventListener("toggle", () => { groupOpen[cls] = d.open; });
      return d;
    }).filter(Boolean), ...(arch ? [arch] : []));
  }

  /* Ana ekranın üst şeridi: rol özeti ve süren işler tek satırda (yatay kayar). Önce seni bekleyenler;
     üstüne gelince ince durum kartı açılır. Ortadaki alan yalnız sohbete kalır. */
  function paintHomeFeed() {
    const box = $("home-feed");
    if (!box) return;
    if (!railJobs.length) { box.replaceChildren(); document.body.classList.remove("has-jobs"); return void loadSuggestions(); }   // son iş de kapandıysa önerisi kalkar
    document.body.classList.add("has-jobs");
    // Sol şeritte rol seçiliyse şerit yalnız o rolün işleridir
    const mine = railJobs.filter(inRole);
    const waiting = mine.filter((j) => jobState(j).cls === "you").length;
    const ready = mine.filter((j) => jobState(j).cls === "ready").length;
    const rl = roleFilter === ALL ? "Tümü" : roleName(roleFilter);
    const parts = [mine.length ? `${mine.length} süren iş` : "süren iş yok"];
    if (waiting) parts.push(`${waiting} seni bekliyor`);
    if (ready) parts.push(`${ready} teklif geldi`);
    const order = { you: 0, ready: 1, run: 2, live: 3 };
    const list = mine.sort((a, b) => order[jobState(a).cls] - order[jobState(b).cls]).slice(0, 12);
    // Rol adına dokununca rol süzgeci değişir (tümü <-> seçili rol)
    const head = el("button", { type: "button", class: "ts-sum", title: roleFilter === ALL ? "Kişisel işlere dön" : "Tüm rollerdeki işleri göster",
      onclick: () => setRole(roleFilter === ALL ? "personal" : ALL) }, [
      el("span", { class: "ts-role", text: rl }), el("span", { class: "ts-n", text: parts.join(" · ") })]);
    box.replaceChildren(head, el("div", { class: "ts-jobs" }, list.map((j) => {
      const st = jobState(j);
      const a = el("a", { class: "ts-job " + st.cls, href: "/is/" + j.intent_id, "aria-label": `${j.title}: ${st.label}` }, [
        stateDot(st), el("span", { class: "ts-t", text: j.title }),
        // "Seni bekliyor" noktanın renginden ve özetten okunur; teklif sayısı yazılır
        st.cls === "ready" ? el("span", { class: "ts-s", text: st.label }) : null, outBadge(j)].filter(Boolean));
      hoverable(a, j);
      return a;
    })));
    loadSuggestions();
  }

  /* Süren işlere uyan öneriler (ana ekranda, sohbet kutusunun altında): "Hepsi" her işten birer kart gösterir, her işin
     sekmesinde o işin 6 kaydı durur (en çok 3'ü sponsorlu; sponsorlu yoksa yeri öbür önerilerindir). Kaydırma yoktur.
     Kayda dokununca inceleme penceresi açılır. */
  const HOME_CARDS = 6, HOME_TABS = 4;
  let suggAt = 0, suggKey = "", sugg = null, suggTab = "", suggRound = 0, suggRole = "";
  const suggDone = new Map();   // rol -> { key, at, data }: rol değişip geri dönünce yeniden aranmaz
  async function loadSuggestions(force) {
    const box = $("home-sugg");
    if (!box) return;
    const key = railJobs.map((j) => j.intent_id + j.phase).join(",");
    if (!railJobs.length) { suggRound++; suggKey = ""; box.hidden = true; box.replaceChildren(); sugg = null; return; }   // yoldaki cevap kapanan işi geri getirmesin
    // Öneriler seçili rolün işlerinindir; Tümü'nde bütün rollerinki karışık gelir
    const role = roleFilter, url = "/v1/home/suggestions" + (role === ALL ? "" : "?rol=" + encodeURIComponent(role));
    if (role !== suggRole) {
      suggRole = role; suggTab = ""; suggAll = tabsAll = false; suggRound++;
      const was = suggDone.get(role);
      if (was && was.key === key) { sugg = was.data; suggKey = key; suggAt = was.at; }
      else {
        sugg = null; suggKey = ""; suggAt = 0;
        box.hidden = !railJobs.some(inRole);
        box.replaceChildren(el("div", { class: "hs-top" }, [el("h2", { class: "hs-h", text: "İşlerine uygun" })]), el("p", { class: "hs-note", text: LOOKING }));
      }
    }
    if (!force && key === suggKey && Date.now() - suggAt < 120000) return void paintSuggestions();
    suggKey = key; suggAt = Date.now();
    const round = ++suggRound;
    let r = null;
    try { r = await api("GET", url); }
    catch (_) { if (round === suggRound && !sugg) { box.hidden = true; suggKey = ""; } return; }
    if (round !== suggRound) return;
    sugg = r || {};
    const keep = () => suggDone.set(role, { key, at: suggAt, data: sugg });
    for (const x of sugg.items || []) if (x.sponsored) adsSeen.add(x.sponsorship_id);   // bunları sunucu saydı
    paintSuggestions();
    // Karşı tarafı henüz bilinmeyen işler (ilk kez): ekranı bekletmeden ikişer ikişer doldurulur
    const wait = (sugg.groups || []).filter((g) => g.pending);
    if (!wait.length) return void keep();
    const next = async () => {
      for (let g; (g = wait.shift()) && round === suggRound;) {
        try { Object.assign(g, { pending: false }, (await api("GET", "/v1/home/suggestions/" + encodeURIComponent(g.for_id))).group); }
        catch (_) { g.pending = false; }
        if (round === suggRound) paintSuggestions();
      }
    };
    await Promise.all([next(), next()]);
    if (round !== suggRound) return;
    try { const last = await api("GET", url); if (round === suggRound) { sugg = last; keep(); paintSuggestions(); } } catch (_) { /* eldekiler kalır */ }
  }
  let suggAll = false, tabsAll = false;
  function paintSuggestions() {
    const box = $("home-sugg");
    if (!box || !sugg || suggRole !== roleFilter) return;
    const jobs = new Map(railJobs.map((j) => [j.intent_id, j]));
    // Tümü'nde süren işler önde, Arşiv'dekiler sonda (seçili rolde liste zaten o rolündür)
    const mine = (g) => (jobs.has(g.for_id) ? inRole(jobs.get(g.for_id)) : false);
    const groups = [...(sugg.groups || [])].sort((a, b) => Number(mine(b)) - Number(mine(a)));
    const mixed = [...(sugg.items || []), ...(sugg.local || [])].sort((a, b) => (a.sponsored ? -1 : a.n) - (b.sponsored ? -1 : b.n));
    const waiting = (sugg.waiting || []).filter((x) => !(groups.find((g) => g.for_id === x.for_id) || {}).pending);
    box.hidden = !groups.length;
    if (box.hidden) return box.replaceChildren();
    if (groups.length === 1) suggTab = groups[0].for_id;
    else if (suggTab && !groups.some((g) => g.for_id === suggTab)) suggTab = "";
    const g = groups.find((x) => x.for_id === suggTab);
    const all = g ? g.items.map((x) => ({ ...x, for_id: g.for_id })) : mixed;
    const cards = (suggAll && !g ? all : all.slice(0, HOME_CARDS));
    countAds(cards);

    const tab = (id, text, title) => el("button", { type: "button", class: "hs-tab" + (suggTab === id ? " on" : ""), role: "tab", "aria-selected": String(suggTab === id),
      title: title || text, text, onclick: () => { suggTab = id; paintSuggestions(); } });
    let tabs = null;
    if (groups.length > 1) {
      // Arşivdeki iş, aynı adlı başka bir iş varken ayrı düğme olmaz; süren her işin kendi düğmesi durur
      const kinds = groups.filter((x, i) => x === g || mine(x) || groups.findIndex((y) => y.for === x.for) === i);
      const first = tabsAll ? kinds : kinds.slice(0, isPhone() ? 2 : HOME_TABS);
      if (g && !first.includes(g)) first.push(g);
      const rest = kinds.length - first.length;
      tabs = el("div", { class: "hs-tabs", role: "tablist", "aria-label": "İşe göre öneriler" }, [tab("", "Hepsi"), ...first.map((x) => tab(x.for_id, x.for)),
        rest || tabsAll ? el("button", { type: "button", class: "hs-tab more", "aria-expanded": String(tabsAll), text: tabsAll ? "Daha az" : `+${rest} iş`, onclick: () => { tabsAll = !tabsAll; paintSuggestions(); } }) : null].filter(Boolean));
    }
    const more = !g && mixed.length > HOME_CARDS ? el("button", { type: "button", class: "link-btn small", "aria-expanded": String(suggAll), text: suggAll ? "Daha az" : "Hepsini göster",
      onclick: () => { suggAll = !suggAll; paintSuggestions(); } }) : null;
    const open = g && g.items.length ? el("button", { type: "button", class: "link-btn small", text: "Hepsini incele", onclick: () => openReview(g.for_id) }) : null;
    box.replaceChildren(...[
      el("div", { class: "hs-top" }, [el("h2", { class: "hs-h", text: "İşlerine uygun" }), more || open].filter(Boolean)), tabs,
      cards.length ? el("div", { class: "hs-list" }, cards.map((x) => suggCard(x, !g))) : null,
      ...(g ? groupState(g) : [groups.some((x) => x.pending) ? el("p", { class: "hs-note", text: "Öbür işlerin için uygun kayıtlara bakıyorum…" }) : null,
        waitingLine("Yerini seçersen öneririm: ", waiting.filter((x) => x.needs_place)),
        waitingLine("Henüz uygun kayıt yok: ", waiting.filter((x) => !x.needs_place))]),
      cards.some((x) => x.node_id) ? el("p", { class: "hs-note", text: "Üye olmayan işletmeler açık veriden (Overture Maps Foundation)." }) : null].filter(Boolean));
  }
  /* Bir işin sekmesinde kart yoksa ya da eksikse nedeni ve yapılacak şey yazar */
  function groupState(g) {
    const job = (text) => el("a", { href: "/is/" + encodeURIComponent(g.for_id), onclick: inWindow(g.for_id), text });
    if (g.pending) return [el("p", { class: "hs-note", text: LOOKING })];
    if (g.needs_place) return [el("p", { class: "hs-note", text: "Yerini seç, yakınındakileri de göstereyim." }), placePicker(g.for_id, null, () => loadSuggestions(true))];
    if (g.items.length) return [];
    if (g.unclear) return [el("p", { class: "hs-note" }, [el("span", { text: "Ne yapacağımız henüz netleşmedi. " }), job("İşi aç"), el("span", { text: ", birkaç seçimle netleşince önerilerim gelir." })])];
    return [el("p", { class: "hs-note" }, [el("span", { text: g.setup ? "Sayfana uyan bir talep şu an yok; yayınlanınca burada görünür. " : "Bu iş için şu an uygun kayıt yok. " }), job("İşi aç")])];
  }
  function suggCard(x, withJob) {
    const start = x.listing_id || x.node_id;
    const open = (ev) => {
      if (ev && (ev.button || ev.metaKey || ev.ctrlKey || ev.shiftKey)) return;
      if (ev) ev.preventDefault();
      openReview(x.for_id, start);
    };
    const kids = [
      el("b", { class: "hs-t", text: x.title }),
      x.promo ? el("span", { class: "hs-promo", text: "Kampanya · " + x.promo }) : null,
      x.node_id ? el("span", { class: "hs-for", text: [x.label, x.where, x.km ? `~${x.km} km` : null].filter(Boolean).join(" · ") })
        : withJob ? null : el("span", { class: "hs-for", text: x.booking ? "Randevu alınabilir" : x.side === "demand" ? "Arıyor" : "Yayında" }),
      withJob ? el("span", { class: "hs-for", text: "↳ " + x.for }) : null].filter(Boolean);
    return x.sponsored ? sponsoredCard(x, kids, open) : el("a", { class: "hs-card", href: "/is/" + encodeURIComponent(x.listing_id || x.for_id), onclick: open }, kids);
  }
  /* Sponsorlu kayıt ekrana ilk gelişinde bir kez sayılır (kişiye bağlanmaz) */
  const adsSeen = new Set();
  function countAds(list) {
    const ids = [...new Set((list || []).filter((x) => x.sponsored && !adsSeen.has(x.sponsorship_id)).map((x) => x.sponsorship_id))].slice(0, 3);
    if (!ids.length) return;
    ids.forEach((i) => adsSeen.add(i));
    api("POST", "/v1/sponsored/seen", { ids }).catch(() => {});
  }
  const adClick = (x) => api("POST", "/v1/sponsored/" + encodeURIComponent(x.sponsorship_id) + "/click").catch(() => {});   // sayım isteğe bağlı
  /* Önerisi çıkmayan işler de söylenir: liste neden kısa, belli olsun */
  function waitingLine(text, jobs) {
    if (!jobs.length) return null;
    const show = jobs.slice(0, 3), rest = jobs.length - show.length;
    return el("p", { class: "hs-note" }, [el("span", { text }), ...show.flatMap((x, i) => [i ? document.createTextNode(", ") : null,
      el("a", { href: "/is/" + encodeURIComponent(x.for_id), onclick: inWindow(x.for_id), text: x.for })]).filter(Boolean),
      rest ? el("span", { text: ` ve ${rest} iş daha` }) : null].filter(Boolean));
  }

  /* Sponsorlu öneri: etiket her zaman görünür, "Neden?" ödeme ve sıralama ölçüsünü açıklar;
     vekil bunu kendi tavsiyesi gibi sunmaz. Tıklama sayılır (kişiye bağlanmaz), sonra kayıt açılır (pencerede). */
  function adRow(x) {
    const why = el("p", { class: "hs-whytext", text: x.why || "", hidden: true });
    return [el("div", { class: "hs-adrow" }, [
      el("span", { class: "hs-ad", text: "Sponsorlu" }),
      el("button", { type: "button", class: "hs-why", "aria-expanded": "false", text: "Neden?",
        onclick: (ev) => { why.hidden = !why.hidden; ev.currentTarget.setAttribute("aria-expanded", String(!why.hidden)); } }),
    ]), why];
  }
  function sponsoredCard(x, kids, open) {
    const [row, why] = adRow(x);
    return el("div", { class: "hs-card sponsored" }, [row,
      el("a", { class: "hs-link", href: "/is/" + encodeURIComponent(x.listing_id), onclick: open }, kids), why]);
  }

  /* İnce durum kartı (üstüne gelince / odaklanınca) */
  let hcTimer = null, hcFor = null;
  function hoverable(anchor, j) {
    const open = () => { clearTimeout(hcTimer); hcTimer = setTimeout(() => showHover(anchor, j), 220); };
    const close = () => { clearTimeout(hcTimer); hcTimer = setTimeout(hideHover, 160); };
    anchor.addEventListener("mouseenter", open);
    anchor.addEventListener("mouseleave", close);
    anchor.addEventListener("focus", open);
    anchor.addEventListener("blur", close);
  }
  function hideHover() { $("hovercard").hidden = true; hcFor = null; }
  function showHover(anchor, j) {
    if (matchMedia("(hover: none)").matches || !$("outmenu").hidden) return;
    const st = jobState(j);
    const hc = $("hovercard");
    hc.replaceChildren(
      el("div", { class: "hc-top" }, [stateIcon(st), el("b", { class: "hc-t", text: j.title }), statePill(st)]),
      el("p", { class: "hc-s", text: j.status || "" }),
      el("div", { class: "hc-foot" }, [roleChip(j.role), outBadge(j), el("span", { class: "muted small", text: ago(j.updated_at) }),
        el("a", { class: "btn hc-go", href: "/is/" + j.intent_id, text: "İşi aç" })]),
    );
    hc.hidden = false;
    hcFor = anchor;
    const r = anchor.getBoundingClientRect();
    const w = hc.offsetWidth, h = hc.offsetHeight;
    let x = r.left, y = r.top - h - 8;
    if (anchor.closest(".board")) { x = r.left - w - 12; y = r.top; }
    if (y < 8) y = r.bottom + 8;
    x = Math.max(8, Math.min(x, innerWidth - w - 8));
    y = Math.max(8, Math.min(y, innerHeight - h - 8));
    hc.style.left = x + "px"; hc.style.top = y + "px";
  }

  let archivedCount = 0;
  let railLoaded = false;
  /* Kişinin beklediği karar (138: belgesi onaylandı ya da onaylanmadı): ana ekranda durur, bakınca kalkar */
  function paintNews(news) {
    const box = $("home-news");
    if (!box) return;
    box.hidden = !news.length;
    box.replaceChildren(...news.map((x) => el("div", { class: "card group" + (x.state === "active" ? "" : " hot") }, [el("span", { text: x.say }),
      el("div", { class: "actions" }, [x.href ? el("a", { class: "btn primary", href: x.href, text: "Kontrol et" }) : el("button", { type: "button", class: "btn primary", text: "Belgeme bak", onclick: () => { box.hidden = true; $("ask-input").value = "belgem"; ask(); } })])])));
  }
  /* Haberler: karşı tarafın yaptığı (randevu, sipariş, teklif, mesaj, karar) ve yaklaşan ya da dolan süreler. Ana ekranın
     başında durur; bir işin içindeyken sol şeritte ve sekme adında sayısı görünür. "Bak" ya da "Tamam" deyince o durum bir
     daha çıkmaz; kaydın kendi sayfası açıksa haberi zaten görülmüştür. */
  const NEWS_TOP = 3;
  let heard = [], heardAll = false;
  const heardDone = (x) => { paintHeard(heard.filter((y) => y !== x)); return api("POST", "/v1/haberler/seen", { key: x.key, stamp: x.stamp }).catch(() => null); };
  function paintHeard(list) {
    const here = /^\/is\//.test(location.pathname) && !document.hidden;
    const open = here ? list.filter((x) => x.href === location.pathname) : [];
    heard = Flow.embed ? [] : list.filter((x) => !open.includes(x));
    if (!Flow.embed) for (const x of open) api("POST", "/v1/haberler/seen", { key: x.key, stamp: x.stamp }).catch(() => null);
    const row = $("rail-news"), n = heard.length;
    row.hidden = !n;
    row.querySelector(".rbadge").textContent = String(n);
    row.setAttribute("aria-label", `Haberler: ${n} yeni`);
    $("rail-toggle").classList.toggle("news", !!n);      // telefonda sol şerit kapalıyken de belli olur
    $("rail-toggle").setAttribute("aria-label", "Roller ve işler" + (n ? `, ${n} haber` : ""));
    const bare = newsCount ? document.title.slice(`(${newsCount}) `.length) : document.title;
    newsCount = n;
    document.title = (n ? `(${n}) ` : "") + bare;
    document.querySelectorAll(".hn-told").forEach((x) => x.remove());
    const some = heardAll ? heard : heard.slice(0, NEWS_TOP);
    (document.querySelector(".hn-push") || $("home-say")).before(...some.map((x) => el("div", { class: "card group hn-told" }, [el("b", { text: x.say }), x.title ? el("span", { class: "muted small", text: x.title }) : null,
      el("div", { class: "actions" }, [el("button", { type: "button", class: "btn primary", text: "Bak", onclick: async () => { await heardDone(x); openNews(x.href); } }),
        el("button", { type: "button", class: "btn", text: "Tamam", onclick: () => heardDone(x) })])].filter(Boolean))),
      ...(n > some.length ? [el("div", { class: "actions hn-told" }, [el("button", { type: "button", class: "chip", text: `${n - some.length} haber daha`, onclick: () => { heardAll = true; paintHeard(heard); } })])] : []));
  }
  /* ---------- Site kapalıyken bildirim (142) ----------
     Kişi isterse haberler telefonuna ya da bilgisayarına da düşer. İzni tarayıcı sorar; yalnız düğmeye basınca sorulur. */
  const KEY_PUSH = "n3_bildirim";      // "hayir": bir daha önerilmez (Panelim'den yine açılır)
  const Push = {
    can: () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window,
    /* iPhone ve iPad bildirime yalnız ana ekrana eklenen sitede izin verir */
    home: () => !Push.can() && /iPhone|iPad|Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1,
    async sub() {
      const reg = Push.can() && await navigator.serviceWorker.getRegistration("/");
      return reg ? reg.pushManager.getSubscription() : null;
    },
    on: async () => Push.can() && Notification.permission === "granted" && !!(await Push.sub().catch(() => null)),
    async open(key) {
      if (await Notification.requestPermission() !== "granted") throw new Error("Tarayıcın bildirime izin vermedi. Adres çubuğundaki site ayarlarından izin verip yeniden dene.");
      await navigator.serviceWorker.register("/sw.js");
      const reg = await Promise.race([navigator.serviceWorker.ready, new Promise((_, no) => setTimeout(() => no(new Error("Bu tarayıcıda bildirim açılamadı. Gizli pencere ya da bir eklenti engelliyor olabilir.")), 10000))]);
      const raw = atob(key.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - key.length % 4) % 4));
      const opt = { userVisibleOnly: true, applicationServerKey: Uint8Array.from(raw, (c) => c.charCodeAt(0)) };
      let sub;
      try { sub = await reg.pushManager.subscribe(opt); }
      catch (_) {      // eski anahtarla açılmış kayıt varsa bırakılıp yeniden alınır
        const old = await reg.pushManager.getSubscription();
        if (old) await old.unsubscribe();
        try { sub = await reg.pushManager.subscribe(opt); } catch (_e) { throw new Error("Bu tarayıcıda bildirim şu an açılamadı. Biraz sonra yeniden dene."); }
      }
      await api("POST", "/v1/bildirim", { endpoint: sub.endpoint });
      store(KEY_PUSH, null);
    },
    async close() {
      const sub = await Push.sub().catch(() => null);
      if (!sub) return;
      await api("POST", "/v1/bildirim/kapat", { endpoint: sub.endpoint }).catch(() => null);
      await sub.unsubscribe().catch(() => null);
    },
    /* Misafirken açan kişi kayıt olunca cihaz hesabına geçer */
    async keep(who) {
      if (sessionStorage.getItem(KEY_PUSH) === who || !(await Push.on())) return;
      sessionStorage.setItem(KEY_PUSH, who);
      await api("POST", "/v1/bildirim", { endpoint: (await Push.sub()).endpoint });
    },
  };
  if ("serviceWorker" in navigator) navigator.serviceWorker.addEventListener("message", (e) => { if (e.data && e.data.n3 === "haber") loadHeard(); });
  const PUSH_NOTE = "Tarayıcının bildirim servisine işinle ilgili hiçbir bilgi gitmez; yazıyı cihazın doğrudan siteden alır.";
  /* Haberlerin altında tek satırlık öneri: yalnız haberi olana, izin hiç sorulmamışsa */
  let pushKey;
  async function offerPush() {
    if (!heard.length || !Push.can() || Notification.permission !== "default" || read(KEY_PUSH)) return;
    if (pushKey === undefined) { try { pushKey = (await api("GET", "/v1/bildirim")).key; } catch (_) { return; } }
    if (!pushKey || !heard.length || document.querySelector(".hn-push")) return;
    const msg = el("div", { "aria-live": "polite" });
    const card = el("div", { class: "card group hn-push" }, [el("b", { text: "Site kapalıyken de haber vereyim mi?" }), el("span", { class: "muted small", text: PUSH_NOTE }),
      el("div", { class: "actions" }, [el("button", { type: "button", class: "btn primary", text: "Haber ver", onclick: async (ev) => {
        ev.target.disabled = true; msg.replaceChildren();
        try { await Push.open(pushKey); card.replaceChildren(el("b", { text: "Tamam. Yeni haber olunca bu cihaza bildirim düşecek." })); }
        catch (e) { ev.target.disabled = false; msg.replaceChildren(say(e.message, "err")); }
      } }), el("button", { type: "button", class: "btn", text: "İstemem", onclick: () => { store(KEY_PUSH, "hayir"); card.remove(); } })]), msg]);
    $("home-say").before(card);
  }
  /* Panelim: bu cihazda bildirim açık mı, aç ya da kapat */
  function pushBox(b) {
    const box = el("div", { class: "push-box" });
    const paint = async (err) => {
      const on = await Push.on();
      const no = !Push.can() || Notification.permission === "denied";
      box.replaceChildren(...[el("p", { class: "small", text: Push.home() ? "iPhone ve iPad'de önce siteyi ana ekrana ekle: Paylaş düğmesi, sonra “Ana Ekrana Ekle”. Oradan açınca bildirimi burada açabilirsin."
        : !Push.can() ? "Bu tarayıcı bildirimi desteklemiyor." : on ? "Bu cihazda açık. Site kapalıyken de yeni haberlerin buraya düşer."
          : no ? "Bu site için bildirim tarayıcında kapalı. Adres çubuğundaki site ayarlarından izin verip sayfayı yenile."
            : "Randevu, sipariş, teklif ve mesaj haberlerin site kapalıyken de bu cihaza düşsün. Gece yalnız bekletilemeyenler gelir." }),
      el("p", { class: "muted small", text: PUSH_NOTE }),
      on || !no ? el("div", { class: "actions" }, [el("button", { type: "button", class: "btn" + (on ? "" : " primary"), text: on ? "Bu cihazda kapat" : "Bildirimi aç", onclick: async (ev) => {
        ev.target.disabled = true;
        try { await (on ? Push.close() : Push.open(b.data.key)); paint(); } catch (e) { paint(e.message); }
      } })]) : null, err ? say(err, "err") : null].filter(Boolean));
    };
    paint();
    return section(b.title, [box]);
  }
  /* Uygulamanın içindeki adres sayfayı yenilemeden, takvim gibi araçların adresi kendi sayfasında açılır */
  const openNews = (href) => (/^\/(is\/|panelim)/.test(href) ? go(href) : location.assign(href));
  /* Sayfa açık dururken de haber gelsin: süren bir işi olan kişide, sekme görünürken ve sekmeye dönünce */
  let heardWatch = 0;
  async function loadHeard() {
    if (Flow.embed) return;
    try {
      const r = await api("GET", "/v1/haberler");
      if (JSON.stringify(r.news) !== JSON.stringify(heard)) paintHeard(r.news);
      offerPush();
      if (r.open && !heardWatch) heardWatch = setInterval(() => { if (!document.hidden) loadHeard(); }, POLL_MS);
      if (!r.open && heardWatch) { clearInterval(heardWatch); heardWatch = 0; }
    } catch (_) { /* sonraki turda */ }
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden && heardWatch) loadHeard(); });
  /* jobs: aynı açılışta zaten istenmiş /v1/jobs (route); verilmezse yeniden istenir. */
  async function loadRail(jobs) {
    // Arşiv yalnız "Taslakta kalan" sayısı içindir: sol taraf onu beklemez, gelince sayı eklenir
    api("GET", "/v1/jobs?archived=true").then((a) => ((a && a.jobs) || []).length, () => 0)
      .then((n) => { if (n !== archivedCount) { archivedCount = n; paintJobsPanel(); } });
    // Geç gelen ya da gelmeyen liste boş sanılmasın: beklerken ve hata olunca sol tarafta yazar
    const slow = railLoaded ? 0 : setTimeout(() => { if (!railLoaded) railNote("İşlerin geliyor…"); }, 1200);
    try {
      const r = await (jobs || api("GET", "/v1/jobs"));
      railJobs = (r && r.jobs) || [];
      railDone = (r && r.done) || [];
      takeStarts(r);
      paintNews((r && r.news) || []);
      loadHeard();
      Push.keep(r && r.viewer && r.viewer.verified ? "uye" : "misafir").catch(() => null);
      paintViewer(r && r.viewer);
      if (r && r.viewer && r.viewer.verified && !toolsAsked) { toolsAsked = true; api("GET", "/v1/me/tools").then(paintTools, () => paintTools(null)); }
      paintActing(r && r.acting);
      railLoaded = true;
      for (const k of Object.keys(outCache)) delete outCache[k]; // sayılar değişmiş olabilir
    } catch (e) {
      if (!railLoaded) {
        if (e.status === 401) railNote();      // aydınlatma metni ya da giriş zaten soruluyor
        else railNote("İşlerin şu an gelmedi.", true);
      }
      return;
    } finally { clearTimeout(slow); }
    paintRail();
    paintRunning();
  }
  /* Arkada süren ya da senin adımını bekleyen toplu iş (ürün yüklemesi): sormadan ana ekranın başında durur, kendini yeniler.
     "Gizle" o durum için geçerlidir; durum değişince yeniden görünür. */
  async function paintRunning() {
    if (Flow.embed) return;
    const tell = railJobs.filter((j) => j.tell).slice(0, 2), sign = (j) => j.intent_id + ":" + j.feed.filter((x) => x !== "busy").join(",");
    document.querySelectorAll(".hn-run").forEach((x) => { if (!tell.some((j) => j.intent_id === x.dataset.run)) x.remove(); });
    for (const j of tell) {
      if (document.querySelector(`.hn-run[data-run="${j.intent_id}"]`) || (read(KEY_HIDDEN) || "").split(" ").includes(sign(j))) continue;
      const box = el("div", { class: "hn-run", "data-run": j.intent_id });
      $("home-say").before(box);
      try {
        const r = await api("GET", `/v1/jobs/${encodeURIComponent(j.intent_id)}/control`), kids = renderBlocks(r.screen.blocks, { x: {}, tid: null });
        box.append(...kids, el("button", { type: "button", class: "btn quiet", text: "Gizle", onclick: () => { store(KEY_HIDDEN, [sign(j), ...(read(KEY_HIDDEN) || "").split(" ")].slice(0, 10).join(" ").trim()); box.remove(); } }));
      } catch (_) { box.remove(); }
    }
  }
  function railNote(text, again) {
    $("rail-list").replaceChildren(...[text ? el("p", { class: "rail-empty", role: "status", text }) : null,
      again ? el("button", { type: "button", class: "btn rail-again", text: "Yeniden dene", onclick: () => { railNote("İşlerin geliyor…"); loadRail(); } }) : null].filter(Boolean));
  }

  /* ---------- Sağ panel: sekmeler İşler · Pano · Bağlam ----------
     Ana ekranda (açık iş yokken) kapalı: işler zaten ortadaki akışta. Bir işin içinde Pano / Bağlam olarak açılır
     (masaüstünde kapatılabilir). İşte somut bir sonuç (öneri, teklif) gelince Pano sekmesi kendiliğinden açılır.
     Telefonda altta "2 teklif geldi" şeridi belirir, dokununca sayfa olarak açılır. */
  const KEY_BOARD = "n3_board_off";
  let boardOff = read(KEY_BOARD) === "1";
  let boardTab = "jobs";
  const isPhone = () => matchMedia("(max-width: 899px)").matches;
  function setTab(t) {
    boardTab = t;
    document.querySelectorAll(".btab").forEach((b) => {
      const on = b.dataset.tab === t;
      b.classList.toggle("on", on); b.setAttribute("aria-selected", String(on));
    });
    $("tab-jobs").hidden = t !== "jobs"; $("tab-role").hidden = t !== "role"; $("tab-pano").hidden = t !== "pano"; $("tab-info").hidden = t !== "info";
    if (t === "pano") $("btab-new").hidden = true;
    if (t === "role") loadRolePane();
  }
  let boardAsked = false;   // kullanıcı paneli açıkça istedi (Ara, İşler): ana ekranda da gösterilir
  function boardReset() {
    boardAsked = false;
    $("board-body").replaceChildren();
    $("board-info").replaceChildren();
    $("board-title").textContent = "";
    document.body.classList.remove("has-board", "board-full", "stage-wide");
    if (boardTab !== "jobs") setTab("jobs");
    boardSync();
  }
  function boardSync() {
    const res = $("board-body").childElementCount > 0;
    const info = $("board-info").childElementCount > 0;
    document.querySelector('.btab[data-tab="pano"]').hidden = !res;
    document.querySelector('.btab[data-tab="info"]').hidden = !info;
    const about = $("board-role").childElementCount > 0;
    document.querySelector('.btab[data-tab="role"]').hidden = !about;
    if ((boardTab === "pano" && !res) || (boardTab === "info" && !info) || (boardTab === "role" && !about)) setTab("jobs");
    document.body.classList.toggle("has-board", res);
    const full = document.body.classList.contains("board-full");
    // Ana ekranda ve Panelim'de kapalı başlar; yalnız bir işin içinde (/is/...) ya da sağ üstteki düğmeyle açılır.
    // (Ana ekranda bir sonuç hazırlanmışsa, or. tek mesajdan çıkan işlerin tablosu, düğmeyle görülür.)
    const home = !current && !boardAsked;
    $("board").hidden = isPhone() ? !(res || full) : (boardOff || home);
    document.body.classList.toggle("board-off", !isPhone() && (boardOff || home));
    $("board-open").hidden = isPhone() || !(boardOff || home);
    $("board-open").classList.toggle("has-new", !!(home && res));
    if ($("jb-info")) $("jb-info").setAttribute("aria-pressed", String(!$("board").hidden && boardTab === "info"));
  }
  function boardOpen(tab) {
    if (tab) setTab(tab);
    boardAsked = true;
    if (isPhone()) document.body.classList.add("board-full");
    else { boardOff = false; store(KEY_BOARD, null); }
    boardSync();
  }
  function boardToggle() {
    const showingInfo = !$("board").hidden && boardTab === "info" && (!isPhone() || document.body.classList.contains("board-full"));
    if (showingInfo) { setTab($("board-body").childElementCount ? "pano" : "jobs"); document.body.classList.remove("board-full"); boardSync(); }
    else boardOpen("info");
  }
  function boardShow(title, peek, nodes, opts = {}) {
    const fresh = $("board-body").childElementCount === 0;
    if (opts.replace !== false) $("board-body").replaceChildren();
    $("board-title").textContent = title;
    $("board-peek-t").textContent = peek || title;
    $("board-body").append(...nodes);
    // Yeni sonuç: Pano sekmesi kendiliğinden öne gelir (panel kapalıysa açılır)
    if (fresh) {
      setTab("pano");
      if (!isPhone() && boardOff) { boardOff = false; }
    }
    boardSync();
  }

  /* Sahne yuvası: panonun en üstü. Canlı ekran (ya da yedeği) burayı değiştirir; altındaki araçlar kalır. */
  function showStage(title, peek, node, live) {
    const fresh = $("board-body").childElementCount === 0;
    let slot = $("lv-slot");
    if (!slot) { slot = el("div", { id: "lv-slot", class: "lv-slot" }); $("board-body").prepend(slot); }
    slot.replaceChildren(node);
    if (live) slot.dataset.live = "1"; else delete slot.dataset.live;
    $("board-title").textContent = title;
    $("board-peek-t").textContent = peek || title;
    if (fresh) {
      setTab("pano");
      if (!isPhone() && boardOff) { boardOff = false; }
    }
    boardSync();
  }

  /* Canlı ekran: model işin o anki ekranını kurar (yerleşim + parçalar), çekirdek denetler.
   * Sohbet içi parçalar akışa, sahne yana ya da geniş alana düşer. Durum değişmedikçe sunucu kayıtlı ekranı verir. */
  let liveSeq = 0;
  async function liveScreen(d) {
    const id = d.intent_id, seq = ++liveSeq;
    const sk = N3Live.skeleton();
    $("thread").append(sk);
    let s = null;
    try { s = await api("POST", `/v1/jobs/${encodeURIComponent(id)}/screen`, {}); } catch (_) { /* ekran isteğe bağlı */ }
    sk.remove();
    if (!s || id !== current || seq !== liveSeq) return;
    const ctx = {
      say: (text) => { if (!text) return; $("add-input").value = text; addInfo(); },
      edit: () => openEdit(id),
      pick: d.phase === "fulfil" ? null : () => showQuotes(id),   // eşleşme sürerken yeniden seçim yok (035)
      tool: () => {
        const f = document.querySelector(".lv-tools");
        if (!f) return;
        f.open = true; boardOpen("pano"); f.scrollIntoView({ block: "nearest", behavior: "smooth" });
      },
    };
    const inl = N3Live.inline(s, ctx);
    if (inl) {
      const plan = $("thread").querySelector(".plancard");
      plan ? $("thread").insertBefore(inl, plan) : $("thread").append(inl);
    }
    const st = N3Live.stage(s, ctx);
    if (st) showStage(s.stage.title, s.stage.sub || s.stage.title, st, true);
    document.body.classList.toggle("stage-wide", !!st && s.layout === "full");
  }

  /* İşletme sayfasının okunur adresi (/is/<ad>-<ilçe>-<il>-<kısa-id>): kaydın kimliğini sunucu sayfaya yazar. */
  const SSR_PAGE = (() => {
    const mt = document.querySelector('meta[name="n3-listing"]');
    const id = mt && mt.getAttribute("content");
    return id && /^[0-9a-fA-F-]{36}$/.test(id) ? { path: location.pathname, id } : null;
  })();

  /* Adresler yol tabanlı: /is/<id> (iş veya yayındaki kayıt), /panelim, /. Eski #is-<id> adresleri çevrilir. */
  /* Kayıt pencereleri (inceleme, işletme) başka sayfaya geçince ekranda kalmaz: kalırsa sayfa arkada açılmış olur */
  function closeLooks() {
    document.querySelectorAll(".rv-wrap").forEach((x) => x.remove());
    document.querySelectorAll(".gw .gw-x").forEach((x) => x.click());
  }
  function go(path) {
    closeLooks();
    if (Flow.embed) {
      const m = /^\/is\/([0-9a-fA-F-]{36})(?:\?(.*))?$/.exec(path);
      if (m) { history.replaceState(null, "", `/is/${m[1]}?pencere=1${m[2] ? "&" + m[2] : ""}`); route(); }
      else if (path === "/") Flow.tell("close");
      else leave(path);
      return;
    }
    if (Flow.isOpen()) Flow.drop();
    if (location.pathname + location.hash !== path) history.pushState(null, "", path);
    toolAsked = path in TOOLS;
    route();
  }

  // Sayfa çizilirken hata çıkarsa ekran boş kalmaz: ne olduğu, yeniden deneme ve bildirme yolu görünür
  window.addEventListener("unhandledrejection", () => {
    if ($("panel").hidden || $("panel").children.length) return;
    $("panel").replaceChildren(el("div", { class: "card p-err" }, [say("Bu sayfa açılamadı.", "err"), el("div", { class: "actions" }, [
      el("button", { type: "button", class: "btn primary", text: "Tekrar dene", onclick: () => location.reload() }),
      el("button", { type: "button", class: "btn", text: "Bildir", onclick: () => feedbackDialog() })])]));
  });

  /* Araç ekranları: sohbetten yapılan değişiklik (stok girişi, gider kaydı ...) ekranda hemen görünsün diye içeriği
     yeniden çizilir; konuşma ve kaydırma yerinde kalır. Bu adreslere giden bağlantı sayfayı yenilemez, sohbet kesilmez. */
  const TOOLS = { "/kredim": ["Kredim", () => openCredit()], "/stok": ["Stok ve depolar", () => openStock()], "/musteriler": ["Müşteri defteri", () => openCustomers()],
    "/izinler": ["İzin ve çalışma planı", () => openLeaves()], "/takvim": ["Takvim", () => window.N3Calendar.open($("panel"), api)],
    "/kampanyalar": ["Kampanyalar", () => openPromos()], "/one-cikar": ["Öne çıkar", () => openSponsor()], "/gelir-gider": ["Gelir-gider defteri", () => openCashbook()],
    "/is-emirleri": ["İş emirleri", () => openWorkOrders()], "/paketler": ["Abonelik ve paketler", () => openPackages()], "/belgeler": ["Belgelerim", () => openDocuments()],
    "/panelim": ["Panelim", () => loadPanel()] };
  const repaintTool = () => { const t = !$("panel").hidden && TOOLS[location.pathname]; if (t) t[1](); };
  // Vekile bakılan ekran da söylenir ("burada ne yapabilirim", "bunu ekle"); davet bağlantısındaki anahtar gitmez
  const lookingAt = () => (!$("panel").hidden && /^\/(?!davet|kurum-davet|bayi-davet|ekip)[a-z0-9/-]{1,80}$/.test(location.pathname) ? { at: location.pathname } : {});

  let stepBack = false;   // geri tuşu
  let opened = false;   // sayfa açıldı mı: ilk iş listesi isteği sayfanın başındaki ön istekle (app/web FIRST_JOBS) aynıdır
  function route() {
    let cu;
    const jobsUrl = opened ? "/v1/jobs" : "/v1/jobs?ilk=1";
    opened = true;
    const old = /^#is-([0-9a-fA-F-]{36})$/.exec(location.hash);
    if (old) history.replaceState(null, "", "/is/" + old[1]);
    else if (location.hash === "#panelim") history.replaceState(null, "", "/panelim");
    // Müşterinin iş durumu sayfası: oturum ve kayıt gerekmez (yalnız görür ve tutarı onaylar)
    const ie = /^\/ie\/([A-Za-z0-9_-]{20,64})$/.exec(location.pathname);
    if (ie) { show("panel"); openWorkOrderPublic(ie[1]); return; }
    const pk = /^\/pk\/([A-Za-z0-9_-]{20,64})$/.exec(location.pathname);
    if (pk) { show("panel"); openPackagePublic(pk[1]); return; }
    const oy = /^\/oy\/([A-Za-z0-9_-]{20,64})$/.exec(location.pathname);
    if (oy) { show("panel"); openPollPublic(oy[1]); return; }
    const bt = /^\/b\/([A-Za-z0-9_-]{20,64})$/.exec(location.pathname);
    if (bt) { show("panel"); openDocumentPublic(bt[1]); return; }
    if (read(KEY_NOTICE) !== NOTICE_VERSION) return SSR_PAGE && location.pathname === SSR_PAGE.path ? openVisit(SSR_PAGE.id) : showNotice();
    document.body.classList.remove("on-visit");
    const jobs = api("GET", jobsUrl);   // sol taraf ve ana ekran aynı listeyi kullanır: tek istek
    loadRail(jobs);
    const m = /^\/is\/([0-9a-fA-F-]{36})$/.exec(location.pathname)
      || (SSR_PAGE && location.pathname === SSR_PAGE.path ? [null, SSR_PAGE.id] : null);
    const inv = /^\/davet\/([A-Za-z0-9_-]{20,64})$/.exec(location.pathname);
    const mem = /^\/ekip\/([0-9a-fA-F-]{36})$/.exec(location.pathname);
    Flow.fromAddress(m ? m[1] : null);
    if (m) openJob(m[1]);
    else if (inv) { show("panel"); openInvite(inv[1]); }
    else if ((cu = /^\/kurum-davet\/([A-Za-z0-9_-]{20,64})$/.exec(location.pathname))) { show("panel"); openOrgInvite(cu[1]); }
    else if ((cu = /^\/bayi-davet\/([A-Za-z0-9_-]{20,64})$/.exec(location.pathname))) { show("panel"); openDealerInvite(cu[1]); }
    else if (mem) { show("panel"); openMembership(mem[1]); }
    else if (location.pathname === "/yonetim") { show("panel"); openAdmin(); }
    else if (location.pathname === "/yonetim/ayarlar") { show("panel"); openAdminSettings(); }
    else if (location.pathname === "/yonetim/sablonlar") { show("panel"); openAdminTemplates(); }
    else if (location.pathname === "/musteriler") { show("panel"); openCustomers(); }
    else if (location.pathname === "/izinler") { show("panel"); openLeaves(); }
    else if (location.pathname === "/takvim") { show("panel"); window.N3Calendar.open($("panel"), api); }
    else if (location.pathname === "/stok") { show("panel"); openStock(); }
    else if (location.pathname === "/kampanyalar") { show("panel"); openPromos(); }
    else if (location.pathname === "/one-cikar") { show("panel"); openSponsor(); }
    else if (location.pathname === "/gelir-gider") { show("panel"); openCashbook(); }
    else if (location.pathname === "/kredim") { show("panel"); openCredit(); }
    else if (location.pathname === "/is-emirleri") { show("panel"); openWorkOrders(); }
    else if (location.pathname === "/paketler") { show("panel"); openPackages(); }
    else if (location.pathname === "/belgeler") { show("panel"); openDocuments(); }
    else if ((cu = /^\/belgeler\/([0-9a-fA-F-]{36})$/.exec(location.pathname))) { show("panel"); openDocument(cu[1]); }
    else if ((cu = /^\/musteriler\/([0-9a-fA-F-]{36})$/.exec(location.pathname))) { show("panel"); openCustomer(cu[1]); }
    else if (location.pathname === "/panelim") { show("panel"); loadPanel(); }
    else openHome(jobs, stepBack && $("ask-form").parentElement === $("panel-ask") && !!$("home-say").querySelector(".bubble"));
    stepBack = false;
    if (location.pathname === "/") { feedbackResults(); jobs.then((r) => { if (((r && r.jobs) || []).length) homeNews(); }, () => null); }
    if (!Flow.embed && new URLSearchParams(location.search).get("bildir") === "1") {   // başka sayfadan (alt bilgi, sohbet) gelen
      history.replaceState(null, "", location.pathname);
      feedbackDialog(feedbackCarried());
    }
  }

  /* Her rolün tek sayfası: "Sayfam" (varsa açar, yoksa kurar). Özel nitelikli rolde sayfa yalnız bağlantıyla açılır. */
  function rolePageButton(r) {
    const b = el("button", { type: "button", class: "chip", text: r.page ? (r.page.live ? "Sayfam · yayında" : "Sayfam · taslak") : "+ Sayfanı kur",
      title: r.link_only ? "Bu rolün sayfası yalnız paylaştığın bağlantıyla açılır" : "", onclick: async () => {
        b.disabled = true;
        try { const x = await api("POST", `/v1/roles/${encodeURIComponent(r.key)}/page`, {}); go("/is/" + x.intent_id); }
        catch (e) { b.disabled = false; b.replaceWith(say(e.message, "err")); }
      } });
    return b;
  }

  /* Rolün meslek kolu (resmî liste): öneriler rol adından gelir, kullanıcı seçer; listede yoksa sektörden seçer.
     Meslek kolu zorunlu değildir; seçilince rolün gereksinimleri ve eşleşmeleri buna göre çalışır. */
  function occupationRow(r) {
    const o = r.occupation;
    const box = el("div", { class: "occ" });
    const pick = el("div", { class: "occ-pick", hidden: true });
    const base = `/v1/roles/${encodeURIComponent(r.key)}/occupation`;
    const save = async (key, btn) => {
      for (const b of pick.querySelectorAll("button")) b.disabled = true;
      try { await api("POST", base, { occupation: key }); roleChanged(); }
      catch (e) { for (const b of pick.querySelectorAll("button")) b.disabled = false; pick.append(say(e.message, "err")); }
    };
    const chip = (x) => el("button", { type: "button", class: "chip" + (o && o.key === x.key ? " on" : ""),
      text: x.label, title: x.sector_label || "", onclick: (ev) => save(x.key, ev.target) });
    const open = async () => {
      if (!pick.hidden) { pick.hidden = true; return; }
      pick.hidden = false;
      pick.replaceChildren(el("p", { class: "muted small", text: "Yükleniyor…" }));
      let c;
      try { c = await api("GET", base + "s"); } catch (e) { pick.replaceChildren(say(e.message, "err")); return; }
      const list = el("div", { class: "occ-list" });
      const sectors = el("div", { class: "chips" }, (c.sectors || []).map((s) => el("button", { type: "button", class: "chip",
        text: s.label, onclick: async (ev) => {
          sectors.querySelectorAll(".chip").forEach((x) => x.classList.toggle("on", x === ev.target));
          list.replaceChildren(el("p", { class: "muted small", text: "Yükleniyor…" }));
          try {
            const x = await api("GET", base + "s?sector=" + encodeURIComponent(s.key));
            list.replaceChildren(el("p", { class: "muted small", text: `${s.label} içindeki meslek kolları:` }),
              el("div", { class: "chips" }, (x.occupations || []).map((y) => chip({ ...y, sector_label: s.label }))));
          } catch (e) { list.replaceChildren(say(e.message, "err")); }
        } })));
      const sug = c.suggestions || [];
      pick.replaceChildren(
        sug.length ? el("p", { class: "small", text: `“${r.label}” için uygun görünenler:` }) : el("p", { class: "muted small", text: `“${r.label}” adından bir meslek kolu çıkaramadım; aşağıdan seçebilirsin.` }),
        sug.length ? el("div", { class: "chips" }, sug.map(chip)) : null,
        el("details", { class: "occ-all", open: !sug.length }, [el("summary", { text: "Resmî listeden seç (sektör → meslek kolu)" }), sectors, list]),
        el("div", { class: "chips" }, [
          o ? el("button", { type: "button", class: "chip esc", text: "Meslek kolunu kaldır", onclick: (ev) => save(null, ev.target) }) : null,
          el("button", { type: "button", class: "chip esc", text: "Vazgeç", onclick: () => { pick.hidden = true; } })].filter(Boolean)));
    };
    box.append(el("div", { class: "occ-head" }, [
      el("span", { class: "muted small", text: "Meslek kolu:" }),
      o ? el("b", { class: "small", text: o.label, title: o.sector_label || "" }) : el("span", { class: "small", text: "seçilmedi" }),
      el("button", { type: "button", class: "chip", text: o ? "Değiştir" : "Seç", onclick: open })]), pick);
    return box;
  }

  /* Rolün resmî belgeleri (MYK ulusal yeterlilikleri gibi): öneriler rol adından ve meslek kolundan gelir,
     kullanıcı işaretler; listede yoksa sektörden seçer. Bu bir beyandır, doğrulama değildir. Belgenin zorunlu
     olduğu iş kaynağın kendi işaretiyle gösterilir. */
  function qualificationRow(r) {
    const cur = r.qualifications || [];
    const sel = new Map(cur.map((q) => [q.key, q]));
    const box = el("div", { class: "occ" });
    const pick = el("div", { class: "occ-pick", hidden: true });
    const base = `/v1/roles/${encodeURIComponent(r.key)}/qualifications`;
    const name = (q) => q.label + (q.level ? ` · Seviye ${q.level}` : "");
    const picked = el("p", { class: "small" });
    const paint = () => picked.replaceChildren(sel.size
      ? `Seçtiklerin (${sel.size}/10): ${[...sel.values()].map(name).join(", ")}` : "Henüz belge seçmedin.");
    const chips = [];
    const chip = (q) => {
      const b = el("button", { type: "button", class: "chip" + (sel.has(q.key) ? " on" : ""), "aria-pressed": sel.has(q.key) ? "true" : "false",
        title: [q.code, q.sector, q.mandatory ? "Belge zorunlu: " + q.mandatory : ""].filter(Boolean).join(" · "),
        onclick: () => {
          if (sel.has(q.key)) sel.delete(q.key);
          else if (sel.size < 10) sel.set(q.key, q);
          for (const c of chips) if (c.dataset.k === q.key) { c.classList.toggle("on", sel.has(q.key)); c.setAttribute("aria-pressed", sel.has(q.key) ? "true" : "false"); }
          paint();
        } }, [el("span", { text: name(q) }), q.mandatory ? el("span", { class: "tag", text: "zorunlu" }) : null].filter(Boolean));
      b.dataset.k = q.key;
      chips.push(b);
      return b;
    };
    const save = async (btn) => {
      btn.disabled = true;
      try { await api("POST", base, { keys: [...sel.keys()] }); roleChanged(); }
      catch (e) { btn.disabled = false; pick.append(say(e.message, "err")); }
    };
    const open = async () => {
      if (!pick.hidden) { pick.hidden = true; return; }
      pick.hidden = false;
      pick.replaceChildren(el("p", { class: "muted small", text: "Yükleniyor…" }));
      let c;
      try { c = await api("GET", base); } catch (e) { pick.replaceChildren(say(e.message, "err")); return; }
      chips.length = 0;
      const list = el("div", { class: "occ-list" });
      const sectors = el("div", { class: "chips" }, (c.sectors || []).map((s) => el("button", { type: "button", class: "chip",
        text: s.label, onclick: async (ev) => {
          sectors.querySelectorAll(".chip").forEach((x) => x.classList.toggle("on", x === ev.target));
          list.replaceChildren(el("p", { class: "muted small", text: "Yükleniyor…" }));
          try {
            const x = await api("GET", base + "?sector=" + encodeURIComponent(s.label));
            list.replaceChildren(el("p", { class: "muted small", text: `${s.label} içindeki belgeler:` }),
              el("div", { class: "chips" }, (x.items || []).map(chip)));
          } catch (e) { list.replaceChildren(say(e.message, "err")); }
        } })));
      const sug = c.suggestions || [];
      paint();
      pick.replaceChildren(
        el("p", { class: "muted small", text: "Sahip olduğun belgeleri işaretle. Bu senin beyanındır; belge numarası istenmez." }),
        sug.length ? el("p", { class: "small", text: `“${r.label}” için uygun görünenler:` }) : el("p", { class: "muted small", text: `“${r.label}” adından bir belge çıkaramadım; aşağıdan seçebilirsin.` }),
        sug.length ? el("div", { class: "chips" }, sug.map(chip)) : null,
        el("details", { class: "occ-all", open: !sug.length }, [el("summary", { text: "Resmî listeden seç (sektör → belge)" }), sectors, list]),
        picked,
        el("div", { class: "chips" }, [
          el("button", { type: "button", class: "chip on", text: "Kaydet", onclick: (ev) => save(ev.target) }),
          el("button", { type: "button", class: "chip esc", text: "Vazgeç", onclick: () => { pick.hidden = true; } })]));
    };
    box.append(el("div", { class: "occ-head" }, [
      el("span", { class: "muted small", text: "Belgelerim (MYK):" }),
      cur.length ? el("b", { class: "small", text: cur.map(name).join(", "), title: "Beyan" }) : el("span", { class: "small", text: "seçilmedi" }),
      el("button", { type: "button", class: "chip", text: cur.length ? "Değiştir" : "Ekle", onclick: open })]), pick);
    return box;
  }

  /* ---------- Panelim: kullanıcının kendi verisi (yalnız kendisi görür) ---------- */
  function section(title, kids) {
    return el("section", { class: "psec" }, [el("h2", { text: title }), ...kids]);
  }

  // Paneli sunucu kurar (yalnız içeriği olan bölümler, seni bekleyenler üstte, role göre sıra); burada çizilir.
  async function loadPanel() {
    let p;
    try { p = await api("GET", "/v1/me"); } catch (_) {
      // Panel hiç gelmediyse boş sayfa yerine ne olduğunu söyle (önceki içerik varsa olduğu gibi kalır)
      if (!$("panel").children.length) $("panel").replaceChildren(el("div", { class: "phead" }, [el("h1", { text: "Panelim" })]),
        el("p", { class: "muted", text: "Panelin şu an yüklenemedi." }),
        el("button", { type: "button", class: "chip", text: "Tekrar dene", onclick: () => { $("panel").replaceChildren(); loadPanel(); } }));
      return;
    }
    if (Array.isArray(p.starters) && p.starters.length) { roleStarters = p.role_starters || {}; paintStarters(p.starters); }
    const scr = p.screen || { blocks: [] };
    const head = (scr.blocks || []).find((b) => b.type === "header");
    const ctx = { x: {}, tid: null };
    const tabs = (scr.tabs || []).filter((t) => (t.blocks || []).length);
    const inTab = new Set(tabs.flatMap((t) => t.blocks));
    const byId = new Map((scr.blocks || []).map((b) => [b.id, b]));
    // Sekmesiz bloklar (seni bekleyenler, misafir kaydı) her zaman üstte; gerisi sekmelerde
    const top = renderBlocks((scr.blocks || []).filter((b) => b.type !== "header" && !inTab.has(b.id)), ctx);
    const kids = [el("div", { class: "phead" }, [el("h1", { text: head ? head.text : "Panelim" }),
      el("span", { class: "tag" + (p.verified ? " shared" : ""), text: (head && head.subtitle) || p.level })]), ...top];
    if (tabs.length) {
      if (!tabs.some((t) => t.id === panelTab)) panelTab = tabs[0].id;
      const panes = tabs.map((t) => el("div", { class: "ptab-pane", role: "tabpanel", id: "ptab-" + t.id, hidden: t.id !== panelTab },
        renderBlocks(t.blocks.map((id) => byId.get(id)).filter(Boolean), ctx)));
      const bar = el("div", { class: "ptabs", role: "tablist", "aria-label": "Panelim bölümleri" }, tabs.map((t) => {
        const on = t.id === panelTab;
        return el("button", { type: "button", class: "ptab" + (on ? " on" : ""), role: "tab", "aria-selected": String(on),
          "aria-controls": "ptab-" + t.id, text: t.title, onclick: () => {
            panelTab = t.id;
            bar.querySelectorAll(".ptab").forEach((x) => { const sel = x === bar.children[tabs.indexOf(t)]; x.classList.toggle("on", sel); x.setAttribute("aria-selected", String(sel)); });
            panes.forEach((x) => { x.hidden = x.id !== "ptab-" + t.id; });
          } });
      }));
      kids.push(bar, ...panes);
    } else kids.push(...renderBlocks((scr.blocks || []).filter((b) => b.type !== "header"), ctx));
    $("panel").replaceChildren(...kids);
    // "Cevapla" uyarısı doğrudan konuşmayı açar (115); kapanınca panel yenilenir
    const talk = /^(order|booking|deal|interest)-([0-9a-f-]{36})$/.exec(new URLSearchParams(location.search).get("konusma") || "");
    if (talk && location.pathname === "/panelim") { history.replaceState(null, "", "/panelim"); openTalk(talk[1], talk[2]).then(() => loadPanel()); }
    // Haberdeki "Bak": anlattığı bölüm açılır (ör. Randevularım)
    const part = /^[a-z_]{2,30}$/.exec(new URLSearchParams(location.search).get("bolum") || "");
    const box = part && $("panel").querySelector(`[data-block="${part[0]}"]`);
    if (part && location.pathname === "/panelim") history.replaceState(null, "", "/panelim");
    if (box) {
      const pane = box.closest(".ptab-pane");
      if (pane && pane.hidden) document.querySelector(`.ptab[aria-controls="${pane.id}"]`).click();
      box.scrollIntoView({ block: "start" });
    }
  }
  let panelTab = "rollerim";
  const roleOpen = {};   // akordeon: kullanıcının açtığı / kapattığı roller (yoksa yalnız etkin rol açık)

  // Panel blokları (verisi sunucudan, çizimi burada)
  function memoryList(list) {
    const memCall = (method, m, body) => async (ev) => {
      ev.target.disabled = true;
      try { await api(method, "/v1/me/memories/" + encodeURIComponent(m.id), body); roleChanged(); }
      catch (e) { ev.target.disabled = false; }
    };
    // Öneri: aynı bilgiyi birkaç işte verdin. Onaylarsan sonraki işlerde tekrar sorulmaz.
    const mem = (list || []).map((m) => el("li", { class: "mem" }, [
      el("span", {}, [el("span", { class: "tag" + (m.proposed ? "" : " shared"), text: m.proposed ? m.type + " · öneri" : m.type }),
        document.createTextNode(" " + m.content)]),
      m.proposed
        ? el("span", { class: "rbtns" }, [
            el("button", { type: "button", class: "chip", text: "Doğru, hatırla", onclick: memCall("POST", m, { accept: true }) }),
            el("button", { type: "button", class: "chip esc", text: "Hayır", onclick: memCall("POST", m, { accept: false }) })])
        : el("button", { type: "button", class: "chip esc", text: "Unut", onclick: memCall("DELETE", m) }),
    ]));
    return mem.length ? [el("ul", { class: "mems" }, mem),
      el("p", { class: "muted small", text: "Onayladıklarını sonraki işlerinde tekrar sormam. İstediğini silebilirsin." })]
      : [el("p", { class: "muted small", text: "Henüz bir şey hatırlamıyorum. Aynı bilgiyi (ör. ilçen, evinin tipi) birkaç işte verirsen hatırlamayı önereceğim; yalnız sen onaylarsan hatırlarım." })];
  }
  /* Sohbetlerim (034, 085): tüm sohbet geçmişini silme, veri seti tercihi ve saklama süreleri. */
  function privacyBox(d) {
    const span = (n) => (n >= 60 ? Math.round(n / 30.4) + " ay" : n + " gün");
    const msg = el("div", { "aria-live": "polite" });
    let armed = false;
    const del = el("button", { type: "button", class: "chip esc", text: "Tüm sohbet geçmişimi sil", onclick: async () => {
      if (!armed) { armed = true; del.textContent = "Emin misin? Silmek için tekrar dokun"; return; }
      del.disabled = true;
      try {
        const r = await api("POST", "/v1/me/chats/erase", {});
        msg.replaceChildren(say("Sohbet geçmişin silindi." + (r.kept ? ` ${r.kept} işin ve kayıtları olduğu gibi duruyor.` : "") +
          (r.open_left ? ` ${r.open_left} taslak da duruyor; istersen taslağı kendi sayfasındaki “Bu sohbeti sil” ile silebilirsin.` : "")));
        armed = false; del.textContent = "Tüm sohbet geçmişimi sil"; del.disabled = false;
      } catch (e) { del.disabled = false; msg.replaceChildren(say(e.message, "err")); }
    } });
    const box = el("input", { type: "checkbox" });
    box.checked = d.contribute !== false;
    box.addEventListener("change", async () => {
      box.disabled = true;
      try { await api("POST", "/v1/me/dataset", { contribute: box.checked }); }
      catch (e) { box.checked = !box.checked; msg.replaceChildren(say(e.message, "err")); }
      box.disabled = false;
    });
    return [
      el("p", { class: "small", text: "Yalnız konuşmalar silinir. İşlerin, ilanların, tekliflerin, randevuların ve belgelerin sohbetten ayrıdır; sohbeti silsen de durur." }),
      el("div", { class: "rbtns-row" }, [del]),
      el("label", { class: "check small" }, [box, document.createTextNode(
        " Sohbetlerim ve işlerimin sonucu sistemin öğrenmesinde kullanılabilir (ad, telefon, adres, kesin tarih çıkarılır; hesabıma bağlanmaz, bu yüzden sonradan bulunup silinemez).")]),
      el("p", { class: "muted small", text: `Kendiliğinden silinme: işe dönüşmeyen sohbet ${span(d.loose_days || 30)}, kapanmış işin sohbeti ${span(d.closed_days || 1095)}, misafir verisi oturum bittikten ${span(d.guest_days || 7)} sonra. İş kayıtların sen silene kadar durur.` }),
      msg,
    ];
  }

  Object.assign(BLOCKS_EXTRA, {
    workspaces: (b) => section(b.title || "Çalıştığın işletmeler", b.data.map((m) => el("a", { class: "sugg bk-sum", href: "/ekip/" + m.id }, [
      el("span", { class: "rhead" }, [el("b", { text: m.business }), el("span", { class: "muted small", text: m.role_label + (m.resource ? " · " + m.resource : "") })]),
      el("span", { class: "chip", text: "Aç" })]))),
    alert: (b) => el("div", { class: "card group" + (b.emphasis === "primary" ? " hot" : "") }, [
      el("span", { class: "small", text: b.text }),
      b.ask ? el("button", { type: "button", class: "btn" + (b.emphasis === "primary" ? " primary" : ""), text: b.label || "Göster", onclick: () => {
        go("/"); $("ask-input").value = b.ask; ask(); } })
        : b.href ? el("a", { class: "btn", href: b.href, text: b.label || "Aç" }) : null].filter(Boolean)),
    // Rollerim: her rol bir özet satırı (akordeon). Yalnız etkin ya da tıklanan rol açılır; işletme araçları
    // (izin ve çalışma planı, müşteri defteri ...) yalnız işletme rolünün içinde durur.
    roles: (b) => section(b.title || "Rollerim", [
      ...b.data.map((r) => {
        // Etkin rol: sol şeritte seçilen (Tümü seçiliyse oturumun rolü)
        const act = roleFilter !== ALL ? r.key === roleFilter : !!r.active;
        const open = roleOpen[r.key] ?? act;
        const total = (r.actions || []).reduce((n, a) => n + (a.count || 0), 0);
        const openN = (r.actions || []).reduce((n, a) => n + (a.open || 0), 0);
        const d = el("details", { class: "role racc" }, [
          el("summary", { class: "rhead" }, [
            el("span", { class: "chip" + (act ? " on" : ""), text: r.label + (act ? " · etkin" : r.proposed ? " · öneri" : "") }),
            el("span", { class: "muted small", text: total ? `${total} iş` + (openN ? ` · ${openN} açık` : "") : "Henüz iş yok" }),
            r.page ? el("span", { class: "tag" + (r.page.live ? " shared" : ""), text: r.page.live ? "Sayfa yayında" : "Sayfa taslak" }) : null]),
          el("div", { class: "racc-body" }, [
            el("div", { class: "rbtns-row" }, [r.proposed ? roleButtons(r.key, () => loadPanel()) : rolePageButton(r),
              el("button", { type: "button", class: "chip", text: "Bu roldeki işler", onclick: () => { setRole(r.key); go("/"); } })]),
            r.can_occupation && !r.proposed ? occupationRow(r) : null,
            r.can_occupation && !r.proposed ? qualificationRow(r) : null,
            (r.actions || []).length
              ? el("ul", { class: "acts" }, r.actions.map((a) => el("li", {}, [
                  el("span", { text: a.label }),
                  el("span", { class: "muted small", text: `${a.count} iş` + (a.open ? ` · ${a.open} açık` : "") })])))
              : el("p", { class: "muted small", text: "Bu rolde henüz bir işin yok." }),
            ...(r.tools || []).map((t) => el("a", { class: "plink rtool", href: t.href }, [
              el("b", { text: t.title }), el("span", { text: t.label }), t.sub ? el("span", { class: "muted small", text: t.sub }) : null])),
            (r.more || []).length ? el("details", { class: "rtools-more" }, [el("summary", { class: "small", text: `Henüz kullanmadığın araçlar · ${r.more.length}` }), ...r.more.map(moreTool)]) : null,
          ]),
        ]);
        d.open = open;
        d.addEventListener("toggle", () => { roleOpen[r.key] = d.open; });
        return d;
      }),
      el("p", { class: "muted small", text: "Her rolün bilgisi ayrı tutulur; biri ötekine sen izin vermeden geçmez." })]),
    guest_save: (b) => guestSave(b.data, b.data.jobs || {}),
    jobs_summary: (b) => {
      const j = b.data.counts || {};
      return section(b.title || "İşlerim", [
        el("div", { class: "counts four" }, [
          ["Seni bekleyen", j.need_you], ["Sırada", j.queued], ["Teklif bekleyen", j.waiting], ["Gelen teklif", j.quotes],
        ].map(([k, v]) => el("div", {}, [el("b", { text: String(v || 0) }), el("span", { text: k })]))),
        ...(b.data.recent || []).map((r) => el("a", { class: "plink", href: "/is/" + r.intent_id }, [
          el("span", { text: r.title }), el("span", { class: "muted small", text: r.status })])),
        j.archived ? archiveBox(j.archived) : null].filter(Boolean));
    },
    results_pending: (b) => resultsPending(b.data, b.title),
    my_bookings: (b) => myBookings(b.data),
    push: (b) => pushBox(b),
    my_waits: (b) => window.N3Calendar.waits(b.data, api, () => loadPanel()),
    my_orders: (b) => myOrders(b.data),
    my_bids: (b) => myBids(b.data),
    memories: (b) => section(b.title || "Hatırladıklarım", memoryList(b.data)),
    orgs: (b) => orgsBlock(b),
    acting: (b) => actingBlock(b.data || {}),
    privacy: (b) => section(b.title || "Sohbetlerim", privacyBox(b.data || {})),
    usage: (b) => {
      const used = Number(b.data.used) || 0, limit = Number(b.data.limit) || 0;   // 0 = sınırsız
      if (!limit) return section(b.title || "Bugünkü kullanım", [
        el("p", { class: "muted small", text: `Son 24 saatte ${used} yapay zekâ isteği · sınırsız.` })]);
      return section(b.title || "Bugünkü kullanım", [bar(Math.round(100 * used / limit)),
        el("p", { class: "muted small", text: `Son 24 saatte ${used} / ${limit} yapay zekâ isteği.` })]);
    },
  });

  /* Her sayfada ve pencerede bulunan "Bildir" bağlantısı; ne yaptığı aşağıda, feedbackDialog'da */
  const fbLink = (text) => el("a", { class: "fb-a small", href: "/?bildir=1", text: text || "Yanlış ya da eksik bir şey mi var? Bildir" });

  /* Pencere (doğrulama, giriş, şifre). body'ye adımlar konur; close(sonuç) pencereyi kapatıp sözü çözer. */
  function dialog(title, intro, cancel, report = true) {      // report: altta "Bildir" (geri bildirimin kendi penceresinde yok)
    let resolve;
    const done = new Promise((r) => { resolve = r; });
    const msg = el("div", { class: "pv-msg", "aria-live": "polite" });
    const body = el("div", { class: "iform" });
    const close = (v) => { wrap.remove(); resolve(v); };
    const box = el("div", { class: "pv-box card", role: "dialog", "aria-modal": "true", "aria-label": title }, [
      el("h3", { text: title }), intro ? el("p", { class: "muted small", text: intro }) : null,
      body, msg, el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: cancel || "Vazgeç", onclick: () => close(false) }), report ? fbLink("Bildir") : null].filter(Boolean)),
    ].filter(Boolean));
    const wrap = el("div", { class: "pv-wrap", onclick: (e) => { if (e.target === wrap) close(false); } }, [box]);
    document.body.append(wrap);
    return { body, msg, close, done, err: (t) => msg.replaceChildren(say(t, "err")), clear: () => msg.replaceChildren() };
  }

  function askShare(s) {
    const d = dialog("İşlem ücreti " + s.amount, "Şimdi kredinden ayrılır. İş gerçekleşince kesilir; iptal olursa, müşteri gelmezse ya da ürün iade edilirse geri döner. Müşteri ödemez.");
    d.body.append(el("p", { class: "small", text: s.enough ? `Kredin: ${s.have}` : `Kredin yetmiyor: ${s.have}. Önce kredi yükle, sonra yeniden onayla.` }),
      s.enough ? el("button", { type: "button", class: "btn primary", text: `${s.amount} ayır ve onayla`, onclick: () => d.close(true) })
        : el("a", { class: "btn primary", href: "/kredim", text: "Kredi yükle" }),
      el("a", { class: "small", href: "/kredim", text: "Her seferinde sorulmasın: Kredim › Sormadan alınabilecekler" }));
    return d.done;
  }

  /* Geri bildirim (128): düğmeye basıldığı an ekranın resmi alınır (bildir.js); kişi bir ya da birkaç neden seçip gönderir.
     Giriş noktaları aynı bağlantıdır (/?bildir=1): sayfa değişmez, bu pencere açılır. İşlem penceresinin içindeyken üstteki
     sayfa sorar; resme pencere de girer. Bildirimin sonucu ana ekranda gösterilir (feedbackResults). */
  const KEY_HIDDEN = "n3_gizli", KEY_FEEDBACK = "n3_bildirim", KEY_CARRIED = "n3_bildirim_resim";
  let feedbackOpen = false;
  /* Kendi betiği olan sayfadan (teklif sohbeti, site metinleri) gelen resim: bildir.js bırakır, bir kez okunur */
  function feedbackCarried() {
    const s = read(KEY_CARRIED);
    if (!s) return null;
    store(KEY_CARRIED, "");
    try {
      const x = JSON.parse(s);
      if (Date.now() - x.t > 120000) return null;
      const b = x.pic ? new Blob([Uint8Array.from(atob(x.pic.split(",")[1]), (c) => c.charCodeAt(0))], { type: "image/jpeg" }) : null;
      return { pic: b, at: { page: x.page, width: x.width, height: x.height } };
    } catch (_) { return null; }
  }
  async function feedbackDialog(from = null) {
    if (Flow.embed && window.parent.N3Feedback) return window.parent.N3Feedback();
    if (feedbackOpen) return;
    feedbackOpen = true;
    try {
      railOpen(false);
      const at = from ? from.at : { page: location.pathname, width: innerWidth, height: innerHeight };
      const job = Flow.openId() || current;
      let pic = from ? from.pic : await window.N3Shot(), url = null;
      if (read(KEY_NOTICE) !== NOTICE_VERSION && !await noticeDialog({ go: "Devam" })) return;
      const d = dialog("Geri bildirim", (pic ? "Ekranının resmini aldık, birlikte gidecek. " : "") + "Ne olduğunu seç, birden çok olabilir. Yalnız ekibimiz görür.", null, false);
      let v;
      try { v = await api("GET", "/v1/feedback"); } catch (e) { d.err(e.message); await d.done; return; }
      const note = el("textarea", { maxlength: 500, rows: 2, placeholder: "Ne bekliyordun? (isteğe bağlı)", "aria-label": "Açıklama", hidden: true });
      const more = el("button", { type: "button", class: "chip small", text: "Not ekle", onclick: () => { note.hidden = false; more.remove(); note.focus(); } });
      const file = el("input", { type: "file", accept: "image/*", hidden: true, "aria-label": "Resim seç" });
      const box = el("div", { class: "fb-shot" });
      const paint = () => {
        if (url) URL.revokeObjectURL(url);
        url = null;
        const btn = (text, onclick) => el("button", { type: "button", class: "chip small", text, onclick });
        if (!pic) return box.replaceChildren(el("div", { class: "fb-acts" }, [btn("Resim ekle", () => file.click()), note.hidden ? more : null].filter(Boolean)), file);
        const im = el("img", { alt: "Gönderilecek ekran görüntüsü" });
        const r = new FileReader();
        r.onload = () => { im.src = r.result; };
        r.readAsDataURL(pic);
        box.replaceChildren(im, el("div", { class: "fb-acts" }, [note.hidden ? more : null, btn("Resmi çıkar", () => { pic = null; paint(); })].filter(Boolean)), file);
      };
      file.addEventListener("change", async () => {
        const f = file.files[0];
        file.value = "";
        if (!f) return;
        d.clear();
        try { pic = await toJpeg(f, (iw, ih) => { const k = Math.min(1, 1600 / Math.max(iw, ih)); return [{ w: Math.round(iw * k), h: Math.round(ih * k), k }]; }); paint(); }
        catch (e) { d.err(e.message); }
      });
      const why = chips(v.kinds, true, null, null);
      why.node.setAttribute("aria-label", "Ne oldu?");
      const send = el("button", { type: "button", class: "btn primary", text: "Gönder", onclick: async () => {
        d.clear();
        if (!why.get().length) return d.err("En az bir neden seç.");
        send.disabled = true;
        try {
          const x = await api("POST", "/v1/feedback", { kinds: why.get(), ...(note.value.trim() ? { note: note.value.trim() } : {}), ...at, ...(job ? { intent_id: job } : {}) });
          store(KEY_FEEDBACK, "1");
          let lost = false;
          if (pic) lost = !(await fetch(`/v1/feedback/${x.id}/shot`, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "image/jpeg" }, body: pic }).catch(() => ({}))).ok;
          d.clear();
          d.body.replaceChildren(say(lost ? "Teşekkürler, bildirimin ulaştı ama resim gönderilemedi." : "Teşekkürler, bildirimin ulaştı.", "ok"),
            el("p", { class: "muted small", text: "Sonucunu ana ekranda göreceksin." }));
          d.body.parentElement.querySelector(".actions .btn").textContent = "Kapat";
        } catch (e) { send.disabled = false; d.err(e.message); }
      } });
      paint();
      const old = v.mine.length ? el("details", { class: "small" }, [el("summary", { text: "Önceki bildirdiklerin" }),
        ...v.mine.map((m) => el("p", { class: "muted" }, [`${dShort(m.at)} · ${m.label}${m.note ? ": " + m.note : ""} · `, el("b", { text: m.result || "İnceleniyor" }), m.answer ? " · " + m.answer : ""]))]) : null;
      d.body.append(...[why.node, note, box, send, old].filter(Boolean));
      await d.done;
    } finally { feedbackOpen = false; }
  }
  window.N3Feedback = () => feedbackDialog();
  document.addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest('a[href="/?bildir=1"]');
    if (!a || e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    e.stopPropagation();
    feedbackDialog();
  }, true);
  /* Bildirilenin sonucu: bir kez, ana ekranın başında. Yalnız bu cihazdan bildirim gönderildiyse sorulur. */
  async function feedbackResults() {
    if (Flow.embed || !read(KEY_FEEDBACK)) return;
    let v;
    try { v = await api("GET", "/v1/feedback"); } catch (_) { return; }
    document.querySelectorAll(".fb-res").forEach((x) => x.remove());
    if (!v.mine.some((m) => m.new || !m.result)) store(KEY_FEEDBACK, "");
    for (const m of v.mine.filter((x) => x.new)) {
      const card = el("div", { class: "card group fb-res" }, [el("b", { text: m.say }),
        el("span", { class: "muted small", text: `${dShort(m.at)} · ${m.label}${m.note ? ": " + m.note : ""}` }), m.answer ? el("span", { class: "small", text: m.answer }) : null,
        el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: "Tamam", onclick: async () => {
          card.remove();
          await api("POST", `/v1/feedback/${m.id}/seen`, {}).catch(() => null);
        } })])]);
      $("home-say").before(card);
    }
  }

  /* Süren işe sonradan gelen karşılık (129): aranan o gün yoktu, şimdi var. Bir kez, ana ekranın başında; bakınca ya da
     "Tamam" deyince görülmüş sayılır. Güven yöneticisi karar bekleyen geri bildirimleri de burada görür. */
  async function homeNews() {
    if (Flow.embed) return;
    let v;
    try { v = await api("GET", "/v1/news"); } catch (_) { return; }
    document.querySelectorAll(".hn").forEach((x) => x.remove());
    const put = (kids) => { const card = el("div", { class: "card group hn" }, kids.filter(Boolean)); $("home-say").before(card); return card; };
    if (v.feedback) put([el("b", { text: `Karar bekleyen ${v.feedback} geri bildirim var` }),
      el("div", { class: "actions" }, [el("a", { class: "btn", href: "/yonetim#geri-bildirimler", text: "Bak" })])]);
    for (const g of v.news) {
      const done = () => { card.remove(); api("POST", `/v1/jobs/${encodeURIComponent(g.intent_id)}/news/seen`, {}).catch(() => null); };
      const look = (id) => {
        openReview(g.intent_id, id, { title: g.title, order: "yeniden eskiye", recs: g.items.map((x) => ({ id: x.listing_id, name: x.title, sub: x.price || "", photo: x.photo, listing: true })) });
        done();
      };
      const card = put([el("b", { text: g.total > 1 ? `İşine uyan ${g.total} yeni kayıt geldi` : "İşine uyan yeni bir kayıt geldi" }), el("span", { class: "muted small", text: g.title }),
        ...g.items.map((x) => el("button", { type: "button", class: "rv-item", onclick: () => look(x.listing_id) }, [
          x.photo ? el("img", { class: "rv-pic", src: picUrl(x.photo), alt: "", loading: "lazy" }) : el("span", { class: "rv-pic none", "aria-hidden": "true", text: [...x.title][0] || "·" }),
          el("span", { class: "lr-text" }, [el("b", { text: x.title }), x.price ? el("span", { class: "muted small", text: x.price }) : null].filter(Boolean))])),
        el("div", { class: "actions" }, [g.total > g.items.length ? el("button", { type: "button", class: "btn", text: "İşi aç", onclick: () => { done(); go("/is/" + g.intent_id); } }) : null,
          el("button", { type: "button", class: "btn", text: "Tamam", onclick: done })].filter(Boolean))]);
    }
  }

  const pwInput = (ph, auto) => el("input", { type: "password", maxlength: 128, placeholder: ph, "aria-label": ph,
    autocomplete: auto || "new-password" });

  /* Aydınlatma metni penceresi: ilk ziyarette (showNotice) ve yayındaki sayfada istek gönderilirken (sayfayı görmek için
     sorulmaz). Metin iki cümledir; tamamını okumak isteyen bağlantıdan okur. Bilgilendirmedir, onay değildir: kutu
     işaretletilmez, düğmeye basınca gösterildiği kayda geçer (privacy_notice_ack). */
  const visiting = () => document.body.classList.contains("on-visit") && read(KEY_NOTICE) !== NOTICE_VERSION;
  let noticeOpen = null;
  function noticeDialog(o = {}) {
    if (noticeOpen) return noticeOpen.done;
    const back = document.activeElement;
    const d = noticeOpen = dialog(o.title || "Göndermeden önce", null, o.cancel, false);
    const go = el("button", { type: "button", id: "notice-go", class: "btn primary", text: o.go || "Gönder", onclick: async () => {
      go.disabled = true;
      try { await startGuest(); store(KEY_NOTICE, NOTICE_VERSION); nameCache = null; d.close(true); }
      catch (e) { d.err(e.message); go.disabled = false; }
    } });
    const text = el("div", { class: "notice-text small", tabindex: "0", role: "region", "aria-label": "Kısa bilgilendirme" },
      [...$("notice-text").querySelectorAll("p:not(.notice-more)")].map((p) => p.cloneNode(true)));
    const more = $("notice-text").querySelector(".notice-more").cloneNode(true);
    for (const a of more.querySelectorAll("a")) { a.target = "_blank"; a.rel = "noopener"; }   // yazılanlar ve pencere yerinde kalır
    d.body.append(text, more, go);
    if (o.alone) d.body.parentElement.querySelector(".actions").remove();   // açılışta tek düğme; dışarı dokunmak ya da Esc kapatır
    const box = d.body.parentElement, wrap = box.parentElement;
    wrap.classList.add("notice-wrap");
    const keys = (e) => {
      if (e.key === "Escape") { e.stopImmediatePropagation(); return d.close(false); }
      if (e.key !== "Tab") return;           // odak pencerede kalır
      const f = [...box.querySelectorAll("[tabindex='0'], a[href], button, input")].filter((x) => !x.disabled);
      const edge = e.shiftKey ? f[0] : f[f.length - 1], at = document.activeElement;
      if (at === edge || at === box || !box.contains(at)) { e.preventDefault(); (e.shiftKey ? f[f.length - 1] : f[0]).focus(); }
    };
    document.addEventListener("keydown", keys, true);
    box.tabIndex = -1;
    box.focus();
    d.done.then(() => {
      noticeOpen = null;
      document.removeEventListener("keydown", keys, true);
      if (back && back.isConnected) back.focus({ preventScroll: true });
    });
    return d.done;
  }

  /* Şifre belirleme adımı (doğrulamadan hemen sonra ya da Panelim'den). current: mevcut şifre sorulsun mu. */
  function passwordStep(d, opts, onDone) {
    const cur = opts.current ? pwInput("Mevcut şifren", "current-password") : null;
    const a = pwInput("Yeni şifre (en az 8 karakter)"), b = pwInput("Yeni şifre (tekrar)");
    const save = el("button", { type: "button", class: "btn primary", text: "Şifreyi kaydet" });
    save.addEventListener("click", async () => {
      if (a.value.length < 8) return d.err("Şifre en az 8 karakter olmalı.");
      if (a.value !== b.value) return d.err("İki şifre aynı değil.");
      save.disabled = true;
      try {
        await api("POST", "/v1/me/password", { password: a.value, current: cur ? cur.value : null }, true);
        onDone();
      } catch (e) { d.err(e.message); save.disabled = false; }
    });
    d.body.replaceChildren(
      el("p", { class: "small", text: opts.text || "Bundan sonra numaran ve bu şifreyle her cihazdan girersin; SMS kodu yalnız şifreni unutursan gerekir." }),
      ...(cur ? [cur] : []), a, b, save,
      ...(opts.skip ? [el("button", { type: "button", class: "link-btn", text: "Sonra belirleyeceğim", onclick: onDone })] : []));
    d.clear();
    (cur || a).focus();
  }

  /* SMS kodu adımı. path'e {code, remember} gönderilir; sonuç onResult'a gider. */
  function codeStep(d, r, remember, onResult, again) {
    const code = el("input", { type: "text", inputmode: "numeric", maxlength: 6, autocomplete: "one-time-code",
      placeholder: "6 haneli kod", "aria-label": "SMS kodu" });
    const ok = el("button", { type: "button", class: "btn primary", text: "Doğrula" });
    const check = async () => {
      if (!/^\d{6}$/.test(code.value.trim())) return d.err("SMS'teki 6 haneli kodu yaz.");
      ok.disabled = true;
      try { onResult(await api("POST", "/v1/phone/verify", { code: code.value.trim(), remember }, true)); }
      catch (e) { d.err(e.message); ok.disabled = false; }
    };
    ok.addEventListener("click", check);
    code.addEventListener("input", () => { if (/^\d{6}$/.test(code.value.trim())) check(); });
    d.body.replaceChildren(el("p", { class: "small", text: `${r.masked} numarasına kod gönderdim. ${Math.round(r.ttl_s / 60)} dakika geçerli.` }),
      code, ok, again ? el("button", { type: "button", class: "link-btn", text: "Numarayı değiştir / yeni kod", onclick: again }) : null);
    d.clear();
    code.focus();
    // Destekleyen tarayıcı SMS'teki kodu kendisi doldurur (WebOTP).
    if ("OTPCredential" in window) {
      navigator.credentials.get({ otp: { transport: ["sms"] } })
        .then((c) => { if (c && c.code && document.body.contains(code)) { code.value = c.code; check(); } })
        .catch(() => {});
    }
  }

  /* Telefon doğrulaması (SMS kodu, bir kez). Doğrulanınca şifre belirlenir; true döner, vazgeçilirse false.
   * Numara başka bir hesaba aitse o hesaba geçmek sorulur (şifremi unuttum yolu da budur). */
  let phoneOpen = null;
  function verifyPhone(title, host) {   // host: açık bir pencerenin içindeki adım (rehberdeki işletme); yoksa kendi penceresi
    if (phoneOpen) return phoneOpen;
    const d = host || dialog(title || "Telefonunu doğrula", "Numaranı bir kez SMS koduyla doğrularsın, sonra şifreyle girersin. " +
      "Numaran kimseyle paylaşılmaz; işlerin kalıcı olur ve başka cihazdan da devam edersin.");
    phoneOpen = d.done.then((v) => { phoneOpen = null; return v === "login" ? loginDialog({ stay: true }) : v; });
    const phone = el("input", { type: "tel", maxlength: 24, placeholder: "05xx xxx xx xx", "aria-label": "Cep numaran", autocomplete: "tel" });
    const send = el("button", { type: "button", class: "btn primary", text: "Kod gönder" });
    // Zaten hesabı olan: şifresiyle girer. Kendi misafir işinin içindeyse numarasıyla geçer; işi yalnız o yol taşır.
    const known = current && !$("job").dataset.listing
      ? el("p", { class: "muted small", text: "Daha önce kayıt olduysan aynı numarayı yaz: hesabına geçersin, bu iş de taşınır." })
      : el("button", { type: "button", class: "link-btn", text: "Zaten hesabın var mı? Şifrenle gir", onclick: () => d.close("login") });
    const askPhone = () => { d.body.replaceChildren(phone, send, known); d.clear(); phone.focus(); };
    send.addEventListener("click", async () => {
      send.disabled = true;
      try {
        const r = await api("POST", "/v1/phone/start", { phone: phone.value.trim() }, true);
        codeStep(d, r, true, (v) => {
          const fin = () => signupRest(d, () => d.close(true));
          if (v.status === "linked") return v.needs_password ? passwordStep(d, { skip: true }, fin) : fin();
          askSwitch();
        }, askPhone);
      } catch (e) {
        if (e.status === 409) return d.close(true);   // bu oturum zaten doğrulanmış (başka sekmede)
        d.err(e.message);
      }
      send.disabled = false;
    });

    function askSwitch() {
      const carry = el("input", { type: "checkbox", checked: true });
      const yes = el("button", { type: "button", class: "btn primary", text: "O hesaba geç", onclick: async () => {
        yes.disabled = true;
        try {
          const r = await api("POST", "/v1/phone/switch", { merge: carry.checked }, true);
          const done = () => signupRest(d, () => { d.close(true); reload(); });  // başka hesap: ekran o hesabın işleriyle açılır
          passwordStep(d, { skip: !r.needs_password, text: r.needs_password ? null
            : "Şifreni unuttuysan şimdi yenisini belirleyebilirsin (15 dakika içinde, eski şifre sorulmaz)." }, done);
        } catch (e) { d.err(e.message); yes.disabled = false; }
      } });
      d.body.replaceChildren(
        el("p", { class: "small", text: "Bu numara daha önce kaydedilmiş bir hesaba ait. O hesaba geçebilirsin." }),
        el("label", { class: "check small" }, [carry, document.createTextNode(" Bu tarayıcıda misafir olarak açtığım işleri de o hesaba taşı (başkasının cihazıysa işaretini kaldır)")]),
        yes);
      d.clear();
    }
    askPhone();
    return phoneOpen;
  }

  /* Giriş: numara + şifre. Başkasının cihazında "hatırla" işaretsiz kalır (oturum 1 gün, tarayıcı kapanınca biter);
   * çıkışta bu tarayıcının önceki misafir oturumu geri gelir. İki aşamalı hesapta ardından SMS kodu sorulur. */
  function loginDialog(o = {}) {   // stay: sayfa yenilenmez, bekleyen istek sürer
    const d = dialog(o.title || "Giriş yap", o.intro);
    const phone = el("input", { type: "tel", maxlength: 24, placeholder: "05xx xxx xx xx", "aria-label": "Cep numaran", autocomplete: "tel" });
    const pw = pwInput("Şifren", "current-password");
    const keep = el("input", { type: "checkbox" });
    const go = el("button", { type: "button", class: "btn primary", text: "Giriş yap" });
    const ok = () => { nameCache = null; d.close(true); if (!o.stay) reload(); };
    go.addEventListener("click", async () => {
      go.disabled = true;
      try {
        const r = await api("POST", "/v1/session/login", { phone: phone.value.trim(), password: pw.value, remember: keep.checked }, true);
        if (r.status === "ok") return ok();
        codeStep(d, r, keep.checked, (v) => (v.status === "login" ? ok() : d.err("Kod doğrulanamadı.")));
      } catch (e) { d.err(e.message); go.disabled = false; }
    });
    pw.addEventListener("keydown", (e) => { if (e.key === "Enter") go.click(); });
    d.body.replaceChildren(phone, pw,
      el("label", { class: "check small" }, [keep, document.createTextNode(" Beni bu cihazda hatırla (kendi cihazın değilse işaretleme)")]),
      go,
      el("button", { type: "button", class: "link-btn", text: "Şifremi unuttum / ilk kez giriyorum: SMS koduyla gir", onclick: async () => {
        if (o.stay) return d.close(verifyPhone("SMS koduyla gir"));
        d.close(false); if (await verifyPhone("SMS koduyla gir")) reload(); } }));
    phone.focus();
    return d.done;
  }

  async function logout() {
    await Push.close().catch(() => null);      // çıkış yapılan cihaza bu hesabın haberi düşmez
    try { await api("POST", "/v1/session/logout", {}, true); } catch (_) {}
    store(KEY_MEMBER, null);
    leave("/");
  }

  /* Panelim: giriş ve güvenlik (doğrulanmış hesap). */
  function accountBox(b) {
    const a = b.data || {};
    const pwBtn = el("button", { type: "button", class: "btn" + (a.has_password ? "" : " primary"),
      text: a.has_password ? "Şifreyi değiştir" : "Şifre belirle", onclick: async () => {
        const d = dialog(a.has_password ? "Şifreyi değiştir" : "Şifre belirle");
        passwordStep(d, { current: a.has_password }, () => d.close(true));
        if (await d.done) loadPanel();
      } });
    const tf = el("button", { type: "button", class: "btn", text: a.two_factor ? "İki aşamalı girişi kapat" : "İki aşamalı girişi aç",
      disabled: !a.has_password, onclick: async () => {
        const d = dialog(a.two_factor ? "İki aşamalı girişi kapat" : "İki aşamalı girişi aç",
          a.two_factor ? null : "Açıkken her girişte şifrenden sonra telefonuna SMS kodu gelir. Şifreni unutursan SMS koduyla tek başına giremezsin.");
        const pw = pwInput("Şifren", "current-password");
        const go = el("button", { type: "button", class: "btn primary", text: "Onayla", onclick: async () => {
          go.disabled = true;
          try { await api("POST", "/v1/me/two-factor", { on: !a.two_factor, password: pw.value }, true); d.close(true); }
          catch (e) { d.err(e.message); go.disabled = false; }
        } });
        d.body.replaceChildren(pw, go);
        pw.focus();
        if (await d.done) loadPanel();
      } });
    return section(b.title || "Giriş ve güvenlik", [
      el("p", { class: "small", text: a.has_password
        ? "Numaran ve şifrenle her cihazdan girersin." + (a.two_factor ? " İki aşamalı giriş açık: şifreden sonra SMS kodu da sorulur." : "")
        : "Henüz şifren yok. Başka bir cihazdan girebilmek için bir şifre belirle." }),
      el("div", { class: "actions" }, [pwBtn, tf,
        el("button", { type: "button", class: "btn", text: "Çıkış yap", onclick: logout })]),
      deviceList(),
    ].filter(Boolean));
  }
  BLOCKS_EXTRA.account = accountBox;

  /* Bilgilerim: ad soyad, e-posta, il/ilçe, adresler, fatura. Bir kez girilen sonraki işlemlerde hazır gelir.
   * Hangi bilginin ne zaman istendiği sunucudaki tanımdan gelir (029); burada yalnız form var. */
  const BILLING_TR = { bireysel: "Bireysel fatura", kurumsal: "Kurumsal fatura" };
  function profileBox(b) {
    const v = b.data || {};
    const row = (k, t) => el("li", {}, [el("span", { class: "muted small", text: k + ": " }), el("span", { class: "small", text: t || "—" })]);
    return section(b.title || "Bilgilerim", [
      v.name ? null : el("p", { class: "small", text: "Adını yaz; randevu ve tekliflerde her seferinde sorulmasın." }),
      el("ul", { class: "flist" }, [row("Ad soyad", v.name), row("E-posta", v.email),
        row("İl / ilçe", [v.city, v.district].filter(Boolean).join(" / ")),
        row("Adresler", v.addresses ? `${v.addresses} kayıtlı` : null), row("Fatura", BILLING_TR[v.billing])]),
      el("p", { class: "muted small", text: "Yalnız sen görürsün. Adresin ve fatura bilgin yalnız ilgili işlemde, onayınla karşı tarafa gider." }),
      el("div", { class: "actions" }, [el("button", { type: "button", class: "btn" + (v.name ? "" : " primary"), text: "Düzenle",
        onclick: async () => { if (await editProfile()) loadPanel(); } }),
        el("button", { type: "button", class: "btn", text: "Satıcı bilgim", onclick: () => sellerEdit() })]),
    ].filter(Boolean));
  }
  BLOCKS_EXTRA.profile = profileBox;

  /* only: yalnız bu alanlar (ör. kayıtta ["name", "city"]); yoksa hepsi. */
  async function editProfile(only, d0) {
    let r;
    try { r = await api("GET", "/v1/me/profile"); } catch (e) { return false; }
    const v = r.values || {};
    const want = (k) => !only || only.includes(k);
    const d = d0 || dialog("Bilgilerim");
    const name = el("input", { type: "text", maxlength: 80, placeholder: "Ad soyad", "aria-label": "Ad soyad", autocomplete: "name", value: v.name || "" });
    const email = el("input", { type: "email", maxlength: 120, placeholder: "E-posta (isteğe bağlı)", "aria-label": "E-posta", autocomplete: "email", value: v.email || "" });
    const pf = placeFields({ city: v.city, district: v.district }, { label: "İl / ilçe" });
    const addrs = (v.addresses || []).slice();
    const addrBox = el("div", { class: "iform" });
    const paintAddr = () => addrBox.replaceChildren(...addrs.map((a, i) => el("div", { class: "plink" }, [
      el("span", { class: "small", text: [a.label, a.line, [a.district, a.city].filter(Boolean).join(" / ")].filter(Boolean).join(" · ") }),
      el("button", { type: "button", class: "chip esc", text: "Sil", onclick: () => { addrs.splice(i, 1); paintAddr(); } })])),
      ...(addrs.length < 5 ? [el("button", { type: "button", class: "link-btn", text: "+ Adres ekle", onclick: () => addAddr() })] : []));
    const addAddr = () => {
      const lab = el("input", { type: "text", maxlength: 40, placeholder: "Ad (ör. Ev, İş)", "aria-label": "Adres adı" });
      const line = el("input", { type: "text", maxlength: 300, placeholder: "Açık adres", "aria-label": "Açık adres", autocomplete: "street-address" });
      const ap = placeFields(null, { label: "Adres", requireDistrict: true });
      const ok = el("button", { type: "button", class: "btn", text: "Ekle", onclick: () => {
        const p = ap.get();
        if (!line.value.trim() || !p.city) return d.err("Açık adres ve il gerekli.");
        addrs.push({ label: lab.value.trim() || null, line: line.value.trim(), city: p.city, district: p.district || null });
        d.clear(); paintAddr();
      } });
      addrBox.replaceChildren(lab, line, ...ap.nodes, ok);
    };
    paintAddr();
    const bType = el("select", { "aria-label": "Fatura türü" }, [el("option", { value: "", text: "Fatura bilgisi yok" }),
      el("option", { value: "bireysel", text: "Bireysel" }), el("option", { value: "kurumsal", text: "Kurumsal (şirket)" })]);
    const bi = v.billing || {};
    bType.value = bi.type || "";
    const bName = el("input", { type: "text", maxlength: 80, placeholder: "Faturadaki ad soyad", "aria-label": "Faturadaki ad soyad", value: bi.name || "" });
    const bCo = el("input", { type: "text", maxlength: 160, placeholder: "Şirket unvanı", "aria-label": "Şirket unvanı", value: bi.company || "" });
    const bOff = el("input", { type: "text", maxlength: 60, placeholder: "Vergi dairesi", "aria-label": "Vergi dairesi", value: bi.tax_office || "" });
    const bNo = el("input", { type: "text", inputmode: "numeric", maxlength: 10, placeholder: "Vergi no (10 hane)", "aria-label": "Vergi no", value: bi.tax_no || "" });
    const bBox = el("div", { class: "iform" });
    const paintB = () => bBox.replaceChildren(...(bType.value === "bireysel" ? [bName] : bType.value === "kurumsal" ? [bCo, bOff, bNo] : []));
    bType.addEventListener("change", paintB); paintB();
    const save = el("button", { type: "button", class: "btn primary", text: "Kaydet" });
    save.addEventListener("click", async () => {
      const body = {};
      if (want("name")) { if (!name.value.trim()) return d.err("Adını ve soyadını yaz."); body.name = name.value.trim(); }
      if (want("email")) body.email = email.value.trim();
      if (want("city")) { const p = pf.get(); body.city = p.city || ""; body.district = p.district || ""; }
      if (want("addresses")) body.addresses = addrs;
      if (want("billing")) body.billing = !bType.value ? null : bType.value === "bireysel" ? { type: "bireysel", name: bName.value.trim() }
        : { type: "kurumsal", company: bCo.value.trim(), tax_office: bOff.value.trim(), tax_no: bNo.value.trim() };
      save.disabled = true;
      try { await api("POST", "/v1/me/profile", body, true); nameCache = null; d.close(true); }
      catch (e) { d.err(e.message); save.disabled = false; }
    });
    const lab = (t) => el("b", { class: "small", text: t });
    d.body.replaceChildren(...[
      want("name") ? [lab("Ad soyad"), name] : [],
      want("city") ? [lab("İl / ilçe (isteğe bağlı; yakınındaki iş ve kişilerle eşleşmek için)"), ...pf.nodes] : [],
      want("email") ? [lab("E-posta"), email] : [],
      want("addresses") ? [lab("Teslimat adresleri"), addrBox] : [],
      want("billing") ? [lab("Fatura bilgisi"), bType, bBox] : [],
      [save]].flat());
    d.clear();
    (want("name") ? name : save).focus();
    return d.done;
  }

  /* Kayıtlı ad (Bilgilerim). Misafirde boş; formları önceden doldurmak için. */
  let nameCache = null;
  function myName() {
    return myProfile().then((p) => p.values.name || "");
  }
  function myProfile() {
    if (!nameCache) nameCache = api("GET", "/v1/me/profile", null, true).then((r) => ({ verified: !!r.verified, values: r.values || {} })).catch(() => ({ verified: false, values: {} }));
    return nameCache;
  }
  const addressText = (a) => [a.line, a.postal, [a.district, a.city].filter(Boolean).join(" / ")].filter(Boolean).join(", ");

  /* Teslimat adresi (KVKK): kayıtlı adresler dokunarak seçilir, yenisi yazılır ve istenirse hesaba kaydedilir. */
  function addressFields(opt = {}) {      // auto: hesaptaki ilk adresi sunucu kendisi kaydeder (satın alma), sorulmaz
    const node = el("div", { class: "iform ord-addr" });
    let list = [], pick = null, verified = false;
    const line = el("textarea", { rows: 2, maxlength: 300, placeholder: "Cadde, sokak, bina ve daire no", "aria-label": "Açık adres", autocomplete: "street-address" });
    const pf = placeFields(null, { label: "Adres", requireDistrict: true });
    const keep = el("input", { type: "checkbox" });
    const keepRow = el("label", { class: "check small", hidden: true }, [keep, document.createTextNode(" Bu adresi hesabıma kaydet")]);
    const fresh = el("div", { class: "iform" }, [line, ...pf.nodes, keepRow]);
    const paint = () => {
      const saved = list.length ? chips([...list.map((a, i) => ({ id: String(i), label: a.label || a.line.slice(0, 40) })), { id: "new", label: "Başka adres" }],
        false, pick == null ? "new" : String(pick), null, () => { const v = saved.get(); pick = v == null || v === "new" ? null : Number(v); paint(); }) : null;
      fresh.hidden = pick != null;
      keepRow.hidden = !verified || list.length >= 5 || (!!opt.auto && !list.length);
      node.replaceChildren(...[saved && saved.node, pick != null ? el("p", { class: "small", text: addressText(list[pick]) }) : null, fresh].filter(Boolean));
    };
    paint();
    myProfile().then((p) => {
      verified = p.verified;
      list = (p.values.addresses || []).filter((a) => a.line && a.city && a.district);
      if (list.length && !line.value.trim()) pick = 0;
      paint();
    });
    return {
      node,
      get() {
        if (pick != null) { const a = list[pick]; return { line: a.line, city: a.city, district: a.district }; }
        const p = pf.get(), t = line.value.trim(), m = p.neighborhood || "";
        if (t.length < 10 || !p.city || !p.district) return null;
        // Listeden seçilen mahalle açık adresin başına yazılır (metinde zaten geçiyorsa bir daha yazılmaz)
        const own = !m || t.toLocaleLowerCase("tr").includes(m.toLocaleLowerCase("tr"));
        return { line: (own ? t : `${m}, ${t}`).slice(0, 300), city: p.city, district: p.district };
      },
      async save() {
        if (pick != null || !keep.checked) return;
        const p = await myProfile(), a = this.get();
        try { await api("POST", "/v1/me/profile", { addresses: [...(p.values.addresses || []), a] }, true); nameCache = null; } catch (_) { /* sipariş gitti; adres hesaba sonra da eklenir */ }
      },
    };
  }

  /* Siparişin adresi: dokununca açılır. İşletmenin her açışı alıcının kaydına düşer. */
  function addressButton(o, label) {
    const box = el("div", { class: "ord-seen" });
    const b = el("button", { type: "button", class: "btn", text: label, onclick: async () => {
      b.disabled = true;
      try {
        const text = addressText((await api("POST", `/v1/orders/${encodeURIComponent(o.id)}/address`, {})).address);
        const copy = el("button", { type: "button", class: "chip", text: "Kopyala", onclick: async () => {
          try { await navigator.clipboard.writeText(text); copy.textContent = "Kopyalandı"; } catch (_) { copy.textContent = "Metni seçip kopyala"; }
        } });
        box.replaceChildren(el("p", { text }), copy);
      } catch (e) { b.disabled = false; box.append(say(e.message, "err")); }
    } });
    box.append(b);
    return box;
  }

  /* Kayıttan hemen sonra: kayıt setinde eksik olan (ad soyad, il/ilçe) aynı pencerede istenir. */
  async function signupRest(d, onDone) {
    let m;
    try { m = await api("GET", "/v1/me/requirements/signup", null, true); } catch (_) { return onDone(); }
    const keys = (m.ask || []).map((x) => x.key).filter((k) => k !== "phone" && k !== "password");
    if (!keys.includes("name")) return onDone();
    const only = keys.includes("city") || keys.includes("district") ? ["name", "city"] : ["name"];
    await editProfile(only, d);   // kaydedince ya da vazgeçince pencereyi kendisi kapatır
    onDone();
  }

  /* Cihazlarım: hesabın açık olduğu her cihaz; tek tek ya da hepsinden (bu cihaz hariç) çıkış. */
  function deviceList() {
    const box = el("div", { class: "devices" }, [el("b", { class: "small", text: "Cihazlarım" })]);
    const when = (t) => new Date(t).toLocaleString("tr-TR", { day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" });
    const load = async () => {
      let r;
      try { r = await api("GET", "/v1/me/devices"); } catch (_) { return; }
      const list = r.devices || [];
      box.replaceChildren(el("b", { class: "small", text: `Cihazlarım (${list.length})` }),
        ...list.map((x) => el("div", { class: "plink" }, [
          el("span", { class: "rhead" }, [el("span", { text: x.device + (x.current ? " · bu cihaz" : "") }),
            el("span", { class: "muted small", text: `Son kullanım ${when(x.seen)}` + (x.remembered ? "" : " · hatırlanmıyor") })]),
          x.current ? null : el("button", { type: "button", class: "chip esc", text: "Çıkış yap", onclick: async (ev) => {
            ev.target.disabled = true;
            try { await api("POST", `/v1/me/devices/${encodeURIComponent(x.id)}/logout`, {}); load(); } catch (_) { ev.target.disabled = false; }
          } })].filter(Boolean))),
        ...(list.length > 1 ? [el("button", { type: "button", class: "link-btn", text: "Bu cihaz dışındaki hepsinden çıkış yap", onclick: async (ev) => {
          ev.target.disabled = true;
          try { await api("POST", "/v1/session/logout-others", {}); load(); } catch (_) { ev.target.disabled = false; }
        } })] : []));
    };
    load();
    return box;
  }

  /* Misafir: işler yalnız bu tarayıcıda durur. Telefonla kayıt kalıcı yapar; hesabı olan giriş yapar. */
  function guestSave(g, j) {
    const n = (j.open || 0) + (j.archived || 0);
    const btn = el("button", { type: "button", class: "btn primary", text: g.available ? "Telefonla kaydet" : "Telefonla kaydet · yakında",
      disabled: !g.available, onclick: async () => { if (await memberNow() || await verifyPhone()) { loadPanel(); loadRail(); } } });
    const login = el("button", { type: "button", class: "btn", text: "Giriş yap", onclick: () => loginDialog() });
    return el("div", { class: "card group warn" }, [
      el("b", { text: "Misafir olarak devam ediyorsun" }),
      el("span", { class: "small", text: (n ? `${n} işin` : "İşlerin") + ` yalnız bu tarayıcıda duruyor ve ${g.days} gün sonra silinir. ` +
        "Telefonunla kaydedersen başka cihazdan da devam edersin, ustalar da sana güvenle döner." }),
      el("div", { class: "actions" }, [btn, login]),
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

  function gapFixes(g, run) {
    const many = (x) => (x.week ? `Bu hafta ${x.week} kişi` : `Toplam ${x.people} kişi`);
    const out = g.items.map((x) => {
      const row = el("div", { class: "card group gapfix" }, [
        el("span", { class: "rhead" }, [el("b", { text: x.title }), el("span", { class: "tag", text: many(x) })]),
        el("p", {}, [el("b", { text: "Neden: " }), document.createTextNode(x.cause)]),
        el("p", {}, [el("b", { text: "Çözüm önerim: " }), document.createTextNode(x.solution)]),
        el("span", { class: "muted small", text: [x.way, x.status_label].filter(Boolean).join(" · ") }),
        el("details", { class: "small" }, [el("summary", { text: "Ne istediler?" }), el("ul", {}, x.asked.map((t) => el("li", { text: t })))])]);
      row.append(el("div", { class: "actions" }, g.statuses.filter((s) => s.id !== x.status).map((s, i) =>
        el("button", { type: "button", class: "btn" + (i ? "" : " primary"), text: s.act, onclick: run(row, `/v1/admin/gaps/${x.id}`, () => ({ status: s.id })) }))));
      return row;
    });
    if (g.loose.total) {
      const row = el("div", { class: "card group" }, [
        el("p", { text: `${g.loose.total} yeni istek henüz incelenmedi. Her gece kendiliğinden incelerim.` }),
        el("details", { class: "small" }, [el("summary", { text: "İstekleri gör" }), el("ul", {}, g.loose.items.map((x) => el("li", { text: `${x.label} (${x.people} kişi, ${x.why.toLocaleLowerCase("tr")})` })))])]);
      row.append(el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: "Şimdi incele", onclick: run(row, "/v1/admin/gaps/look", () => ({})) })]));
      out.push(row);
    }
    return out.length ? out : [el("p", { class: "muted small", text: "Şu an yapamadığımız bir istek yok." })];
  }

  /* ---------- Ana ekran ---------- */
  /* "Birlikte yapacağımız işi söyle": sohbet kutusunun altında örnek cümleler (veriden; işletmesi olana kendi
     modüllerinin hızlı işleri). Örneğe dokununca doğrudan gönderilir. */
  let homeStarts = null, ownStarters = null, roleStarters = {};
  function paintStarters(list) {
    if (list) ownStarters = list.length ? list : null;   // boş liste: işletme yok, örnekler gelir
    const s = homeStarts || {};
    // işletmesi olana kendi modüllerinin eylemleri gelir; misafire ve kişiye aynı örnekler (başlık "Örnek")
    // Rol seçiliyse hızlı işler o rolün sayfasınındır; o rolde sayfa yoksa çıkmaz. Tümü'nde hepsi
    const mine = roleFilter === ALL ? ownStarters : ownStarters && roleStarters[roleFilter];
    const own = !!mine && !!s.examples && JSON.stringify(mine) !== JSON.stringify(s.examples);
    // Genel örneğe dokununca cümle kutuya yazılır ve denklemi belirir (gönderilmez); işletmenin hızlı işi doğrudan gider
    const examples = (mine || s.examples || []).map((t) =>
      el("button", { type: "button", class: "chip", text: t, onclick: () => {
        $("ask-input").value = t;
        if (own) ask(); else { Eq.typed(); $("ask-input").focus(); }
      } }));
    // İşlem fiilleri (Hizmet almak, Fatura kesmek ...) ana ekranda gösterilmez: iş tek cümleyle anlatılır,
    // işlemi model bulur. Yalnız örnek cümleler (işletmeye kendi hızlı işleri) kalır.
    // Genel örnek satırı gösterilmez: boş ekranda denklemin kendisi seçenekleri gösterir (proje sahibi istedi).
    // İşletmesi olana kendi hızlı işleri kalır.
    $("starters").replaceChildren(...[
      own && examples.length ? el("div", { class: "examples" + (own ? "" : " generic"), role: "group", "aria-label": "Örnekler" },
        [el("span", { class: "ex-h", text: own ? "Hızlı işler" : "Örnek" }), ...examples]) : null,
    ].filter(Boolean));
    paintNeeds();
  }
  /* Neler getirilebilir: hayatın her alanından cümleler. Dokununca kutuya yazılır, kişi değiştirip gönderir. */
  let needAt = 0;
  function paintNeeds() {
    const all = (homeStarts || {}).needs || [], n = isPhone() ? 4 : 6;
    $("needs").hidden = !all.length || !!ownStarters;
    if (!all.length) return;
    const some = Array.from({ length: Math.min(n, all.length) }, (_, i) => all[(needAt + i) % all.length]);
    $("needs").replaceChildren(el("h2", { text: "Neye ihtiyacın var?" }),
      el("div", { class: "needs-l" }, some.map((t) => el("button", { type: "button", class: "need", text: t, onclick: () => {
        $("ask-input").value = t; Eq.typed(); $("ask-input").focus();
        $("ask-form").scrollIntoView({ block: "center" });
      } }))),
      el("button", { type: "button", class: "link-btn", text: "Başka örnekler", onclick: () => { needAt = (needAt + n) % all.length; paintNeeds(); } }));
  }
  /* N3 denklemi (equation.py): Kim × Rol × Ne × İşlem = Sonuç. Boş ekranda gizli; kişi yazınca ya da örneğe dokununca
     belirir. Yazarken gelen tür ve işlem modelsiz bir ipucudur (kesikli çizgi): dokununca kişinin seçimi olur. Yalnız
     dokunarak kurulursa cümle kutuya işlemin kendi cümlesiyle yazılır; işi her zaman kişi "Hallet" ile başlatır ve
     türü/işlemi yine model önerir, çekirdek karar verir. Satırlar sözlükten gelir; sektör ve işlem burada yazılmaz. */
  const Eq = (() => {
    let rows = null, hint = {}, pick = {}, timer = 0, seq = 0, built = false, roleRow = null, choosing = false;
    // Satırların sırası sabit değil: kişinin kendi işleri, aynı roldekilerin yaptıkları ve modelin o rol için önerisi (/v1/equation/live)
    let use = [], all = { ne: false, act: false }, browsing = false, orgs = null;
    const lives = new Map(), FIRST = { ne: 8, act: 5, own: 4 };
    const roleNow = () => (pick.role ? "ad:" + pick.role : roleFilter);
    async function fresh() {
      if (read(KEY_NOTICE) !== NOTICE_VERSION) return;
      const key = roleNow(), had = lives.get(key);
      use = had || [];
      if (had) return;
      lives.set(key, []);                                       // aynı istek iki kez gitmez; gelince yenisi yazılır
      const q = "/v1/equation/live?" + (pick.role ? "ad=" + encodeURIComponent(pick.role) : roleFilter === ALL ? "" : "rol=" + encodeURIComponent(roleFilter));
      const put = (r) => {
        if (!r) return void lives.delete(key);
        lives.set(key, r.pairs);
        if (key !== roleNow()) return;
        use = r.pairs;
        if (rows && !choosing && !browsing) paint();      // kişi bir listenin içindeyken altından çekilmez
      };
      const r = await api("GET", q).catch(() => null);
      put(r);
      if (r && r.more) put(await api("GET", q + "&sor=true").catch(() => null));
    }
    const isFree = (k) => !!(rows.free || []).includes(k);      // işe tür bağlanmayan işlem: her türle, türsüz de olur
    const goes = (type, j) => { const x = (rows.all_types || []).find((y) => y.key === type); return isFree(j) || !x || !x.journeys.length || x.journeys.includes(j); };
    // Öne çıkanlar: önce öbür satırda seçilenle birlikte yapılanlar, sonra bu rolün onunla yürüyen diğerleri. Kişinin
    // kendi işleri listeyi doldurmasın diye araya diğerleri girer
    const lead = (field, other, value) => [...new Set([...ranked(field, use.filter((p) => !value || p[other] === value)),
      ...(value ? ranked(field, use.filter((p) => (field === "type" ? goes(p.type, value) : goes(value, p.journey)))) : [])])];
    function ranked(field, fit) {
      const keys = (l) => [...new Set(l.map((p) => p[field]))];
      const own = keys(fit.filter((p) => p.by === "own")), rest = keys(fit.filter((p) => p.by !== "own"));
      return [...new Set([...own.slice(0, FIRST.own), ...rest, ...own])];
    }
    const load = async () => rows || (rows = await api("GET", "/v1/equation").catch(() => null));
    const lower = (t) => (t ? t[0].replace("I", "ı").replace("İ", "i").toLowerCase() + t.slice(1) : t);
    const types = () => (rows ? rows.types.flatMap((x) => (x.kids.length ? x.kids : [x])) : []);
    // Hemen alınabilen ürünü olan tür ve onu almak: iş açmadan önce ürünler gelir (rows.shelf, rows.on_sale sunucudan)
    const onShelf = (t, j) => !!(rows && rows.on_sale && rows.on_sale.includes(t) && rows.shelf.includes(j));
    const typeOf = (k) => types().find((x) => x.key === k) || (rows ? rows.types.find((x) => x.key === k)
      || (rows.all_types || []).find((x) => x.key === k) : null);
    const jOf = (k) => (rows ? rows.journeys.find((x) => x.key === k) : null);
    function compose() {
      // yalnız dokunarak kurulan iş: işlemin cümlesi + tür + konum (kutu boşsa ya da önceki birleşik cümleyse)
      const j = jOf(pick.journey), t = typeOf(pick.type);
      if (!j || !(t || isFree(j.key))) return;
      const inp = $("ask-input");
      if (inp.value.trim() && !built) return;
      const p = hint.place;
      const where = p ? (p.district ? `${p.city} ${p.district}` : p.city) + " bölgesinde " : "";
      // sözlükten seçilen, henüz kullanıcının olmayan rol cümlenin başına yazılır: rolü model önerir, kişi onaylar
      inp.value = (pick.role ? `Rolüm: ${pick.role}. ` : "") + where
        + (j.tpl && t ? j.tpl.replace("{tur}", lower(t.label)) : (t ? lower(t.label) + " için " : "") + lower(j.label) + " istiyorum");
      built = true;
    }
    function chip(label, on, ai, fn) {
      return el("button", { type: "button", class: "chip eq-c" + (on ? " on" : "") + (ai ? " ai" : ""),
        "aria-pressed": String(!!on), text: label, onclick: fn });
    }
    function row(k, kids) {
      return el("div", { class: "eq-row" }, [el("span", { class: "eq-k", text: k }), el("div", { class: "eq-v" }, kids)]);
    }
    const op = (t) => el("div", { class: "eq-op", "aria-hidden": "true", text: t });
    function paint() {
      const box = $("eq");
      if (!rows) { box.hidden = true; return; }
      browsing = false;
      const tKey = pick.type || (hint.type && hint.type.key);
      const jKey = pick.journey || (hint.journey && hint.journey.key);
      const t = typeOf(tKey);
      const jAll = rows.journeys.filter((x) => x.label);
      // işlemler türün tanımından daralır: yazılandan gelen ipucu ya da sayfanın türü (all_types.journeys)
      const tj = (rows.all_types || []).find((x) => x.key === tKey);
      const jOk = hint.journeys && hint.journeys.length && tKey === (hint.type && hint.type.key)
        ? jAll.filter((x) => hint.journeys.includes(x.key) || isFree(x.key))
        : tj && tj.journeys.length ? jAll.filter((x) => tj.journeys.includes(x.key) || isFree(x.key)) : jAll;
      const jLead = lead("journey", "type", tKey).filter((k) => jOk.some((x) => x.key === k));
      const at = (k) => (jLead.includes(k) ? jLead.indexOf(k) : jLead.length);
      const jSort = [...jOk].sort((a, b) => at(a.key) - at(b.key));
      // tür seçiliyse türün kendi işlemleri hep görünür; türe bağlı olmayan ve bu rolde öne çıkmayanlar "Hepsi"nde
      const mine = (x) => x.key === jKey || jLead.includes(x.key) || !!(tj && tj.journeys.includes(x.key));
      const jShow = all.act || jLead.length < 2 ? jSort : jSort.filter((x, i) => (tKey ? mine(x) : i < FIRST.act || x.key === jKey));
      const jIdea = !jKey && jLead.length ? jLead[0] : null;
      // Bütün aktörler: kişi, işletme, yarı kurum, kurum ve yapay zekâ vekili aynı denklemle iş yapar. Seçili olan
      // bu ekrandaki kişi; yapay zekâ vekili sahibi adına (A2A, vekil) çalışır, burada yalnız gösterilir.
      const who = rows.actors || [];
      const res = jOf(jKey) && jOf(jKey).result;
      // Rol: kullanıcının kendi rolleri (seçince iş o rolde açılır) ve sözlükteki meslekler (sektör > meslek kolu)
      const rolRow = row("Rol", []);
      const rolV = rolRow.querySelector(".eq-v");
      const paintRoles = () => { choosing = false; rolV.replaceChildren(
        ...[...roleNames.entries()].map(([k, label]) => chip(label, !pick.role && (roleFilter === k || (roleFilter === ALL && k === "personal")), false,
          () => { pick.role = null; setRole(k); })),
        ...(pick.role ? [chip(pick.role, true, false, () => { pick.role = null; fresh(); paint(); })] : []),
        ...((rows.roles || []).length ? [chip(pick.role ? "Değiştir" : "+ Rol seç", false, false, () => { choosing = true; rolV.replaceChildren(
          ...rows.roles.map((sec) => chip(sec.label, false, false, () => rolV.replaceChildren(
            ...sec.kids.map((o) => chip(o.label, false, false, () => { pick.role = o.label; fresh(); paint(); compose(); })),
            chip("Geri", false, false, paintRoles)))),
          chip("Vazgeç", false, false, paintRoles)); })] : [])); };
      roleRow = paintRoles;
      paintRoles();
      const setType = (k) => { pick.type = k; all.act = false; paint(); compose(); };
      const setAct = (k) => { pick.journey = pick.journey === k ? null : k; all.ne = false; paint(); compose(); };
      const neLead = lead("type", "journey", jKey).filter(typeOf);
      const neRow = row("Ne", []);
      const neV = neRow.querySelector(".eq-v");
      if (t) neV.replaceChildren(chip(t.label, !!pick.type, !pick.type, () => setType(t.key)),
        chip("Değiştir", false, false, () => { pick.type = null; hint.type = null; paint(); }));
      else if (!all.ne && neLead.length >= 3) neV.replaceChildren(...neLead.slice(0, FIRST.ne).map((k, i) => chip(typeOf(k).label, false, !i, () => setType(k))),
        chip("Hepsi", false, false, () => { all.ne = true; paint(); }));
      else neV.replaceChildren(...((rows.goods || []).length ? [chip("Satıştaki ürünler", false, false, () => {
        // satıştan seçen alacaktır: işlemi hazır gelir, isterse aşağıdan değiştirir
        browsing = true;
        neV.replaceChildren(...rows.goods.map((k) => chip(k.label, false, false, () => { pick.journey = pick.journey || rows.shelf[0]; setType(k.key); })), chip("Geri", false, false, paint));
      })] : []), ...rows.types.filter((x) => !jKey || goes(x.key, jKey) || x.kids.some((k) => goes(k.key, jKey))).map((x) => chip(x.label, false, false, () => {
        // üst türe dokununca alt türleri açılır; işlem seçiliyse yalnız o işlemin yürüdüğü türler
        browsing = true;
        const kids = x.kids.filter((k) => !jKey || goes(k.key, jKey));
        if (kids.length) neV.replaceChildren(...kids.map((k) => chip(k.label, false, false, () => setType(k.key))));
        else setType(x.key);
      })), ...(all.ne && neLead.length >= 3 ? [chip("Daha az", false, false, () => { all.ne = false; paint(); })] : []));
      const wrote = $("ask-input").value.trim(), ready = wrote || (pick.journey && (pick.type || isFree(pick.journey)));
      const goods = (built || !wrote) && onShelf(pick.type, pick.journey);
      box.replaceChildren(...[
        kimRow(who),
        op("×"),
        rolRow,
        op("×"),
        neRow,
        op("×"),
        row("İşlem", [...jShow.map((x) => chip(x.label, pick.journey === x.key, !pick.journey && (jKey === x.key || jIdea === x.key), () => setAct(x.key))),
          ...(jShow.length < jSort.length ? [chip("Hepsi", false, false, () => { all.act = true; paint(); })]
            : all.act && jLead.length >= 2 ? [chip("Daha az", false, false, () => { all.act = false; paint(); })] : [])]),
        op("="),
        // işlem seçilmeden görünen işlemlerin bilinen sonuçları (sözlükten, tekrarsız); sonuca dokunmak ona götüren işlemi seçer
        row("Sonuç", res ? [el("span", { class: "eq-res", text: res })]
          : [...new Map(jShow.flatMap((x) => (x.results || []).map((r) => [r, x.key])).reverse())].reverse().map(([r, k]) => chip(r, false, false, () => setAct(k)))),
        el("p", { class: "eq-note small muted" }, [el("span", { class: "eq-dash", "aria-hidden": "true" }),
          el("span", { text: " önerdiğim; dokununca senin seçimin olur. İşi sen başlatırsın." })]),
        // İşi kişi başlatır: kutuda cümle varsa o gider; yoksa dokunarak kurulan tür ve işlem cümleye çevrilir
        ready ? null : el("p", { class: "eq-miss small muted", id: "eq-miss", text: `Başlamak için ${[pick.type || (pick.journey && isFree(pick.journey)) ? null : "Ne", pick.journey ? null : "İşlem"].filter(Boolean).join(" ve ")} satırından seç ya da isteğini yaz.` }),
        el("button", { type: "button", class: "btn primary eq-go", text: goods ? "Ürünleri göster" : "Bu işi başlat",
          disabled: !ready, ...(ready ? {} : { "aria-describedby": "eq-miss" }),
          onclick: () => {
            const inp = $("ask-input");
            if (!inp.value.trim()) compose();
            else if (pick.role && !built && !inp.value.startsWith("Rolüm: ")) inp.value = `Rolüm: ${pick.role}. ` + inp.value;
            if (inp.value.trim()) ask({ start: true, ...(goods ? { chosen: { type: pick.type, journey: pick.journey } } : {}) });
          } }),
      ].filter(Boolean));
      box.hidden = false;
    }
    async function typed() {
      const text = $("ask-input").value.trim();
      clearTimeout(timer);
      if (!text) { hint = {}; built = false; paint(); return; }   // boş ekranda da denklem açık (onaylanan taslak)
      built = false;
      if (read(KEY_NOTICE) !== NOTICE_VERSION) return paint();   // aydınlatma metni okunmadan yazılan sunucuya gitmez
      timer = setTimeout(async () => {
        const n = ++seq;
        await load();
        const g = await api("GET", "/v1/equation/guess?text=" + encodeURIComponent(text)).catch(() => ({}));
        if (n !== seq) return;
        hint = g || {};
        paint();
      }, 350);
    }
    function reset() { hint = {}; pick = {}; built = false; all = { ne: false, act: false }; lives.clear(); fresh(); paint(); }
    /* Kim: kişi ya da adına çalıştığı kurum. Dokununca o türdeki kurumları gelir, seçince onun adına çalışılır (039); yoksa kurma yolu.
       Yapay zekâ vekili sahibi adına çalışır, tek başına seçilmez: ne yaptığı kendi sayfasında. */
    function kimRow(who) {
      const r = row("Kim", []), v = r.querySelector(".eq-v");
      const top = (o) => { const has = (t) => t.key === o.type || (t.kinds || []).some(has); const t = (orgs.types || []).find(has); return t && t.key; };
      const now = actingName && orgs ? (orgs.orgs || []).find((o) => o.id === orgs.acting) : null;
      const on = now ? top(now) : actingName ? null : (who[0] || {}).key;
      const back = () => r.replaceWith(kimRow(who));
      const open = async (a) => {
        browsing = true;
        try { orgs = orgs || await api("GET", "/v1/orgs"); } catch (_) { orgs = null; }
        const mine = orgs ? (orgs.orgs || []).filter((o) => o.act_as && top(o) === a.key) : [];
        v.replaceChildren(...[...mine.map((o) => { const b = chip(o.name, orgs.acting === o.id, false, () => orgAct(o.id, b)); return b; }),
          mine.length ? null : el("span", { class: "eq-say small muted", text: `Adına çalıştığın ${lower(a.label)} yok.` }),
          chip(`+ ${a.label} ekle`, false, false, () => go("/panelim")), chip("Geri", false, false, () => { browsing = false; back(); })].filter(Boolean));
      };
      v.append(...who.map((a, i) => {
        if (a.org) return chip(a.label, on === a.key, false, () => open(a));
        if (i === 0) return chip(a.label, on === a.key, false, (ev) => { if (actingName) orgSelf(ev.currentTarget); });
        return el("a", { class: "chip eq-c", href: "/ajan", target: "_blank", rel: "noopener", text: a.label, title: "Senin adına çalışır: nasıl çalıştığını gör" });
      }));
      if (actingName && !orgs) api("GET", "/v1/orgs").then((x) => { orgs = x; if (!browsing) back(); }, () => null);
      return r;
    }
    // Giriş sayfası (/agri/foto, /turkiye/elektrik, /samsun): sayfanın türü ve konumu denklemde hazır gelir;
    // işlemi kişi seçer. Değerler sunucunun sayfasından (data-*), adres metninden değil.
    function preset() {
      const d = ($("ssr") || {}).dataset || {};
      // listede olmayan tür (resmî sözlükten): adı ve işlemleri sayfanın kendisinde gelir
      if (d.type && !typeOf(d.type) && d.typeLabel && rows) {
        (rows.all_types = rows.all_types || []).push({ key: d.type, label: d.typeLabel, journeys: (d.journeys || "").split(" ").filter(Boolean) });
      }
      if (d.type && typeOf(d.type)) pick.type = d.type;
      if (d.city) hint.place = { city: d.city, ...(d.district ? { district: d.district } : {}) };
    }
    async function show() { await load(); preset(); fresh(); paint(); }
    // Sol kenardaki rol denklemde de seçilidir. chosen: kişi soldan rol seçti, sözlükten seçilen rolün yerini alır;
    // değilse yalnız işler yüklenince gelen roller eklenir, açık meslek listesine dokunulmaz
    function role(chosen) {
      if (chosen && pick.role) { pick.role = null; if (built) compose(); }
      if (roleRow && (chosen || !choosing)) roleRow();
      if (chosen && rows) { all = { ne: false, act: false }; fresh(); paint(); }
    }
    return { typed, reset, load, show, role };
  })();
  $("ask-input").addEventListener("input", () => Eq.typed());

  /* Giriş sayfası (/samsun/ilkadim/elektrik): tür, konum ve işlem sunucunun cümlesinde hazır gelir. Düğmeye
     dokunmak kullanıcının kendi isteğidir: cümle sohbete gider, iş başlar. Adresten metin okunmaz. */
  let pendingStart = null;   // aydınlatma metni henüz okunmadıysa: okununca bu cümleyle iş başlar
  let pendingTyped = false;  // o cümleyi kişi kendisi yazdıysa düğme sayılmaz: arama da olabilir
  let pendingChosen = null;  // o cümlenin dokunarak seçilmiş türü ve işlemi: satışta ürünü varsa önce ürünler gelir
  function startFromPage(text, typed = false, chosen = null) {
    $("ask-input").value = text;
    ask({ start: !typed, ...(chosen ? { chosen } : {}) });
    $("home-say").scrollIntoView({ block: "start", behavior: "smooth" });
  }
  document.addEventListener("click", (ev) => {
    const b = ev.target.closest && ev.target.closest("#ssr [data-start]");
    if (!b) return;
    ev.preventDefault();
    const type = ($("ssr").dataset || {}).type, chosen = type && b.dataset.journey ? { type, journey: b.dataset.journey } : null;
    if (read(KEY_NOTICE) === NOTICE_VERSION) return startFromPage(b.dataset.start, false, chosen);
    pendingStart = b.dataset.start; pendingTyped = false; pendingChosen = chosen;
    showNotice();
  });
  /* ---------- Rehberdeki işletme penceresi ----------
     Klasik firma sayfası değil, denklemin hazır hali: kim, ne ve nerede bellidir; kişi yalnız rolünü seçer. Müşteriyse
     işlemi seçip bu işletmeyle işi başlatır; işletmenin sahibiyse aynı pencerede kaydolup üzerine alır. İşlemler ve
     sonuçları sunucudan (sözlükten) gelir. Oturum istemez: ilk kez gelen de görür, metin ilk adımda sorulur. */
  /* Ürün, hizmet ve gün seçimi (13.18 g): iki pencere de (rehber ve inceleme) bunu kullanır. Seçenekler sunucudan gelir;
     fiyat yazılmaz, işletmenin kendi listesi olmadığı söylenir. onChange seçimi alır: { items, day, part, days }. */
  function askBox(items, when, ask, note, onChange) {
    const st = { items: [...((ask || {}).items || [])], day: (ask || {}).day || null, part: (ask || {}).part || null, days: (ask || {}).days || null };
    const row = (cls, opts, isOn, tap) => {
      const paint = () => btns.forEach((b, i) => { const on = isOn(opts[i].id); b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on)); });
      const btns = opts.map((o) => el("button", { type: "button", class: "chip", text: o.label, onclick: () => { tap(o.id); sync(); onChange({ ...st }); } }));
      return { node: el("div", { class: "chips " + cls }, btns), paint };
    };
    const rows = [], box = el("div", { class: "pa-box" });
    const add = (r) => { rows.push(r); return r.node; };
    const toggle = (n) => { const i = st.items.indexOf(n); if (i >= 0) st.items.splice(i, 1); else if (st.items.length < 8) st.items.push(n); };
    const sec0 = (title, ...kids) => el("section", { class: "pa-sec" }, [el("h4", { text: title }), ...kids.filter(Boolean)]);
    if ((items || []).length) {
      const both = items.some((x) => x.goods) && items.some((x) => !x.goods);
      const group = (title, list) => (list.length ? [both ? el("span", { class: "muted small", text: title }) : null,
        add(row("pa-items", list.map((x) => ({ id: x.name, label: x.name })), (n) => st.items.includes(n), toggle))] : []);
      box.append(sec0(both ? "Ürün ve hizmetler" : items[0].goods ? "Ürünler" : "Hizmetler", el("p", { class: "muted small", text: note }),
        ...group("Ürün", items.filter((x) => x.goods)), ...group("Hizmet", items.filter((x) => !x.goods))));
    }
    let sync = () => { for (const r of rows) r.paint(); };
    if (when) {
      const slot = when.hold === "slot";
      const later = el("input", { type: "date", min: when.min, max: when.max, "aria-label": "Başka bir gün", onchange: () => {
        if (!later.value || later.value < when.min || later.value > when.max) return;
        st.day = later.value; sync(); onChange({ ...st }); } });
      const more = el("div", { class: "pa-more" }, slot
        ? [add(row("pa-part", when.parts, (k) => st.part === k, (k) => { st.part = st.part === k ? null : k; }))]
        : [el("span", { class: "muted small", text: "Kaç gün?" }), add(row("pa-len", when.lengths.map((n) => ({ id: n, label: String(n) })), (k) => st.days === k, (k) => { st.days = st.days === k ? null : k; }))]);
      box.append(sec0(slot ? "Randevu için hangi gün?" : "Rezervasyon hangi günden başlasın?",
        add(row("pa-days", when.days.map((x) => ({ id: x.date, label: x.label })), (k) => st.day === k, (k) => { st.day = st.day === k ? null : k; if (!st.day) st.part = st.days = null; })),
        el("label", { class: "pa-later small muted" }, [el("span", { text: "Başka bir gün" }), later]), more));
      const paint = sync;
      sync = () => { paint(); more.hidden = !st.day; later.value = st.day && !when.days.some((x) => x.date === st.day) ? st.day : ""; };
    }
    sync();
    return box;
  }
  /* İşletme kendi listesini eklememiş: sahibine çağrı. Dokununca aynı pencerenin "İşletme benim" tarafı açılır. */
  const ownerCall = (hold, onclick) => el("div", { class: "pa-own" }, [
    el("p", { class: "small", text: `İşletme senin mi? Ürün ve hizmetlerini, fiyatlarını${hold ? (hold === "slot" ? " ve boş randevu saatlerini" : " ve boş günlerini") : ""} kendin ekle; müşterilerin burada görsün.` }),
    el("button", { type: "button", class: "btn", text: "Ürün ve hizmetlerimi ekle", onclick })]);
  const KEY_PLACE = "n3_isletme";   // üstlenirken hesap değişti, sayfa yenilendi: pencere kaldığı yerden açılır
  let wanted = null;                // iş bu işletmenin penceresinden başladı: { id, name, text }
  async function sendWanted(intentId) {
    const w = wanted;
    if (!w) return null;
    wanted = null;
    try { await api("POST", `/v1/jobs/${encodeURIComponent(intentId)}/wanted`, { place: w.id, ...(w.more ? { more: w.more } : {}), ...(w.ask ? { ask: w.ask, ...(w.tur ? { tur: w.tur } : {}) } : {}) }); return w.name; }
    catch (_) { return null; }     // iş yine başlar; işletme listeden elle seçilir
  }
  document.addEventListener("click", (ev) => {
    const row = ev.target.closest && ev.target.closest("#ssr li[data-place]");
    if (row && !ev.target.closest("a, .g-go, .g-pick")) openPlace(row.dataset.place, ev.target.closest(".g-mine") ? "owner" : "customer", ev.target.closest(".g-mine") || row.querySelector(".g-name"));
  });

  /* Listedeki satırdan hemen iş başlatma: tek işletmeyle ya da işaretlenenlerin hepsiyle (en çok 5). Cümle listenin
     kendisinde gelir (data-text: türün işlemi ve yeri); iş, seçilenler başta ve işaretli olarak açılır. */
  const ASK_MAX = 5;
  function askPlaces(list, rows) {
    const text = list && list.dataset.text, name = (li) => li.querySelector(".g-name").textContent;
    if (!text || !rows.length) return;
    const tur = ($("ssr").dataset || {}).type;
    wanted = { id: rows[0].dataset.place, name: rows.length > 1 ? `${name(rows[0])} ve seçtiğin ${rows.length - 1} işletme` : name(rows[0]), text, tur,
      more: rows.slice(1).map((li) => li.dataset.place) };
    if (read(KEY_NOTICE) === NOTICE_VERSION) return startFromPage(text);
    pendingStart = text; pendingTyped = false; pendingChosen = null;
    showNotice();
  }
  document.addEventListener("click", (ev) => {
    const go = ev.target.closest && ev.target.closest("#ssr .g-go, #ssr [data-ask-picked]");
    if (!go) return;
    const list = go.closest("ul.guide") || go.closest(".g-ask").previousElementSibling;
    askPlaces(list, go.matches(".g-go") ? [go.closest("li")] : [...list.querySelectorAll("li")].filter((li) => li.querySelector(".g-pick input:checked")));
  });
  document.addEventListener("change", (ev) => {
    const list = ev.target.matches && ev.target.matches("#ssr .g-pick input") && ev.target.closest("ul.guide");
    if (!list) return;
    const all = [...list.querySelectorAll(".g-pick input")], n = all.filter((x) => x.checked).length, bar = list.nextElementSibling;
    for (const x of all) x.disabled = !x.checked && n >= ASK_MAX;
    bar.hidden = !n;
    bar.firstElementChild.textContent = `Seçtiklerime sor (${n})`;
  });
  /* "Bulunduğum ilçeyi aç": konum yalnız il ve ilçeyi bulmak için bir kez sorulur, kaydedilmez. */
  document.addEventListener("click", async (ev) => {
    const b = ev.target.closest && ev.target.closest("#ssr [data-locate]");
    if (!b) return;
    if (read(KEY_NOTICE) !== NOTICE_VERSION) {      // konum kişisel bilgidir: önce kısa bilgilendirme
      if (!await noticeDialog({ title: "Hoş geldin", go: "Başla", alone: true })) return;
      noticeRead();
    }
    const say2 = b.parentElement.querySelector("[role=status]");
    if (!navigator.geolocation) { say2.textContent = "Tarayıcın konum vermiyor; listeden seçebilirsin."; return; }
    b.disabled = true; say2.textContent = "Konumun alınıyor…";
    navigator.geolocation.getCurrentPosition(async (pos) => {
      try {
        const { slug, place } = await api("POST", "/v1/places/locate", { lat: pos.coords.latitude, lon: pos.coords.longitude });
        const at0 = location.pathname.split("/").filter(Boolean);
        if (at0.length > 1) return location.assign(`/${slug.city}/${slug.district}/${at0[1]}`);
        if (at0[0] !== slug.city) return location.assign("/" + slug.city);
        for (const a of document.querySelectorAll("#ssr ul.links a")) {      // iş bağlantıları artık bu ilçeye gider
          const p = new URL(a.href).pathname.split("/").filter(Boolean);
          if (p.length === 2) a.href = `/${p[0]}/${slug.district}/${p[1]}`;
        }
        say2.textContent = `${place.district} seçildi; aşağıdan bir iş seç. Konumun kaydedilmez.`;
      } catch (e) { say2.textContent = e.message; }
      b.disabled = false;
    }, () => { b.disabled = false; say2.textContent = "Konum izni verilmedi; listeden seçebilirsin."; }, { enableHighAccuracy: false, timeout: 10000, maximumAge: 600000 });
  });

  const SIK = "Bu türde sık sunulanlar; işletme kendi listesini henüz eklemedi. İstediklerini işaretle, işine yazılır.";
  async function openPlace(id, role, back, type) {
    if (document.querySelector(".gw")) return;
    const tur = type || (($("ssr") || {}).dataset ? $("ssr").dataset.type : "");
    const path = "/v1/guide/" + encodeURIComponent(id);
    const fetchPlace = () => api("GET", path + (tur ? "?tur=" + encodeURIComponent(tur) : ""));
    const d = dialog("İşletme", null, "Kapat");
    const box = d.body.parentElement, wrap = box.parentElement, title = box.querySelector("h3");
    wrap.classList.add("gw");
    const main = el("div", { class: "gw-main" }), left = el("div", { class: "gw-left" }, [...box.childNodes]), side = sidePane(box, main, openPage);
    main.prepend(left);
    box.append(main);
    box.append(el("button", { type: "button", class: "icon-btn gw-x", "aria-label": "İşletme penceresini kapat", text: "×", onclick: () => d.close(false) }));
    const keys = (e) => {
      const all = document.querySelectorAll(".pv-wrap");
      if (all[all.length - 1] !== wrap || Flow.isOpen()) return;      // üstte başka pencere (aydınlatma metni, giriş) açık
      if (e.key === "Escape") return d.close(false);
      if (e.key !== "Tab") return;
      const f = [...box.querySelectorAll("a[href], button, input")].filter((x) => !x.disabled && x.offsetParent);
      const edge = e.shiftKey ? f[0] : f[f.length - 1], at0 = document.activeElement;
      if (at0 === edge || at0 === box || !box.contains(at0)) { e.preventDefault(); (e.shiftKey ? f[f.length - 1] : f[0]).focus(); }
    };
    document.addEventListener("keydown", keys);
    d.done.then(() => { document.removeEventListener("keydown", keys); if (back && back.isConnected) back.focus({ preventScroll: true }); });
    box.tabIndex = -1;
    box.focus();
    d.body.append(working("Bilgileri getiriyorum…"));
    let v;
    try { v = await fetchPlace(); } catch (e) { d.body.replaceChildren(); return d.err(e.message); }
    if (!wrap.isConnected) return;
    const p = v.place, where = [p.district, p.city].filter(Boolean).join(" / ");
    title.textContent = p.name;
    box.setAttribute("aria-label", p.name);
    if (p.claim !== "mine") side.load(p.id, p.type);
    const row = (k, ...kids) => el("div", { class: "eq-row" }, [el("span", { class: "eq-k", text: k }), el("div", { class: "eq-v" }, kids)]);
    const pane = el("div", { class: "gw-pane" });
    const roles = [["customer", "Müşterisiyim"], ["owner", "İşletme benim"]].filter(([k]) => k === "customer" || p.claimable)
      .map(([k, text]) => el("button", { type: "button", class: "chip eq-c", "data-rol": k, text, onclick: () => setRole(k) }));
    const rv = p.reviews;
    d.body.replaceChildren(
      el("p", { class: "muted small" }, [el("span", { text: [p.label, where].filter(Boolean).join(" · ") }),
        rv ? el("span", { class: "g-star", text: ` ★ ${String(rv.avg).replace(".", ",")} (${rv.count})` }) : null]),
      row("Rol", ...roles), pane);

    function setRole(k) {
      for (const b of roles) { const on = b.dataset.rol === k; b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on)); }
      d.clear();
      side.hide(k === "owner");      // sahibine başkaları gösterilmez
      (k === "owner" ? ownerPane : customerPane)();
    }

    function customerPane() {
      const web = /^https?:\/\//.test(p.website || "") ? p.website : null;
      const tel = /^tel:\+90\d{7,10}$/.test(p.tel || "") ? p.tel : null;
      const link = (href, text, out) => (href ? el("a", { class: "btn", href, text, ...(out ? { target: "_blank", rel: "noopener noreferrer nofollow" } : {}) }) : null);
      const res = el("span", { class: "eq-res" });
      let act = p.starts[0] || null;
      const acts = p.starts.map((s) => el("button", { type: "button", class: "chip eq-c", text: s.label, onclick: () => { act = s; paint(); } }));
      // Ürün, hizmet ve gün: kendi sayfası varsa yazdıkları; yoksa türünde sık sunulanlardan işaretler, seçtikleri işe yazılır
      const own = p.own, can = (own && own.calls) || [], asks = el("div", { class: "pa-slot" });
      let ask = null;
      const paint = () => { acts.forEach((b, i) => { const on = p.starts[i] === act; b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on)); });
        res.textContent = act.result || "Karar"; paintAsk(); };
      const paintAsk = () => {
        const w = can.length ? null : act ? act.when : p.when;      // işlem cümlesi olmayan türde kişi ne istediğini yazar; seçtikleri yine işe geçer
        if (ask && !w) ask = { items: ask.items };      // seçilen işlemde gün sorulmuyor
        asks.replaceChildren(askBox(own && own.items.length ? [] : p.items, w, ask, SIK, (a) => { ask = a; }));
      };
      if (act) paint(); else paintAsk();
      const PAGE = { booking: "Randevu al", rental: "Kirala", order: "Sipariş ver" };
      const go = el("button", { type: "button", class: "btn primary eq-go", text: act ? "Bu işletmeyle başlat" : "Ne istediğini yaz", onclick: () => {
        const a = ask && (ask.items.length || ask.day) ? Object.fromEntries(Object.entries(ask).filter(([, x]) => x)) : null;
        wanted = { id: p.id, name: p.name, text: act ? act.text : null, ask: a, tur: p.type };
        back = null;
        d.close(true);
        if (!act) { $("ask-input").focus(); $("ask-input").scrollIntoView({ block: "center" }); return; }
        if (read(KEY_NOTICE) === NOTICE_VERSION) return startFromPage(act.text);
        pendingStart = act.text; pendingTyped = false; pendingChosen = null;
        showNotice();
      } });
      pane.replaceChildren(...[
        acts.length ? row("İşlem", ...acts) : null,
        act ? row("Sonuç", res) : null,
        own && own.items.length ? el("section", { class: "pa-sec" }, [el("h4", { text: "Ürün ve hizmetler" }), offeringList(own.items)]) : null,
        p.page && can.length ? el("div", { class: "actions" }, can.filter((k) => PAGE[k]).map((k) => el("a", { class: "btn", href: `/is/${encodeURIComponent(p.page)}`, text: PAGE[k] }))) : null,
        asks,
        go,
        el("p", { class: "muted small", text: "Birkaç soruyla işini netleştiririm; bu işletme listede ilk sırada ve seçili gelir. İstersen başkalarına da sorarsın." }),
        el("div", { class: "actions" }, [link(tel, "Ara"), link(p.map, "Yol tarifi", true), link(web, "Web sitesi", true),
          p.page ? link("/is/" + encodeURIComponent(p.page), "Sayfasını aç") : null].filter(Boolean)),
        p.address ? el("p", { class: "small", text: p.address }) : null,
        p.claimable && p.claim === "none" ? ownerCall((p.when || (p.starts.find((s) => s.when) || {}).when || {}).hold, () => { setRole("owner"); left.scrollTop = main.scrollTop = 0; }) : null,
        reviewsBox(rv) || (p.closed || []).includes("review") ? reviewsBox(rv) : el("p", { class: "muted small gw-norate", text: "Henüz puanı yok. Puanı ve yorumu yalnız bu işletmeyle burada iş tamamlayan bırakır." }),
        el("p", { class: "muted small", text: `${p.claim === "none" || p.claim === "asked" ? "Platform üyesi değil; bilgiler" : "İletişim bilgileri"} açık veriden (${p.source.replace(/^Kaynak: | \(açık veri\)$/g, "")}).` }),
      ].filter(Boolean));
    }

    /* Sahibi: kayıt (telefon) ve kanıt aynı pencerede. Kanıt, listedeki numaranın sahibi olmaktır; kararı çekirdek verir. */
    function ownerPane() {
      const step = el("div", { class: "iform gw-step" });
      const say1 = (t) => el("p", { class: "small", text: t });
      const btn = (text, onclick, cls) => { const b = el("button", { type: "button", class: "btn" + (cls ? " " + cls : ""), text, onclick: async () => { b.disabled = true; try { await onclick(); } finally { b.disabled = false; } } }); return b; };
      const head = (t, op) => pane.replaceChildren(row("İşlem", el("span", { class: "chip eq-c on", text: op || "Üzerime al" })),
        row("Sonuç", el("span", { class: "eq-res", text: t })), step);
      const host = () => {      // telefon doğrulaması ayrı pencere açmaz, bu adımın içinde ilerler
        let done; const p1 = new Promise((r) => { done = r; });
        d.done.then(() => done(false));
        return { body: step, msg: d.msg, err: d.err, clear: d.clear, close: done, done: p1 };
      };
      async function claim(way) {
        d.clear();
        let r;
        try { r = await api("POST", path + "/claim", { ...(way ? { way } : {}), ...(p.type ? { tur: p.type } : {}) }, true); }
        catch (e) { d.err(e.message); return; }
        if (!wrap.isConnected) return;
        if (r.status === "active") {
          back = null;
          d.close(true);
          loadRail();
          startedHere(r.job, `${p.name} artık senin hesabında. Bildiklerimi sayfana yazdım; telefonun ve adresin, sen işaretlersen görünür.`);
        } else if (r.status === "code") codeStep({ ...host(), close: () => {} }, r, true, () => claim("code"), () => ways(r0));
        else if (r.status === "asked") asked(r.ref);
        else ways(r);
      }
      let r0 = null;
      function ways(r) {
        r0 = r;
        d.clear();
        step.replaceChildren(...[
          say1("Numaran listedekiyle aynı değil. İşletmenin senin olduğunu şöyle gösterebilirsin:"),
          r.sms ? btn(`${r.sms} numarasına kod gönder`, () => claim("sms"), "primary") : null,
          btn(r.phone ? "O numaraya ulaşamıyorum, ekip baksın" : "Ekip doğrulasın", () => claim("review"), r.sms ? "" : "primary"),
          el("p", { class: "muted small", text: r.phone ? "Ekip listedeki numarayı arar ve sana vereceğimiz kodu sorar." : "Listede numara yok; ekip adresinden ya da web sitesinden doğrular." }),
        ].filter(Boolean));
      }
      function asked(ref) {
        head("Başvurun bizde");
        step.replaceChildren(...[el("p", {}, [el("span", { text: "Başvuru kodun: " }), el("b", { class: "gw-ref", text: ref })]),
          say1(p.phone ? "Ekip listedeki numarayı arayıp bu kodu soracak. Telefona bakan kişiye kodu söyle." : "Ekip işletmeyi doğrulayınca burada açılır."),
          p.claim === "asked" && p.phone ? btn("Başka bir yolla doğrula", async () => ways(await api("POST", path + "/claim", {}, true))) : null].filter(Boolean));
      }
      async function register() {
        if (read(KEY_NOTICE) !== NOTICE_VERSION) {
          if (!await noticeDialog({ title: "Kaydolmadan önce", go: "Devam et", cancel: "Şimdi değil" })) return;
          noticeRead();
          v = await fetchPlace().catch(() => v);
          if (v.verified) return claim();
        }
        const drop = () => { try { sessionStorage.removeItem(KEY_PLACE); } catch (_) { /* yok */ } };
        try { sessionStorage.setItem(KEY_PLACE, JSON.stringify([p.id, location.pathname])); } catch (_) { /* yenilenince elle açılır */ }
        d.done.then(drop);     // pencereyi kapatan vazgeçti: sayfa yenilenince kendiliğinden açılmaz
        const lead = say1("Cep numaranla kaydol. Listedeki numarayla aynıysa işletme hemen senin olur.");
        step.before(lead);
        const ok = await verifyPhone(null, host());
        lead.remove();
        if (!wrap.isConnected) return;
        drop();
        if (ok) claim(); else ownerPane();
      }

      if (p.claim === "mine") {
        head("İşletme senin hesabında", "Yönet");
        const seen = () => (p.hidden ? "Rehberde yeniden göster" : "Rehberden gizle");
        const hide = btn(seen(), async () => {
          try { p.hidden = (await api("POST", path + "/hidden", { hidden: !p.hidden })).hidden; hide.textContent = seen(); }
          catch (e) { d.err(e.message); }
        });
        step.replaceChildren(btn(p.page ? "Sayfamı yönet" : "Sayfamı kur", () => claim(), "primary"), hide);
        const prev = afterAct;
        d.done.then(() => { afterAct = prev; });
        afterAct = async () => { try { p.inbox = (await fetchPlace()).place.inbox; } catch (_) { return; } if (wrap.isConnected) ownerPane(); };
        const inbox = ownerReviews(p.inbox);
        if (inbox) step.append(inbox);
        return;
      }
      if (p.claim === "other") {
        head("Bu işletmenin sahibi var");
        step.replaceChildren(el("p", { class: "small" }, [el("span", { text: "Başka bir hesap bu işletmeyi doğrulayarak üzerine aldı. Bir yanlışlık varsa " }), el("a", { href: "/iletisim", text: "bize yaz" }), el("span", { text: "." })]));
        return;
      }
      if (p.claim === "asked") return asked(p.ref);
      head("İşletme senin hesabında");
      if (v.verified) {
        step.replaceChildren(btn("Üzerime al", () => claim(), "primary"),
          el("p", { class: "muted small", text: "Doğruladığın numara listedekiyle aynıysa hemen senin olur; değilse nasıl göstereceğini sorarım." }));
      } else if (read(KEY_NOTICE) === NOTICE_VERSION) {
        register();
      } else {
        step.replaceChildren(btn("Kaydol ve üzerime al", register, "primary"));
      }
      pane.append(el("p", { class: "muted small", text: "Üzerine alınca bilgilerini düzeltir, sayfanı açar, gelen işleri ve puanları yanıtlarsın. Ücretsizdir. " +
        "Yalnız listeden çıkmak istersen üzerine alıp gizleyebilir ya da İletişim'den yazabilirsin." }));
    }

    setRole(role === "owner" && p.claimable || p.claim === "mine" ? "owner" : "customer");
    if (role === "owner" && v.verified && p.claim === "none") (pane.querySelector(".gw-step .btn") || { click() {} }).click();
  }
  /* Hesap değişince sayfa yenilendi: üstlenme kaldığı yerden sürer */
  function resumePlace() {
    let s = null;
    try { s = JSON.parse(sessionStorage.getItem(KEY_PLACE)); sessionStorage.removeItem(KEY_PLACE); } catch (_) { /* yok */ }
    if (s && s[1] === location.pathname) openPlace(s[0], "owner");
  }

  function takeStarts(r) {
    if (!r || !r.starts) return;
    // örnekler her açılışta karışık gelir; sayfa açıkken yenilenen listede ekran oynamasın diye ilk gelen kalır
    const next = homeStarts ? { ...r.starts, examples: homeStarts.examples } : r.starts;
    const same = JSON.stringify(next) === JSON.stringify(homeStarts);
    homeStarts = next;
    if (!same) paintStarters();
  }

  async function openHome(jobs, keep) {
    current = null;
    show("home");
    roleUrl();
    $("home").classList.toggle("talking", !!keep);      // geri tuşuyla araçtan dönen, konuşmasını yerinde bulur
    if (!keep) {
      $("home-say").replaceChildren();
      delete $("home-say").dataset.chat;
      delete $("home-say").dataset.turns;
    }
    paintStarters();
    // Boş ekranda denklemin bütün satırları açık: kim, rol, ne, işlem, sonuç (sözlükten). Sunucunun düz HTML
    // bölümü (.eq-ssr, "Bütün türler, işlemler ve iller") herkese görünür, kapalı durur; gizlenmez.
    Eq.show();
    await openHomeLists(jobs);
    loadSuggestions();
  }

  async function openHomeLists(asked) {
    try {
      const r = await (asked || api("GET", "/v1/jobs"));
      const jobs = (r && r.jobs) || [];
      takeStarts(r);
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

  /* Yazma kutusundaki adam (logo): "dusun" yanıt beklerken, "mutlu" iş doğunca kısa süre; boşta kendi hali */
  let moodTimer = 0;
  function mood(m, ms) {
    clearTimeout(moodTimer);
    if (m) $("ask-form").dataset.mood = m; else delete $("ask-form").dataset.mood;
    if (ms) moodTimer = setTimeout(mood, ms);
  }

  /* Cevabı gelen soru işaretlenir: ekran sayfanın sonuna değil, soruya ve cevabının başına bakar (follow). */
  function answered(box, on) {
    box.querySelectorAll("[data-asked]").forEach((x) => delete x.dataset.asked);
    const q = on && [...box.querySelectorAll(".me")].pop();
    if (q) q.dataset.asked = "1";
  }

  async function ask(opts = {}) {
    const text = (opts.text || $("ask-input").value).trim();
    if (!text) return;
    // Pencereyi kapatıp yazmaya başlayan: metin okunmadan istek gitmez; okununca bu cümleyle iş başlar
    if (visiting() && onRecord()) { if (!await noticeDialog({ title: "Vekiline yazmadan önce", go: "Devam et", cancel: "Şimdi değil" })) return; }
    if (read(KEY_NOTICE) !== NOTICE_VERSION) { pendingStart = text; pendingTyped = !opts.start; pendingChosen = opts.chosen || null; return showNotice(); }
    const box = $("home-say");
    // Sohbet ekranda birikir. İş doğunca sohbet yerinde kalır, iş açılır pencerede ilerler;
    // zaten pencerenin içindeysek iş aynı pencerede açılır.
    const talk = box.dataset.chat === "1";
    const turns = talk ? Number(box.dataset.turns || 0) : 0;   // ekranda görünen işsiz sohbet mesajları
    box.querySelectorAll(".chips").forEach((x) => { if (!x.closest(".kredi, #panel")) x.remove(); });   // açık ödeme formu soru sorunca bozulmaz
    answered(box, false);
    const shown = [...box.querySelectorAll(".fd, .kid")].pop();   // ekrandaki liste: "dizel olsun" gibi kısa bir ek onu daraltır
    const wait = working("Anlamaya çalışıyorum…");
    if (wanted && wanted.text !== null && wanted.text !== text) wanted = null;   // kişi başka bir şey yazdı
    const mineFirst = async (id) => { const n = await sendWanted(id); if (n) box.append(say(`${n} listede ilk sırada ve seçili gelecek.`)); };
    if (talk) box.append(say(text, "me"), wait); else box.replaceChildren(say(text, "me"), wait);
    if (onRecord()) followNow();      // konuşma sayfanın altında: yazan, sözünü ve cevabı görür
    $("ask-go").disabled = true;
    mood("dusun");
    try {
      const r = await api("POST", "/v1/chat", { message: text, ...(opts.fresh ? { new: true } : {}), ...(opts.start ? { start: true } : {}), ...(opts.chosen ? { chosen: opts.chosen } : {}),
        ...(shown && shown.found ? { after: shown.found.q, drop: shown.found.drop } : {}),
        ...(roleChosen && roleFilter !== ALL ? { role: roleFilter } : {}), ...(turns ? { talk: turns } : {}),
        ...(Flow.from ? { parent: Flow.from } : {}), ...lookingAt(), ...lastSeen(onRecord() ? current : null), ...(onRecord() ? { record: current } : {}) });
      $("ask-input").value = "";
      if (r.leave && Flow.embed) return Flow.tell("close", {});
      if (r.leave && onRecord()) return go("/");
      if (r.to) {      // bu kaydın bir bölümü istendi: burada açılır
        wait.remove();
        box.append(say(r.reply));
        box.dataset.chat = "1"; box.dataset.turns = String(turns + 1);
        mood();
        return openPart(r.to);
      }
      Eq.reset();
      if (r.intent_id || r.multi) mood("mutlu", 1800); else mood();
      if (!r.intent_id && !r.multi && !r.resume) { box.dataset.chat = "1"; box.dataset.turns = String(turns + 1); }
      else { box.dataset.chat = "1"; box.dataset.turns = "0"; }   // iş doğdu: sonraki mesaj yeni bir konudur
      if (r.resume && r.resume.go) {
        // Kullanıcı sürmekte olan bir işine dönmek istedi (model seçti): doğrudan o işe
        const id = r.resume.intent_id;
        if (r.resume.record) { wait.remove(); $("home").classList.add("talking"); box.append(say(r.reply)); return Flow.open(id); }      // işi değil, baktığı kayıt
        try { await api("POST", `/v1/jobs/${encodeURIComponent(id)}/restore`, {}); } catch (_) { /* arşivde değilse gerekmez */ }
        wait.remove();
        await mineFirst(id);
        if (r.resume.pick) keepPick(id, r.resume.pick);
        if (r.resume.edit) try { sessionStorage.setItem(KEY_EDIT, id); } catch (_) { /* form elle açılır */ }
        startedHere(id, r.reply);
        return;
      }
      if (r.resume) {
        // Benzer yarım iş var: kopyası açılmadı. Oradan devam ya da (bilerek) yeni iş.
        $("home").classList.add("talking");
        const id = r.resume.intent_id;
        wait.remove();
        box.append(say(r.reply), el("div", { class: "chips" }, [
          el("button", { type: "button", class: "chip", text: r.resume.page ? "Sayfama git" : "Oradan devam edelim", onclick: async () => {
            try { await api("POST", `/v1/jobs/${encodeURIComponent(id)}/restore`, {}); } catch (_) { /* arşivde değilse gerekmez */ }
            box.querySelectorAll(":scope > .chips").forEach((x) => x.remove());
            if (!r.resume.page) await mineFirst(id);
            if (r.resume.page) { box.replaceChildren(); go("/is/" + id); } else startedHere(id);
          } }),
          el("button", { type: "button", class: "chip" + (r.resume.page ? "" : " esc"), text: r.resume.page ? "Yeni iş aç" : "Hayır, yeni iş aç", onclick: () => ask({ text, fresh: true }) }),
        ]));
        return;
      }
      if (r.said) [...box.querySelectorAll(".bubble.me")].pop().textContent = r.said;   // bayi bağlantısındaki anahtar ekranda kalmasın (116)
      if (r.intent_id) {
        wait.remove();
        if (r.notice) box.append(say(r.notice));
        await mineFirst(r.intent_id);
        if (Flow.embed) pending = r;
        startedHere(r.intent_id, r.reply);
        return;
      }
      if (r.multi) {
        $("home").classList.add("talking");
        wait.remove();
        if (r.reply) box.append(say(r.reply));
        box.append(multiView(r.multi));
        multiStage(r.multi);
        openHomeLists();
        loadRail();
        return;
      }
      // Selamlaşma / sohbet ya da işletmeni yönetme: talep açılmaz, Pano açılmaz; yanıt ve (varsa) asistanın blokları
      $("home").classList.add("talking");
      wait.remove();
      if (r.reply && !(r.screen && r.screen.blocks.some((b) => b.type === "results"))) answered(box, true);
      if (r.notice) box.append(say(r.notice));
      if (r.reply && !hasJob(r)) box.append(say(r.reply));
      if (r.screen) {
        afterAct = () => { $("ask-input").value = text; ask(); };
        if (r.screen.blocks.some((b) => b.type === "results")) box.querySelectorAll(".fd").forEach((x) => x.remove());   // yeni liste eskisinin yerine
        box.append(...renderBlocks(r.screen.blocks, { x: {}, tid: null }));
      }
      if (Array.isArray(r.suggestions) && r.suggestions.length) {
        box.append(el("div", { class: "chips" }, r.suggestions.slice(0, 4).map((t) =>
          el("button", { type: "button", class: "chip", text: t, onclick: () => { $("ask-input").value = t; ask(); } }))));
      }
    } catch (e) {
      mood();
      wait.remove();
      box.append(say(e.message, "err"));
    } finally {
      $("ask-go").disabled = false;
    }
  }

  /* Ana ekrandaki (ya da Panelim'deki) sohbetten başlayan iş: sohbette kartı durur, kendisi pencerede ilerler. */
  function startedHere(id, reply) {
    if (Flow.embed) { $("home-say").replaceChildren(); go("/is/" + id); return; }
    $("home").classList.add("talking");
    const box = $("home-say");
    if (reply) box.append(say(reply));
    box.querySelectorAll(`.kid[data-job="${id}"]`).forEach((x) => x.remove());   // aynı iş iki kez listelenmez
    const card = el("button", { type: "button", class: "kid", "data-job": id, text: "Açılıyor…", onclick: () => Flow.open(id) });
    box.append(card);
    paintStarted(card);
    loadRail();
    Flow.open(id);
  }
  /* Soldaki "Ara": ayrı bir arama kutusu yok, vekil sohbette sorar. Seçenekler o an var olan durumlardır; dokununca
     o cümle sohbete yazılmış gibi gider. Bir işin içindeyken o işin sohbetinde, değilse ortadaki sohbette. */
  function askJobs() {
    railOpen(false);
    if (isPhone()) { document.body.classList.remove("board-full"); boardSync(); }
    const inJob = !!(current && $("add-input").offsetParent);
    if (!inJob && !$("ask-input").offsetParent) go("/");
    const box = $(inJob ? "thread" : "home-say"), inp = $(inJob ? "add-input" : "ask-input");
    if (!inJob) { $("home").classList.add("talking"); box.dataset.chat = "1"; }
    document.querySelectorAll("[data-find]").forEach((x) => x.remove());
    const send = (t) => { document.querySelectorAll("[data-find]").forEach((x) => x.remove()); inp.value = t; (inJob ? addInfo : ask)(); };
    const live = FIND_SAYS.filter(([cls]) => railJobs.some((j) => jobState(j).cls === cls)).map(([, t]) => t);
    const says = [...(railJobs.length ? [...live, "İşlerim"] : []), ...(archivedCount ? ["Arşivim"] : [])];
    const q = el("div", { class: inJob ? "msg ai" : "bubble sys", "data-find": "1", text: says.length
      ? "Hangi işine bakalım? Seç ya da “yayındaki işlerim” gibi yaz." : "Henüz bir işin yok. Ne yapmak istediğini yaz, birlikte başlayalım." });
    box.append(q);
    if (says.length) box.append(el("div", { class: "chips", "data-find": "1" }, says.map((t) => el("button", { type: "button", class: "chip", text: t, onclick: () => send(t) }))));
    followNow();
    if (!isPhone()) inp.focus({ preventScroll: true });   // telefonda klavye seçenekleri örtmesin
  }
  async function paintStarted(card) {
    try { card.replaceChildren(...kidBody(await api("GET", "/v1/jobs/" + encodeURIComponent(card.dataset.job)))); }
    catch (e) { if (e.status === 404) card.remove(); }   // taslak pencerede silindi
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

  /* Sohbetteki iş bağlantısı pencerede açılır; yeni sekmede açma (Ctrl, orta tuş) çalışmaya devam eder */
  const inWindow = (id) => (ev) => {
    if (Flow.embed || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey) return;
    ev.preventDefault();
    Flow.open(id);
  };

  /* Tek mesajdan çıkan işler: ortada rol rol kısa kartlar, yanda bir bakışta tüm tablo.
     Hassas parçalar rol başına tek rıza kutusunda toplanır (aynı açıklama dört kez yazılmaz). */
  function multiView(m) {
    const wrap = el("div", { class: "multi" });
    const items = m.items || [], pend = m.pending || [];
    const soon = items.filter((i) => i.when);
    if (soon.length) wrap.append(el("div", { class: "soonrow" }, [el("span", { class: "muted small", text: "Yakında:" }),
      ...soon.slice(0, 4).map((i) => el("a", { class: "chip", href: "/is/" + i.intent_id, onclick: inWindow(i.intent_id), text: `${i.title} · ${i.when}` }))]));
    const roles = (m.roles || []).slice();
    const keyed = new Set(roles.map((r) => r.key));
    for (const p of pend) if (!keyed.has(p.role_key)) { roles.push({ key: p.role_key, label: p.role, status: "needs_consent" }); keyed.add(p.role_key); }
    for (const role of roles) {
      const mine = items.filter((i) => i.role === role.key);
      const wait = pend.filter((p) => p.role_key === role.key);
      const head = el("div", { class: "rhead" }, [el("h3", { text: role.label }),
        el("span", { class: "muted small", text: [mine.length ? `${mine.length} iş` : "", wait.length ? `${wait.length} onay bekliyor` : ""].filter(Boolean).join(" · ") })]);
      const card = el("div", { class: "card group mrole" }, [head]);
      if (role.status === "proposed") head.append(roleButtons(role.key, (ok) => { if (!ok) card.classList.add("done"); }));
      if (mine.length) card.append(el("div", { class: "mlinks" }, mine.map((it) => {
        const row = el("div", { class: "mrow" }, [el("a", { class: "plink", href: "/is/" + it.intent_id, onclick: inWindow(it.intent_id) }, [
          el("span", { text: it.title }), it.when ? el("span", { class: "muted small", text: it.when }) : null])]);
        if (it.merged) {
          // İki iş birleşmiş olabilir: tek dokunuşla ikiye ayrılır
          const b = el("button", { type: "button", class: "chip", text: "İkiye ayır", onclick: async () => {
            b.disabled = true;
            try {
              const r = await api("POST", `/v1/jobs/${encodeURIComponent(it.intent_id)}/split`, {});
              row.replaceChildren(...r.items.map((x) => el("a", { class: "plink", href: "/is/" + x.intent_id, onclick: inWindow(x.intent_id) }, [el("span", { text: x.title })])));
              loadRail();
            } catch (e) { b.disabled = false; row.append(say(e.message, "err")); }
          } });
          row.append(b);
        }
        return row;
      })));
      if (wait.length) card.append(consentGroup(wait));
      wrap.append(card);
    }
    return wrap;
  }

  /* Yan panoda genel tablo: canlı ekran parçalarıyla (sayılar + rol sütunları) */
  function multiStage(m) {
    const items = m.items || [], pend = m.pending || [];
    const roles = (m.roles || []).map((r) => ({ title: r.label,
      items: [...items.filter((i) => i.role === r.key).map((i) => i.title),
        ...pend.filter((p) => p.role_key === r.key).map((p) => "Onayını bekliyor · " + p.label)].slice(0, 8) }))
      .filter((c) => c.items.length);
    if (!roles.length) return;
    const s = { layout: "side", stage: { title: `${items.length + pend.length} iş, ${roles.length} rol`,
      sub: "Tek mesajından çıkardım. Bir işe dokununca o iş açılır.", blocks: [
        { type: "stats", items: [{ value: String(items.length), label: "iş açıldı" }, { value: String(roles.length), label: "rol" },
          ...(pend.length ? [{ value: String(pend.length), label: "onayını bekliyor" }] : [])] },
        ...roles.map((c) => ({ type: "checklist", title: `${c.title} · ${c.items.length}`, items: c.items.map((t) => ({ text: t })) })),
      ] } };
    const st = N3Live.stage(s, { say: () => {}, tool: () => {} });
    if (!st) return;
    showStage(s.stage.title, s.stage.title, st, true);
  }

  /* Hassas parçalar: kaydedilmedi, modele gitmedi. Açık rıza verilirse iş olarak kaydedilir (KVKK md.6 ve 9):
     aktarım dayanağı varsa (p.ai) yapay zekâyla, yoksa yerel seçeneklerle ilerler. Rol başına tek kutu. */
  function consentGroup(list) {
    const p0 = list[0];
    const box = el("div", { class: "consent" }, [
      el("b", { text: p0.label + (list.length > 1 ? ` · ${list.length} iş` : "") }),
      el("ul", { class: "clist" }, list.map((p) => el("li", { text: "“" + p.text + "”" }))),
      el("span", { class: "small", text: p0.ai
        ? "Özel nitelikli olabilir; henüz kaydedilmedi. Açık rıza verirsen kaydedilir ve yapay zekâyla işlenir (hizmet yurt dışında olabilir; aktarım KVKK'ya uygun sözleşmeyle). Kimlik ve iletişim bilgin gönderilmez. İstediğin an kapatabilirsin."
        : "Özel nitelikli olabilir; henüz kaydedilmedi. Açık rıza verirsen kaydedilir ve yapay zekâya gönderilmeden seçeneklerle ilerler. İstediğin an kapatabilirsin." }),
    ]);
    const acts = el("div", { class: "actions" });
    acts.append(
      el("button", { type: "button", class: "btn", text: list.length > 1 ? "Hepsine açık rıza ver" : "Açık rıza ver", onclick: async () => {
        for (const b of acts.querySelectorAll("button")) b.disabled = true;
        const done = [];
        try {
          for (const p of list) {
            const r = await api("POST", "/v1/consents", { category: p.category, role: p.role, text: p.text, consent: true });
            done.push(el("a", { class: "plink", href: "/is/" + r.intent_id, onclick: inWindow(r.intent_id) }, [el("span", { text: r.title }),
              el("span", { class: "muted small", text: "rızayla kaydedildi" })]));
          }
          box.replaceChildren(...done);
        } catch (e) { for (const b of acts.querySelectorAll("button")) b.disabled = false; box.append(...done, say(e.message, "err")); }
        openHomeLists(); loadRail();
      } }),
      el("button", { type: "button", class: "btn", text: "Şimdilik geç", onclick: () => {
        box.replaceChildren(el("span", { class: "muted small", text: "Geçildi. Bu bilgiler saklanmadı." }));
      } }),
    );
    box.append(acts);
    return box;
  }

  /* ---------- İş ekranı ---------- */
  let pending = null; // ana ekrandan gelen ilk tur (yanıt + kart)
  /* Kendi ekranı olan işte (sayfa kurulumu, belge, plan, katalog) formda kaydedilmemiş seçim varken sohbete yazılırsa
     ekran baştan çizilmez: yanıt sohbete eklenir, form olduğu gibi kalır. Değer: dokunulan işin kimliği. */
  let nowTouched = null, shownJob = null;
  for (const ev of ["input", "change", "click"]) $("now").addEventListener(ev, () => { nowTouched = current; }, true);
  const ownScreen = (d) => !!d && (d.catalog || d.route === "offer_booking" || d.phase === "doc_draft" || (d.planning && d.phase === "gathering"));
  async function answerInJob(r, wait) {
    if (r.card || nowTouched !== current || !ownScreen(shownJob)) return refresh(r.card ? r : { reply: r.reply, notice: r.notice });
    const out = [r.notice, r.reply].filter(Boolean).map((t) => el("div", { class: "msg ai", text: t }));
    if (out.length) wait.replaceWith(...out); else wait.remove();
  }

  /* "Son pencereyi aç": bu tarayıcıda açılan son iki kaydın kimliği (ad ya da içerik tutulmaz) */
  const seenJobs = () => { try { return JSON.parse(read("n3_son") || "[]").filter((x) => /^[0-9a-f-]{36}$/i.test(x)); } catch (_) { return []; } };
  const lastSeen = (here) => { const id = seenJobs().find((x) => x !== here); return id ? { last: id } : {}; };

  async function openJob(id) {
    store("n3_son", JSON.stringify([id, ...seenJobs().filter((x) => x !== id)].slice(0, 2)));
    show("job");
    delete $("job").dataset.listing;
    current = id;
    afterAct = () => refresh();
    const first = pending && pending.intent_id === id ? pending : null;
    pending = null;
    $("thread").replaceChildren();
    $("jobbar").hidden = true;
    $("now").replaceChildren(working());
    followNow();   // iş her açılışta son adımından başlar
    await refresh(first);
  }

  /* İş kartını sunucudan yeniden çizer; turn verilirse (yanıt + kart) onu gösterir, yoksa bekleyen kartı. */
  async function refresh(turn) {
    const id = current;
    let d, tl;
    try {
      // Sohbet akışı isteğe bağlı: alınamazsa iş yine açılır
      [d, tl] = await Promise.all([api("GET", "/v1/jobs/" + encodeURIComponent(id)),
        api("GET", "/v1/jobs/" + encodeURIComponent(id) + "/timeline").catch(() => null)]);
    } catch (e) {
      if (id !== current) return;
      if (e.status === 404 && await openListing(id)) return;
      $("jobcard").replaceChildren();
      $("jobbar").hidden = true;
      $("thread").replaceChildren();
      $("now").replaceChildren(say(e.status === 404 ? "Bu iş bulunamadı veya kapanmış." : e.message, "err"),
        el("a", { class: "btn", href: "/", text: HOME_LABEL }));
      $("add-form").hidden = true;
      return;
    }
    if (id !== current) return;
    shownJob = d;
    setTitle(d.title);
    setAccent(d.role);
    followJobRole(d);
    paintRail();
    boardReset();
    $("jobcard").replaceChildren();
    paintJobBar(d);
    paintJobCard(d);
    Flow.tell("state", { job: { intent_id: d.intent_id, title: d.title, plan: d.plan, phase: d.phase, status: d.status, quotes: d.quotes,
      listed: d.listed, supply: d.supply, planning: d.planning, undecided: d.undecided, page_renew: d.page_renew, closed: d.closed, result: d.result } });
    // İşin içinde sağ panel İşler listesiyle değil, işin kendisiyle (Bağlam; sonuç gelince Pano) açılır
    if (boardTab === "jobs") { setTab("info"); boardSync(); }
    const card = (turn && turn.card) || d.card;
    paintThread((tl && tl.items) || [], d, card, turn);
    if (d.closed) {   // sonuçlanmış iş: salt okunur; yazma, kart ve canlı ekran yok
      $("add-form").hidden = true;
      $("now").replaceChildren(closedCard(d));
      return;
    }
    // Belge formu (065): modelin canlı ekranı ("hazırladım, onaylıyor musun?") formla yarışmasın
    // Açık her işte vekile yazılır: sayfa kurulumu, belge, plan ve katalog dahil
    $("add-form").hidden = false;
    $("add-input").placeholder = d.phase === "collect" && !isPhone() ? "Vekiline yaz: bir şey ekle ya da düzelt…" : "Vekiline yaz…";
    nowTouched = null;
    if (d.catalog) {   // tedarikçi kataloğu (116): kartı yoktur, kendi ekranı açılır (supplyOwner)
      afterAct = () => supplyOwner(d);
      return supplyOwner(d);
    }
    if (d.route !== "offer_booking" && !["doc_draft", "steps"].includes(d.phase)) liveScreen(d);
    const now = $("now");
    now.replaceChildren();
    if (d.route === "offer_booking") {
      now.append(working("Sayfanı hazırlıyorum…"));
      const keep = [...now.childNodes].slice(0, -1);
      await bookingOwner(d);
      if (id === current && keep.length) now.prepend(...keep);
      return;
    }
    if (d.suggest_offer_booking) now.append(convertBanner(d));
    if (!card && (d.card_stale || (d.phase === "collect" && !(turn && turn.reply)))) {
      // Çok işli mesajdan doğan iş ya da süresi dolmuş / yedek kart: soruyu şimdi (yeniden) hazırla
      now.append(working(d.card_stale ? "Soruyu güncelliyorum…" : "İlk soruyu hazırlıyorum…"));
      try {
        const r = await api("POST", "/v1/jobs/" + encodeURIComponent(id) + "/next", {});
        if (id === current) return refresh(r);
      } catch (e) { now.replaceChildren(say(e.message, "err")); }
      return;
    }
    const goods = turn && turn.card && turn.screen ? renderBlocks(turn.screen.blocks, { x: {}, tid: id }) : null;   // satıştaki ürünler (Almak seçildi)
    if (card) {
      if (goods) now.append(...goods);
      now.append(render(card, { onAction }));
      if (goods) {      // sona kaymaz: söylediği ve ürünler görünür, soru onların altında durur
        pinned = false;
        ([...$("thread").querySelectorAll(".msg.ai, .bubble.sys")].pop() || goods[0]).scrollIntoView({ block: "start" });
      }
    } else if (d.phase === "fulfil" && d.match) {
      // Eşleşme sonrası adımlar (035): sıradaki adım, kimin onayı bekleniyor, ustaya bağlantı
      now.append(matchPanel(d, turn && turn.link ? turn : null));
      now.append(roomsCard(d));
      startPoll(d);
    } else if (d.phase === "steps") {
      stepsCard(d, now);
    } else if (d.phase === "doc_draft") {
      try { now.append(docDraft(await api("GET", `/v1/jobs/${encodeURIComponent(id)}/document-draft`))); }
      catch (e) { now.append(say(e.message, "err")); }
    } else if (d.planning && d.phase === "gathering") {
      now.append(await planGather(d));
    } else if (d.phase === "awaiting_quotes") {
      now.append(traceLine(d.quotes ? (d.quotes > 1 ? `${d.quotes} teklif geldi; birini öneriyorum` : "Bir teklif geldi") : d.bid_over ? d.status : "Teklifleri bekliyorum; gelince burada öneririm", true));
      if (d.links) now.append(roomsCard(d));
      if (d.quotes) {
        // Vekil önerir, kullanıcı onaylar: öneri sohbetin içinde, tablo "Hepsini göster" altında
        const slot = el("div", {}, [working("Teklifleri tartıyorum…")]);
        now.append(slot);
        api("GET", `/v1/intents/${encodeURIComponent(id)}/quotes`).then((r) => {
          if (id !== current) return;
          const ok = (r.card.components || []).some((c) => c.type === "comparison");
          slot.replaceChildren(ok ? render(r.card, { onAction: closeWith, escapes: false }) : el("span"));
        }).catch((e) => slot.replaceChildren(say(e.message, "err")));
      }
      if (!$("lv-slot") || !$("lv-slot").dataset.live)
        showStage(d.quotes ? `${d.quotes} teklif geldi` : d.bid_over ? "Sıradaki teklif" : "Teklifleri bekliyorum", d.quotes ? `${d.quotes} teklif geldi · bakmak için dokun` : d.bid_over ? d.status : "Gerisini ben takip ediyorum", trackPanel(d));
      startPoll(d);
    }
    if (d.phase === "pick_providers" || d.phase === "awaiting_quotes") loadMatch(d);
    else if (card && !goods && (d.phase === "collect" || d.phase === "confirm"))
      now.append(findsSlot(id, (card.components || []).some((c) => c.type === "location")));
    if (wantEdit(id) && d.editable) openEdit(id);
  }

  /* ---------- Yayındaki kayıt (paylaşılan /is/<id> bağlantısı) ---------- */
  /* İlk kez gelen (oturumu yok): uygulama kabuğu olmadan yalnız sayfa açılır; bakmak ve seçmek için onay istenmez */
  async function openVisit(id) {
    document.body.classList.add("on-visit");
    show("job");
    current = id;
    $("jobbar").hidden = true;
    $("add-form").hidden = true;
    if (!await openListing(id) && id === current) showNotice();
  }

  /* Sayfadaki düğme: ilgili forma götürür; kalemin yanındaki düğmeyse o kalemi seçer */
  function callTo(btn, to, name) {
    const page = btn.closest(".pvw-page") || $("job");
    const t = page.querySelector(`[data-block="${to}"]`);
    if (!t) return;
    if (t.pick) t.pick(name || null);
    t.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  }

  /* Randevulu sayfada en yakın boş saat (gerçek müsaitlikten; yoksa satır görünmez) */
  async function nextFree(x) {
    const s = ((x.booking || {}).services || [])[0];
    if (!s) return null;
    const r = await api("GET", `/v1/listings/${encodeURIComponent(x.listing_id)}/slots?services=${encodeURIComponent(s.name)}`);
    const t = r.slots.find((z) => z.free), dd = r.days.find((z) => z.date === r.date);
    return t && dd ? `${dd.label} ${t.time}` : null;
  }

  /* Kaydın sayfasında da sohbet: ana ekrandaki kutunun kendisi sayfanın altına gelir, vekil bakılan kaydı bilir. */
  function seatRecord() {
    if (!$("home").classList.contains("talking")) {
      $("home-say").replaceChildren();
      delete $("home-say").dataset.chat; delete $("home-say").dataset.turns;
    }
    $("panel-ask").hidden = false;
    $("panel-ask").append($("home-say"), $("ask-form"));
    document.body.classList.add("on-kayit");
    pinned = false;      // sayfa başından okunur
    talkFace();
  }
  const onRecord = () => document.body.classList.contains("on-kayit") && !$("job").hidden;
  /* Vekilin açtığı bölüm: gizliyse açılır, sayfa oraya iner */
  function openPart(to) {
    const t = $("now").querySelector(`[data-block="${to}"]`);
    if (!t) return;
    t.hidden = false;
    if (to === "message" && !t.querySelector(".iform") && t.querySelector("button")) t.querySelector("button").click();
    pinned = false;
    t.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  }

  async function openListing(id) {
    let x;
    try { x = (await api("GET", "/v1/listings/" + encodeURIComponent(id))).listing; } catch (_) { return false; }
    if (id !== current) return true;
    const ssr = $("ssr");   // sunucunun düz HTML hali: etkileşimli sayfa kurulunca gerekmez
    if (ssr) ssr.remove();
    // Sahibi kendi sayfasını ve ilanını herkesin gördüğü gibi görür (yönetim bağlantısı sayfanın başında)
    Flow.tell("state", { job: { intent_id: id, title: x.title, plan: [], listed: true, supply: true, phase: "awaiting_quotes" } });
    // Sayfa sohbet değildir: başından açılır, en alta kaymaz; telefonda boş pano şeridi görünmez
    $("job").dataset.listing = "1";
    boardReset();
    $("add-form").hidden = true;
    $("jobbar").hidden = true;
    $("thread").replaceChildren();
    // Sayfayı sunucu kurar (hangi bloklar, hangi sırayla); burada yalnız çizilir.
    const talep = new URLSearchParams(location.search).get("talep");
    const ctx = { x, tid: /^[0-9a-fA-F-]{36}$/.test(talep || "") ? talep : null };
    const scr = x.screen || { head: [], blocks: [] };
    $("jobcard").replaceChildren(...renderBlocks(scr.head, ctx));
    $("now").replaceChildren(...renderBlocks(scr.blocks, ctx), ...(x.own_intent_id ? [] : [reportBox("listing", x.listing_id || id)]));
    seatRecord();
    window.scrollTo({ top: 0, behavior: "instant" });   // yüklenirken başlayan kaydırma da durur
    // Bir asistan (A2A) buraya yönlendirdiyse: istek gönderilmedi, kullanıcı kendisi kontrol edip gönderir.
    // Adresten gelen metin gösterilmez (yalnız sabit uyarı), yalnız ilgili bölüme gidilir.
    const ajan = new URLSearchParams(location.search).get("ajan");
    if (ajan && /^(booking|order|rental|quote)$/.test(ajan)) {
      $("now").prepend(el("div", { class: "card group hot" }, [el("span", { class: "small",
        text: "Bir asistan seni bu sayfaya yönlendirdi. İstek henüz gönderilmedi: bilgileri kontrol et ve istersen kendin gönder." })]));
      const target = $("now").querySelector({ booking: "[data-block=booking]", order: "[data-block=order]",
        rental: "[data-block=rental]", quote: "[data-block=message]" }[ajan]);
      if (target) target.scrollIntoView({ block: "start" });
    }
    return true;
  }

  /* Şikayet: herkese açık sayfa ya da yorum. Nedeni işaretle, istersen kısa not; yönetim inceler. */
  const REPORT_REASONS = [["misleading", "Yanıltıcı bilgi"], ["fake", "Sahte / gerçek değil"], ["inappropriate", "Uygunsuz içerik"],
    ["fraud", "Dolandırıcılık şüphesi"], ["other", "Diğer"]];
  function reportBox(kind, targetId) {
    const box = el("div", { class: "report" });
    const open = el("button", { type: "button", class: "linkish muted small", text: kind === "review" ? "Yorumu şikayet et" : "Bu sayfayı şikayet et", onclick: () => {
      const why = chips(REPORT_REASONS.map(([id, label]) => ({ id, label })), false, null, null);
      const note = el("input", { type: "text", maxlength: 300, placeholder: "Kısa not (isteğe bağlı)", "aria-label": "Not" });
      const msg = el("div");
      const send = el("button", { type: "button", class: "btn", text: "Gönder", onclick: async () => {
        msg.replaceChildren();
        if (!why.get()) return msg.append(say("Bir neden seç.", "err"));
        send.disabled = true;
        try {
          await api("POST", "/v1/reports", { target_kind: kind, target_id: targetId, reason: why.get(), ...(note.value.trim() ? { note: note.value.trim() } : {}) });
          box.replaceChildren(say("Teşekkürler. Yönetim inceleyecek; kimin şikayet ettiği sayfa sahibine gösterilmez."));
        } catch (e) { send.disabled = false; msg.append(say(e.message, "err")); }
      } });
      box.replaceChildren(el("div", { class: "card group" }, [el("b", { class: "small", text: "Neden şikayet ediyorsun?" }), why.node, note,
        el("div", { class: "actions" }, [send]), msg]));
    } });
    box.append(open);
    return box;
  }

  /* Yönetimin kaldırdığı sayfa: gerekçe ve itiraz */
  function moderationCard(m) {
    const box = el("div", { class: "card group warn" }, [el("h3", { text: "Sayfan yayından kaldırıldı" }),
      el("p", { class: "small", text: "Gerekçe: " + (m.reason || "-") })]);
    if (m.appeal_open) { box.append(el("p", { class: "muted small", text: "İtirazın inceleniyor. Karar verilince burada görürsün." })); return box; }
    const note = el("textarea", { maxlength: 300, rows: 2, placeholder: "Ne değiştirdin, neden yeniden açılmalı?", "aria-label": "İtiraz" });
    const msg = el("div");
    const send = el("button", { type: "button", class: "btn primary", text: "İtiraz et", onclick: async () => {
      msg.replaceChildren();
      if (note.value.trim().length < 3) return msg.append(say("Kısaca açıkla.", "err"));
      send.disabled = true;
      try { await api("POST", "/v1/reports", { target_kind: "listing", target_id: m.listing_id, reason: "appeal", note: note.value.trim() }); refresh(); }
      catch (e) { send.disabled = false; msg.append(say(e.message, "err")); }
    } });
    box.append(el("p", { class: "muted small", text: "Sayfanı düzeltip itiraz edebilirsin; başka bir yönetici inceler." }), note, el("div", { class: "actions" }, [send]), msg);
    return box;
  }

  /* ---------- Müşteri defteri: randevu ve siparişlerden kendiliğinden; not, etiket, takip yalnız işletmenin ---------- */
  const dShort = (iso) => new Date(iso).toLocaleDateString("tr-TR", { day: "numeric", month: "short" });
  function customerRow(c) {
    const sub = [c.total + " iş", c.last_at ? "son: " + dShort(c.last_at) : null, c.next_at ? "sıradaki: " + dShort(c.next_at) : null,
      c.spent_try ? TL.format(c.spent_try) + " TL" : null].filter(Boolean).join(" · ");
    return el("a", { class: "bk-sum cust", href: "/musteriler/" + c.id }, [el("span", { class: "rhead" }, [
      el("b", { text: c.name }), el("span", { class: "muted small", text: sub }),
      c.note ? el("span", { class: "small", text: "“" + c.note + "”" }) : null].filter(Boolean)),
      el("span", { class: "chips" }, [...(c.due ? [el("span", { class: "tag unverified", text: "Ara" })] : []),
        ...[...c.badges, ...c.tags].slice(0, 3).map((t) => el("span", { class: "tag", text: t }))])]);
  }
  BLOCKS_EXTRA.customers = (b) => section(b.title || "Müşterilerin", [...b.data.map(customerRow),
    el("a", { class: "btn", href: "/musteriler", text: "Müşteri defteri" })]);

  async function openCustomers() {
    const list = el("div", { class: "bk-sums" });
    const q = el("input", { type: "search", maxlength: 40, placeholder: "Ad, etiket ya da numara", "aria-label": "Ara" });
    let only = false;
    const dueBtn = el("button", { type: "button", class: "chip", text: "Bugün aranacaklar", onclick: () => { only = !only; dueBtn.classList.toggle("on", only); load(); } });
    let t;
    q.addEventListener("input", () => { clearTimeout(t); t = setTimeout(load, 250); });
    async function load() {
      let v;
      try { v = await api("GET", "/v1/customers?" + new URLSearchParams({ ...(q.value.trim() ? { q: q.value.trim() } : {}), ...(only ? { due: "true" } : {}) })); }
      catch (e) { list.replaceChildren(say(e.message, "err")); return; }
      list.replaceChildren(...(v.customers.length ? v.customers.map(customerRow)
        : [el("p", { class: "muted small", text: q.value || only ? "Uyan müşteri yok." : "Defterin boş. Randevu, kiralama ve siparişlerle kendiliğinden dolar." })]));
    }
    $("panel").replaceChildren(el("div", { class: "phead" }, [el("h1", { text: "Müşteri defteri" })]),
      el("p", { class: "muted small", text: "Müşterinin sana bıraktığı ad ve numaradan oluşur; yalnız sen görürsün. Toplu mesaj gönderilmez." }),
      el("div", { class: "row" }, [q, dueBtn]), list);
    load();
  }

  async function openCustomer(id) {
    let c;
    try { c = await api("GET", "/v1/customers/" + encodeURIComponent(id)); }
    catch (e) { $("panel").replaceChildren(el("div", { class: "card" }, [say(e.message, "err"), el("a", { class: "btn", href: "/musteriler", text: "Müşteri defteri" })])); return; }
    const acts = [];
    if (typeof c.phone === "string" && /^\+905\d{9}$/.test(c.phone)) {
      acts.push(el("a", { class: "btn", href: "tel:" + c.phone, text: "Ara" }),
        el("a", { class: "btn wa", target: "_blank", rel: "noopener noreferrer", href: "https://wa.me/" + c.phone.slice(1), text: "WhatsApp" }));
    }
    const note = el("textarea", { maxlength: 500, rows: 3, placeholder: "Not (yalnız sen görürsün): tercihleri, dikkat edilecekler…", "aria-label": "Not" });
    note.value = c.note || "";
    const tags = new Set(c.tags || []);
    const tagBox = el("div", { class: "chips" });
    const paintTags = () => tagBox.replaceChildren(...[...new Set([...(c.tag_suggestions || []), ...tags])].map((x) => el("button", { type: "button",
      class: "chip" + (tags.has(x) ? " on" : ""), text: x, onclick: () => { if (tags.has(x)) tags.delete(x); else if (tags.size < 10) tags.add(x); paintTags(); } })));
    paintTags();
    const newTag = el("input", { type: "text", maxlength: 24, placeholder: "Başka etiket", "aria-label": "Etiket" });
    const addTag = el("button", { type: "button", class: "chip", text: "+ Ekle", onclick: () => { const x = newTag.value.trim(); if (x && tags.size < 10) { tags.add(x); newTag.value = ""; paintTags(); } } });
    const FU = [{ id: "none", label: "Takip yok" }, { id: "0", label: "Bugün" }, ...(c.follow_days || [1, 7, 30, 90]).map((d) => ({ id: String(d), label: d === 1 ? "Yarın" : d + " gün sonra" }))];
    const fu = chips(FU, false, c.follow_up ? "keep" : "none", null);
    const msg = el("div");
    const save = el("button", { type: "button", class: "btn primary", text: "Kaydet", onclick: async () => {
      save.disabled = true; msg.replaceChildren();
      const sel = fu.get();
      const keepDays = c.follow_up ? Math.max(0, Math.round((new Date(c.follow_up) - new Date(new Date().toDateString())) / 864e5)) : null;
      const days = sel === "none" || sel === null ? (sel === null && c.follow_up ? keepDays : null) : Number(sel);
      try { await api("PUT", "/v1/customers/" + encodeURIComponent(id), { note: note.value.trim() || null, tags: [...tags], follow_up_days: days }); openCustomer(id); }
      catch (e) { save.disabled = false; msg.append(say(e.message, "err")); }
    } });
    const forget = el("button", { type: "button", class: "chip esc", text: "Defterden çıkar", onclick: async () => {
      if (forget.dataset.sure !== "1") { forget.dataset.sure = "1"; forget.textContent = "Emin misin? Not ve etiketler silinir"; return; }
      forget.disabled = true;
      try { await api("DELETE", "/v1/customers/" + encodeURIComponent(id)); go("/musteriler"); } catch (e) { forget.disabled = false; msg.append(say(e.message, "err")); }
    } });
    const stat = [c.total + " iş", c.done + " tamamlandı", c.spent_try ? TL.format(c.spent_try) + " TL (yazdığın fiyatlarla)" : null].filter(Boolean).join(" · ");
    $("panel").replaceChildren(...[
      el("div", { class: "phead" }, [el("h1", { text: c.name }), ...[...c.badges].map((b) => el("span", { class: "tag shared", text: b }))]),
      el("p", { class: "small", text: stat + (c.follow_up ? " · takip: " + dShort(c.follow_up) : "") }),
      acts.length ? el("div", { class: "actions" }, acts) : null,
      section("Not ve etiketler", [note, tagBox, el("div", { class: "row add-svc" }, [newTag, addTag]),
        el("span", { class: "help", text: c.follow_up ? "Takip (şu an " + dShort(c.follow_up) + "; seçmezsen aynı kalır)" : "Takip: ne zaman aransın?" }), fu.node,
        el("div", { class: "actions" }, [save]), msg]),
      section("Geçmiş", c.history.map((h) => el("div", { class: "bk-sum" }, [el("span", { class: "rhead" }, [
        el("b", { text: dShort(h.at) + " · " + (h.what || "") }),
        el("span", { class: "muted small", text: { booking: "Randevu", rental: "Kiralama", order: "Sipariş" }[h.kind] + " · " + h.status + (h.amount_try != null ? " · " + TL.format(h.amount_try) + " TL" : "") })])]))),
      el("div", { class: "actions" }, [el("a", { class: "btn", href: "/musteriler", text: "Tüm müşteriler" }), forget]),
    ].filter(Boolean));
  }

  /* ---------- İzin ve çalışma planı: plan sayfanın randevu ayarından; izin ve kapalı gün o günleri müşteriye kapatır ---------- */
  function weekTable(w) {
    if (!w || !(w.rows || []).length) return el("p", { class: "muted small", text: "Plan yok." });
    return el("div", { class: "wk-wrap" }, [el("table", { class: "wk" }, [
      el("thead", {}, [el("tr", {}, [el("th", { text: "" }), ...w.days.map((d) => el("th", { text: d.label }))])]),
      el("tbody", {}, w.rows.map((r) => el("tr", {}, [el("th", { text: r.name }),
        ...r.cells.map((c) => el("td", { class: "wk-" + c.state, title: c.bookings ? c.bookings + " randevu" : "" }, [
          el("span", { text: c.text }), c.bookings ? el("span", { class: "wk-n", text: c.bookings + " r." }) : null].filter(Boolean)))]))),
    ])]);
  }

  function leaveRow(x, opt = {}) {
    const msg = el("span");
    const btns = [];
    const act = (label, cls, fn) => { const b = el("button", { type: "button", class: "chip" + (cls ? " " + cls : ""), text: label, onclick: async () => {
      b.disabled = true; msg.replaceChildren();
      try { const r = await fn(); if (r && r.conflicts) alert0(msg, r.conflicts); else opt.done && opt.done(); }
      catch (e) { b.disabled = false; msg.replaceChildren(say(e.message, "err")); }
    } }); btns.push(b); };
    const alert0 = (m, n) => { m.replaceChildren(say(`Onaylandı. O günlerde ${n} randevu var; müşterilerle sen konuş.`, "")); setTimeout(() => opt.done && opt.done(), 2500); };
    if (x.status === "requested" && opt.decide) {
      act("Onayla", "on", () => api("POST", opt.decide(x.id), { accept: true }));
      act("Reddet", "esc", () => api("POST", opt.decide(x.id), { accept: false }));
    }
    if (x.can_cancel && opt.cancel !== false) act(x.status === "requested" ? "Geri çek" : "İptal et", "esc", () => api("DELETE", "/v1/leaves/" + encodeURIComponent(x.id)));
    return el("div", { class: "lv" + (x.status === "requested" ? " hot" : "") }, [
      el("b", { text: `${x.who} · ${x.label}` }),
      el("span", { class: "muted small", text: [x.kind_label, x.days > 1 ? x.days + " gün" : null, x.status_label].filter(Boolean).join(" · ") }),
      btns.length ? el("div", { class: "chips" }, btns) : null, msg].filter(Boolean));
  }

  // Gün seçimi: önümüzdeki 21 gün (yazmadan seçilir)
  function dayChoices(todayIso) {
    const t0 = new Date(todayIso + "T12:00:00");
    const DN = ["Paz", "Pzt", "Sal", "Çar", "Per", "Cum", "Cmt"];
    return Array.from({ length: 21 }, (_, i) => {
      const d = new Date(t0); d.setDate(t0.getDate() + i);
      const iso = d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
      return { id: iso, label: i === 0 ? "Bugün" : i === 1 ? "Yarın" : DN[d.getDay()] + " " + d.getDate() };
    });
  }

  // İzin kartı: (sahip: kim) → hangi gün → kaç gün → tür
  function leaveForm({ who, kinds, dayN, today, submit, title, button }) {
    const whoC = who ? chips(who, false, null, null, () => paintKind()) : null;
    const start = chips(dayChoices(today), false, null, null);
    const days = chips((dayN || [1, 2, 3, 5, 7, 14]).map((n) => ({ id: String(n), label: n + " gün" })), false, "1", null);
    const kindBox = el("div");
    let kind = null;
    const paintKind = () => {
      const closed = whoC && whoC.get() === "__closed";
      kind = closed ? null : chips(kinds, false, "annual", null);
      kindBox.replaceChildren(...(kind ? [el("span", { class: "help", text: "Tür (sebep yazılmaz)" }), kind.node] : []));
    };
    paintKind();
    const msg = el("div");
    const go_ = el("button", { type: "button", class: "btn primary", text: button || "Kaydet", onclick: async () => {
      msg.replaceChildren();
      if (whoC && !whoC.get()) return msg.append(say("Kim izinli? Seç.", "err"));
      if (!start.get()) return msg.append(say("Hangi gün başlıyor? Seç.", "err"));
      go_.disabled = true;
      try {
        const r = await submit({ who: whoC ? whoC.get() : null, start: start.get(), days: Number(days.get() || 1), kind: kind ? kind.get() || "annual" : "closed" });
        msg.append(say(r.text, ""));
        setTimeout(r.then || (() => {}), r.wait || 1200);
      } catch (e) { go_.disabled = false; msg.append(say(e.message, "err")); }
    } });
    return sec(title || "İzin ekle", null, [
      ...(whoC ? [el("span", { class: "help", text: "Kim?" }), whoC.node] : []),
      el("span", { class: "help", text: "Hangi gün başlıyor?" }), start.node,
      el("span", { class: "help", text: "Kaç gün?" }), days.node, kindBox,
      el("div", { class: "actions" }, [go_]), msg]);
  }

  async function openLeaves() {
    let v;
    try { v = await api("GET", "/v1/leaves"); }
    catch (e) { $("panel").replaceChildren(el("div", { class: "card" }, [say(e.message, "err")])); return; }
    const parts = [el("div", { class: "phead" }, [el("h1", { text: "İzin ve çalışma planı" }),
      v.pending ? el("span", { class: "tag unverified", text: v.pending + " istek bekliyor" }) : null].filter(Boolean)),
      el("p", { class: "muted small", text: "Plan, sayfandaki çalışma günleri ve saatlerinden gelir. İzinli günde müşteri o kişiyi, kapalı günde işletmeni seçemez. Var olan randevular kendiliğinden iptal edilmez." })];
    if (!v.pages.length) parts.push(el("div", { class: "card" }, [el("p", { class: "small", text: "Plan için randevu alan bir sayfan yayında olmalı." }), el("a", { class: "btn", href: "/", text: "Sayfa kur" })]));
    for (const p of v.pages) {
      const who = [...p.resources.map((r) => ({ id: r.key, label: r.name })), { id: "__closed", label: "Bütün işletme (kapalı)" }];
      parts.push(section(v.pages.length > 1 ? p.name : "Bu hafta", [weekTable(p.week)]),
        section("İzinler", p.leaves.length ? p.leaves.map((x) => leaveRow(x, { decide: (id) => `/v1/leaves/${encodeURIComponent(id)}/decide`, done: openLeaves }))
          : [el("p", { class: "muted small", text: "Bekleyen ya da yaklaşan izin yok." })]),
        el("div", { class: "card" }, [leaveForm({ who, kinds: v.kinds, dayN: v.day_choices, today: v.today, title: "İzin ya da kapalı gün ekle", button: "Ekle",
          submit: async (f) => {
            const r = await api("POST", "/v1/leaves", { listing_id: p.listing_id, resource_key: f.who === "__closed" ? null : f.who, start: f.start, days: f.days, kind: f.kind });
            return { text: `${r.label} kapandı.` + (r.conflicts ? ` O günlerde ${r.conflicts} randevu var; müşterilerle sen konuş.` : ""), then: openLeaves, wait: r.conflicts ? 3500 : 900 };
          } })]));
    }
    $("panel").replaceChildren(...parts);
  }

  // Üye ekranındaki izin bölümü
  function memberLeaves(id, L) {
    const kids = [];
    if (L.week) kids.push(weekTable(L.week));
    kids.push(...(L.items.length ? L.items.map((x) => leaveRow(x, { decide: L.can_decide ? (lid) => `/v1/memberships/${encodeURIComponent(id)}/leaves/${encodeURIComponent(lid)}/decide` : null,
      cancel: true, done: () => openMembership(id) })) : [el("p", { class: "muted small", text: "Yaklaşan izin yok." })]));
    if (L.can_request) kids.push(leaveForm({ kinds: L.kinds, dayN: L.day_choices, today: L.today, title: "İzin iste", button: "İste",
      submit: async (f) => { const r = await api("POST", `/v1/memberships/${encodeURIComponent(id)}/leaves`, { start: f.start, days: f.days, kind: f.kind });
        return { text: `${r.label} için isteğin gönderildi. Onaylanınca o günler müşteriye kapanır.`, then: () => openMembership(id) }; } }));
    return section(L.can_request && !L.can_decide ? "İzinlerim" : "İzinler ve plan", kids);
  }
  Object.assign(BLOCKS_EXTRA, {
    work_week: (b) => section(b.title || "Bu hafta", [weekTable(b.data)]),
    leaves: (b) => section(b.title || "İzinler", [...b.data.map((x) => leaveRow(x, { decide: (id) => `/v1/leaves/${encodeURIComponent(id)}/decide`, done: () => go("/izinler") })),
      el("a", { class: "btn", href: "/izinler", text: "İzin ve çalışma planı" })]),
  });

  /* ---------- Stok ve tedarik: stok sayfanın sipariş ayarında; her değişiklik bir hareket (yalnız eklenir) ---------- */
  function stockLine(i) {
    return i.stock == null ? "Sınırsız (stok tutulmuyor)"
      : `Stok ${i.stock}` + (i.available != null && i.available !== i.stock ? ` · alınabilir ${i.available}` : "") +
        (i.min_stock != null ? ` · sınır ${i.min_stock}` : "") + (i.supplier ? ` · ${i.supplier}` : "");
  }
  function supplierMsg(business, items) {
    return [`Merhaba, ${business} için sipariş vermek istiyorum:`, ...items.map((i) => `- ${i.name}: ... adet (elimde ${i.available != null ? i.available : i.stock} kaldı)`), "Teşekkürler."].join("\n");
  }
  BLOCKS_EXTRA.stock_levels = (b) => section(b.title || "Stok", [...b.data.map((i) => el("div", { class: "lv" + (i.low ? " hot" : "") }, [
    el("b", { text: i.name }), el("span", { class: "muted small", text: stockLine(i) })])),
    el("a", { class: "btn", href: "/stok", text: "Stok ve depolar" })]);

  async function openStock() {
    let v;
    try { v = await api("GET", "/v1/stock"); }
    catch (e) { $("panel").replaceChildren(el("div", { class: "card" }, [say(e.message, "err")])); return; }
    const sups = v.suppliers || [];
    const depots = v.depots || [];
    const parts = [el("div", { class: "phead" }, [el("h1", { text: "Stok ve depolar" }),
      v.low ? el("span", { class: "tag unverified", text: v.low + " kalem az kaldı" }) : null,
      v.in_transit ? el("span", { class: "tag", text: v.in_transit + " transfer yolda" }) : null].filter(Boolean)),
      el("p", { class: "muted small", text: "Müşteri, sayfandaki adede göre sipariş bırakır; depolar müşteriye görünmez. Onaylanan sipariş stoktan düşer; her değişiklik aşağıdaki deftere yazılır, silinmez." })];
    if (!v.pages.length && !depots.length) parts.push(el("div", { class: "card" }, [el("p", { class: "small", text: "Stok için sipariş alan bir sayfan yayında olmalı ya da bir depo ekle." }), el("a", { class: "btn", href: "/", text: "Sayfa kur" })]));
    // Yerler: sayfalar (merkez, şube) ve depolar. Kalem × yer tablosu, transferler, transfer başlat.
    const places = [...v.pages.slice().reverse().map((p) => ({ id: p.listing_id, depot: false, name: p.name, items: p.items, moves: p.moves })),
      ...depots.map((d) => ({ id: d.id, depot: true, name: d.name, items: d.items, moves: d.moves }))];
    if (places.length > 1) parts.push(placesGrid(places));
    const tr = transfersCard(v.transfers || []);
    if (tr) parts.push(tr);
    if (places.length > 1) parts.push(transferForm(places));
    for (const p of v.pages) {
      const lc = lowCard(p.name, p.items, sups);
      if (lc) parts.push(lc);
      parts.push(section(v.pages.length > 1 ? p.name : "Kalemler", p.items.map((i) => stockItem(p, i, sups))));
      if (p.moves.length) parts.push(section("Hareketler", p.moves.map((m) => el("div", { class: "lv" }, [
        el("b", { text: `${m.item} · ${m.delta > 0 ? "+" : ""}${m.delta}` }),
        el("span", { class: "muted small", text: [new Date(m.at).toLocaleString("tr-TR", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }),
          m.kind_label, m.supplier, m.unit_cost_try != null ? "birim " + TL.format(m.unit_cost_try) + " TL" : null,
          m.stock_after != null ? "kalan " + m.stock_after : null].filter(Boolean).join(" · ") })]))));
    }
    for (const d of depots) {
      const place = { id: d.id, depot: true, name: d.name };
      const lc = lowCard(d.name, d.items, sups);
      if (lc) parts.push(lc);
      parts.push(section("Depo · " + d.name, [...d.items.map((i) => stockItem(place, i, sups)), depotAdd(place, d)]));
      if (d.moves.length) parts.push(section("Hareketler · " + d.name, d.moves.map(moveRow)));
    }
    parts.push(depotNew(depots.length));
    parts.push(suppliersCard(sups));
    $("panel").replaceChildren(...parts);
  }
  /* ---------- Kampanyalar (063): sayfadaki fiyatlara süreli indirim. Fiyat işletmenin beyanı; model önermez.
     Müşteri istek bıraktığında kampanya fiyatı veride uygulanır; sonra değişen kampanya verilen fiyatı değiştirmez. */
  async function openPromos(focus) {
    let v;
    try { v = await api("GET", "/v1/promos"); }
    catch (e) { $("panel").replaceChildren(el("div", { class: "card" }, [say(e.message, "err")])); return; }
    const parts = [el("div", { class: "phead" }, [el("h1", { text: "Kampanyalar" }),
      v.live ? el("span", { class: "tag", text: v.live + " kampanya yayında" }) : null].filter(Boolean)),
      el("p", { class: "muted small", text: "Sayfandaki fiyatlara süreli indirim koy. Müşteri sayfanda eski ve yeni fiyatı birlikte görür; sipariş ve randevular kampanya fiyatıyla gelir, gelir-gider defterine de öyle yazılır." }),
      el("p", { class: "muted small" }, ["Sayfanı işine uyan kişilere göstermek için: ", el("a", { href: "/one-cikar", text: "Öne çıkar (Sponsorlu yer)" })])];
    if (!v.pages.length) {
      parts.push(el("div", { class: "card" }, [el("p", { class: "small", text: "Kampanya için fiyatlı kalemi olan bir sayfan yayında olmalı." }), el("a", { class: "btn", href: "/", text: "Sayfa kur" })]));
      $("panel").replaceChildren(...parts); return;
    }
    parts.push(promoForm(v));
    const groups = [["live", "Yayında"], ["soon", "Başlayacak"], ["paused", "Duraklatılan"], ["ended", "Bitenler"]];
    for (const [st, title] of groups) {
      const xs = v.promos.filter((p) => p.state === st);
      if (xs.length) parts.push(section(title, xs.map((p) => promoCard(p, v.pages.length > 1))));
    }
    $("panel").replaceChildren(...parts);
    if (focus) { const n = document.getElementById("promo-" + focus); n && n.scrollIntoView({ block: "center" }); }
  }
  /* ---------- Öne çıkar (066): yayındaki kaydın için gün başına sponsorlu yer. Gün fiyatı finans
     yöneticilerinin açtığı kuraldan gelir (model ve kod tutar bilmez); kayıt yalnız konusu uyan kişilere, önerilerin
     başında "Sponsorlu" etiketiyle görünür, diğer önerilerin yerini almaz. ---------- */
  const tlk = (k) => new Intl.NumberFormat("tr-TR", { minimumFractionDigits: k % 100 ? 2 : 0, maximumFractionDigits: 2 }).format(k / 100) + " TL";
  async function openSponsor() {
    let v;
    try { v = await api("GET", "/v1/sponsored"); }
    catch (e) { $("panel").replaceChildren(el("div", { class: "card" }, [say(e.message, "err")])); return; }
    const live = (v.items || []).filter((x) => x.state === "live").length;
    const parts = [el("div", { class: "phead" }, [el("h1", { text: "Öne çıkar" }),
      live ? el("span", { class: "tag", text: live + " sponsorlu yer yayında" }) : null].filter(Boolean)),
      el("p", { class: "muted small", text: "Yayındaki kaydın, işine konu olarak uyan kişilerin öneri alanında “Sponsorlu” etiketiyle görünür. Diğer önerilerin yerini almaz; kişi etiketi ve nedenini görür. Kendi kaydın sana gösterilmez." })];
    // Süren ve başlayacak sponsorluklar formun üstünde (sonuç önce), bitenler altta
    const card = (x) => el("div", { class: "card promo" + (x.state === "live" ? " live" : "") }, [
      el("div", { class: "promo-head" }, [el("b", { text: x.name }), el("span", { class: "tag" + (x.state === "live" ? "" : " unverified"), text: x.state_label })]),
      el("p", { class: "small", text: `${x.starts_on} – ${x.ends_on} · ${x.days} gün · ${x.paid}` }),
      el("p", { class: "muted small", text: `${TL.format(x.impressions)} gösterim · ${TL.format(x.clicks)} tıklama` })]);
    const now = (v.items || []).filter((x) => x.state !== "ended"), old = (v.items || []).filter((x) => x.state === "ended");
    if (now.length) parts.push(section("Sponsorluklarım", now.map(card)));
    if (!v.installed) parts.push(el("div", { class: "card" }, [el("p", { class: "small", text: "Sponsorlu yer henüz kurulmadı." })]));
    else if (!v.pages.length) parts.push(el("div", { class: "card" }, [el("p", { class: "small", text: "Öne çıkarmak için yayında bir kaydın (sayfa ya da ilan) olmalı." }), el("a", { class: "btn", href: "/", text: "Sayfa kur" })]));
    else if (!v.open) parts.push(el("div", { class: "card" }, [el("p", { class: "small", text: "Sponsorlu yer şu an satışta değil. Fiyatı açılınca buradan gün satın alabilirsin." })]));
    else parts.push(sponsorForm(v));
    if (old.length) parts.push(section("Bitenler", old.map(card)));
    $("panel").replaceChildren(...parts);
  }
  function sponsorForm(v) {
    const key = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random()).replace(/[^A-Za-z0-9]/g, "").slice(0, 40);
    let page = v.pages[0];
    const pagePick = v.pages.length > 1 ? chips(v.pages.map((p) => ({ id: p.listing_id, label: p.name })), false, page.listing_id, null, () => {
      page = v.pages.find((p) => p.listing_id === pagePick.get()) || v.pages[0]; armed = false; paint(); }) : null;
    const names = { 1: "Bugün", 3: "3 gün", 7: "1 hafta", 14: "2 hafta", 30: "1 ay" };
    const dayK = () => (page.price ? page.price.day_kurus : 0);   // gün fiyatı kaydın türüne göre değişebilir
    const freeOf = (d) => Math.min(d, page.free_days || 0);           // paket hakkından gelecek gün (091); kaydın türüne göre (092)
    const costOf = (d) => (d - freeOf(d)) * dayK();
    const fits = v.days.filter((d) => costOf(d) <= v.available_kurus && d <= 7);
    const days = chips(v.days.map((d) => ({ id: d, label: names[d] || d + " gün" })), false, fits.length ? fits[fits.length - 1] : 7, null, () => paint());
    const sum = el("ul", { class: "summary" });
    const out = el("div");
    let armed = false;
    const buy = el("button", { type: "button", class: "btn primary", onclick: async () => {
      const d = Number(days.get()) || 0;
      if (!d) return out.replaceChildren(say("Kaç gün öne çıkacağını seç.", "err"));
      if (!armed) { armed = true; return paint(); }
      buy.disabled = true; out.replaceChildren();
      try {
        await api("POST", "/v1/sponsored", { listing_id: page.listing_id, days: d, expected_day_kurus: dayK(), expected_free: freeOf(d), key });
        openSponsor();
      } catch (e) {
        buy.disabled = false; armed = false; paint();
        out.replaceChildren(say(e.message, "err"), e.status === 402 ? el("p", { class: "small" }, [el("a", { href: "/kredim", text: "Kredi yükle" })]) : "");
      }
    } });
    function paint() {
      const d = Number(days.get()) || 0;
      const total = costOf(d), free = freeOf(d);
      buy.hidden = !page.price;
      sum.replaceChildren(
        el("li", {}, [el("span", { class: "k", text: "Kayıt" }), el("span", { class: "v", text: page.name })]),
        el("li", {}, [el("span", { class: "k", text: "Başlangıç" }), el("span", { class: "v", text: page.starts_on + (d > 1 ? " · " + d + " gün" : "") })]),
        el("li", {}, [el("span", { class: "k", text: "Gün fiyatı" }), el("span", { class: "v", text: page.price ? page.price.day : "bu tür için satışta değil" })]),
        el("li", {}, [el("span", { class: "k", text: "Toplam" }), el("span", { class: "v", text: d && page.price ? (free ? `${free} günü paketinden` + (total ? `, ${tlk(total)}` : "") : tlk(total)) : "—" })]),
        el("li", {}, [el("span", { class: "k", text: "Kredin" }), el("span", { class: "v", text: v.available })]));
      buy.textContent = armed ? `Onayla: ${d} gün · ` + (free ? `${free} günü paket hakkından` + (total ? `, ${tlk(total)} krediden düşülür` : "") : `${tlk(total)} krediden düşülür`) : "Satın al";
      const short = d && total > v.available_kurus;
      if (short && !armed) out.replaceChildren(el("p", { class: "muted small" }, ["Kredin bu süreye yetmiyor. ", el("a", { href: "/kredim", text: "Kredi yükle" })]));
      else if (!armed) out.replaceChildren();
    }
    paint();
    return el("div", { class: "card promo-new" }, [
      el("h2", { text: "Gün satın al" }),
      pagePick ? el("p", { class: "muted small", text: "Hangi kaydın?" }) : null, pagePick ? pagePick.node : null,
      el("p", { class: "muted small", text: "Kaç gün?" }), days.node, sum,
      el("p", { class: "muted small", text: v.rules }),
      el("div", { class: "actions" }, [buy]), out].filter(Boolean));
  }

  function promoCard(p, showPage, here) {      // here: sohbetin içinde, kart yerinde yenilenir
    const out = el("div", { class: "msg" });
    const act = (action, label, cls) => el("button", { type: "button", class: "btn " + (cls || ""), text: label, onclick: async (ev) => {
      ev.target.disabled = true;
      try { const r = await api("POST", `/v1/promos/${encodeURIComponent(p.id)}`, { action });
        if (!here) return openPromos(p.id);
        box.replaceWith(promoCard(r.promos.find((x) => x.id === p.id), showPage, true)); }
      catch (e) { ev.target.disabled = false; out.replaceChildren(say(e.message, "err")); }
    } });
    const btns = p.state === "ended" ? [] : [
      p.state === "paused" ? act("resume", "Sürdür", "primary") : act("pause", "Duraklat"),
      act("end", "Bitir")];
    const box = el("div", { class: "card promo" + (p.state === "live" ? " live" : ""), id: "promo-" + p.id }, [
      el("div", { class: "promo-head" }, [el("b", { text: p.title }), el("span", { class: "tag" + (p.state === "live" ? "" : " unverified"), text: p.state_label })]),
      el("p", { class: "small", text: [p.text, showPage ? p.page : null, p.when].filter(Boolean).join(" · ") }),
      (p.preview || []).length ? el("ul", { class: "summary promo-prev" }, p.preview.slice(0, 6).map((x) => el("li", {}, [
        el("span", { class: "k", text: x.name }),
        el("span", { class: "v" }, [el("s", { class: "muted", text: `${TL.format(x.list_price_try)} TL` }), ` ${TL.format(x.price_try)} TL`])]))) : null,
      el("p", { class: "muted small", text: p.uses ? `${p.uses} sipariş / randevu getirdi · müşteriye toplam ${TL.format(p.discount_try)} TL indirim` : "Henüz bu kampanyayla gelen sipariş ya da randevu yok." }),
      btns.length ? el("div", { class: "actions" }, btns) : null, out].filter(Boolean));
    return box;
  }
  /* Yeni kampanya: sayfa → indirim (yüzde / tutar) → kalemler (hepsi ya da seçilenler) → süre. Önizleme anında. */
  function promoForm(v) {
    const box = el("div", { class: "card promo-new" });
    let page = v.pages[0];
    const pagePick = v.pages.length > 1 ? chips(v.pages.map((p) => ({ id: p.listing_id, label: p.name })), false, page.listing_id, null, () => {
      page = v.pages.find((p) => p.listing_id === pagePick.get()) || v.pages[0]; paintItems(); }) : null;
    const title = el("input", { type: "text", maxlength: 60, placeholder: "Kampanyanın adı (ör. Yılbaşı indirimi)", "aria-label": "Kampanyanın adı" });
    const kind = chips([{ id: "percent", label: "Yüzde (%)" }, { id: "amount", label: "Tutar (TL)" }], false, "percent", null, () => paintPrev());
    const value = el("input", { type: "text", inputmode: "numeric", maxlength: 7, placeholder: "10", "aria-label": "İndirim", oninput: () => paintPrev() });
    value.value = "10";
    const quick = el("div", { class: "chips" }, [10, 15, 20, 25].map((n) => el("button", { type: "button", class: "chip", text: "%" + n, onclick: () => {
      value.value = String(n); if (kind.get() !== "percent") { kind.clear(); kind.node.firstChild.click(); } paintPrev(); } })));
    const days = chips([{ id: 1, label: "Bugün" }, { id: 3, label: "3 gün" }, { id: 7, label: "1 hafta" }, { id: 14, label: "2 hafta" }, { id: 30, label: "1 ay" }],
      false, 7, null, () => paintPrev());
    const itemsBox = el("div");
    const prev = el("ul", { class: "summary promo-prev" });
    const out = el("div");
    let all, pick;
    function priced() { return page.items.filter((i) => i.price_try != null); }
    function paintItems() {
      all = chips([{ id: "all", label: "Tüm kalemler" }], false, "all", null, () => { pick.node.hidden = all.get() === "all"; paintPrev(); });
      pick = chips(priced().map((i) => ({ id: i.name, label: `${i.name} · ${TL.format(i.price_try)} TL` })), true, [], 50, () => paintPrev());
      pick.node.hidden = true;
      itemsBox.replaceChildren(all.node, pick.node);
      paintPrev();
    }
    function chosen() { return all && all.get() === "all" ? priced() : priced().filter((i) => pick.get().includes(i.name)); }
    function cut(price) {
      const n = Number(value.value.replace(/\D/g, "")) || 0;
      if (!n) return price;
      return Math.max(0, price - (kind.get() === "percent" ? Math.round(price * Math.min(n, 90) / 100) : n));
    }
    function paintPrev() {
      const xs = chosen().slice(0, 8);
      prev.replaceChildren(...xs.map((i) => el("li", {}, [el("span", { class: "k", text: i.name }),
        el("span", { class: "v" }, cut(i.price_try) < i.price_try
          ? [el("s", { class: "muted", text: `${TL.format(i.price_try)} TL` }), ` ${TL.format(cut(i.price_try))} TL`]
          : [`${TL.format(i.price_try)} TL`])])));
      const d = days.get();
      if (d) { const end = new Date(); end.setDate(end.getDate() + Number(d)); hint.textContent = `${end.toLocaleDateString("tr-TR", { day: "numeric", month: "long" })} gece yarısına kadar sürer.`; }
    }
    const hint = el("p", { class: "muted small" });
    const go = el("button", { type: "button", class: "btn primary", text: "Kampanyayı başlat", onclick: async () => {
      const n = Number(value.value.replace(/\D/g, ""));
      out.replaceChildren();
      if (title.value.trim().length < 2) return out.append(say("Kampanyaya kısa bir ad ver.", "err"));
      if (!n) return out.append(say("İndirimi yaz.", "err"));
      if (kind.get() === "percent" && n > 90) return out.append(say("Yüzde indirim en çok %90 olabilir.", "err"));
      if (all.get() !== "all" && !pick.get().length) return out.append(say("En az bir kalem seç ya da “Tüm kalemler”i işaretle.", "err"));
      go.disabled = true;
      try {
        const r = await api("POST", "/v1/promos", { listing_id: page.listing_id, title: title.value.trim(), kind: kind.get() || "percent", value: n,
          items: all.get() === "all" ? null : pick.get(), days: Number(days.get() || 7) });
        openPromos(r.id);
      } catch (e) { go.disabled = false; out.append(say(e.message, "err")); }
    } });
    box.append(...[el("h3", { text: "Yeni kampanya" }),
      pagePick ? el("div", {}, [el("b", { class: "small", text: "Hangi sayfada?" }), pagePick.node]) : null,
      title,
      el("div", {}, [el("b", { class: "small", text: "İndirim" }), kind.node, el("div", { class: "promo-val" }, [value, quick])]),
      el("div", {}, [el("b", { class: "small", text: "Hangi kalemlerde?" }), itemsBox]),
      el("div", {}, [el("b", { class: "small", text: "Ne kadar sürsün?" }), days.node, hint]),
      el("div", {}, [el("b", { class: "small", text: "Müşteri böyle görecek" }), prev]),
      el("div", { class: "actions" }, [go]), out].filter(Boolean));
    paintItems();
    return box;
  }

  const moveRow = (m) => el("div", { class: "lv" }, [
    el("b", { text: `${m.item} · ${m.delta > 0 ? "+" : ""}${m.delta}` }),
    el("span", { class: "muted small", text: [new Date(m.at).toLocaleString("tr-TR", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }),
      m.kind_label, m.supplier, m.unit_cost_try != null ? "birim " + TL.format(m.unit_cost_try) + " TL" : null,
      m.stock_after != null ? "kalan " + m.stock_after : null].filter(Boolean).join(" · ") })]);

  /* Az kalanlar: tedarikçi başına hazır mesaj (sen gönderirsin; platform tedarikçiye bir şey göndermez). */
  function lowCard(name, items, sups) {
    const lows = items.filter((i) => i.low);
    const bySup = {};
    for (const i of lows) (bySup[i.supplier_id || ""] = bySup[i.supplier_id || ""] || []).push(i);
    const lowKids = Object.entries(bySup).map(([sid, its]) => {
      const s = sups.find((x) => x.id === sid);
      return el("div", { class: "lv hot" }, [el("b", { text: its.map((i) => i.name).join(", ") }),
        el("span", { class: "muted small", text: s ? "Tedarikçi: " + s.name : "Tedarikçi seçilmemiş" }),
        s && s.phone ? el("div", { class: "chips" }, [el("a", { class: "btn wa", target: "_blank", rel: "noopener noreferrer",
          href: "https://wa.me/" + s.phone.slice(1) + "?text=" + encodeURIComponent(supplierMsg(name, its)), text: "Tedarikçiye yaz" })]) : null].filter(Boolean));
    });
    return lowKids.length ? section("Az kalanlar · " + name, [...lowKids, el("p", { class: "muted small", text: "Mesajı sen gönderirsin; adetleri yazıp yolla. Platform tedarikçiye bir şey göndermez." })]) : null;
  }
  /* Kalem × yer tablosu: her yerde kaç tane var; az kalan işaretli, yoldaki mal "+N yolda". */
  function placesGrid(places) {
    const names = [...new Set(places.flatMap((p) => p.items.map((i) => i.name)))];
    const cell = (p, n) => {
      const i = p.items.find((x) => x.name === n);
      if (!i) return el("td", { class: "na", text: "—", title: "Bu yerde yok" });
      const v = i.stock == null ? "sınırsız" : String(i.stock);
      return el("td", { class: i.low ? "low" : "" }, [el("span", { text: v }), i.low ? el("span", { class: "dn", "aria-label": "az kaldı", text: " ↓" }) : null,
        i.incoming ? el("span", { class: "inc", text: ` +${i.incoming} yolda` }) : null].filter(Boolean));
    };
    return section("Yerler", [el("div", { class: "stk-grid-wrap" }, [el("table", { class: "stk-grid" }, [
      el("thead", {}, [el("tr", {}, [el("th", { text: "Kalem" }), ...places.map((p) => el("th", {}, [el("span", { text: p.name }),
        el("span", { class: "muted small", text: p.depot ? "depo" : "sayfa" })]))])]),
      el("tbody", {}, names.map((n) => el("tr", {}, [el("th", { scope: "row", text: n }), ...places.map((p) => cell(p, n))])))])]),
      el("p", { class: "muted small", text: "“—”: kalem o yerde yok. Sayfadaki kalemi o sayfanın düzenleme ekranından eklersin; depoya her kalem girer." })]);
  }

  /* Transferler: yoldakiler (teslim al / geri al) ve son kapananlar. Transfer bir iştir, bir sonuçla kapanır. */
  function transfersCard(list) {
    if (!list.length) return null;
    const row = (t) => {
      const msg = el("div");
      const act = (receive, label, cls) => {
        const b = el("button", { type: "button", class: cls, text: label, onclick: async () => {
          b.disabled = true;
          try { await api("POST", `/v1/stock/transfers/${encodeURIComponent(t.id)}/close`, { receive }); openStock(); }
          catch (e) { b.disabled = false; msg.replaceChildren(say(e.message, "err")); }
        } });
        return b;
      };
      return el("div", { class: "lv" + (t.state === "sent" ? " hot" : "") }, [
        el("b", { text: `${t.from} → ${t.to}` }),
        el("span", { class: "small", text: t.items.map((x) => `${x.qty} × ${x.item}`).join(" · ") }),
        el("span", { class: "muted small", text: [t.state_label, ago(t.closed_at || t.at), t.note].filter(Boolean).join(" · ") }),
        t.state === "sent" ? el("div", { class: "chips" }, [act(true, "Teslim alındı", "btn primary"), act(false, "Geri al", "btn")]) : null,
        msg].filter(Boolean));
    };
    const open = list.filter((t) => t.state === "sent"), done = list.filter((t) => t.state !== "sent").slice(0, 5);
    return section("Transferler", [...open.map(row), ...done.map(row),
      el("p", { class: "muted small", text: "Gönderince çıkan yerin stoğu hemen düşer (mal yolda). Alan yer teslim alınca orada artar; geri alırsan mal geri döner." })]);
  }

  /* Transfer başlat: nereden, nereye, hangi kalemden kaç tane. */
  function transferForm(places) {
    const box = el("div", { class: "stk-tr" });
    const ref = (p) => (p.depot ? "d:" : "p:") + p.id;
    let from = places.find((p) => p.items.some((i) => (i.stock || 0) > 0)) || places[0];
    let to = places.find((p) => p !== from);
    const msg = el("div");
    const lines = el("div", { class: "stk-lines" });
    const note = el("input", { type: "text", maxlength: 200, placeholder: "Not (teslim alan kişi, araç…)", "aria-label": "Not" });
    const qtys = new Map();
    const paint = () => {
      qtys.clear();
      const its = from.items.filter((i) => (i.available ?? i.stock ?? 0) > 0);
      lines.replaceChildren(...(its.length ? its.map((i) => {
        const q = el("input", { type: "number", min: 0, max: i.available ?? i.stock, inputmode: "numeric", placeholder: "0", "aria-label": i.name + " adet" });
        qtys.set(i.name, q);
        const there = to.items.some((x) => x.name === i.name);
        return el("label", { class: "stk-line" + (!to.depot && !there ? " off" : "") }, [el("span", { text: i.name }),
          el("span", { class: "muted small", text: `elde ${i.available ?? i.stock}` + (!to.depot && !there ? " · gideceği sayfada yok" : "") }), q]);
      }) : [el("p", { class: "muted small", text: "Bu yerde gönderilecek stok yok." })]));
    };
    // Seçimler kalıcı: aynı çipe yeniden dokunmak seçimi kaldırmaz; gönderen değişince alan, başka bir yere geçer
    const fromBox = el("div"), toBox = el("div");
    const paintPlaces = () => {
      const fromC = chips(places.map((p) => ({ id: ref(p), label: p.name })), false, ref(from), null, () => {
        from = places.find((p) => ref(p) === fromC.get()) || from;
        if (to === from) to = places.find((p) => p !== from);
        paintPlaces(); paint();
      });
      const toC = chips(places.filter((p) => p !== from).map((p) => ({ id: ref(p), label: p.name })), false, ref(to), null, () => {
        to = places.find((p) => ref(p) === toC.get()) || to; paintPlaces(); paint();
      });
      fromBox.replaceChildren(fromC.node); toBox.replaceChildren(toC.node);
    };
    paintPlaces();
    const go = el("button", { type: "button", class: "btn primary", text: "Transferi başlat", onclick: async () => {
      msg.replaceChildren();
      if (from === to) return msg.append(say("Gönderen ve alan yer aynı olamaz.", "err"));
      const items = [...qtys.entries()].filter(([, q]) => Number(q.value) > 0).map(([item, q]) => ({ item, qty: Number(q.value) }));
      if (!items.length) return msg.append(say("En az bir kalemin adedini yaz.", "err"));
      go.disabled = true;
      try {
        await api("POST", "/v1/stock/transfers", { from_place: from.id, from_depot: from.depot, to_place: to.id, to_depot: to.depot,
          items, ...(note.value.trim() ? { note: note.value.trim() } : {}) });
        openStock();
      } catch (e) { go.disabled = false; msg.append(say(e.message, "err")); }
    } });
    paint();
    box.append(el("span", { class: "help", text: "Nereden?" }), fromBox, el("span", { class: "help", text: "Nereye?" }), toBox,
      el("span", { class: "help", text: "Ne gidiyor?" }), lines, note, el("div", { class: "actions" }, [go]), msg);
    return section("Transfer başlat", [box]);
  }

  /* Depoya kalem ekle: adı ve elindeki adet (sayım). Depoda kalem serbesttir. */
  function depotAdd(place, d) {
    const name = el("input", { type: "text", maxlength: 120, placeholder: "Kalem adı", "aria-label": "Kalem adı", list: "stk-names" });
    const qty = el("input", { type: "number", min: 0, max: 100000, inputmode: "numeric", placeholder: "Elindeki adet", "aria-label": "Adet" });
    const msg = el("div");
    const add = el("button", { type: "button", class: "btn", text: "Depoya kalem ekle", onclick: async () => {
      msg.replaceChildren();
      if (!name.value.trim() || qty.value === "") return msg.append(say("Kalemin adını ve elindeki adedi yaz.", "err"));
      add.disabled = true;
      try { await api("POST", `/v1/stock/depots/${encodeURIComponent(place.id)}/moves`, { item: name.value.trim(), kind: "count", qty: Number(qty.value) }); openStock(); }
      catch (e) { add.disabled = false; msg.append(say(e.message, "err")); }
    } });
    const off = el("button", { type: "button", class: "link-btn", text: "Depoyu kapat", onclick: async () => {
      off.disabled = true;
      try { await api("POST", `/v1/stock/depots/${encodeURIComponent(place.id)}/archive`, {}); openStock(); }
      catch (e) { off.disabled = false; msg.replaceChildren(say(e.message, "err")); }
    } });
    return el("div", { class: "stk-ed" }, [el("div", { class: "stk-row" }, [name, qty, add]), d.items.length ? null : off, msg].filter(Boolean));
  }

  function depotNew(n) {
    const name = el("input", { type: "text", maxlength: 60, placeholder: "Depo adı (ör. Ana depo, Arka oda, Araç)", "aria-label": "Depo adı" });
    const msg = el("div");
    const add = el("button", { type: "button", class: "btn", text: "Depo ekle", onclick: async () => {
      msg.replaceChildren();
      if (!name.value.trim()) return msg.append(say("Deponun adını yaz.", "err"));
      add.disabled = true;
      try { await api("POST", "/v1/stock/depots", { name: name.value.trim() }); openStock(); }
      catch (e) { add.disabled = false; msg.append(say(e.message, "err")); }
    } });
    return section(n ? "Yeni depo" : "Depo", [el("p", { class: "muted small", text: "Depo müşteriye görünmez: ana depo, arka oda, araç. Mal sayfana transferle geçer; depoya gelen malın maliyeti ilk sayfanın gelir-gider defterine yazılır." }),
      el("div", { class: "stk-row" }, [name, add]), msg]);
  }

  function stockItem(p, i, sups) {
    const box = el("div", { class: "lv" + (i.low ? " hot" : "") });
    const head = [el("b", { text: i.name }), el("span", { class: "muted small", text: stockLine(i) })];
    const open = el("button", { type: "button", class: "chip", text: "Hareket gir", onclick: () => { open.remove(); box.append(editor()); } });
    box.append(...head, el("div", { class: "chips" }, [open]));
    function editor() {
      const ed = el("div", { class: "stk-ed" });
      const kinds = (i.stock == null && !p.depot ? [{ id: "count", label: "Sayım (stoğu tutmaya başla)" }]
        : [{ id: "restock", label: "Mal geldi" }, { id: "waste", label: "Fire" }, { id: "count", label: "Sayım" }]);
      const supBox = el("div");
      let supC = null;
      const cost = el("input", { type: "number", min: 0, inputmode: "numeric", placeholder: "Birim maliyet (TL, isteğe bağlı)", "aria-label": "Birim maliyet" });
      const kind = chips(kinds, false, kinds[0].id, null, () => paintSup());
      const paintSup = () => {
        const restock = kind.get() === "restock";
        supC = restock && sups.length ? chips(sups.map((s) => ({ id: s.id, label: s.name })), false, i.supplier_id, null) : null;
        supBox.replaceChildren(...(restock ? [...(supC ? [el("span", { class: "help", text: "Kimden geldi?" }), supC.node] : []), cost] : []));
      };
      const qty = el("input", { type: "number", min: 0, max: 100000, inputmode: "numeric", placeholder: "Adet", "aria-label": "Adet" });
      const quick = el("div", { class: "chips" }, [1, 5, 10, 20, 50].map((n) => el("button", { type: "button", class: "chip", text: String(n), onclick: () => { qty.value = n; } })));
      // ayar: az kalan sınırı ve tedarikçi
      const minC = chips([{ id: "none", label: "Uyarı yok" }, ...[...new Set([2, 5, 10, 20, 50, ...(i.min_stock != null ? [i.min_stock] : [])])].sort((a, b) => a - b).map((n) => ({ id: String(n), label: n + " ve altı" }))], false,
        i.min_stock == null ? "none" : String(i.min_stock), null);
      const defSup = sups.length ? chips(sups.map((s) => ({ id: s.id, label: s.name })), false, i.supplier_id, null) : null;
      const msg = el("div");
      const save = el("button", { type: "button", class: "btn primary", text: "Kaydet", onclick: async () => {
        msg.replaceChildren(); save.disabled = true;
        try {
          if (qty.value !== "") {
            await api("POST", p.depot ? `/v1/stock/depots/${encodeURIComponent(p.id)}/moves` : "/v1/stock/moves", {
              ...(p.depot ? {} : { listing_id: p.listing_id }), item: i.name, kind: kind.get(), qty: Number(qty.value),
              ...(supC && supC.get() ? { supplier_id: supC.get() } : {}), ...(kind.get() === "restock" && cost.value !== "" ? { unit_cost_try: Number(cost.value) } : {}) });
          }
          const m = minC.get();
          const newMin = m === "none" || m === null ? null : Number(m);
          const newSup = defSup ? defSup.get() : null;
          if (newMin !== (i.min_stock ?? null) || (newSup || null) !== (i.supplier_id || null)) {
            await api("PUT", p.depot ? `/v1/stock/depots/${encodeURIComponent(p.id)}/items` : "/v1/stock/items",
              { ...(p.depot ? {} : { listing_id: p.listing_id }), item: i.name, min_stock: newMin, supplier_id: newSup || null });
          }
          openStock();
        } catch (e) { save.disabled = false; msg.append(say(e.message, "err")); }
      } });
      paintSup();
      ed.append(el("span", { class: "help", text: "Ne oldu?" }), kind.node, el("span", { class: "help", text: "Kaç adet? (sayımda: elinde olan)" }), qty, quick, supBox,
        el("span", { class: "help", text: "Ne zaman uyarayım?" }), minC.node,
        ...(defSup ? [el("span", { class: "help", text: "Tedarikçisi" }), defSup.node] : []),
        el("div", { class: "actions" }, [save]), msg);
      return ed;
    }
    return box;
  }

  function suppliersCard(sups) {
    const kids = sups.map((s) => {
      const off = el("button", { type: "button", class: "chip esc", text: "Kaldır", onclick: async () => {
        off.disabled = true;
        try { await api("DELETE", "/v1/suppliers/" + encodeURIComponent(s.id)); openStock(); } catch (_) { off.disabled = false; }
      } });
      return el("div", { class: "lv" }, [el("b", { text: s.name }), el("span", { class: "muted small", text: [s.phone, s.note].filter(Boolean).join(" · ") || "Numara yok" }),
        el("div", { class: "chips" }, [s.phone ? el("a", { class: "chip", href: "tel:" + s.phone, text: "Ara" }) : null, off].filter(Boolean))]);
    });
    const name = el("input", { type: "text", maxlength: 60, placeholder: "Tedarikçinin adı", "aria-label": "Tedarikçi adı" });
    const phone = el("input", { type: "tel", maxlength: 20, placeholder: "Cep numarası (isteğe bağlı)", "aria-label": "Numara" });
    const note = el("input", { type: "text", maxlength: 300, placeholder: "Not (ne getirir, ne zaman)", "aria-label": "Not" });
    const msg = el("div");
    const add = el("button", { type: "button", class: "btn", text: "Tedarikçi ekle", onclick: async () => {
      msg.replaceChildren();
      if (!name.value.trim()) return msg.append(say("Adını yaz.", "err"));
      add.disabled = true;
      try { await api("POST", "/v1/suppliers", { name: name.value.trim(), phone: phone.value.trim() || null, note: note.value.trim() || null }); openStock(); }
      catch (e) { add.disabled = false; msg.append(say(e.message, "err")); }
    } });
    return section("Tedarikçiler", [...(kids.length ? kids : [el("p", { class: "muted small", text: "Henüz tedarikçi yok. Mal aldığın kişileri ekle; az kalınca hazır mesajla yazarsın." })]),
      el("div", { class: "card" }, [name, phone, note, el("div", { class: "actions" }, [add]), msg])]);
  }

  /* Sunucuda çalıştırılmamış adımlar ve kapalı ayarlar: kodu yayında olup da kullanılamayan özelliklerin nedeni (yalnız hesap sahibi) */
  function setupSection(x) {
    if (!x) return "";
    const miss = x.missing || [], off = x.switches || [];
    if (!miss.length && !off.length) return section("Kurulum", [el("p", { class: "muted small", text: "Veritabanı adımlarının hepsi çalıştırılmış, ayarlar açık." })]);
    const all = miss.map((m) => m.command).concat(miss.length ? ["sudo systemctl restart n3"] : []).join("\n");
    return section("Kurulum: eksik adımlar", [
      miss.length ? el("p", { class: "small", text: `Sunucuda ${miss.length} veritabanı adımı çalıştırılmamış ya da eski kalmış. Bunların özellikleri kimseye görünmez. Aşağıdaki komutları sunucuda, uygulamanın klasöründe sırayla çalıştır.` }) : null,
      miss.length ? el("ul", { class: "setup" }, miss.map((m) => el("li", {}, [el("span", { text: m.title }), el("span", { class: "muted small", text: m.file })]))) : null,
      miss.length ? el("div", { class: "card" }, [el("pre", { class: "cmds", tabindex: "0", "aria-label": "Komutlar", text: all }), el("button", { type: "button", class: "btn", text: "Komutları kopyala", onclick: async (ev) => {
        const b = ev.target;
        try { await navigator.clipboard.writeText(all); b.textContent = "Kopyalandı"; } catch (_) { getSelection().selectAllChildren(b.previousSibling); b.textContent = "Seçildi, kopyala"; }
      } })]) : null,
      off.length ? el("ul", { class: "setup" }, off.map((o) => el("li", {}, [el("span", { text: o.effect }), el("span", { class: "muted small", text: o.name })]))) : null].filter(Boolean));
  }

  /* ---------- Platform yönetimi: yalnız yetkili alanlar gelir (sunucu denetler, her karar denetim izine) ---------- */
  async function openAdmin() {
    let v, feeds = null;
    try { v = await api("GET", "/v1/admin"); }
    catch (e) {
      const box = el("div", { class: "card" }, [say(e.message, "err")]);
      $("panel").replaceChildren(box);
      // Yönetici eklemek için hesap kimliği (yalnız veritabanından eklenir; bkz. README)
      try { const w = await api("GET", "/v1/admin/whoami"); box.append(el("p", { class: "muted small", text: "Hesap kimliğin: " + w.id })); } catch (_) {}
      return;
    }
    afterAct = () => openAdmin();
    const st = v.stats || {};
    const parts = [el("div", { class: "phead" }, [el("h1", { text: "Yönetim" }), el("span", { class: "tag shared", text: (v.role_labels || []).join(" · ") })]),
      adminTabs("/yonetim", v.roles, v.settings_waiting, v.templates_waiting),
      setupSection(v.setup),
      section("Bugün", [el("ul", { class: "summary" }, [["Kişi", st.people], ["Yayındaki sayfa", st.pages_live], ["Kaldırılan sayfa", st.pages_removed],
        ["Son 24 saatte iş", st.intents_24h], ["Son 24 saatte randevu", st.bookings_24h], ["Açık şikayet", st.reports_open],
        ["Onay bekleyen toplu iş", st.requests_pending]].map(([k, n]) => el("li", {}, [el("span", { class: "k", text: k }), el("span", { class: "v", text: String(n ?? 0) })])))])];
    if (st.llm) parts.push(section("Model ve maliyet (24 saat)", st.llm.length ? st.llm.map((x) => el("div", { class: "bk-sum" }, [el("span", { class: "rhead" }, [
      el("b", { text: x.provider }), el("span", { class: "muted small", text: `${x.calls} çağrı · ${x.users} kişi · ${x.failed} hatalı` })]),
      el("b", { text: "$" + Number(x.cost_usd).toFixed(2) })])) : [el("p", { class: "muted small", text: "Son 24 saatte model çağrısı yok." })]));
    const reason = (ph) => el("input", { type: "text", maxlength: 300, placeholder: ph, "aria-label": "Gerekçe" });
    const run = (row, path, body) => async (ev) => {
      for (const b of row.querySelectorAll("button")) b.disabled = true;
      try { await api("POST", path, body()); openAdmin(); }
      catch (e) { for (const b of row.querySelectorAll("button")) b.disabled = false; row.append(say(e.message, "err")); }
    };
    if (v.requests) parts.push(section("Dört göz: onay bekleyen toplu işler", v.requests.length ? v.requests.map((q) => {
      const row = el("div", { class: "card group" }, [el("b", { text: `Bir kişinin ${q.pages} sayfasını kaldır` }), el("span", { class: "small", text: "Gerekçe: " + q.reason })]);
      row.append(q.mine ? el("p", { class: "muted small", text: "Bu isteği sen açtın; başka bir yönetici onaylamalı." })
        : el("div", { class: "actions" }, [el("button", { type: "button", class: "btn primary", text: "Onayla ve uygula", onclick: run(row, `/v1/admin/requests/${q.id}`, () => ({ accept: true })) }),
          el("button", { type: "button", class: "btn", text: "Reddet", onclick: run(row, `/v1/admin/requests/${q.id}`, () => ({ accept: false })) })]));
      return row;
    }) : [el("p", { class: "muted small", text: "Bekleyen istek yok." })]));
    if (v.badges) parts.push(section("Kurum doğrulamaları", v.badges.length ? v.badges.map((b) => {
      const why = reason(b.status === "active" ? "Geri alma gerekçesi (kuruma gösterilir)" : "Gerekçe (kuruma gösterilir)");
      const reg = b.registry || {};
      const row = el("div", { class: "card group" + (b.org_pending && b.activates ? " hot" : "") }, [
        el("span", { class: "rhead" }, [el("b", { text: b.org_name }),
          el("span", { class: "tag" + (b.status === "active" ? " shared" : ""), text: `${b.org_type || "Kurum"}${b.org_pending ? " · onay bekliyor" : ""}` })]),
        el("span", { class: "small", text: `${b.label}: ${b.value}` + (b.method === "domain" ? (b.checked ? " · dosya görüldü" : "") : "") }),
        b.activates && b.org_pending ? el("span", { class: "muted small", text: "Onaylarsan kurum açılır ve adına çalışılabilir." }) : null,
        b.badge === "detsis" ? (b.registry_match
          ? el("span", { class: "small", text: `DETSİS listesinde: ${b.registry_match.path || b.registry_match.label}` + (b.registry_match.status ? ` · ${b.registry_match.status}` : "") })
          : el("span", { class: "muted small", text: "Bu numara yüklü DETSİS listesinde yok (liste eksik olabilir); resmî kayda bak." })) : null,
        b.activates ? (b.public_list && b.public_list.length
          ? el("span", { class: "small", text: "TÜİK kamu sektörü listesinde benzer ad: " + b.public_list.map((m) => m.label).join(" · ") })
          : el("span", { class: "muted small", text: "Kurum adı TÜİK kamu sektörü listesinde bulunamadı." })) : null,
        b.method === "domain" ? el("a", { class: "small", href: b.proof_url, target: "_blank", rel: "noopener noreferrer", text: "Doğrulama dosyasını aç" })
          : reg.url ? el("a", { class: "small", href: reg.url, target: "_blank", rel: "noopener noreferrer", text: `Resmî kayıtta bak: ${reg.label || reg.url}` })
          : reg.label ? el("span", { class: "muted small", text: `Bakılacak kayıt: ${reg.label}` }) : null,
        why].filter(Boolean));
      const body = (action) => () => ({ action, reason: why.value.trim() });
      row.append(el("div", { class: "actions" }, b.status === "active"
        ? [el("button", { type: "button", class: "chip esc", text: "Rozeti geri al", onclick: run(row, `/v1/admin/badges/${b.id}`, body("revoke")) })]
        : [el("button", { type: "button", class: "btn primary", text: "Onayla", onclick: run(row, `/v1/admin/badges/${b.id}`, body("accept")) }),
           el("button", { type: "button", class: "btn", text: "Reddet", onclick: run(row, `/v1/admin/badges/${b.id}`, body("reject")) })]));
      return row;
    }) : [el("p", { class: "muted small", text: "Bekleyen doğrulama yok." })]));
    if (v.sellers) parts.push(section("Satıcı bilgileri", v.sellers.length ? v.sellers.map((x) => {
      const wait = x.status === "pending";
      const why = reason(wait ? "Gerekçe (satıcıya gösterilir)" : "Geri alma gerekçesi (satıcıya gösterilir)");
      const row = el("div", { class: "card group" + (wait ? " hot" : "") }, [
        el("span", { class: "rhead" }, [el("b", { text: x.title }), el("span", { class: "tag" + (wait ? "" : " shared"), text: wait ? "onay bekliyor" : "doğrulandı" })]),
        BLOCKS.facts(x),
        x.changed ? el("span", { class: "small", text: "Değişiklik: onaylanana kadar eski bilgisiyle satışa devam ediyor." }) : null,
        x.same_tax ? el("span", { class: "small", text: `Aynı vergi numarası ${x.same_tax} başka hesapta da var.` }) : null,
        wait ? el("span", { class: "muted small", text: "Unvanı ve vergi numarasını Gelir İdaresi'nin vergi kimlik sorgusuyla, hesap adını unvanla karşılaştır; numarayı ara." }) : null, why].filter(Boolean));
      const body = (action) => () => ({ action, reason: why.value.trim() });
      row.append(el("div", { class: "actions" }, wait
        ? [el("button", { type: "button", class: "btn primary", text: "Onayla", onclick: run(row, `/v1/admin/sellers/${x.id}`, body("accept")) }),
           el("button", { type: "button", class: "btn", text: "Reddet", onclick: run(row, `/v1/admin/sellers/${x.id}`, body("reject")) })]
        : [el("button", { type: "button", class: "chip esc", text: "Onayı geri al", onclick: run(row, `/v1/admin/sellers/${x.id}`, body("revoke")) })]));
      return row;
    }) : [el("p", { class: "muted small", text: "Bekleyen satıcı yok." })]));
    if (v.licenses) parts.push(section("Mesleki belgeler", v.licenses.length ? v.licenses.map((x) => {
      const wait = x.status === "pending";
      const why = reason(wait ? "Gerekçe (belgenin sahibine gösterilir)" : "Geri alma gerekçesi (belgenin sahibine gösterilir)");
      const until = el("input", { type: "date", "aria-label": "Belgenin resmî kayıttaki son günü" });
      until.value = x.until || "";
      const row = el("div", { class: "card group" + (wait ? " hot" : "") }, [
        el("span", { class: "rhead" }, [el("b", { text: `${x.trade}: ${x.label}` }), el("span", { class: "tag" + (wait ? "" : " shared"), text: wait ? "onay bekliyor" : "onaylı" })]),
        BLOCKS.facts({ rows: [{ k: "Belge no", v: x.number }, { k: "Veren", v: x.issuer }, { k: "Hesap", v: (x.name || "Adı yok") + (x.org ? " (kurum)" : "") }, ...(x.until ? [{ k: "Son günü", v: x.until.split("-").reverse().join(".") }] : [])] }),
        x.same ? el("span", { class: "small", text: `Aynı numara ${x.same} başka hesapta da var.` }) : null,
        wait ? (x.url ? el("a", { class: "small", href: x.url, target: "_blank", rel: "noopener noreferrer", text: "Resmî kayıtta sorgula" })
          : el("span", { class: "muted small", text: "Belgeyi veren kurumun kaydından numarayı ve adı kontrol et; kontrol edemiyorsan nedenini yazıp reddet." })) : null,
        wait ? el("label", { class: "afield" }, [el("span", { class: "small", text: "Belgenin son günü (varsa; o gün geçince onay işareti kalkar)" }), until]) : null, why].filter(Boolean));
      const body = (action) => () => ({ action, reason: why.value.trim(), ...(action === "accept" && until.value ? { until: until.value } : {}) });
      row.append(el("div", { class: "actions" }, wait
        ? [el("button", { type: "button", class: "btn primary", text: "Onayla", onclick: run(row, `/v1/admin/licenses/${x.id}`, body("accept")) }),
           el("button", { type: "button", class: "btn", text: "Reddet", onclick: run(row, `/v1/admin/licenses/${x.id}`, body("reject")) })]
        : [el("button", { type: "button", class: "chip esc", text: "Onayı geri al", onclick: run(row, `/v1/admin/licenses/${x.id}`, body("revoke")) })]));
      return row;
    }) : [el("p", { class: "muted small", text: "Bekleyen belge yok." })]));
    // İki taraf "Gerçekleşti mi?" sorusuna farklı cevap verdi: karar iki tarafa gerekçesiyle bildirilir, sonuç kapanır
    if ((v.disputes || []).length) parts.push(section("Çelişen sonuçlar", v.disputes.map((d) => {
      const why = reason("Kararın gerekçesi (iki taraf da okur)");
      const day = (t) => (t ? new Date(t).toLocaleDateString("tr-TR", { day: "numeric", month: "long" }) : "");
      const row = el("div", { class: "card group hot" }, [
        el("span", { class: "rhead" }, [el("b", { text: d.provider }), el("span", { class: "tag", text: d.noun + (d.opens_at ? " · " + day(d.opens_at) : "") })]),
        el("span", { class: "small", text: "İşletme: " + (d.provider_answer_label || "cevap yok") }),
        el("span", { class: "small", text: "Müşteri: " + (d.customer_answer_label || "cevap yok") }),
        d.dispute_until ? el("span", { class: "muted small", text: `Karar verilmezse ${day(d.dispute_until)} günü kendiliğinden kapanır.` }) : null, why].filter(Boolean));
      const send = (done) => run(row, `/v1/admin/results/${d.id}/decide`, () => ({ done, reason: why.value.trim() }));
      row.append(el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: "Gerçekleşti", onclick: send(true) }), el("button", { type: "button", class: "btn", text: "Gerçekleşmedi", onclick: send(false) })]));
      return row;
    })));
    if (v.claims) parts.push(section("İşletme başvuruları", v.claims.length ? v.claims.map((c) => {
      const live = c.status === "active";
      const why = reason(live ? "Geri alma gerekçesi" : "Gerekçe (örn: numara arandı, kod doğru)");
      const tel = /^\+90\d{7,10}$/.test(c.phone || "") ? c.phone : null;
      const row = el("div", { class: "card group" + (live ? "" : " hot") }, [
        el("span", { class: "rhead" }, [el("b", { text: c.name }), el("span", { class: "tag" + (live ? " shared" : ""), text: live ? "sahibinde" : "onay bekliyor" })]),
        el("span", { class: "small", text: [c.address, c.district, c.city].filter(Boolean).join(", ") }),
        live ? el("span", { class: "muted small", text: { phone: "Kanıt: listedeki numara kendi numarası", code: "Kanıt: listedeki numaraya giden kod" }[c.proof] || "Kanıt: ekip doğruladı" })
          : el("span", { class: "small" }, [el("span", { text: tel ? "Listedeki numarayı ara, kodu sor: " : "Listede numara yok; web sitesi ya da adresinden doğrula. Kod: " }), el("b", { text: c.ref })]),
        tel && !live ? el("a", { class: "btn", href: "tel:" + tel, text: "Ara: " + tel }) : null, why]);
      const body = (action) => () => ({ action, reason: why.value.trim() });
      row.append(el("div", { class: "actions" }, live
        ? [el("button", { type: "button", class: "chip esc", text: "Hesaptan geri al", onclick: run(row, `/v1/admin/claims/${c.id}`, body("revoke")) })]
        : [el("button", { type: "button", class: "btn primary", text: "İşletmeyi ver", onclick: run(row, `/v1/admin/claims/${c.id}`, body("accept")) }),
           el("button", { type: "button", class: "btn", text: "Reddet", onclick: run(row, `/v1/admin/claims/${c.id}`, body("reject")) })]));
      return row;
    }) : [el("p", { class: "muted small", text: "Bekleyen başvuru yok." })]));
    if (v.feedback) parts.push(feeds = section(`Geri bildirimler (${v.feedback.total})`, v.feedback.items.length ? v.feedback.items.map((f) => {
      const c = f.context || {}, src = `/v1/admin/feedback/${f.id}/shot.jpg`;
      const end = chips(v.feedback.results, false, null, null);
      const why = el("input", { type: "text", maxlength: 300, placeholder: "Kişiye yazılacak cevap (isteğe bağlı)", "aria-label": "Cevap" });
      const row = el("div", { class: "card group fb-row" }, [
        el("span", { class: "rhead" }, [el("b", { text: f.label }), el("span", { class: "tag", text: f.member ? "üye" : "misafir" })]),
        f.note ? el("span", { class: "small", text: "“" + f.note + "”" }) : null,
        f.shot ? el("a", { href: src, target: "_blank", rel: "noopener", title: "Büyük aç" }, [el("img", { src, alt: "Kişinin gördüğü ekran", loading: "lazy" })]) : null,
        el("span", { class: "muted small", text: [new Date(f.at).toLocaleString("tr-TR", { dateStyle: "short", timeStyle: "short" }), c.page, c.screen].filter(Boolean).join(" · ") }),
        end.node, why].filter(Boolean));
      const go = el("button", { type: "button", class: "btn primary", text: "Sonuçlandır", onclick: (ev) => end.get()
        ? run(row, `/v1/admin/feedback/${f.id}`, () => ({ result: end.get(), ...(why.value.trim() ? { answer: why.value.trim() } : {}) }))(ev)
        : row.append(say("Bir sonuç seç.", "err")) });
      row.append(el("div", { class: "actions" }, [go]));
      return row;
    }) : [el("p", { class: "muted small", text: "Bekleyen geri bildirim yok." })]));
    // Sistemin yapamadıkları: nedeni ve çözümü sistem yazar, yönetici yalnız karar verir. Kişi görünmez, sayısı yazar
    if (v.gaps) parts.push(section("Yapamadıklarımız ve çözüm önerilerim", gapFixes(v.gaps, run)));
    if (v.reports) parts.push(section("Şikayetler", v.reports.length ? v.reports.map((r) => {
      const why = reason(r.reason === "appeal" ? "Kararın gerekçesi (sahibe gösterilir)" : "Gerekçe (sahibe gösterilir)");
      const row = el("div", { class: "card group" + (r.reason === "appeal" ? " hot" : "") }, [
        el("span", { class: "rhead" }, [el("b", { text: r.title || "-" }), el("span", { class: "tag", text: r.reason_label + (r.same_target > 1 ? ` · ${r.same_target} şikayet` : "") })]),
        r.summary ? el("span", { class: "muted small", text: r.summary }) : null,
        r.note ? el("span", { class: "small", text: "“" + r.note + "”" }) : null,
        r.target_kind === "listing" && !r.hidden ? el("a", { class: "small", href: "/is/" + r.target_id, target: "_blank", rel: "noopener", text: "Sayfayı aç" }) : null,
        why].filter(Boolean));
      const body = (action) => () => ({ action, reason: why.value.trim() });
      const acts = r.reason === "appeal"
        ? [el("button", { type: "button", class: "btn primary", text: "İtirazı kabul et, geri aç", onclick: run(row, `/v1/admin/reports/${r.id}/decide`, body("restore")) }),
           el("button", { type: "button", class: "btn", text: "İtirazı reddet", onclick: run(row, `/v1/admin/reports/${r.id}/decide`, body("dismiss")) })]
        : [el("button", { type: "button", class: "btn primary", text: r.target_kind === "review" ? "Yorumu kaldır" : "Sayfayı kaldır", onclick: run(row, `/v1/admin/reports/${r.id}/decide`, body("remove")) }),
           el("button", { type: "button", class: "btn", text: "Yerinde değil", onclick: run(row, `/v1/admin/reports/${r.id}/decide`, body("dismiss")) }),
           r.target_owner && r.target_kind === "listing" ? el("button", { type: "button", class: "chip esc", text: "Tüm sayfalarını kaldır (iki onay)",
             onclick: run(row, "/v1/admin/requests", () => ({ action: "user.suspend_pages", target_id: r.target_owner, reason: why.value.trim() })) }) : null].filter(Boolean);
      row.append(el("div", { class: "actions" }, acts));
      return row;
    }) : [el("p", { class: "muted small", text: "Açık şikayet yok." })]));
    if (v.types) parts.push(section("Yeni türler (kullanımla büyüyen katalog)", v.types.length ? v.types.map((t) => {
      const row = el("div", { class: "bk-sum" }, [el("span", { class: "rhead" }, [el("b", { text: t.label || t.key }),
        el("span", { class: "muted small", text: `${t.key} · ${t.users} kişi kullandı` })])]);
      row.append(el("span", { class: "rbtns" }, [el("button", { type: "button", class: "chip", text: "Onayla", title: "Ortak listeye al", onclick: run(row, `/v1/admin/types/${t.key}`, () => ({ action: "share" })) }),
        el("button", { type: "button", class: "chip esc", text: "Arşivle", onclick: run(row, `/v1/admin/types/${t.key}`, () => ({ action: "archive" })) })]));
      return row;
    }) : [el("p", { class: "muted small", text: "Yeni tür yok." })]));
    if (v.signals) {
      const dims = { urgency: "Aciliyet", time: "Zaman", budget: "Bütçe", location: "Konum" };
      const stat = { proposed: "Önerildi", active: "Açık", archived: "Kapalı" };
      parts.push(section("Ön süzgeç sinyalleri (modelden önce, kelimeyle)", [
        el("p", { class: "muted small", text: "Açık sinyal yalnız ipucudur: modele “şunu zaten söyledi” diye gider, karar vermez. Önerilenler açılana kadar hiçbir akışta kullanılmaz. Değişiklik en geç 5 dakikada devreye girer." }),
        ...(v.signals.length ? v.signals.map((g) => {
          const row = el("div", { class: "bk-sum" }, [el("span", { class: "rhead" }, [el("b", { text: `${dims[g.dimension] || g.dimension}: ${g.label}` }),
            el("span", { class: "muted small", text: `${stat[g.status] || g.status} · ${(g.words || []).join(", ")}` })])]);
          const b = [];
          if (g.status !== "active") b.push(el("button", { type: "button", class: "chip", text: "Aç", onclick: run(row, `/v1/admin/signals/${g.key}`, () => ({ action: "activate" })) }));
          if (g.status !== "archived") b.push(el("button", { type: "button", class: "chip esc", text: "Kapat", onclick: run(row, `/v1/admin/signals/${g.key}`, () => ({ action: "archive" })) }));
          row.append(el("span", { class: "rbtns" }, b));
          return row;
        }) : [el("p", { class: "muted small", text: "Sinyal yok." })])]));
    }
    if (v.actions) {
      const stat = { proposed: "Önerildi", active: "Açık", archived: "Kapalı" };
      const risk = { normal: "", money: " · para", legal: " · hukuk", health: " · sağlık" };
      const where = (e) => (e || []).map((x) => (x === "chat" ? "sohbet" : "sayfa")).join(" + ");
      parts.push(section("İşlemler (hangi işler yapılabilir)", [
        el("p", { class: "muted small", text: "Her işlem bir veri kaydıdır; kod değişmeden açılır ya da kapanır. Sözlükte olmayan işlemi model kurar: isteyen kişi hemen kullanır, 5 farklı kişi isteyince herkese açılır. Sağlık ve kapalı alanlar (işe alım, bağış toplama) yalnız buradan açılır. Kapatılan sohbet işlemi yeni işlerde seçilemez ve modelin listesinden çıkar. Sayfa işlemleri (sipariş, kiralama…) şimdilik modül kaydından açılır; buradaki kayıt onların tanımıdır. Değişiklik en geç 5 dakikada devreye girer." }),
        ...(v.actions.length ? v.actions.map((x) => {
          const row = el("div", { class: "bk-sum" }, [el("span", { class: "rhead" }, [el("b", { text: x.label || x.key }),
            el("span", { class: "muted small", text: `${stat[x.status] || x.status} · ${x.key} · ${where(x.entry)}${risk[x.risk] || ""}${x.supporters ? ` · ${x.supporters} kişi istedi` : ""}` })])]);
          const b = [];
          if (x.status !== "active") b.push(el("button", { type: "button", class: "chip", text: "Aç", onclick: run(row, `/v1/admin/actions/${x.key}`, () => ({ action: "activate" })) }));
          if (x.status !== "archived") b.push(el("button", { type: "button", class: "chip esc", text: "Kapat", onclick: run(row, `/v1/admin/actions/${x.key}`, () => ({ action: "archive" })) }));
          row.append(el("span", { class: "rbtns" }, b));
          if (!x.edit) return row;
          const slot = el("div"), out = el("div", { class: "aout" });
          b.unshift(el("button", { type: "button", class: "chip", text: "Düzenle", "aria-expanded": "false", onclick: (ev) => {
            if (slot.firstChild) slot.replaceChildren(); else slot.replaceChildren(actionForm(x, () => slot.replaceChildren(), out), out);
            ev.target.setAttribute("aria-expanded", String(!!slot.firstChild));
          } }));
          row.lastChild.replaceChildren(...b);
          return el("div", {}, [row, slot]);
        }) : [el("p", { class: "muted small", text: "İşlem yok." })])]));
    }
    if (v.seeds) {
      const when = (s) => (s ? new Date(s).toLocaleDateString("tr-TR", { day: "numeric", month: "short", year: "numeric" }) : "");
      parts.push(section("Veri tohumları (dış kaynaklardan sözlük)", [
        el("p", { class: "muted small", text: "Her kaynak kullanım şartı ve sürümüyle kayıtlıdır. Resmî listeler açık yüklenir; diğerleri (topluluk verisi, kuralla çıkarılan adlar) önerilen olarak bekler ve burada açılana kadar hiçbir yerde görünmez. Kapatılan kaynak bir daha yüklenmez. Fiyat hiçbir kaynaktan alınmaz." }),
        ...(v.seeds.length ? v.seeds.map((x) => {
          const row = el("div", { class: "bk-sum" }, [el("span", { class: "rhead" }, [el("b", { text: x.label || x.key }),
            el("span", { class: "muted small", text: `${x.publisher || ""} · sürüm ${x.version || "?"}${x.official ? " · resmî" : ""}` +
              ` · ${x.active} açık${x.proposed ? ` · ${x.proposed} önerilen` : ""}${x.archived ? ` · ${x.archived} kapalı` : ""}` +
              (x.status === "archived" ? " · kaynak kapalı" : "") + (x.loaded_at ? ` · yüklendi ${when(x.loaded_at)}` : "") }),
            x.url ? el("a", { class: "small", href: x.url, target: "_blank", rel: "noopener noreferrer", text: "Kaynak sayfası" }) : null].filter(Boolean))]);
          if (x.proposed && x.sample && x.sample.length) row.append(el("p", { class: "muted small", text: "Örnek önerilenler: " +
            x.sample.map((s) => (s.en ? `${s.label} (${s.en})` : s.label)).join(" · ") }));
          const b = [];
          if (x.proposed || x.status === "archived") b.push(el("button", { type: "button", class: "chip", text: x.status === "archived" ? "Yeniden aç" : `Önerilenleri aç (${x.proposed})`, onclick: run(row, `/v1/admin/seeds/${x.key}`, () => ({ action: "activate" })) }));
          if (x.status !== "archived") b.push(el("button", { type: "button", class: "chip esc", text: "Kaynağı kapat", onclick: run(row, `/v1/admin/seeds/${x.key}`, () => ({ action: "archive" })) }));
          row.append(el("span", { class: "rbtns" }, b));
          return row;
        }) : [el("p", { class: "muted small", text: "Yüklü veri tohumu yok." })])]));
    }
    if (v.learning) {
      const L = v.learning;
      const li = (k, n) => el("li", {}, [el("span", { class: "k", text: k }), el("span", { class: "v", text: String(n ?? 0) })]);
      parts.push(section("Öğrenme veri seti (yerel model için)", [
        el("p", { class: "muted small", text: "Biten işlerin ve sohbetlerin kişisel bilgisi çıkarılmış örnekleri; her gece eklenir. Yalnız sayılar gösterilir; örneklerin metni burada açılmaz. Her örnek bir kez eğitim ya da değerlendirme kümesine ayrılır." }),
        el("ul", { class: "summary" }, [li("Örnek", L.samples), li("Eğitim / değerlendirme", `${L.train ?? 0} / ${L.eval ?? 0}`),
          li("İş örneği (yolu onaylı)", `${L.jobs ?? 0} (${L.confirmed ?? 0})`), li("Sohbet örneği", L.chats), li("Sırada bekleyen", L.inbox)]),
        ...(L.kinds && L.kinds.length ? [el("p", { class: "muted small", text: "İş yolları: " + L.kinds.map((x) => `${x.label || x.kind} ${x.n}`).join(" · ") })] : []),
        ...(L.months && L.months.length ? [el("p", { class: "muted small", text: "Aylar: " + L.months.map((x) => `${x.month} ${x.n}`).join(" · ") })] : [])]));
    }
    if (v.log) parts.push(section("Denetim izi (değiştirilemez)", v.log.length ? [el("ul", { class: "summary" }, v.log.map((l) => el("li", {}, [
      el("span", { class: "k", text: new Date(l.created_at).toLocaleString("tr-TR", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) }),
      el("span", { class: "v", text: [l.label, l.target_label, (l.roles || []).join(", "), l.reason,
        l.mine ? "sen" : l.from_server ? "sunucudan" : l.actor_name].filter(Boolean).join(" · ") })])))] : [el("p", { class: "muted small", text: "Kayıt yok." })]));
    $("panel").replaceChildren(...parts);
    if (feeds && location.hash === "#geri-bildirimler") feeds.scrollIntoView();      // ana ekrandaki "Bak"
  }

  // İşlem kaydını düzenleme (081): alanlar sunucudan gelir; yalnız değişen alan gönderilir
  function actionForm(x, close, out) {
    const e = x.edit, get = {};
    const lines = (t) => [...new Set(t.value.split(/[\n,]/).map((w) => w.trim()).filter(Boolean))];
    const field = (label, input, help) => el("label", { class: "afield" }, [el("span", { class: "small", text: label }), input,
      help ? el("span", { class: "muted small", text: help }) : null].filter(Boolean));
    const area = (label, list, sep, rows) => { const t = el("textarea", { rows, maxlength: 1600, "aria-label": label }); t.value = list.join(sep); return t; };
    const kids = [];
    if ("choice" in e) {
      const t = el("input", { type: "text", maxlength: 60, "aria-label": "Kartta görünen ad" }); t.value = e.choice;
      kids.push(field("Kartta görünen ad", t)); get.choice = () => t.value.trim();
    }
    if ("words" in e) {
      const t = area("Tanıma sözcükleri", e.words, ", ", 3);
      kids.push(field("Tanıma sözcükleri", t, "Virgülle ayır. Model yanıt veremezse işlem cümledeki bu sözcüklerden bulunur.")); get.words = () => lines(t);
    }
    if ("examples" in e) {
      const t = area("Örnek cümleler", e.examples, "\n", 3);
      kids.push(field("Ana ekrandaki örnek cümleler", t, "Her satıra bir cümle, en çok 6.")); get.examples = () => [...new Set(t.value.split("\n").map((w) => w.trim()).filter(Boolean))];
    }
    if (e.setup) {
      const s = e.setup, DAYS = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"], days = new Set(s.hours.days);
      const units = area("Fiyat birimleri", s.units, ", ", 2);
      const time = (label, v) => { const t = el("input", { type: "time", "aria-label": label }); t.value = v; return t; };
      const open = time("Açılış", s.hours.open), shut = time("Kapanış", s.hours.close);
      const words = s.module_words.map((m) => [m, area(m.label, m.words, ", ", 3)]);
      const uwords = s.unit_words ? area("Birim sözcükleri", Object.entries(s.unit_words).map(([u, ws]) => `${u}: ${ws.join(", ")}`), "\n", 6) : null;
      const byUnit = () => Object.fromEntries(uwords.value.split("\n").map((l) => { const i = l.indexOf(":"); return i < 1 ? null
        : [l.slice(0, i).trim(), l.slice(i + 1).split(",").map((w) => w.trim()).filter(Boolean)]; }).filter((x) => x && x[1].length));
      kids.push(el("b", { class: "small", text: "Sayfa kurulumu" }),
        el("p", { class: "muted small", text: "Boş formun başlangıç değerleri. Aynı türde 5 işletme aynı değeri kullanınca o türde onların değeri önerilir." }),
        field("Fiyat birimleri", units, "Virgülle ayır."),
        el("div", { class: "chips", role: "group", "aria-label": "Çalışma günleri" }, DAYS.map((d, i) => {
          const c = el("button", { type: "button", class: "chip" + (days.has(i + 1) ? " on" : ""), text: d, "aria-pressed": String(days.has(i + 1)), onclick: () => {
            if (days.has(i + 1)) days.delete(i + 1); else days.add(i + 1);
            c.classList.toggle("on", days.has(i + 1)); c.setAttribute("aria-pressed", String(days.has(i + 1)));
          } });
          return c;
        })),
        el("div", { class: "arow" }, [open, shut]),
        ...words.map(([m, t]) => field(`“${m.label}” hangi sözcüklerde önerilsin?`, t, "Virgülle ayır.")),
        ...(uwords ? [field("Hangi kaleme hangi birim önerilsin?", uwords, "Her satıra bir birim. Örnek: kg: bal, peynir, zeytin")] : []));
      get.setup = () => ({ units: lines(units), hours: { days: [...days].sort(), open: open.value, close: shut.value },
        module_words: Object.fromEntries(words.map(([m, t]) => [m.key, lines(t)])), ...(uwords ? { unit_words: byUnit() } : {}) });
    }
    const was = JSON.stringify(Object.fromEntries(Object.entries(get).map(([k, f]) => [k, f()]))), first = JSON.parse(was);
    const go = el("button", { type: "button", class: "btn primary", text: "Kaydet", onclick: async () => {
      const edit = Object.fromEntries(Object.entries(get).map(([k, f]) => [k, f()]).filter(([k, val]) => JSON.stringify(val) !== JSON.stringify(first[k])));
      if (!Object.keys(edit).length) return out.replaceChildren(say("Değişen bir şey yok.", "err"));
      go.disabled = true; out.replaceChildren();
      try { await api("POST", `/v1/admin/actions/${x.key}`, { action: "edit", seen: x.updated_at, edit }); openAdmin(); }
      catch (err) { go.disabled = false; out.replaceChildren(say(err.message, "err")); }
    } });
    return el("div", { class: "card group agrid" }, [...kids, el("div", { class: "actions" }, [go, el("button", { type: "button", class: "btn", text: "Vazgeç", onclick: close })])]);
  }

  /* ---------- Yönetim › Şablonlar: tür × işlem soruları (080). Tür, işlem ve soru biçimi listeleri sunucudan gelir ---------- */
  async function openAdminTemplates(at = { show: "all", q: "" }) {
    const url = (offset) => `/v1/admin/templates?show=${at.show}&offset=${offset}` + (at.q ? "&q=" + encodeURIComponent(at.q) : "");
    let v;
    try { v = await api("GET", url(0)); }
    catch (e) {
      $("panel").replaceChildren(el("div", { class: "phead" }, [el("h1", { text: "Şablonlar" })]),
        el("div", { class: "card" }, [say(e.message, "err"), el("a", { class: "small", href: "/yonetim", text: "Yönetime dön" })]));
      return;
    }
    const btn = (text, cls, onclick) => el("button", { type: "button", class: cls, text, onclick });
    const field = (label, input, help) => el("label", { class: "afield" }, [el("span", { class: "small", text: label }), input,
      help ? el("span", { class: "muted small", text: help }) : null].filter(Boolean));
    const input = (label, attrs) => el("input", { type: "text", autocomplete: "off", "aria-label": label, ...attrs });

    // Soru formu (ekleme ve düzenleme); biçimin istediği ayarlar v.forms'tan
    const form = (q, saveText, save, close) => {
      const c = (q && q.comp) || {};
      const label = input("Soru", { maxlength: 80, placeholder: "Örnek: Kaç oda boyanacak?", value: (q && q.label) || "" });
      const type = el("select", { "aria-label": "Yanıt biçimi" }, v.forms.map((f) => el("option", { value: f.key, text: f.label })));
      type.value = c.type || v.forms[0].key;
      const opts = el("textarea", { rows: 5, maxlength: 700, "aria-label": "Seçenekler" });
      opts.value = (c.options || []).join("\n");
      const num = (name, x) => input(name, { inputmode: "decimal", placeholder: name, value: x == null ? "" : String(x).replace(".", ",") });
      const unit = input("Birim", { maxlength: 12, placeholder: "Birim (m², adet…)", value: c.unit || "" });
      const min = num("En az", c.min), max = num("En çok", c.max);
      const oBox = field("Seçenekler", opts, "Her satıra bir seçenek yaz. “Diğer” kendiliğinden eklenir.");
      const nBox = el("div", { class: "arow" }, [min, max, unit]);
      const needs = () => v.forms.find((f) => f.key === type.value).needs;
      const sync = () => {
        const n = needs();
        oBox.hidden = !n.includes("options");
        for (const [k, x] of [["min", min], ["max", max], ["unit", unit]]) x.hidden = !n.includes(k);
        nBox.hidden = !n.some((k) => k !== "options");
      };
      type.addEventListener("change", sync); sync();
      const out = el("div", { class: "aout" });
      const go = btn(saveText, "btn primary", async () => {
        const n = needs(), body = { label: label.value.trim(), type: type.value };
        const bad = (text, x) => { out.replaceChildren(say(text, "err")); x.focus(); };
        if (body.label.length < 3) return bad("Soruyu yaz.", label);
        if (n.includes("options")) body.options = opts.value.split("\n").map((x) => x.trim()).filter(Boolean);
        if (n.includes("unit")) body.unit = unit.value.trim() || null;
        for (const [k, x] of [["min", min], ["max", max]]) if (n.includes(k) && x.value.trim()) {
          body[k] = numOf(x.value);
          if (Number.isNaN(body[k])) return bad("Değeri sayıyla yaz.", x);
        }
        go.disabled = true; out.replaceChildren();
        try { await save(body); } catch (e) { go.disabled = false; out.replaceChildren(say(e.message, "err")); }
      });
      return el("div", { class: "agrid" }, [field("Soru", label), field("Yanıt biçimi", type), oBox, nBox,
        el("div", { class: "actions" }, [go, btn("Vazgeç", "btn", close)]), out]);
    };

    const HOLD = { money: "Tutar sorusu", legal: "Hukuk sorusu" };
    const questionRow = (q, reload) => {
      const model = q.source === "model";
      const from = q.fixed ? "İşlemin kendi sorusu" : q.source === "catalog" ? "Katalog alanı"
        : q.source === "admin" ? "Yönetici yazdı" : q.verified ? "Model önerdi, yönetici onayladı" : "Model önerdi, doğrulanmadı";
      const state = q.waits ? "Onay bekliyor" : { proposed: "Öneri", active: "Açık", archived: "Kapalı" }[q.status];
      const use = q.shown ? `${q.shown} kişi gördü, ${q.answered} kişi yanıtladı` + (q.finished ? `, ${q.finished} kişinin işi sonuçlandı` : "") : "Henüz kimseye sorulmadı";
      const note = q.waits ? `${HOLD[q.hold] || "Riskli işlemin sorusu"}: yalnız sen onaylarsan herkese açılır.`
        : q.status === "proposed" ? `${v.open_at} kişi yanıtlayınca kendiliğinden herkese açılır.` : null;
      const out = el("div", { class: "aout" }), slot = el("div");
      const box = el("div", { class: "card group" + (q.waits ? " hot" : "") }, [
        el("span", { class: "rhead" }, [el("b", { text: q.label }), el("span", { class: "tag" + (q.status === "active" ? " shared" : ""), text: state })]),
        el("span", { class: "small", text: q.shape }),
        el("span", { class: "muted small", text: `${from} · ${use}` }),
        note ? el("span", { class: "muted small", text: note }) : null].filter(Boolean));
      const send = async (body) => { await api("POST", `/v1/admin/templates/${q.id}`, { ...body, seen: q.seen }); await reload(); };
      const act = (action) => async () => {
        box.querySelectorAll("button").forEach((b) => { b.disabled = true; });
        out.replaceChildren();
        try { await send({ action }); }
        catch (e) { box.querySelectorAll("button").forEach((b) => { b.disabled = false; }); out.replaceChildren(say(e.message, "err")); }
      };
      const acts = [];
      if (!q.fixed) {
        if (q.status === "archived") acts.push(btn("Yeniden aç", "chip", act("approve")));
        else if (q.status === "proposed" || (model && !q.verified)) acts.push(btn("Onayla", "chip", act("approve")));
        if (q.source !== "catalog") acts.push(btn("Düzenle", "chip", () => {
          if (slot.firstChild) return slot.replaceChildren();
          slot.replaceChildren(form(q, "Kaydet ve aç", (question) => send({ action: "edit", question }), () => slot.replaceChildren()));
        }));
        if (q.status !== "archived") acts.push(btn("Kapat", "chip esc", act("archive")));
      }
      box.append(el("div", { class: "rbtns-row" }, acts), slot, out);
      return box;
    };

    const groupCard = (g) => {
      const body = el("div", { class: "agrid" });
      const counts = el("span", { class: "muted small" });
      const setCounts = (n) => { counts.textContent = [n.waiting ? `${n.waiting} onay bekliyor` : null, `${n.active} açık`,
        n.proposed - n.waiting > 0 ? `${n.proposed - n.waiting} öneri` : null, n.archived ? `${n.archived} kapalı` : null,
        g.people ? `${g.people} kişi kullandı` : null].filter(Boolean).join(" · "); };
      setCounts(g);
      const load = async () => {
        const { questions } = await api("GET", `/v1/admin/templates/questions?action=${g.action_key}` + (g.type_key ? `&type_key=${g.type_key}` : ""));
        const n = (f) => questions.filter(f).length;
        setCounts({ waiting: n((q) => q.waits), proposed: n((q) => q.status === "proposed"), active: n((q) => q.status === "active"), archived: n((q) => q.status === "archived") });
        const slot = el("div");
        body.replaceChildren(...questions.map((q) => questionRow(q, load)), btn("Soru ekle", "chip", () => {
          if (slot.firstChild) return slot.replaceChildren();
          slot.replaceChildren(form(null, "Ekle ve aç", async (question) => {
            await api("POST", "/v1/admin/templates", { type_key: g.type_key, action: g.action_key, question });
            await load();
          }, () => slot.replaceChildren()));
        }), slot);
      };
      const open = btn("Soruları gör", "chip", async () => {
        if (body.firstChild) { body.replaceChildren(); open.textContent = "Soruları gör"; return open.setAttribute("aria-expanded", "false"); }
        open.disabled = true;
        try { await load(); open.textContent = "Gizle"; open.setAttribute("aria-expanded", "true"); }
        catch (e) { body.replaceChildren(say(e.message, "err")); }
        open.disabled = false;
      });
      open.setAttribute("aria-expanded", "false");
      return el("div", { class: "card group" + (g.waiting ? " hot" : "") }, [
        el("span", { class: "rhead" }, [el("b", { text: [g.type_label || g.type_key, g.action_label].filter(Boolean).join(" · ") }), el("span", { class: "rbtns" }, [open])]),
        counts, body]);
    };

    // Henüz sorusu olmayan tür × işlem için ilk soru
    const starter = () => {
      const action = el("select", { "aria-label": "İşlem" }, v.actions.map((a) => el("option", { value: a.key, text: a.label })));
      const find = input("Tür", { maxlength: 60, placeholder: "Türün adını yaz (en az 2 harf)" });
      const hits = el("div", { class: "chips" }), out = el("div");
      const typed = () => v.actions.find((a) => a.key === action.value).typed;
      const tBox = field("Tür", find, "Seçtiğin türün altındaki türlerde de sorulur.");
      const show = (t) => out.replaceChildren(el("p", { class: "small", text: [t && t.label, action.selectedOptions[0].text].filter(Boolean).join(" · ") }),
        form(null, "Ekle ve aç", async (question) => {
          await api("POST", "/v1/admin/templates", { type_key: t ? t.key : null, action: action.value, question });
          openAdminTemplates({ show: "all", q: t ? t.label : action.selectedOptions[0].text });
        }, () => out.replaceChildren()));
      const sync = () => { tBox.hidden = !typed(); find.value = ""; hits.replaceChildren(); out.replaceChildren(); if (!typed()) show(null); };
      action.addEventListener("change", sync);
      let timer = 0, turn = 0;
      find.addEventListener("input", () => {
        clearTimeout(timer);
        const text = find.value.trim(), my = ++turn;
        out.replaceChildren();
        if (text.length < 2) return hits.replaceChildren();
        timer = setTimeout(async () => {
          try {
            const { types } = await api("GET", "/v1/admin/templates/types?q=" + encodeURIComponent(text));
            if (my !== turn) return;
            hits.replaceChildren(...(types.length ? types.map((t) => btn(t.label, "chip", () => { find.value = t.label; hits.replaceChildren(); show(t); }))
              : [el("span", { class: "muted small", text: "Bu adla tür yok. Türler kullanımla açılır." })]));
          } catch (e) { if (my === turn) hits.replaceChildren(say(e.message, "err")); }
        }, 250);
      });
      const box = el("div", { class: "card group" }, [field("İşlem", action), tBox, hits, out]);
      sync();
      return box;
    };

    const find = input("Şablon ara", { type: "search", maxlength: 60, placeholder: "Tür, işlem ya da soru ara", value: at.q });
    const search = el("form", { class: "arow" }, [find, el("button", { type: "submit", class: "btn", text: "Ara" })]);
    search.addEventListener("submit", (ev) => { ev.preventDefault(); openAdminTemplates({ ...at, q: find.value.trim() }); });
    const list = el("div", { class: "agrid" }, v.groups.map(groupCard));
    if (!v.groups.length) list.append(el("p", { class: "muted small", text: at.q || at.show !== "all" ? "Bu süzgece uyan şablon yok."
      : "Henüz şablon yok. Kullanıcılar soru kartlarını yanıtladıkça burada oluşur." }));
    let offset = v.groups.length;
    const more = btn("Daha fazla göster", "btn", async () => {
      more.disabled = true;
      try { const n = await api("GET", url(offset)); offset += n.groups.length; list.append(...n.groups.map(groupCard)); more.hidden = !n.more; }
      catch (e) { list.append(say(e.message, "err")); }
      more.disabled = false;
    });
    more.hidden = !v.more;
    const slot = el("div");
    $("panel").replaceChildren(el("div", { class: "phead" }, [el("h1", { text: "Şablonlar" })]), adminTabs("/yonetim/sablonlar", v.roles, 0, v.waiting),
      el("p", { class: "muted small", text: "Her tür ve işlemin soruları kullanımla oluşur. Modelin önerdiği soruyu onaylayabilir, düzenleyebilir ya da kapatabilirsin. Düzenlediğin soru öne geçer ve kullanımla değişmez; kapattığın soru artık sorulmaz." }),
      el("nav", { class: "chips", "aria-label": "Süzgeç" }, [["all", "Hepsi"], ["waiting", "Onay bekleyen" + (v.waiting ? ` (${v.waiting})` : "")], ["proposed", "Öneriler"], ["active", "Açık"], ["archived", "Kapalı"]]
        .map(([k, text]) => { const b = btn(text, "chip" + (at.show === k ? " on" : ""), () => openAdminTemplates({ ...at, show: k })); b.setAttribute("aria-pressed", String(at.show === k)); return b; })),
      search, list, more,
      section("Başka bir tür ya da işlem için soru ekle", [btn("Soru ekle", "btn", () => { if (slot.firstChild) slot.replaceChildren(); else slot.replaceChildren(starter()); }), slot]));
  }

  /* ---------- Yönetim › Kullanıcılar ve ayarlar: yöneticiler (owner), fiyatlar ve kredi politikası (finance) ----------
   * Fiyat kalemleri, roller ve politika alanları sunucudan gelir; burada kalem adı yoktur. Öneren onaylayamaz. */
  function adminTabs(at, roles, waiting, asks) {
    const has = (...r) => (roles || []).some((x) => r.includes(x));
    const n = (text, k) => text + (k ? ` (${k})` : "");
    const tabs = [["/yonetim", "Genel"], has("catalog") ? ["/yonetim/sablonlar", n("Şablonlar", asks)] : null,
      has("owner", "finance") ? ["/yonetim/ayarlar", n("Kullanıcılar ve ayarlar", waiting)] : null].filter(Boolean);
    if (tabs.length < 2) return "";
    return el("nav", { class: "chips", "aria-label": "Yönetim bölümleri" }, tabs.map(([href, text]) =>
      el("a", { class: "chip" + (href === at ? " on" : ""), href, text, "aria-current": href === at ? "page" : null })));
  }
  // "1.250,50" → 125050 kuruş; okunamazsa NaN ("49.90" da kabul, "1.250" binliktir)
  function kurusOf(raw) {
    const t = String(raw || "").replace(/\s|TL|₺/gi, "");
    if (!/^(\d{1,3}(\.\d{3})+(,\d{1,2})?|\d+([.,]\d{1,2})?)$/.test(t)) return NaN;
    const n = /^\d{1,3}(\.\d{3})+/.test(t) ? t.replace(/\./g, "").replace(",", ".") : t.replace(",", ".");
    return Math.round(Number(n) * 100);
  }
  const kurusText = (k) => (k == null ? "" : tlk(k).replace(" TL", ""));
  const numOf = (raw) => (/^\d+([.,]\d+)?$/.test(String(raw).trim()) ? Number(String(raw).trim().replace(",", ".")) : NaN);

  const qrImg = (src) => el("img", { class: "qr", src, alt: "Banka karekodu", width: 200, height: 200 });

  // Karekod görseli küçük PNG'ye çevrilir (konum gibi gömülü bilgiler de düşer); büyük kalırsa siyah beyaza indirilir
  async function qrPng(file) {
    const bad = () => new Error("Görsel okunamadı; PNG ya da JPG bir karekod görseli seç.");
    const url = await new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = () => no(bad()); r.readAsDataURL(file); });
    const img = await new Promise((ok, no) => { const i = new Image(); i.onload = () => ok(i); i.onerror = () => no(bad()); i.src = url; });
    const k = Math.min(1, 600 / Math.max(img.naturalWidth, img.naturalHeight));
    const c = el("canvas", { width: Math.max(1, Math.round(img.naturalWidth * k)), height: Math.max(1, Math.round(img.naturalHeight * k)) });
    const g = c.getContext("2d");
    g.fillStyle = "#fff"; g.fillRect(0, 0, c.width, c.height); g.drawImage(img, 0, 0, c.width, c.height);
    let out = c.toDataURL("image/png");
    if (out.length > 90000) {
      const d = g.getImageData(0, 0, c.width, c.height);
      for (let i = 0; i < d.data.length; i += 4) d.data[i] = d.data[i + 1] = d.data[i + 2] = (d.data[i] * 3 + d.data[i + 1] * 6 + d.data[i + 2]) / 10 > 140 ? 255 : 0;
      g.putImageData(d, 0, 0);
      out = c.toDataURL("image/png");
    }
    if (out.length > 90000) throw new Error("Görsel çok ayrıntılı. Yalnız karekod kalacak biçimde kırpıp yeniden seç.");
    return out;
  }

  async function openAdminSettings(note) {
    let v;
    try { v = await api("GET", "/v1/admin/settings"); }
    catch (e) {
      $("panel").replaceChildren(el("div", { class: "phead" }, [el("h1", { text: "Kullanıcılar ve ayarlar" })]),
        el("div", { class: "card" }, [say(e.message, "err"), el("a", { class: "small", href: "/yonetim", text: "Yönetime dön" })]));
      return;
    }
    const field = (label, input, help) => el("label", { class: "afield" }, [el("span", { class: "small", text: label }), input,
      help ? el("span", { class: "muted small", text: help }) : null].filter(Boolean));
    const input = (label, attrs) => el("input", { type: "text", maxlength: 300, autocomplete: "off", "aria-label": label, ...attrs });
    const rows = (list) => el("ul", { class: "summary" }, list.map((r) => el("li", {}, [el("span", { class: "k", text: r.label }),
      el("span", { class: "v" }, [r.before ? el("s", { class: "muted", text: r.before }) : null, r.before ? " " : null,
        r.before ? el("b", { text: r.value }) : r.value].filter(Boolean))])));
    // Gönder: düğmeler kilitlenir, hata kartın içinde kalır (yazılanlar kaybolmaz), başarıda ekran yenilenir
    const send = async (box, path, body, done) => {
      const btns = [...box.querySelectorAll("button")];
      const out = box.querySelector(".aout");
      out.replaceChildren();
      btns.forEach((b) => { b.disabled = true; });
      try { await api("POST", path, body); openAdminSettings(done); }
      catch (e) { btns.forEach((b) => { b.disabled = false; }); out.replaceChildren(say(e.message, "err")); }
    };
    const fail = (box, text) => box.querySelector(".aout").replaceChildren(say(text, "err"));
    const whyOk = (box, why) => (why.value.trim().length >= 3 ? true : (fail(box, "Gerekçe yazmalısın (en az 3 harf); denetim izine geçer."), why.focus(), false));
    const btn = (text, cls, onclick) => el("button", { type: "button", class: cls, text, onclick });
    const fold = (label, build) => {      // düğmeye basınca açılan form
      const slot = el("div");
      const b = btn(label, "chip", () => { if (slot.firstChild) slot.replaceChildren(); else slot.replaceChildren(build()); b.setAttribute("aria-expanded", String(!!slot.firstChild)); });
      b.setAttribute("aria-expanded", "false");
      return [b, slot];
    };

    /* Havale kararı: tutarı yönetici bankada gördüğü gibi yazar, çekirdek siparişle karşılaştırır */
    const day = (t) => new Date(t).toLocaleString("tr-TR", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
    const transferCard = (x) => {
      const box = el("div", { class: "card group" + (x.sent_at && !x.mine ? " hot" : "") }, [
        el("span", { class: "rhead" }, [el("b", { text: `${x.code} · ${x.amount}` }), el("span", { class: "tag" + (x.sent_at ? " shared" : ""), text: x.sent_at ? "Gönderdim dedi" : x.late ? "Süresi geçti" : "Bekleniyor" })]),
        el("span", { class: "small", text: "Gönderen: " + x.payer + (x.billing_name !== x.payer ? ` · Fatura: ${x.billing_name}` : "") }),
        el("span", { class: "muted small", text: `Sipariş ${day(x.created_at)}` + (x.sent_at ? ` · bildirim ${day(x.sent_at)}` : ` · son gün ${day(x.expires_at)}`) })]);
      if (x.mine) { box.append(el("p", { class: "muted small", text: "Bu senin siparişin; başka bir finans yöneticisi karar verir." })); return box; }
      const got = input("Hesaba gelen tutar", { inputmode: "decimal", placeholder: "Hesaba gelen tutar (TL)" });
      const why = input("Not", { placeholder: "Not (gelmediyse zorunlu)" });
      const path = `/v1/admin/transfers/${x.id}/decide`;
      let armed = false;
      const no = btn("Gelmedi, siparişi kapat", "btn", () => {
        if (!whyOk(box, why)) return;
        if (!armed) { armed = true; no.textContent = "Eminim, kapat"; return; }
        send(box, path, { received: false, reason: why.value.trim() }, `${x.code} kapatıldı.`);
      });
      box.append(el("div", { class: "arow stack" }, [got, why]), el("div", { class: "actions" }, [btn("Ödeme geldi, krediyi yükle", "btn primary", () => {
        const n = kurusOf(got.value);
        if (!(n > 0)) { fail(box, "Bankada gördüğün tutarı yaz."); return got.focus(); }
        send(box, path, { received: true, amount_kurus: n, reason: why.value.trim() || null }, `${x.code} onaylandı, ${x.amount} kredi yüklendi.`);
      }), no]), el("div", { class: "aout" }));
      return box;
    };
    const refundCard = (x) => {
      const box = el("div", { class: "card group" + (x.mine ? "" : " hot") }, [el("span", { class: "rhead" }, [el("b", { text: `İade: ${x.code} · ${x.amount}` })]),
        el("span", { class: "small", text: `${x.payer} adına gelen havalenin gönderildiği hesaba bankadan geri yolla, sonra burada kapat.` }), el("span", { class: "muted small", text: "İstek " + day(x.created_at) })]);
      if (x.mine) { box.append(el("p", { class: "muted small", text: "Bu senin iaden; başka bir finans yöneticisi karar verir." })); return box; }
      const why = input("Not", { placeholder: "Banka işlem numarası ya da not" });
      const go = (sent, done) => () => { if (whyOk(box, why)) send(box, `/v1/admin/transfers/refunds/${x.op_id}`, { sent, reason: why.value.trim() }, done); };
      box.append(why, el("div", { class: "actions" }, [btn("İadeyi gönderdim", "btn primary", go(true, `${x.code} iadesi kapatıldı.`)),
        btn("İade yapılamadı, krediyi geri yükle", "btn", go(false, `${x.code} iadesi iptal edildi, kredi geri yüklendi.`))]), el("div", { class: "aout" }));
      return box;
    };

    /* Faturalar (133): kesilemeyen ya da panelde iptal edilen fatura yeniden kesime gider; kesilmiş fatura burada değiştirilmez */
    const billForm = (b) => {
      const kind = chips([{ id: "person", label: "Bireysel" }, { id: "company", label: "Kurumsal" }], false, b.kind || "person", null, () => paint(), true);
      const f = {}, w = {};
      const mk = (k, label, attrs) => { f[k] = input(label, { value: b[k] || "", ...attrs }); w[k] = field(label, f[k]); return w[k]; };
      const box = el("div", { class: "card group" }, [el("span", { class: "small", text: "Fatura bu bilgilerle kesilir. Kişisel bilgi denetim izine yazılmaz, yalnız hangi alanın değiştiği." }),
        kind.node, mk("name", "Ad soyad ya da unvan"), mk("email", "E-posta", { inputmode: "email" }),
        mk("tax_id", "Vergi numarası (10 hane)", { inputmode: "numeric", maxlength: 10 }), mk("tax_office", "Vergi dairesi"),
        mk("address", "Adres"), mk("district", "İlçe"), mk("city", "İl"), mk("phone", "Cep telefonu", { inputmode: "tel", maxlength: 20, placeholder: "Boş bırakırsan kayıtlı numara değişmez" })]);
      const paint = () => { const co = kind.get() === "company"; w.tax_id.hidden = w.tax_office.hidden = !co; };
      paint();
      const get = () => {
        const o = { kind: kind.get() || "person" };
        for (const k of ["name", "email", "address", "district", "city", "phone", ...(o.kind === "company" ? ["tax_id", "tax_office"] : [])]) {
          const t = f[k].value.trim();
          if (t) o[k] = t;
        }
        return o;
      };
      return { node: box, get };
    };
    const invoiceCard = (x) => {
      const box = el("div", { class: "card group" + (x.late || x.status === "failed" ? " hot" : "") }, [
        el("span", { class: "rhead" }, [el("b", { text: `${x.name || "Adı yok"} · ${x.amount}` }),
          el("span", { class: "tag" + (x.status === "issued" ? " shared" : ""), text: x.late ? x.status_label + " · süre doluyor" : x.status_label })]),
        el("span", { class: "small", text: [x.kind, x.psp, x.invoice_no ? "No " + x.invoice_no : null, x.system].filter(Boolean).join(" · ") }),
        el("span", { class: "muted small", text: [`Ödeme ${x.paid_on || ""}`, x.invoiced_on ? `fatura ${x.invoiced_on}` : null, x.refunded ? `${x.refunded} iade edildi` : null, `sipariş ${x.oid}`].filter(Boolean).join(" · ") })]);
      if (x.error) box.append(el("p", { class: "small", text: "Entegratörün yanıtı: " + x.error }));
      if (x.status === "issued") {
        box.append(el("div", { class: "actions" }, [el("a", { class: "small", href: `/v1/admin/invoices/${x.id}/pdf`, target: "_blank", rel: "noopener", text: "PDF'i aç" }),
          ...fold("Panelde iptal ettim", () => {
            const inner = el("div", { class: "card group" });
            const why = input("Gerekçe", { placeholder: "Neden iptal edildi (denetim izine geçer)" });
            let armed = false;
            const go = btn("İptal edildi olarak işaretle", "btn", () => {
              if (!whyOk(inner, why)) return;
              if (!armed) { armed = true; go.textContent = "Eminim, işaretle"; return; }
              send(inner, `/v1/admin/invoices/${x.id}/cancelled`, { reason: why.value.trim() }, `${x.invoice_no || x.oid} iptal edildi olarak işaretlendi. Yeniden kesmek için Faturalar bölümüne bak.`);
            });
            inner.append(el("p", { class: "muted small", text: "Önce faturayı BirFatura panelinde iptal et. Bu düğme yalnız sitedeki kaydı günceller; kullanıcı iptal edilen faturayı açamaz." }),
              why, el("div", { class: "actions" }, [go]), el("div", { class: "aout" }));
            return inner;
          })]));
        return box;
      }
      if (x.queued) {
        box.append(el("p", { class: "muted small", text: x.next_try ? `Sırada; ${x.attempts}. denemeden sonra yeniden denenecek (${x.next_try}).` : "Sırada; ödeme işçisi birkaç dakika içinde keser." }));
        return box;
      }
      const why = input("Gerekçe", { placeholder: "Gerekçe (denetim izine geçer)" });
      let bill = null;
      const [fb, slot] = fold("Fatura bilgisini düzelt", () => { bill = billForm(x.billing || {}); return bill.node; });
      fb.addEventListener("click", () => { if (!slot.firstChild) bill = null; });
      box.append(why, el("div", { class: "actions" }, [btn("Yeniden kes", "btn primary", () => {
        if (!whyOk(box, why)) return;
        send(box, `/v1/admin/invoices/${x.id}/requeue`, { reason: why.value.trim(), ...(bill ? { billing: bill.get() } : {}) },
          `${x.oid} faturası sıraya alındı; ödeme işçisi birkaç dakika içinde keser.`);
      }), fb]), slot, el("div", { class: "aout" }));
      if (x.mine) box.append(el("p", { class: "muted small", text: "Bu senin ödemen: yeniden kesebilirsin, fatura bilgisini ise başka bir finans yöneticisi düzeltir." }));
      return box;
    };

    /* Müşteri ödemeleri (134): ödeme isteği (müşteri kartla kendisi öder) ve elle ödeme kaydı (iki finans yöneticisi) */
    const today = () => new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);
    const copyBtn = (text, label) => { const b = btn(label, "chip", async () => {
      try { await navigator.clipboard.writeText(text); b.textContent = "Kopyalandı"; } catch (_) { b.textContent = "Kopyalanamadı, metni seç"; }
    }); return b; };
    const shareRow = (x) => el("div", { class: "chips" }, [copyBtn(x.link, "Bağlantıyı kopyala"), copyBtn(x.text, "Mesajı kopyala"),
      el("a", { class: "chip", href: x.wa || "https://wa.me/?text=" + encodeURIComponent(x.text), target: "_blank", rel: "noopener", text: "WhatsApp'tan gönder" })]);
    const requestForm = () => {
      const phone = input("Müşterinin cep numarası", { inputmode: "tel", maxlength: 20, placeholder: "05xx xxx xx xx" });
      const amount = input("Tutar", { inputmode: "decimal", maxlength: 12, placeholder: "ör. 1.500" });
      const note = input("Ne için", { maxlength: 200, placeholder: "ör. Yıllık sponsorlu yer" });
      const days = chips([3, 7, 14, 30].map((n) => ({ id: String(n), label: n + " gün" })), false, "7", null, null, true);
      const box = el("div", { class: "card group" }, [
        field("Müşterinin cep numarası", phone, "Numara saklanmaz. Bu numarayla giriş yapan hesap isteği Kredim'de görür."),
        field("Tutar (TL, KDV dahil)", amount), field("Ne için (müşteri görür)", note),
        el("span", { class: "small", text: "Geçerlilik" }), days.node]);
      const go = btn("İsteği oluştur", "btn primary", async () => {
        const n = kurusOf(amount.value);
        if (phone.value.replace(/\D/g, "").length < 10) { fail(box, "Müşterinin cep numarasını yaz."); return phone.focus(); }
        if (!(n > 0)) { fail(box, "Tutarı yaz (ör. 1.500 ya da 1500,50)."); return amount.focus(); }
        if (note.value.trim().length < 3) { fail(box, "Ne için olduğunu yaz; müşteri bunu görür."); return note.focus(); }
        go.disabled = true;
        box.querySelector(".aout").replaceChildren();
        let r;
        try { r = await api("POST", "/v1/admin/pay-requests", { phone: phone.value.trim(), amount_kurus: n, note: note.value.trim(), days: Number(days.get()) }); }
        catch (e) { go.disabled = false; return fail(box, e.message); }
        box.replaceChildren(...[say(`İstek oluşturuldu: ${tlk(n)}. Bağlantıyı müşteriye gönder.`, "sys"),
          el("p", { class: "small", text: r.account ? "Bu numarayla bir hesap var; müşteri giriş yapınca Kredim'de görür." : "Bu numarayla henüz hesap yok. Müşteri bağlantıyı açıp bu numarayla giriş yapınca görür." }),
          r.warning ? el("p", { class: "small", text: "Dikkat: " + r.warning }) : null,
          el("p", { class: "muted small", text: r.text }), shareRow(r),
          el("div", { class: "actions" }, [btn("Tamam", "btn", () => openAdminSettings())])].filter(Boolean));
      });
      box.append(el("div", { class: "actions" }, [go]), el("div", { class: "aout" }));
      return box;
    };
    const manualForm = () => {
      const phone = input("Müşterinin cep numarası", { inputmode: "tel", maxlength: 20, placeholder: "05xx xxx xx xx" });
      const amount = input("Tutar", { inputmode: "decimal", maxlength: 12, placeholder: "ör. 1.500" });
      const how = chips([{ id: "nakit", label: "Nakit" }, { id: "havale", label: "Banka havalesi / EFT" }], false, "havale", null, null, true);
      const on = input("Tarih", { type: "date", max: today(), value: today() });
      const ref = input("Referans", { maxlength: 100, placeholder: "Makbuz ya da banka işlem numarası" });
      const payer = input("Gönderen", { maxlength: 140, placeholder: "Parayı veren ya da gönderen" });
      const note = input("Açıklama", { maxlength: 200, placeholder: "ör. Ofiste elden ödendi" });
      const bill = billForm({});
      const box = el("div", { class: "card group" }, [
        el("p", { class: "muted small", text: "Parayı kasada ya da banka hesabında gördükten sonra yaz. Başka bir finans yöneticisi onaylayınca kredi yüklenir ve fatura kesilir. Kendi hesabına yazamazsın." }),
        field("Müşterinin cep numarası", phone, "Telefonunu doğrulamış hesap olmalı."), field("Tutar (TL, KDV dahil)", amount),
        el("span", { class: "small", text: "Nasıl geldi" }), how.node, field("Geldiği gün", on), field("Referans (isteğe bağlı)", ref),
        field("Gönderen", payer), field("Açıklama (yöneticiler görür)", note), el("span", { class: "small", text: "Fatura" }), bill.node,
        v.finance_admins < 2 ? el("p", { class: "small", text: "Şu an tek finans yöneticisi var; onay için ikinci bir finans yöneticisi gerekir." }) : null].filter(Boolean));
      box.append(el("div", { class: "actions" }, [btn("Onaya gönder", "btn primary", () => {
        const n = kurusOf(amount.value), b = bill.get();
        if (phone.value.replace(/\D/g, "").length < 10) { fail(box, "Müşterinin cep numarasını yaz."); return phone.focus(); }
        if (!(n > 0)) { fail(box, "Tutarı yaz (ör. 1.500 ya da 1500,50)."); return amount.focus(); }
        if (payer.value.trim().length < 2) { fail(box, "Parayı vereni ya da göndereni yaz."); return payer.focus(); }
        if (note.value.trim().length < 3) { fail(box, "Kısa bir açıklama yaz."); return note.focus(); }
        if (!b.name || !b.email || !b.address || !b.city) return fail(box, "Fatura için ad ya da unvan, e-posta, adres ve il gerekir.");
        send(box, "/v1/admin/manual-payments", { phone: phone.value.trim(), amount_kurus: n, method: how.get(), received_on: on.value,
          reference: ref.value.trim() || null, payer: payer.value.trim(), note: note.value.trim(), billing: b },
          `Elle ödeme kaydı (${tlk(n)}) onaya gönderildi. Başka bir finans yöneticisi onaylayınca kredi yüklenir.`);
      })]), el("div", { class: "aout" }));
      return box;
    };
    const linkCard = (x) => {
      const box = el("div", { class: "card group" }, [el("span", { class: "rhead" }, [el("b", { text: `${x.note} · ${x.amount}` }),
        el("span", { class: "tag" + (x.status === "paid" ? " shared" : ""), text: x.status_label })]),
        el("span", { class: "muted small", text: [`${x.by} · ${x.on}`, x.open ? `son gün ${x.until}` : null, x.paid_on ? `ödendi ${x.paid_on}` : null,
          x.open ? (x.account ? "hesap var" : "henüz hesap yok") : null].filter(Boolean).join(" · ") })]);
      if (!x.open) return box;
      const [cb, slot] = fold("İptal et", () => {
        const inner = el("div", { class: "card group" });
        const why = input("Gerekçe", { placeholder: "Neden iptal (denetim izine geçer)" });
        inner.append(why, el("div", { class: "actions" }, [btn("İsteği iptal et", "btn", () => {
          if (whyOk(inner, why)) send(inner, `/v1/admin/pay-requests/${x.id}/cancel`, { reason: why.value.trim() }, `${x.note} isteği iptal edildi.`);
        })]), el("div", { class: "aout" }));
        return inner;
      });
      box.append(shareRow(x), el("div", { class: "chips" }, [cb]), slot);
      return box;
    };
    const manualCard = (x) => {
      const box = el("div", { class: "card group" + (x.status === "proposed" && !x.mine && !x.own ? " hot" : "") }, [
        el("span", { class: "rhead" }, [el("b", { text: `${x.account} · ${x.amount}` }), el("span", { class: "tag" + (x.status === "approved" ? " shared" : ""), text: x.status_label })]),
        el("span", { class: "small", text: [x.method, x.received_on, x.reference, "gönderen " + x.payer].filter(Boolean).join(" · ") }),
        el("span", { class: "small", text: `Fatura: ${x.billing_name} (${x.billing_kind})` }),
        el("span", { class: "muted small", text: [`${x.mine ? "Sen önerdin" : x.by + " önerdi"} · ${x.on}`, x.note, x.code ? "kod " + x.code : null,
          x.decided_by ? `${x.decided_by} · ${x.decided_on}${x.decide_reason ? " · " + x.decide_reason : ""}` : null].filter(Boolean).join(" · ") })]);
      if (x.status !== "proposed") return box;
      if (x.mine || x.own) { box.append(el("p", { class: "muted small", text: x.own ? "Bu kayıt senin hesabına; başka bir finans yöneticisi karar verir." : "Kendi önerini onaylayamazsın; başka bir finans yöneticisi karar verir." })); return box; }
      const why = input("Gerekçe", { placeholder: "Not (reddederken zorunlu)" });
      let armed = false;
      const yes = btn("Para geldi, onayla", "btn primary", () => {
        if (!armed) { armed = true; yes.textContent = `Eminim, ${x.amount} kredi yükle`; return; }
        send(box, `/v1/admin/manual-payments/${x.id}/decide`, { accept: true, reason: why.value.trim() || null }, `${x.account} hesabına ${x.amount} kredi yüklendi; fatura sıraya alındı.`);
      });
      box.append(why, el("div", { class: "actions" }, [yes, btn("Reddet", "btn", () => {
        if (whyOk(box, why)) send(box, `/v1/admin/manual-payments/${x.id}/decide`, { accept: false, reason: why.value.trim() }, "Elle ödeme kaydı reddedildi.");
      })]), el("div", { class: "aout" }));
      return box;
    };

    const finance = !!v.prices;
    const pend = finance ? [...v.prices.filter((p) => p.pending).map((p) => ({ title: p.label, path: `/v1/admin/prices/${p.key}/decide`, p: p.pending,
      body: [el("p", { class: "small" }, [p.now ? el("span", { class: "muted", text: `Şimdi ${p.now.text} → ` }) : el("span", { class: "muted", text: "Şimdi kapalı → " }), el("b", { text: p.pending.view.text })]),
        p.pending.view.rows.length ? rows(p.pending.view.rows) : null] })),
      ...(v.policy && v.policy.pending ? [{ title: v.policy.pending.title, path: "/v1/admin/credit-policy/decide", p: v.policy.pending, body: [rows(v.policy.pending.rows)] }] : []),
      ...(v.payments && v.payments.pending ? [{ title: "Ödeme ayarları", path: "/v1/admin/payments/decide", p: v.payments.pending,
        body: [rows(v.payments.pending.rows), v.payments.pending.rules.transfer && v.payments.pending.rules.transfer.qr ? qrImg(v.payments.pending.rules.transfer.qr) : null, ...v.payments.pending.warnings.map((w) => el("span", { class: "small", text: "Dikkat: " + w }))] }] : [])] : [];
    const T = finance && v.payments ? v.payments.transfer : null;      // doğrudan havale (074); kurulmamışsa yok
    const INV = finance ? v.invoices : null;                         // faturalar (133); kurulmamışsa yok
    const PR = finance ? v.pay_requests : null;                      // müşteri ödemeleri (134); kurulmamışsa yok
    const waiting = pend.filter((x) => !x.p.mine).length + (T ? T.waiting.filter((x) => x.sent_at && !x.mine).length + T.refunds.filter((x) => !x.mine).length : 0)
      + (INV ? INV.open.filter((x) => !x.queued).length : 0) + (PR ? PR.waiting : 0);

    const parts = [el("div", { class: "phead" }, [el("h1", { text: "Kullanıcılar ve ayarlar" })]), adminTabs("/yonetim/ayarlar", v.roles, waiting)];
    if (note) parts.push(say(note, "sys"));

    /* Onay bekleyenler */
    if (finance) parts.push(section("Onay bekleyen öneriler", pend.length ? pend.map((x) => {
      const why = input("Gerekçe", { placeholder: "Gerekçe (reddederken zorunlu)" });
      const box = el("div", { class: "card group" + (x.p.mine ? "" : " hot") }, [el("span", { class: "rhead" }, [el("b", { text: x.title })]),
        ...x.body.filter(Boolean),
        el("span", { class: "muted small", text: `${x.p.mine ? "Sen önerdin" : x.p.by + " önerdi"} · ${new Date(x.p.at).toLocaleString("tr-TR", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })} · ${x.p.reason || ""}` })]);
      const decide = (accept) => () => {
        if (!accept && !whyOk(box, why)) return;
        send(box, x.path, { accept, seen: x.p.seen, reason: why.value.trim() || null }, accept ? `${x.title} onaylandı ve açıldı.` : `${x.title} önerisi reddedildi.`);
      };
      box.append(...(x.p.mine ? [el("p", { class: "muted small", text: "Kendi önerini onaylayamazsın; başka bir finans yöneticisi karar verir." })]
        : [why, el("div", { class: "actions" }, [btn("Onayla ve aç", "btn primary", decide(true)), btn("Reddet", "btn", decide(false))])]), el("div", { class: "aout" }));
      return box;
    }) : [el("p", { class: "muted small", text: "Bekleyen öneri yok." })]));
    if (T && (T.open || T.waiting.length || T.refunds.length)) parts.push(section("Gelen havaleler", [
      el("p", { class: "muted small", text: "Banka hesabında parayı görmeden onaylama. Onaylayınca kredi yüklenir ve fatura işi açılır. Kendi siparişine karar veremezsin." }),
      ...(T.waiting.length ? T.waiting.map(transferCard) : [el("p", { class: "muted small", text: "Bekleyen havale yok." })]), ...T.refunds.map(refundCard)]));
    if (PR) {
      const props = PR.manual.filter((x) => x.status === "proposed"), live = PR.links.filter((x) => x.open);
      const past = [...PR.links.filter((x) => !x.open), ...PR.manual.filter((x) => x.status !== "proposed")];
      const [rb, rslot] = fold("Ödeme isteği oluştur", requestForm), [mb, mslot] = fold("Elle ödeme kaydı", manualForm);
      rb.addEventListener("click", () => mslot.replaceChildren());
      mb.addEventListener("click", () => rslot.replaceChildren());
      parts.push(section("Müşteri ödemeleri", [
        el("p", { class: "muted small", text: "Kartla ödeme için müşteriye ödeme isteği gönder; müşteri kendi telefonundan öder, kart bilgisi sana gelmez. Nakit ya da bankaya doğrudan gelen parayı elle kaydet. İkisinde de kredi yüklenir ve fatura kendiliğinden kesilir." }),
        el("div", { class: "chips" }, [rb, mb]), rslot, mslot, ...props.map(manualCard), ...live.map(linkCard),
        ...(past.length ? [el("h3", { class: "small", text: "Son 60 gün" }), ...past.slice(0, 20).map((x) => (x.method ? manualCard(x) : linkCard(x)))] : [])]));
    }
    if (INV) parts.push(section("Faturalar", [
      el("p", { class: "muted small", text: "Fatura her ödemede kendiliğinden kesilir. Kesilmiş e-Arşiv faturası değiştirilemez: iptali BirFatura panelinde yap, burada işaretle, sonra yeniden kes." }),
      INV.note ? say(INV.note, "sys") : null,
      el("p", { class: "small", text: [`Bu ay kesilen: ${INV.counts.issued_month}`, INV.counts.failed ? `kesilemeyen: ${INV.counts.failed}` : null,
        INV.counts.pending ? `sırada: ${INV.counts.pending}` : null, INV.counts.cancelled ? `iptal edilen: ${INV.counts.cancelled}` : null,
        INV.counts.late ? `7 gün süresi dolmak üzere: ${INV.counts.late}` : null].filter(Boolean).join(" · ") }),
      ...(INV.open.length ? INV.open.map(invoiceCard) : [el("p", { class: "muted small", text: "Bekleyen ya da sorunlu fatura yok." })]),
      ...(INV.recent.length ? [el("h3", { class: "small", text: "Son kesilenler" }), ...INV.recent.map(invoiceCard)] : [])].filter(Boolean)));
    if (INV) {
      const list = el("div");
      const open = btn("Adresleri aç", "btn", async () => {
        if (list.firstChild) { list.replaceChildren(); open.textContent = "Adresleri aç"; return; }
        open.disabled = true;
        try {
          const g = await api("GET", "/v1/admin/gifts");
          list.replaceChildren(...(g.items.length ? g.items.map((x) => { const lines = [x.address, [x.district, x.city].filter(Boolean).join(" / "), x.phone].filter(Boolean);
            return el("div", { class: "lv" }, [el("b", { text: x.name }), el("span", { class: "small", text: lines.join(" · ") }), el("span", { class: "muted small", text: "İzin: " + x.given_on }),
              el("div", { class: "chips" }, [copyBtn([x.name, ...lines].join("\n"), "Adresi kopyala")])]); })
            : [el("p", { class: "muted small", text: "Hediye izni veren müşteri henüz yok." })]));
          open.textContent = "Kapat";
        } catch (e) { list.replaceChildren(say(e.message, "err")); }
        open.disabled = false;
      });
      parts.push(section("Hediye gönderebileceğin müşteriler", [
        el("p", { class: "muted small", text: "Ödeme yaparken hediye gönderilmesine ayrıca izin veren müşteriler. İznini geri alan listeden düşer. Listeyi her açışın denetim izine yazılır." }),
        el("div", { class: "actions" }, [open]), list]));
    }
    if (finance && v.finance_admins < 2) parts.push(el("p", { class: "small", text: "Şu an tek finans yöneticisi var. Önerini onaylayacak ikinci bir finans yöneticisi gerekir." }));

    /* Yöneticiler */
    if (v.admins) {
      const roleForm = (p, isNew) => {
        const pick = chips(v.role_options.map((r) => ({ id: r.id, label: r.label })), true, p.roles);
        const why = input("Gerekçe", { placeholder: "Gerekçe (denetim izine geçer)" });
        const box = el("div", { class: "card group" }, [isNew ? null : el("span", { class: "small", text: "Yetkileri" }), pick.node,
          el("p", { class: "muted small", text: v.role_options.map((r) => `${r.label}: ${r.help}.`).join(" ") }), why]
          .filter(Boolean));
        const who = p.name || "Kişi";
        box.append(el("div", { class: "actions" }, [btn(isNew ? "Yönetici yap" : "Kaydet", "btn primary", () => {
          if (!pick.get().length) return fail(box, isNew ? "En az bir yetki seç." : "En az bir yetki seç; tamamen çıkarmak için “Yöneticilikten çıkar”ı kullan.");
          if (whyOk(box, why)) send(box, `/v1/admin/people/${p.id}/roles`, { roles: pick.get(), reason: why.value.trim() }, isNew ? `${who} yönetici oldu.` : `${who} için yetkiler güncellendi.`);
        }), isNew ? null : btn("Yöneticilikten çıkar", "chip esc", () => {
          if (whyOk(box, why)) send(box, `/v1/admin/people/${p.id}/roles`, { roles: [], reason: why.value.trim() }, `${who} artık yönetici değil.`);
        })].filter(Boolean)), el("div", { class: "aout" }));
        return box;
      };
      const person = (p) => {
        const row = el("div", { class: "lv" }, [el("b", { text: (p.name || "Adı yazılmamış hesap") + (p.mine ? " (sen)" : "") }),
          el("span", { class: "small", text: p.role_labels.join(" · ") }), el("span", { class: "muted small", text: "Hesap: " + p.id })]);
        if (p.mine) row.append(el("span", { class: "muted small", text: "Kendi yetkini değiştiremezsin." }));
        else row.append(...fold("Düzenle", () => roleForm(p, false)));
        return row;
      };
      const q = input("Telefon ya da hesap kimliği", { placeholder: "Cep numarası (05…) ya da hesap kimliği", maxlength: 60 });
      const found = el("div");
      const find = btn("Bul", "btn", async () => {
        found.replaceChildren();
        if (q.value.trim().length < 3) return found.append(say("Cep numarasını ya da hesap kimliğini yaz.", "err"));
        find.disabled = true;
        try {
          const { person: p } = await api("POST", "/v1/admin/people/lookup", { query: q.value.trim() });
          if (!p) found.append(el("p", { class: "small", text: "Bu bilgiyle kayıtlı kişi yok. Numara tam mı, kişi siteye bu numarayla giriş yaptı mı?" }));
          else if (p.mine) found.append(el("p", { class: "small", text: "Bu sensin. Kendi yetkini değiştiremezsin." }));
          else if (p.roles.length) found.append(el("p", { class: "small", text: `${p.name || "Bu kişi"} zaten yönetici (${p.role_labels.join(", ")}). Yukarıdaki listeden düzenle.` }));
          else if (!p.eligible) found.append(el("p", { class: "small", text: "Bu hesabın telefonu doğrulanmamış. Kişi önce siteye numarasıyla giriş yapmalı." }));
          else found.append(el("p", { class: "small" }, ["Bulundu: ", el("b", { text: p.name || "Adı yazılmamış hesap" })]), roleForm(p, true));
        } catch (e) { found.append(say(e.message, "err")); }
        find.disabled = false;
      });
      q.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); find.click(); } });
      parts.push(section("Yöneticiler", [...v.admins.map(person),
        el("b", { class: "small", text: "Yönetici ekle" }),
        el("p", { class: "muted small", text: "Kişi siteye telefonuyla giriş yapmış olmalı. Gizlilik için ada göre arama yoktur; her arama denetim izine yazılır." }),
        el("div", { class: "arow" }, [q, find]), found]));
    }

    /* Ödeme ayarları (073, 074): kuruluşlar ve ödeme şekilleri sözlükten gelir, anahtarlar hiç gelmez */
    if (finance && v.payments) {
      const Y = v.payments;
      const yn = (label, a, b, on, cb) => { const c = chips([{ id: "1", label: a }, { id: "0", label: b }], false, on ? "1" : "0", null, cb); return { get: () => c.get() === "1", none: () => !c.get(), node: el("div", { class: "afield" }, [el("span", { class: "small", text: label }), c.node]) }; };
      const payForm = () => {
        const base = (Y.pending && Y.pending.mine && Y.pending.rules) || Y.rules;
        const opts = Y.providers.map((p) => ({ id: p.key, label: p.label }));
        const first = chips(opts, false, base.primary, null, () => paint());
        const second = chips([...opts, { id: "-", label: "Yedek yok" }], false, base.backup || "-", null, () => paint());
        const cards = Y.providers.map((p) => {
          const b = base.providers[p.key] || { enabled: false, test_mode: false, methods: [] };
          const can = p.methods.filter((m) => m.ready), wait = p.methods.filter((m) => !m.ready);
          const on = yn("Durum", "Açık", "Kapalı", b.enabled, () => paint());
          const mode = yn("Ortam", "Canlı", "Test", !b.test_mode, () => paint());
          const ways = chips(can.map((m) => ({ id: m.id, label: m.label })), true, b.methods.filter((m) => can.some((x) => x.id === m)));
          const more = el("div", { class: "agrid" }, [mode.node, el("div", { class: "afield" }, [el("span", { class: "small", text: "Ödeme şekilleri" }), ways.node,
            wait.length ? el("span", { class: "muted small", text: `${wait.map((m) => m.label).join(", ")}: bu kuruluşta henüz hazır değil.` }) : null].filter(Boolean))]);
          const note = el("p", { class: "small" });
          return { p, on, mode, ways, more, note, node: el("div", { class: "card group" }, [el("b", { text: p.label }), on.node, more, note]) };
        });
        const used = (c) => c.p.key === first.get() || c.p.key === second.get();
        const paint = () => cards.forEach((c) => {
          c.node.hidden = !used(c); c.more.hidden = !c.on.get();
          c.note.textContent = c.on.get() && !c.mode.get() && !c.mode.none() ? "Test modunda para çekilmez ama kredi yüklenir; bu yüzden yalnız yöneticiler ödeme yapabilir." : "";
          c.note.hidden = !c.note.textContent;
        });
        /* Doğrudan havale: kuruluş gerekmez; hesap bilgisi buradan gelir */
        const t0 = base.transfer || {};
        const tOn = yn("Durum", "Açık", "Kapalı", !!t0.enabled, () => { tMore.hidden = !tOn.get(); });
        const iban = input("IBAN", { maxlength: 40, placeholder: "TR.. .... .... .... .... .... ..", value: (t0.iban || "").replace(/(.{4})(?=.)/g, "$1 ") });
        const holder = input("Alıcı adı", { maxlength: 140, placeholder: "Şirket unvanı", value: t0.holder || (T && T.holder) || "" });
        const bank = input("Banka", { maxlength: 80, placeholder: "ör. banka adı", value: t0.bank || "" });
        const wait = chips([1, 3, 5, 7].map((n) => ({ id: String(n), label: n + " gün" })), false, String(t0.wait_days || 3));
        let qr = t0.qr || null;
        const qrBox = el("div", { class: "qr-pick" });
        const qrOut = el("div");
        const file = el("input", { type: "file", accept: "image/png,image/jpeg,image/webp", hidden: true, "aria-label": "Karekod görseli" });
        const paintQr = () => qrBox.replaceChildren(...(qr ? [qrImg(qr), btn("Karekodu kaldır", "chip esc", () => { qr = null; paintQr(); })] : []), btn(qr ? "Değiştir" : "Karekod görseli seç", "chip", () => file.click()));
        file.addEventListener("change", async () => {
          const f = file.files[0]; file.value = ""; qrOut.replaceChildren();
          if (!f) return;
          try { qr = await qrPng(f); paintQr(); } catch (e) { qrOut.replaceChildren(say(e.message, "err")); }
        });
        paintQr();
        const tMore = el("div", { class: "agrid" }, [field("Alıcı adı", holder), field("IBAN", iban), field("Banka", bank),
          el("div", { class: "afield" }, [el("span", { class: "small", text: "Sipariş kaç gün havaleyi beklesin" }), wait.node]),
          el("div", { class: "afield" }, [el("span", { class: "small", text: "Karekod (isteğe bağlı)" }), qrBox, file, qrOut,
            el("span", { class: "muted small", text: "Bankanın uygulamasında bu IBAN için oluşturduğun TR Karekod'un görselini, yalnız karekod kalacak biçimde kırpıp yükle. Mevzuat gereği ödeme karekodunu yalnız bankalar ve ödeme kuruluşları üretebilir; site kendisi üretmez." })])]);
        tMore.hidden = !t0.enabled;
        const tCard = T ? el("div", { class: "card group" }, [el("b", { text: "Doğrudan havale / EFT" }),
          el("span", { class: "muted small", text: "Müşteri şirketin hesabına kendi bankasından gönderir. Ödeme kuruluşu gerekmez; sen onaylayınca kredi yüklenir." }), tOn.node, tMore]) : null;
        const transfer = () => {      // boş bırakılmış kapalı bölüm ayara yazılmaz
          const t = { enabled: tOn.get(), iban: iban.value.replace(/\s/g, ""), holder: holder.value.trim(), bank: bank.value.trim(), wait_days: Number(wait.get() || 3), qr };
          return !T || (!t.enabled && !base.transfer) ? {} : { transfer: t.enabled ? t : { ...base.transfer, enabled: false } };
        };
        const why = input("Gerekçe", { placeholder: "Neden bu değişiklik? (onaylayan görür)" });
        const box = el("div", { class: "card group" }, [
          tCard,
          el("div", { class: "afield" }, [el("span", { class: "small", text: "Asıl kuruluş" }), first.node, el("span", { class: "muted small", text: "Yeni ödemeler buradan alınır." })]),
          el("div", { class: "afield" }, [el("span", { class: "small", text: "Yedek kuruluş" }), second.node, el("span", { class: "muted small", text: "Asıl kuruluş kapalıysa ya da hazır değilse kullanılır." })]),
          ...cards.map((c) => c.node), why,
          Y.pending ? el("p", { class: "small", text: "Bekleyen bir öneri var; yeni öneri onun yerine geçer." }) : null,
          el("div", { class: "actions" }, [btn("Öneriyi gönder", "btn primary", () => {
            if (!first.get()) return fail(box, "Asıl kuruluşu seç.");
            if (first.get() === second.get()) return fail(box, "Asıl ve yedek kuruluş aynı olamaz.");
            const open = cards.find((c) => used(c) && (c.on.none() || (c.on.get() && c.mode.none())));
            if (open) return fail(box, `${open.p.label}: durumu ve ortamı seç.`);
            const bad = cards.find((c) => used(c) && c.on.get() && !c.ways.get().length);
            if (bad) return fail(box, `${bad.p.label}: en az bir ödeme şekli seç.`);
            if (T && tOn.none()) return fail(box, "Doğrudan havale için açık ya da kapalı seç.");
            if (T && tOn.get() && !(iban.value.trim() && holder.value.trim().length > 1 && bank.value.trim().length > 1)) return fail(box, "Doğrudan havale: alıcı adını, IBAN'ı ve bankayı yaz.");
            const rules = { ...transfer(), primary: first.get(), backup: !second.get() || second.get() === "-" ? null : second.get(),
              providers: Object.fromEntries(cards.map((c) => [c.p.key, { enabled: used(c) && c.on.get(), test_mode: !c.mode.get(), methods: c.ways.get() }])) };
            if (whyOk(box, why)) send(box, "/v1/admin/payments/propose", { rules, reason: why.value.trim() }, "Ödeme ayarı önerin onaya gönderildi.");
          })]), el("div", { class: "aout" })].filter(Boolean));
        paint();
        return box;
      };
      const closeForm = (p) => {
        const why = input("Gerekçe", { placeholder: "Neden kapatılıyor?" });
        const box = el("div", { class: "card group" }, [el("p", { class: "small", text: "Hemen kapanır ve yeni ödeme almaz. Başlamış ödemelerin sonucu ve iadeler işlenmeye devam eder. Yeniden açmak iki finans yöneticisi ister." }), why,
          el("div", { class: "actions" }, [btn(p.key === "transfer" ? "Havaleyi kapat" : "Kuruluşu kapat", "btn", () => { if (whyOk(box, why)) send(box, `/v1/admin/payments/${p.key}/close`, { reason: why.value.trim() }, `${p.label} kapatıldı.`); })]),
          el("div", { class: "aout" })]);
        return box;
      };
      const provider = (p) => {
        const out = el("div");
        const probe = btn("Bağlantıyı sına", "chip", async () => {
          probe.disabled = true; out.replaceChildren(el("p", { class: "muted small", text: "Kuruluşa soruluyor…" }));
          try { const r = await api("POST", `/v1/admin/payments/${p.key}/check`, {}); out.replaceChildren(say(r.text, r.ok ? "sys" : "err")); }
          catch (e) { out.replaceChildren(say(e.message, "err")); }
          probe.disabled = false;
        });
        const [cb, cs] = Y.active && p.state.level !== "off" ? fold("Kapat", () => closeForm(p)) : [null, null];
        const last = p.last_paid_at ? new Date(p.last_paid_at).toLocaleString("tr-TR", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "yok";
        return el("div", { class: "lv" }, [
          el("span", { class: "rhead" }, [el("b", { text: p.label }), p.role ? el("span", { class: "tag", text: p.role === "primary" ? "Asıl" : "Yedek" }) : null,
            el("span", { class: "tag" + ({ ok: " shared", bad: " unverified", test: " unverified" }[p.state.level] || ""), text: p.state.label })].filter(Boolean)),
          rows([{ label: "Anahtarlar", value: p.keys.length && p.keys.every((k) => k.set) ? "tanımlı" : "eksik" },
            { label: "Son başarılı ödeme", value: last }, { label: "Son 7 gün", value: `${p.paid} ödendi, ${p.failed} tamamlanmadı` }]),
          ...p.problems.map((x) => el("span", { class: "small", text: x })),
          el("details", {}, [el("summary", { class: "small", text: "Bildirim adresi" }), el("p", { class: "muted small wrap", text: p.callback_url })]),
          el("div", { class: "chips" }, [probe, cb].filter(Boolean)), out, cs].filter(Boolean));
      };
      const direct = () => {
        const t = Y.rules.transfer, [cb, cs] = Y.active && T.open ? fold("Kapat", () => closeForm({ key: "transfer", label: "Doğrudan havale" })) : [null, null];
        return el("div", { class: "lv" }, [el("span", { class: "rhead" }, [el("b", { text: "Doğrudan havale / EFT" }), el("span", { class: "tag" + (T.open ? " shared" : ""), text: T.open ? "Açık" : "Kapalı" })]),
          el("span", { class: "muted small", text: t ? "Şirketin banka hesabı. Gelen parayı “Gelen havaleler” bölümünde onaylarsın." : "Hesap tanımlı değil. “" + (Y.active ? "Değişiklik öner" : "Ayarı öner") + "” ile IBAN'ı gir; ödeme kuruluşu gerekmez." }),
          t && t.qr ? qrImg(t.qr) : null, cb ? el("div", { class: "chips" }, [cb]) : null, cs].filter(Boolean));
      };
      const [b, slot] = fold(Y.active ? "Değişiklik öner" : "Ayarı öner", payForm);
      parts.push(section("Ödeme ayarları", [
        el("p", { class: "muted small", text: "Kredi yüklemesinin hangi kuruluştan, hangi ödeme şekilleriyle ve hangi banka hesabına alınacağı. Bir finans yöneticisi önerir, başka biri onaylar. Gizli anahtarlar sunucudaki .env dosyasında kalır, burada görünmez." }),
        Y.active ? null : el("span", { class: "small", text: "Henüz onaylı ayar yok; sunucudaki .env seçimi (N3_PSP) geçerli." }),
        Y.fake ? el("p", { class: "small", text: "Sunucu deneme kuruluşuyla çalışıyor (N3_PSP=fake); bu sürede buradaki ayar kullanılmaz." }) : null,
        Y.note ? el("span", { class: "small", text: "Dikkat: " + Y.note }) : null,
        rows(Y.rows), T ? direct() : null, ...Y.providers.map(provider), el("div", { class: "chips" }, [b]), slot].filter(Boolean)));
    }

    /* Kredi paketleri (075): Fiyatlar sayfasındaki kartlar; sıra listedeki sıradır */
    if (finance && v.packages) {
      const K = v.packages;
      const packForm = () => {
        const list = el("div", { class: "agrid" });
        const cards = [];                     // ekrandaki sırayla
        const move = (c, d) => {
          const i = cards.indexOf(c), j = i + d;
          if (j < 0 || j >= cards.length) return;
          cards.splice(i, 1); cards.splice(j, 0, c); paint();
          const b = d < 0 ? c.up : c.down;    // düğme uca gelip kapandıysa odak ötekine geçer
          (b.disabled ? (d < 0 ? c.down : c.up) : b).focus();
        };
        const yes = (label, on, onpick) => { const c = el("input", { type: "checkbox", onchange: onpick }); c.checked = !!on; return { node: el("label", { class: "check small" }, [c, document.createTextNode(" " + label)]), get: () => c.checked, set: (v) => { c.checked = v; } }; };
        const whole = (v) => (/^\d{1,6}$/.test(v.trim()) ? Number(v.trim()) : NaN);
        const day = (label, value) => { const x = input(label, { type: "date" }); x.value = value || ""; return x; };
        const count = (label, value, placeholder) => input(label, { inputmode: "numeric", maxlength: 6, placeholder, value: value ? String(value) : "" });
        const more1 = (title, on, kids) => el("details", { class: "small", open: !!on }, [el("summary", { text: title }), el("div", { class: "agrid" }, kids)]);
        const add = (p, at) => {
          const c = {};
          c.amount = input("Paket tutarı", { inputmode: "decimal", maxlength: 12, placeholder: "ör. 250", value: kurusText(p.amount_kurus) });
          c.bonus = input("Hediye kredi", { inputmode: "decimal", maxlength: 12, placeholder: "yok", value: p.bonus_kurus ? kurusText(p.bonus_kurus) : "" });
          c.open = chips([{ id: "1", label: "Açık" }, { id: "0", label: "Kapalı" }], false, p.open ? "1" : "0");
          c.notes = el("textarea", { rows: 3, maxlength: 600, "aria-label": "Açıklama maddeleri", placeholder: "Her satıra bir madde" });
          c.notes.value = p.notes.join("\n");
          c.title = input("Paketin adı", { maxlength: 40, placeholder: "ör. Başlangıç", value: p.name || "" });
          c.intro = input("Kısa tanıtım", { maxlength: 120, placeholder: "Bu paket kimin için?", value: p.intro || "" });
          c.badge = input("Etiket", { maxlength: 24, placeholder: "ör. Kampanya", value: p.badge || "" });
          c.star = yes("Öne çıkar (Fiyatlar'da vurgulu durur, Kredim'de seçili gelir)", p.highlight, () => { if (c.star.get()) cards.forEach((o) => { if (o !== c) { o.star.set(false); o.show(); } }); });
          // Haklar: kalem başına bir ya da birkaç satır (adet, fiyat sınırı). Sınır yalnız fiyatı türe göre değişen kalemde sorulur (092).
          c.rights = K.rights.map((x) => {
            const R = { ...x, lines: [], ask: K.limits && x.varies }, box = el("div", { class: "agrid" }), range = x.min_kurus ? (x.varies ? `Ücreti türe göre ${tlk(x.min_kurus)} ile ${tlk(x.max_kurus)} arasında.` : `Ücreti ${tlk(x.min_kurus)}.`) : "Fiyatı henüz açık değil.";
            R.line = (n, max) => {
              const L = { n: count(x.unit, n, "yok"), max: R.ask || max ? input(x.unit + " fiyat sınırı", { inputmode: "decimal", maxlength: 12, placeholder: "ör. " + (x.min_kurus ? kurusText(x.min_kurus) : "25"), value: max ? kurusText(max) : "" }) : null, info: el("span", { class: "muted small" }) };
              L.node = el("div", { class: "agrid" }, [field(R.lines.length ? "Kaç tane daha" : "Kaç " + x.unit, L.n), L.max ? field("Tanesinin ücreti en çok kaç TL olabilir", L.max) : null, L.info].filter(Boolean));
              R.lines.push(L); box.append(L.node); return L;
            };
            const had = (p.rights || []).filter((y) => y.price_key === x.key);
            if (had.length) had.forEach((y) => R.line(y.count, y.max_kurus)); else R.line(null, null);
            const plus = R.ask ? btn("Başka fiyat sınırıyla ekle", "chip", () => { R.line(null, null).n.focus(); if (R.lines.length >= 3) plus.hidden = true; }) : null;
            R.node = el("div", { class: "afield" }, [el("b", { class: "small", text: x.unit[0].toLocaleUpperCase("tr") + x.unit.slice(1) }), el("span", { class: "muted small", text: range }), box, plus ? el("div", { class: "chips" }, [plus]) : null].filter(Boolean));
            // Yazılan sınırın hangi türleri kapsadığı
            R.paint = () => { for (const L of R.lines) {
              const m = L.max && L.max.value.trim() ? kurusOf(L.max.value) : 0, inn = x.types.filter((t) => t.kurus <= m), out = x.types.filter((t) => t.kurus > m);
              const names = (list) => list.slice(0, 6).map((t) => t.label.replace(" (alt türleriyle)", "")).join(", ") + (list.length > 6 ? ` ve ${list.length - 6} tür daha` : "");
              L.info.textContent = !m || !x.types.length ? "" : !inn.length ? "Bu sınır hiçbir türü kapsamıyor." : `Kapsar: ${names(inn)}.` + (out.length ? ` Kapsamaz: ${names(out)}.` : "");
            } };
            return R;
          });
          c.lines = () => c.rights.flatMap((x) => x.lines.map((L) => ({ x, L, k: whole(L.n.value), max: L.max && L.max.value.trim() ? kurusOf(L.max.value) : null })).filter((y) => y.L.n.value.trim() && y.L.n.value.trim() !== "0"));
          c.rdays = count("Hakların geçerlilik günü", p.rights_days, "süresiz");
          c.from = day("Satış başlangıcı", p.from); c.until = day("Satışın son günü", p.until);
          c.who = chips([{ id: "", label: "Herkes" }, { id: "person", label: "Bireysel hesap" }, { id: "org", label: "İşletme ve kurum" }, { id: "licensed", label: "Meslek belgesi onaylı hesap" }], false, (p.for || [""])[0]);
          c.limit = count("Hesap başına en çok", p.limit, "sınırsız"); c.stock = count("Toplam adet", p.stock, "sınırsız");
          c.first = yes("Yalnız ilk kredi yüklemesinde alınabilsin", p.first);
          c.hidden = yes("Listede gösterme, yalnız bağlantısıyla satılsın", p.hidden);
          c.name = el("b"); c.worth = el("p", { class: "muted small" }); c.view = el("div");
          c.up = btn("Yukarı", "chip", () => move(c, -1));
          c.down = btn("Aşağı", "chip", () => move(c, 1));
          // Önizleme: Fiyatlar sayfasındaki kartın aynısı; yazdıkça değişir
          c.show = () => {
            const n = kurusOf(c.amount.value) || 0, gift = c.bonus.value.trim() ? kurusOf(c.bonus.value) || 0 : 0, credit = (k) => tlk(k).replace(" TL", "");
            c.rights.forEach((x) => x.paint());
            const rights = c.lines().filter((y) => y.k > 0);
            const title = c.title.value.trim(), tr = (iso) => iso.split("-").reverse().join(".");
            const terms = [{ person: "Yalnız bireysel hesaplar için", org: "Yalnız işletme ve kurum hesapları için", licensed: "Yalnız meslek belgesi onaylı hesaplar için" }[c.who.get()], c.first.get() ? "Yalnız ilk kredi yüklemesinde" : null,
              whole(c.limit.value) ? `Hesap başına en çok ${whole(c.limit.value)} kez` : null, c.until.value ? "Son gün " + tr(c.until.value) : null, whole(c.stock.value) ? `En çok ${whole(c.stock.value)} adet` : null];
            c.view.replaceChildren(el("div", { class: "pack" + (c.star.get() ? " pack-star" : "") }, [c.badge.value.trim() ? el("span", { class: "tag", text: c.badge.value.trim() }) : null,
              el("h2", { text: title || credit(n + gift) + " kredi" }), title ? el("p", { class: "amount", text: credit(n + gift) + " kredi" }) : null,
              c.intro.value.trim() ? el("p", { class: "muted small", text: c.intro.value.trim() }) : null,
              gift ? el("p", { class: "gift", text: `${credit(n)} + ${credit(gift)} hediye` }) : null, el("p", { class: "price", text: tlk(n) }),
              rights.length ? el("ul", { class: "rights" }, rights.map((y) => el("li", { text: `${y.k} ${y.x.unit}` + (y.max > 0 ? ` (ücreti ${tlk(y.max)}'ye kadar olanlar)` : "") }))) : null,
              el("ul", {}, [...c.notes.value.split("\n").map((x) => x.trim()), ...terms, ...K.auto_notes].filter(Boolean).map((x) => el("li", { text: x })))].filter(Boolean)));
            const known = rights.filter((y) => y.x.min_kurus), lo = known.reduce((a, y) => a + y.k * y.x.min_kurus, 0);
            const hi = known.reduce((a, y) => a + y.k * (y.max > 0 ? Math.max(y.x.min_kurus, Math.min(y.max, y.x.max_kurus)) : y.x.max_kurus), 0);
            c.worth.textContent = !rights.length ? "" : (known.length ? `Bu haklar tek tek alınsa: ${lo === hi ? tlk(lo) : tlk(lo) + " ile " + tlk(hi) + " arası"}.` : "")
              + (known.length < rights.length ? ` Fiyatı açık olmayan kalem hesaba katılmadı: ${rights.filter((y) => !y.x.min_kurus).map((y) => y.x.unit).join(", ")}.` : "");
          };
          const kids = [c.name, K.rich ? field("Paketin adı (isteğe bağlı)", c.title) : null, field("Tutar (TL, KDV dahil)", c.amount, "Ödeyen bu tutar kadar kredi alır (1 kredi = 1 TL). Her paketin tutarı farklı olmalı."),
            field("Hediye kredi (TL, isteğe bağlı)", c.bonus, "Ödenen krediye eklenir. Faturaya girmez, paraya çevrilmez; yükleme iade edilirse iptal olur."),
            el("div", { class: "afield" }, [el("span", { class: "small", text: "Durum" }), c.open.node]),
            K.rich ? more1("Paketin içindeki haklar", (p.rights || []).length, [
              el("p", { class: "muted small", text: "Kredinin üstüne verilir. Müşteri yayınlarken ya da öne çıkarırken önce bu haklar kullanılır, kredisi düşmez. İade alırsa kullandıklarının bedeli düşülür." }),
              ...c.rights.map((x) => x.node), field("Haklar kaç gün geçerli", c.rdays, "Boş bırakırsan süresizdir."), c.worth]) : null,
            K.rich ? more1("Tanıtım", p.intro || p.badge || p.highlight, [field("Kısa tanıtım", c.intro), field("Etiket", c.badge, "Kartın üstünde küçük yazı. “En çok satan” gibi bir iddia yazıyorsan doğru olmalı."), c.star.node]) : null,
            field("Açıklama maddeleri", c.notes),
            K.rich ? more1("Satış koşulları", p.from || p.until || p.for || p.limit || p.stock || p.first || p.hidden, [
              field("Satış başlangıcı", c.from, "Boşsa hemen."), field("Satışın son günü", c.until, "O gün dahil. Boşsa süresiz."),
              el("div", { class: "afield" }, [el("span", { class: "small", text: "Kim alabilir?" }), c.who.node]),
              field("Hesap başına en çok kaç kez", c.limit), field("Toplam kaç adet satılsın", c.stock, "Kalan adet müşteriye görünür. Başlangıç tarihi varsa o günden sonraki, yoksa bu tutardaki bütün satışlar sayılır."),
              c.first.node, c.hidden.node]) : null,
            el("details", { class: "small" }, [el("summary", { text: "Önizleme" }), c.view]),
            el("div", { class: "chips" }, [c.up, c.down, btn("Kopyala", "chip", () => { if (cards.length >= K.max) return; const q = c.raw(); const n = add({ ...q, amount_kurus: null, highlight: false }, cards.indexOf(c) + 1); paint(); n.amount.focus(); }),
              btn("Sil", "chip esc", () => { cards.splice(cards.indexOf(c), 1); paint(); })])];
          // Formdaki değerler, denetlenmeden (kopya ve gönderim aynı yerden okur)
          c.raw = () => {
            const out = { amount_kurus: kurusOf(c.amount.value), bonus_kurus: c.bonus.value.trim() ? kurusOf(c.bonus.value) : 0, open: c.open.get() === "1",
              notes: c.notes.value.split("\n").map((x) => x.trim()).filter(Boolean) };
            if (!K.rich) return out;
            const text = { name: c.title, intro: c.intro, badge: c.badge }, num = { limit: c.limit, stock: c.stock, rights_days: c.rdays };
            for (const [k, x] of Object.entries(text)) if (x.value.trim()) out[k] = x.value.trim();
            for (const [k, x] of Object.entries(num)) if (x.value.trim()) out[k] = whole(x.value);
            if (c.star.get()) out.highlight = true;
            if (c.first.get()) out.first = true;
            if (c.hidden.get()) out.hidden = true;
            if (c.from.value) out.from = c.from.value;
            if (c.until.value) out.until = c.until.value;
            if (c.who.get()) out.for = [c.who.get()];
            const rights = c.lines().map((y) => ({ price_key: y.x.key, count: y.k, ...(y.max === null ? {} : { max_kurus: y.max }) }));
            if (rights.length) out.rights = rights;
            return out;
          };
          c.node = el("div", { class: "card group", oninput: () => c.show(), onclick: () => c.show() }, kids.filter(Boolean));
          c.show();
          cards.splice(at === undefined ? cards.length : at, 0, c);
          return c;
        };
        const blank = { amount_kurus: null, bonus_kurus: 0, open: true, notes: [] };
        const more = btn("Boş paket ekle", "chip", () => { const c = add({ ...blank, notes: K.draft.length ? K.draft[0].notes : [] }); paint(); c.amount.focus(); });
        const ready = K.templates.length ? el("div", { class: "afield" }, [el("span", { class: "small", text: "Hazır paketten başla (tutarı sen yazarsın, her alanı değiştirebilirsin)" }),
          el("div", { class: "chips" }, K.templates.map((t) => btn(t.label, "chip", () => {
            const { label, days, ...rest } = t, iso = (n) => new Date(Date.now() + n * 864e5).toLocaleDateString("sv-SE", { timeZone: "Europe/Istanbul" });
            if (rest.highlight && cards.some((o) => o.star.get())) delete rest.highlight;      // öne çıkan paket tektir; seçilmişi bozma
            const c = add({ ...blank, ...rest, ...(days ? { from: iso(0), until: iso(days) } : {}) }); paint(); c.amount.focus();
          })))]) : null;
        const paint = () => {
          list.replaceChildren(...cards.map((c) => c.node));
          cards.forEach((c, i) => { c.name.textContent = `${i + 1}. paket`; c.up.disabled = !i; c.down.disabled = i === cards.length - 1; });
          more.hidden = cards.length >= K.max; if (ready) ready.hidden = more.hidden;
        };
        K.draft.forEach((p) => add(p));
        const read = () => {
          const seen = new Set();
          if (!cards.length) throw new Error("En az bir paket olmalı.");
          const out = cards.map((c, i) => {
            const at = `${i + 1}. paket: `, p = c.raw(), n = p.amount_kurus;
            const bad = (text, x) => { if (x) { const d = x.closest("details"); if (d) d.open = true; x.focus(); } throw new Error(at + text); };
            if (!(n >= 100 && n <= 10000000)) bad("1 ile 100.000 TL arasında bir tutar yaz.", c.amount);
            if (seen.has(n)) bad("aynı tutarda başka bir paket var.", c.amount);
            seen.add(n);
            if (!(p.bonus_kurus >= 0 && p.bonus_kurus <= n)) bad("hediye kredi, paketin tutarından fazla olamaz; hediye yoksa boş bırak.", c.bonus);
            if (!c.open.get()) bad("açık ya da kapalı seç.");
            if (p.notes.length > K.max_notes) bad(`en çok ${K.max_notes} madde yazılabilir.`, c.notes);
            if (p.notes.some((x) => x.length < 2 || x.length > 80)) bad("her madde 2 ile 80 harf arasında olmalı.", c.notes);
            for (const [k, x, t] of [["name", c.title, "ad"], ["intro", c.intro, "tanıtım"], ["badge", c.badge, "etiket"]]) if (p[k] && p[k].length < 2) bad(`${t} en az 2 harf olmalı.`, x);
            const pairs = new Set();
            for (const { x, L, k, max } of c.lines()) {
              if (!(k >= 1 && k <= 1000)) bad(`${x.unit} için 1 ile 1000 arasında tam sayı yaz.`, L.n);
              if (x.ask && max === null) bad(`${x.unit} için fiyat sınırını yaz; ücreti türe göre değişiyor.`, L.max);
              if (max !== null && !(max >= (x.min_kurus || 1) && max <= 10000000)) bad(`${x.unit} için fiyat sınırı en az ${tlk(x.min_kurus || 100)} olmalı.`, L.max);
              if (pairs.has(x.key + max)) bad(`${x.unit} aynı fiyat sınırıyla iki kez yazılmış; adetleri birleştir.`, L.n);
              pairs.add(x.key + max);
            }
            for (const [k, x, max, t] of [["rights_days", c.rdays, 3650, "hakların geçerlilik günü"], ["limit", c.limit, 100, "hesap başına alım"], ["stock", c.stock, 100000, "toplam adet"]])
              if (k in p && !(p[k] >= 1 && p[k] <= max)) bad(`${t} 1 ile ${TL.format(max)} arasında tam sayı olmalı.`, x);
            if (p.rights_days && !p.rights) bad("geçerlilik günü yazdın ama pakette hak yok.", c.rdays);
            if (p.from && p.until && p.until < p.from) bad("satışın son günü başlangıçtan önce olamaz.", c.until);
            return p;
          });
          if (!out.some((p) => p.open)) throw new Error("En az bir paket açık olmalı.");
          return out;
        };
        const why = input("Gerekçe", { placeholder: "Neden bu değişiklik? (onaylayan görür)" });
        const box = el("div", { class: "card group" }, [
          el("p", { class: "muted small", text: `Şunlar her pakete kendiliğinden eklenir, yazman gerekmez: ${K.auto_notes.join(" · ")}. Süreleri kredi politikasından gelir.` }),
          list, ready, more, why,
          v.policy.pending ? el("p", { class: "small", text: "Bekleyen bir öneri var. Kendi önerinse yenisi onun yerine geçer; başkasınınsa ve politikayı da değiştiriyorsa önce o karara bağlanır." }) : null,
          el("div", { class: "actions" }, [btn("Öneriyi gönder", "btn primary", () => {
            let packages; try { packages = read(); } catch (e) { return fail(box, e.message); }
            if (whyOk(box, why)) send(box, "/v1/admin/credit-packages/propose", { packages, reason: why.value.trim() }, "Paket önerin onaya gönderildi.");
          })]), el("div", { class: "aout" })].filter(Boolean));
        paint();
        return box;
      };
      const [b, slot] = fold("Paketleri düzenle", packForm);
      parts.push(section("Kredi paketleri", [
        el("p", { class: "muted small" }, [el("a", { href: "/fiyatlar", text: "Fiyatlar" }), " sayfasında ve Kredim'de bu sırayla görünür. Bir finans yöneticisi önerir, başka biri onaylayınca en geç bir dakika içinde yayımlanır."]),
        K.active ? null : el("p", { class: "muted small", text: "Kredi politikası henüz onaylanmadı; aşağıdaki paketler taslaktır ve sitede görünmez." }),
        ...K.items.map((p) => el("div", { class: "lv" }, [el("span", { class: "rhead" }, [el("b", { text: (p.name ? p.name + " · " : "") + tlk(p.amount_kurus) + (p.bonus_kurus ? ` + ${tlk(p.bonus_kurus)} hediye kredi` : "") }),
          el("span", { class: "tag" + (p.open && K.active ? " shared" : ""), text: !p.open ? "Kapalı" : K.active ? "Açık" : "Taslak" }),
          p.highlight ? el("span", { class: "tag", text: "Öne çıkan" }) : null, p.badge ? el("span", { class: "tag", text: p.badge }) : null].filter(Boolean)),
          p.about ? el("span", { class: "small", text: p.about }) : null,
          p.warn ? el("span", { class: "small", text: "Dikkat: " + p.warn + "." }) : null,
          K.rich && K.active ? el("span", { class: "small", text: p.stats }) : null,
          p.hidden ? el("span", { class: "small" }, ["Satış bağlantısı: ", el("a", { href: "/kredim?paket=" + p.amount_kurus, text: location.origin + "/kredim?paket=" + p.amount_kurus })]) : null,
          p.notes.length ? el("span", { class: "muted small", text: p.notes.join(" · ") }) : null].filter(Boolean))),
        el("div", { class: "chips" }, [b]), slot].filter(Boolean)));
    }

    /* Fiyatlar */
    if (finance) {
      const priceForm = (p) => {
        const fields = v.rule_fields.filter((f) => p.rule_fields.includes(f.id));     // kalemin neye göre fiyatlanabileceği sözlükten
        const saved = (p.pending && p.pending.mine && p.pending.rule) || p.rule || {};
        const r0 = p.kinds.includes(saved.kind) && (saved.kind !== "by_key" || p.rule_fields.includes(saved.field)) ? saved : {};
        const kind = chips([{ id: "fixed", label: "Sabit tutar" }, { id: "percent", label: "Yüzde" },
          { id: "by_key", label: fields.length === 1 ? fields[0].label : "Türe / işleme göre" }].filter((k) => p.kinds.includes(k.id)), false, r0.kind || "fixed", null, () => paint());
        const amount = input("Tutar", { inputmode: "decimal", placeholder: "ör. 50", value: kurusText(r0.amount_kurus) });
        const pct = input("Yüzde", { inputmode: "decimal", placeholder: "ör. 5", value: r0.bps ? String(r0.bps / 100).replace(".", ",") : "" });
        const min = input("En az", { inputmode: "decimal", placeholder: "ör. 10", value: kurusText(r0.min_kurus) });
        const max = input("En çok", { inputmode: "decimal", placeholder: "ör. 200", value: kurusText(r0.max_kurus) });
        const fld = chips(fields.map((f) => ({ id: f.id, label: f.label })), false, r0.field || (fields[0] || {}).id, null, () => { list.replaceChildren(); addRow(); paint(); });
        const dflt = input("Listede olmayanlar", { inputmode: "decimal", placeholder: p.free_quota ? "boş: ücretsiz" : "boş: satışa kapalı", value: kurusText(r0.default_kurus) });
        const list = el("div", { class: "agrid" });
        const addRow = (k, val) => {
          const opts = (fields.find((f) => f.id === fld.get()) || { options: [] }).options;
          const known = !k || opts.some((o) => o.key === k);
          const option = (o) => el("option", { value: o.key, text: o.label, selected: o.key === k });
          const groups = [...new Set(opts.map((o) => o.group || ""))];
          const key = opts.length ? el("select", { "aria-label": "Hangisi" }, [el("option", { value: "", text: "Seç…" }),
            ...(known ? [] : [option({ key: k, label: k })]),
            ...groups.flatMap((g) => { const own = opts.filter((o) => (o.group || "") === g).map(option); return g && own.length > 1 ? [el("optgroup", { label: g }, own)] : own; })])
            : input("Anahtar", { placeholder: "anahtar (ör. ayse)", value: k || "", maxlength: 80 });
          const row = el("div", { class: "arow" }, [key, input("Tutar", { inputmode: "decimal", placeholder: "Tutar (TL)", value: kurusText(val) }),
            btn("Sil", "chip esc", () => row.remove())]);
          list.append(row);
        };
        for (const [k, a] of Object.entries(r0.amounts || {})) addRow(k, a);
        if (!list.firstChild) addRow();
        const free1 = `Her hesaba ilk kaç ${p.free_bid ? "ilanda teklif" : "yayın"} ücretsiz`;
        const free = p.free_quota ? input(free1, { inputmode: "numeric", maxlength: 4, placeholder: "boş: ücretsiz hak yok", value: r0.free_first ? String(r0.free_first) : "" }) : null;
        const withFree = (r) => {
          if (!free || !free.value.trim()) return r;
          const n = numOf(free.value);
          if (!(Number.isInteger(n) && n >= 1 && n <= 1000)) throw new Error("Ücretsiz hak: 1 ile 1000 arasında bir sayı yaz ya da boş bırak.");
          return { ...r, free_first: n };
        };
        const why = input("Gerekçe", { placeholder: "Neden bu fiyat? (onaylayan görür)" });
        const slot = el("div", { class: "agrid" });
        const paint = () => {
          const k = kind.get();
          slot.replaceChildren(...(k === "fixed" ? [field("Tutar (TL, KDV dahil)", amount)]
            : k === "percent" ? [field("İşin tutarının yüzdesi (%)", pct), field("En az (TL)", min, "İşin tutarı bilinmiyorsa bu alınır."), field("En çok (TL)", max)]
            : k === "by_key" ? [fields.length > 1 ? fld.node : null, fld.get() === "type_key" ? el("p", { class: "muted small", text: "Üst türe yazdığın tutar altındaki bütün türlere geçer. Yalnız farklı olmasını istediğin alt türü ayrıca ekle." }) : null, list, btn("Satır ekle", "chip", () => addRow()), field("Listede olmayanlar (TL)", dflt, p.free_quota ? "Yukarıya eklemediğin türlerden bu tutar alınır. Boş bırakırsan o türlerden ücret alınmaz, yine yayınlanır." : "Yukarıya eklemediğin türlerden bu tutar alınır. Boş bırakırsan bu hizmet o türlere satılmaz.")].filter(Boolean)
            : [el("p", { class: "muted small", text: "Fiyatın nasıl hesaplanacağını seç." })]));
        };
        const rule = () => {
          const need = (x, name) => { const n = kurusOf(x.value); if (!(n >= 1 && n <= 10000000)) throw new Error(`${name}: 0,01 ile 100.000 TL arasında bir tutar yaz.`); return n; };
          const k = kind.get();
          if (k === "fixed") return { kind: k, amount_kurus: need(amount, "Tutar") };
          if (k === "percent") {
            const b = Math.round(numOf(pct.value) * 100);
            if (!(b >= 1 && b <= 10000)) throw new Error("Yüzde 0,01 ile 100 arasında olmalı.");
            const r = { kind: k, bps: b, min_kurus: need(min, "En az"), max_kurus: need(max, "En çok") };
            if (r.min_kurus > r.max_kurus) throw new Error("“En az”, “en çok”tan büyük olamaz.");
            return r;
          }
          if (k !== "by_key") throw new Error("Fiyatın nasıl hesaplanacağını seç.");
          const amounts = {};
          for (const row of list.children) {
            const [a, b] = row.querySelectorAll("select, input");
            const id = a.value.trim();
            if (!b.value.trim()) continue;      // tutarı yazılmamış satır öneriye girmez
            if (!/^[a-z0-9][a-z0-9_.:-]{0,79}$/.test(id)) throw new Error("Her satırda bir seçim yap.");
            if (id in amounts) throw new Error("Aynı satır iki kez yazılmış.");
            amounts[id] = need(b, "Tutar");
          }
          if (!Object.keys(amounts).length) throw new Error("En az bir satır ekle.");
          if (!fld.get()) throw new Error("Neye göre değişeceğini seç.");
          return { kind: k, field: fld.get(), amounts, default_kurus: dflt.value.trim() ? need(dflt, "Listede olmayanlar") : null };
        };
        const box = el("div", { class: "card group" }, [el("span", { class: "small", text: "Fiyat nasıl hesaplansın?" }), kind.node, slot,
          free ? field(free1, free, p.free_bid ? "Ör. 3 yazarsan her hesabın teklif verdiği ilk 3 ilandan bu ücret alınmaz, sonrakiler yukarıdaki tutarla ücretlenir." : "Ör. 3 yazarsan her hesabın ilk 3 yayınından bu ücret alınmaz, sonrakiler yukarıdaki tutarla ücretlenir. Sayım onaydan sonraki yayınlarla başlar.") : null, why,
          p.pending ? el("p", { class: "small", text: "Bu kalemde bekleyen bir öneri var; yeni öneri onun yerine geçer." }) : null,
          el("div", { class: "actions" }, [btn("Öneriyi gönder", "btn primary", () => {
            let r; try { r = withFree(rule()); } catch (e) { return fail(box, e.message); }
            if (whyOk(box, why)) send(box, `/v1/admin/prices/${p.key}/propose`, { rule: r, reason: why.value.trim() }, `${p.label}: önerin onaya gönderildi.`);
          })]), el("div", { class: "aout" })].filter(Boolean));
        paint();
        return box;
      };
      const closeForm = (p) => {
        const why = input("Gerekçe", { placeholder: "Neden kapatılıyor?" });
        const box = el("div", { class: "card group" }, [el("p", { class: "small", text: "Kapatınca bu kalemden yeni ücret alınmaz. Yeniden açmak iki finans yöneticisi ister." }), why,
          el("div", { class: "actions" }, [btn("Fiyatı kapat", "btn", () => { if (whyOk(box, why)) send(box, `/v1/admin/prices/${p.key}/close`, { reason: why.value.trim() }, `${p.label} kapatıldı.`); })]),
          el("div", { class: "aout" })]);
        return box;
      };
      parts.push(section("Fiyatlar", [
        el("p", { class: "muted small", text: "Kalemler sözlükten gelir. Bir finans yöneticisi önerir, başka bir finans yöneticisi onaylayınca fiyat açılır." }),
        ...v.prices.map((p) => {
          const [b1, s1] = fold(p.now ? "Yeni fiyat öner" : "Fiyat öner", () => priceForm(p));
          const [b2, s2] = p.now ? fold("Kapat", () => closeForm(p)) : [null, null];
          return el("div", { class: "lv" }, [el("span", { class: "rhead" }, [el("b", { text: p.label }),
            el("span", { class: "tag" + (p.now ? " shared" : ""), text: p.now ? p.now.text : "Kapalı" }), p.pending ? el("span", { class: "tag unverified", text: "Öneri bekliyor" }) : null].filter(Boolean)),
            p.description ? el("span", { class: "muted small", text: p.description }) : null,
            p.now && p.now.rows.length ? el("details", {}, [el("summary", { class: "small", text: "Tutarlar" }), rows(p.now.rows)]) : null,
            el("div", { class: "chips" }, [b1, b2].filter(Boolean)), s1, s2].filter(Boolean));
        })]));
    }

    /* Kredi politikası */
    if (finance && v.policy) {
      const P = v.policy;
      const policyForm = () => {
        const base = (P.pending && P.pending.mine && P.pending.rules) || P.rules || {};
        const show = (f) => { const x = base[f.key]; return x == null ? "" : f.unit === "tl" ? kurusText(x) : f.unit === "%" ? String(Math.round(x * 10000) / 100).replace(".", ",") : String(x); };
        const ins = P.fields.map((f) => [f, input(f.label, { value: show(f), inputmode: f.unit === "text" ? null : "decimal", maxlength: 200 })]);
        const unit = { tl: " (TL)", text: "", "%": " (%)" };
        const why = input("Gerekçe", { placeholder: "Neden bu değişiklik? (onaylayan görür)" });
        const read = ([f, i]) => {
          const t = i.value.trim();
          if (!t && f.empty) return null;
          const n = f.unit === "text" ? t : f.unit === "tl" ? kurusOf(t)
            : f.unit === "%" ? Math.round(numOf(t) * 100) / 10000 : numOf(t);
          const bad = f.unit === "text" ? !n : Number.isNaN(n) || (f.unit !== "%" && !Number.isInteger(n));
          if (bad) { i.focus(); throw new Error(`${f.label}: değeri kontrol et.`); }
          return n;
        };
        const box = el("div", { class: "card group" }, [el("div", { class: "agrid" }, ins.map(([f, i]) => field(f.label + (unit[f.unit] ?? ` (${f.unit})`), i, f.help))), why,
          P.pending ? el("p", { class: "small", text: "Bekleyen bir öneri var. Kendi önerinse yenisi onun yerine geçer; başkasınınsa önce o karara bağlanır." }) : null,
          el("div", { class: "actions" }, [btn("Öneriyi gönder", "btn primary", () => {
            let rules; try { rules = Object.fromEntries(ins.map((x) => [x[0].key, read(x)])); } catch (e) { return fail(box, e.message); }
            if (whyOk(box, why)) send(box, "/v1/admin/credit-policy/propose", { rules, reason: why.value.trim() }, "Kredi politikası önerin onaya gönderildi.");
          })]), el("div", { class: "aout" })].filter(Boolean));
        return box;
      };
      const [b, slot] = fold(P.active ? "Değişiklik öner" : "Politikayı öner", policyForm);
      parts.push(section("Kredi politikası", [el("span", { class: "rhead" }, [el("span", { class: "tag" + (P.active ? " shared" : ""), text: P.active ? "Açık" : "Kapalı: kredi yüklenemez" })]),
        P.active ? null : el("p", { class: "muted small", text: "Aşağıdaki değerler taslaktır; ikinci finans yöneticisi onaylayınca açılır." }),
        rows(P.rows), el("div", { class: "chips" }, [b]), slot].filter(Boolean)));
    }
    $("panel").replaceChildren(...parts.filter(Boolean));
    if (note) window.scrollTo({ top: 0 });
  }

  // İşletme işlemi (onayla, reddet, yanıtla) sonrası: iş sayfasında sayfa yenilenir; sohbette aynı soru
  // yeniden sorulur ve güncel liste gelir (asistan bloğu).
  let afterAct = () => refresh();

  /* ---------- Blok çizici: ekran zarfındaki blokları katalogdaki çizicilerle gösterir ----------
   * Katalog dışı blok çizilmez. Yeni bir modül yeni blok tipi getirmedikçe buraya kod eklenmez. */
  /* Tekil ilanın başlığı tabeladadır: üstünde türün sahnesi (088), yoksa logodaki adam arkasından bakar */
  const signHead = (b) => el("div", { class: "ilan-bas" + (b.scene ? "" : " duz") }, [
    b.scene ? el("picture", {}, [el("source", { media: "(prefers-reduced-motion: reduce)", srcset: `/sahne/${b.scene}.svg?duran=1` }),
      el("img", { class: "sahne", src: `/sahne/${b.scene}.svg`, alt: "",
        onerror: (e) => { const h = e.currentTarget.closest(".ilan-bas"); if (h) h.replaceWith(signHead({ ...b, scene: null })); } })])
      : null,
    el("div", { class: "tabela" }, [b.scene ? null : el("img", { class: "tabela-adam", src: "/static/tabela-adam.svg", alt: "" }), el("h1", { text: b.text })]),
    b.subtitle ? el("span", { class: "jc-status", text: b.subtitle }) : null,
    b.meta ? el("span", { class: "muted small", text: b.meta }) : null].filter(Boolean));
  /* Telefonda altta duran fiyat ve düğme: not kutusu ekrana gelince çekilir, formun üstünü örtmez */
  function barAway(bar, to) {
    if (!("IntersectionObserver" in window)) return;
    requestAnimationFrame(() => {
      const m = document.querySelector(`[data-block="${to || "message"}"]`);
      if (m) new IntersectionObserver((r) => { bar.hidden = r[r.length - 1].isIntersecting; }).observe(m);
    });
  }
  /* Kişinin kendi ürünleri ("ürünlerim"): resim, ad, fiyat, stok; dokununca kendi kaydı açılır */
  const ownGoods = (b) => el("section", { class: "fd card group", "aria-label": b.title }, [el("h3", { text: b.title }),
    el("ul", { class: "fd-list" }, b.items.map((l) => el("li", {}, [el("a", { class: "fd-item", href: l.href }, [
      l.photo ? el("img", { class: "rv-pic", src: picUrl(l.photo), alt: "", loading: "lazy" }) : el("span", { class: "rv-pic none", "aria-hidden": "true", text: [...l.label][0] || "·" }),
      el("span", { class: "fd-text" }, [el("span", { class: "fd-top" }, [el("b", { text: l.label }), l.price ? el("b", { class: "fd-price", text: l.price }) : null].filter(Boolean)),
        l.sub ? el("span", { class: "muted small", text: l.sub }) : null].filter(Boolean))])])))]);
  /* Yüklediği tek tek ürünler: satışta mı, değilse neden; satıştan çekme ve geri koyma aynı satırda. Topluca değişecekse önce sorulur. */
  function goodsCard(b) {
    const box = el("section", { class: "fd card group goodsc", "aria-label": "Ürünlerin" }), id = (r) => ({ job: r.job, sku: r.sku }), key = (r) => r.job + r.sku;
    let rows = b.rows, ask = b.change || [];
    const list = el("ul", { class: "fd-list" }), foot = el("div", { class: "actions" }), msg = el("p", { class: "small", role: "status", hidden: true });
    const tell = (text) => { msg.textContent = text; msg.hidden = !text; };
    const put = async (items, on) => {
      box.querySelectorAll("button").forEach((x) => { x.disabled = true; });
      try {
        const r = await api("POST", "/v1/goods", { items, on }), now = new Map(((r.screen && r.screen.blocks[0].rows) || []).map((x) => [key(x), x]));
        // Geri konan ürün arkada yayına hazırlanır: satır bunu söyler
        rows = rows.map((x) => now.get(key(x)) || (items.length > 1 && items.some((i) => key(i) === key(x)) ? { ...x, state: on ? "wait" : "off", note: on ? "Yayına hazırlanıyor" : "Satıştan sen çektin" } : x));
        ask = []; tell(r.reply); loadRail();
      } catch (e) { tell(e.message); }
      paint();
    };
    const btn = (text, cls, on) => el("button", { type: "button", class: "btn" + (cls ? " " + cls : ""), text, onclick: on });
    const paint = () => {
      list.replaceChildren(...rows.map((r) => el("li", {}, [el(r.href ? "a" : "div", { class: "fd-item", ...(r.href ? { href: r.href } : {}) }, [
        r.photo ? el("img", { class: "rv-pic", src: picUrl(r.photo), alt: "", loading: "lazy" }) : el("span", { class: "rv-pic none", "aria-hidden": "true", text: [...r.name][0] || "·" }),
        el("span", { class: "fd-text" }, [el("span", { class: "fd-top" }, [el("b", { text: r.name }), r.price ? el("b", { class: "fd-price", text: r.price }) : null].filter(Boolean)), el("span", { class: "muted small", text: r.note })])]),
        r.state === "wait" || ask.length === 1 ? null : el("div", { class: "actions" }, [r.state === "on" ? btn("Satıştan çek", "", () => put([id(r)], false)) : btn("Satışa geri koy", "", () => put([id(r)], true))])].filter(Boolean))));
      foot.hidden = !ask.length;
      foot.replaceChildren(...(ask.length ? [btn(b.on ? "Evet, satışa koy" : "Evet, satıştan çek", "primary", () => put(ask, b.on)), btn("Vazgeç", "", () => { ask = []; paint(); })] : []));
    };
    paint();
    const more = b.total - b.rows.length;
    box.append(foot, msg, list, ...(more > 0 ? [el("p", { class: "muted small", text: `${more.toLocaleString("tr-TR")} ürün daha var. Adıyla yazarsan onu getiririm.` })] : []));
    return box;
  }
  const BLOCKS = {
    goods: goodsCard,
    promos: (b) => section(b.title || "Kampanyaların", b.data.map((p) => promoCard(p, false, true))),
    header: (b) => (b.sign ? signHead(b) : el("div", {}, [
      b.cover ? el("img", { class: "biz-cover", src: b.cover_src || picUrl(b.cover), alt: b.cover_alt || "" }) : null,
      b.logo ? el("img", { class: "biz-logo" + (b.cover ? " on-cover" : ""), src: b.logo_src || picUrl(b.logo), alt: b.logo_alt || b.text + " logosu" }) : null,
      el("div", { class: "jc-head" }, [el("h1", { class: "jc-title", text: b.text }),
        b.subtitle ? el("span", { class: "jc-status", text: b.subtitle }) : null].filter(Boolean)),
      b.meta ? el("span", { class: b.meta.startsWith("✓ ") ? "tag shared seal" : "muted small", text: b.meta }) : null].filter(Boolean))),
    product: (b) => {
      // Seçilenler nota yazılır; tutarı olmayan üründe not fiyat sorusuyla başlar
      const asks = b.amount || !b.button ? "" : "Fiyatı nedir?";
      const choose = (note, picked) => {
        const m = document.querySelector('[data-block="message"]'), o = document.querySelector('[data-block="order"]');
        if (m && m.choose) m.choose([asks, note].filter(Boolean).join(" "));
        if (o && o.choose && picked) o.choose(picked);
      };
      const price = () => el("b", { class: b.amount ? "pr-money" : "pr-none", text: b.price || "Fiyat yazılmamış" });
      const go = () => el("button", { type: "button", class: "btn primary", text: b.button, onclick: () => {
        const o = b.opens === "order" ? document.querySelector('[data-block="order"]') : null;
        if (o) { o.hidden = false; return o.scrollIntoView({ behavior: "smooth", block: "start" }); }
        const m = document.querySelector('[data-block="message"]');
        if (!m) return;
        if (!m.querySelector(".iform")) { if (asks && !m.chosen()) choose(""); m.querySelector("button").click(); }
        m.scrollIntoView({ behavior: "smooth", block: "center" });
      } });
      const bar = b.button ? el("div", { class: "pr-bar" }, [price(), go()]) : null;
      if (bar) barAway(bar, b.opens);
      return el("div", { class: "pr-head pr-live" }, [
        (b.crumbs || []).length ? el("nav", { class: "pr-crumbs", "aria-label": "Konum" }, b.crumbs.map((c) => el("a", { href: c.href, text: c.label }))) : null,
        el("span", { class: "tag", text: b.tag }), el("h1", { text: b.text }), price(),
        b.options.length ? productOptions(b.options, b.pick ? choose : null) : null,
        b.seller ? el("div", { class: "pr-seller" }, [el("b", { text: b.seller.title }), b.seller.sub ? el("span", { text: b.seller.sub }) : null,
          b.seller.note ? el("span", { class: "muted small", text: b.seller.note }) : null].filter(Boolean)) : null,
        b.button ? go() : null,
        b.meta ? el("span", { class: "muted small", text: b.meta }) : null, bar].filter(Boolean));
    },
    details: (b) => el("section", { class: "card group pr-details" + (b.stacked ? " stacked" : "") }, [el("h2", { text: b.title }), b.text ? el("p", { text: b.text }) : null,
      (b.rows || []).length ? BLOCKS.facts(b) : null].filter(Boolean)),
    photos: (b) => {
      const link = el("a", { class: "foto", target: "_blank", rel: "noopener" }, [el("img", { alt: b.alt })]);
      const strip = b.items.length > 1 ? el("div", { class: "foto-serit" }, b.items.map((id, n) => el("button", { type: "button",
        "aria-label": `${n + 1}. resmi göster`, onclick: () => show(n) }, [el("img", { src: picUrl(id), alt: "", loading: "lazy" })]))) : null;
      const show = (n) => {
        link.href = link.firstChild.src = picUrl(b.items[n]);
        if (strip) [...strip.children].forEach((x, i) => x.setAttribute("aria-current", String(i === n)));
      };
      show(0);
      return el("div", { class: "fotolar" }, [link, strip].filter(Boolean));
    },
    rating: (b) => el("p", { class: "small stars-t", text: `★ ${String(b.avg).replace(".", ",")} · ${b.count} doğrulanmış yorum` }),
    text: (b) => el("p", { text: b.text }),
    calls: (b, c) => {
      const box = el("div", { class: "calls" }, b.items.map((i, n) => (i.tel
        ? el("a", { class: "btn" + (n ? "" : " primary"), href: "tel:" + i.tel, text: i.label })
        : el("button", { type: "button", class: "btn" + (n ? "" : " primary"), text: i.label, onclick: (e) => callTo(e.currentTarget, i.to) }))));
      const wrap = el("div", { class: "calls-box" }, [box]);
      if (!c.preview && b.items.some((i) => i.to === "booking")) nextFree(c.x).then((t) => {
        if (t) wrap.prepend(el("p", { class: "small calls-next" }, ["En yakın boş saat: ", el("b", { text: t })]));
      }).catch(() => {});
      return wrap;
    },
    offerings: (b) => offeringList(b.items),
    results: (b) => foundList(b),
    facts: (b) => el("ul", { class: "summary" }, b.rows.map((r) => el("li", {}, [el("span", { class: "k", text: r.k }), el("span", { class: "v", text: r.v })]))),
    notice: (b) => el("p", { class: b.emphasis === "quiet" ? "muted small" : "small", text: b.text }),
    contact: (b, c) => el("div", { class: "card biz-contact" }, [el("h3", { text: b.title }),
      b.phone ? el("a", { class: "btn", href: "tel:" + b.phone, text: "Ara: " + (b.phone_text || b.phone) }) : null,
      b.address ? el("a", { class: "btn", target: "_blank", rel: "noopener noreferrer", text: "Yol tarifi", href: "https://www.google.com/maps/search/?api=1&query="
        + encodeURIComponent([b.address, ...["district", "city"].map((k) => ((c.x.business || {}).place || {})[k])].filter(Boolean).join(", ")) }) : null,
      b.address ? el("span", { class: "small", text: b.address }) : null].filter(Boolean)),
    links: (b) => b.items.some((l) => l.price) ? ownGoods(b) : el("div", { class: "card group" }, [b.title ? el("h3", { text: b.title }) : null,
      ...b.items.map((l) => l.button ? el("div", { class: "ownrow" }, [el("span", { class: "muted small", text: l.sub || "" }), el("a", { class: "btn primary", href: l.href, text: l.label })])
        : l.job ? jobLink(l, b.items.length === 1) : el("a", { class: "plink", href: l.href }, [el("span", { text: l.label }), l.sub ? el("span", { class: "muted small", text: l.sub }) : null].filter(Boolean)))].filter(Boolean)),
    guide: (b) => el("div", { class: "card group", "data-guide": b.trade }, [b.title ? el("h3", { text: b.title }) : null,
      ...b.items.map((x) => el("button", { type: "button", class: "plink tap", onclick: (ev) => openPlace(x.place, "customer", ev.currentTarget, b.trade) },
        [el("span", { text: x.name }), x.sub ? el("span", { class: "muted small", text: x.sub }) : null].filter(Boolean)))].filter(Boolean)),
    job: (b) => jobControl(b),
    action: (b) => el("a", { class: "btn" + (b.emphasis === "primary" ? " primary" : ""), href: b.href, text: b.label }),
    booking: (b, c) => titled(bookingCustomer({ ...c.x, booking: b.data }, c.tid), b.title),
    rental: (b, c) => titled(rentalCustomer({ ...c.x, rental: b.data }, c.tid), b.title),
    order: (b, c) => {
      if (!b.data.terms) return titled(orderCustomer({ ...c.x, order: b.data }, c.tid), b.title);
      const card = buyCard(c.x.listing_id, { intentId: c.tid });      // ürün ilanı: "Satın al"a dokununca açılır
      card.hidden = true;
      return titled(card, b.title);
    },
    bidding: (b, c) => bidBox(c.x.listing_id, b.data),
    message: (b, c) => {
      const q = el("div", { class: "card group" }, [el("h3", { text: b.title || "Mesaj bırak" }),
        b.help ? el("p", { class: "muted small", text: b.help }) : null].filter(Boolean));
      const open = el("button", { type: "button", class: "btn" + (b.emphasis === "primary" ? " primary" : ""), text: b.button || "Mesaj bırak", onclick: () => {
        open.remove(); q.append(interestForm(c.x, c.tid, q, !!b.help));
      } });
      q.pick = (name) => {
        if (open.isConnected) open.click();
        const note = q.querySelector("[aria-label=Not]");
        if (name && note && (!note.value || note.dataset.auto === note.value)) note.value = note.dataset.auto = `${name} hakkında bilgi almak istiyorum.`;
      };
      // Ürün ilanında seçilen beden, renk: form açılmaz, açılınca nota yazılı gelir
      let want = "";
      const fill = () => {
        const note = q.querySelector("[aria-label=Not]");
        if (note && (!note.value || note.dataset.auto === note.value)) note.value = note.dataset.auto = want;
      };
      q.choose = (t) => { want = t; fill(); };
      q.chosen = () => want;
      open.addEventListener("click", fill);
      q.append(open);
      return q;
    },
    ask: (b, c) => {
      const box = el("div", { class: "card group agent-ask" }, [
        el("h3", {}, [document.createTextNode(b.title || "Sorunuz mu var?"), el("span", { class: "tag", text: "Yapay zekâ · " + b.agent })]),
        b.help ? el("p", { class: "muted small", text: b.help }) : null].filter(Boolean));
      const log = el("div", { class: "agent-ask-log" });
      const q = el("input", { type: "text", maxlength: 200, placeholder: "Ya da kısaca sorun (ör. saç kesimi ne kadar?)", "aria-label": "Sorunuz" });
      const goTo = (key) => {
        const t = document.querySelector(`[data-block="${key}"]`);
        if (!t) return;
        t.scrollIntoView({ behavior: "smooth", block: "start" });
        if (key === "message") { const o = t.querySelector("button"); if (o && !t.querySelector(".iform")) o.click(); }
      };
      const NEXT = { booking: "Randevu al", rental: "Kirala", order: "Sipariş ver", message: "Mesaj bırak" };
      const ask = async (body, label, btn) => {
        if (btn) btn.disabled = true;
        const row = el("div", { class: "agent-ask-row" }, [el("p", { class: "small agent-ask-q", text: label })]);
        log.append(row);
        try {
          const r = await api("POST", `/v1/listings/${encodeURIComponent(c.x.listing_id)}/ask`, body);
          row.append(el("p", { class: "small agent-ask-a", text: r.text }));
          if (r.next && NEXT[r.next] && document.querySelector(`[data-block="${r.next}"]`))
            row.append(el("button", { type: "button", class: "chip", text: NEXT[r.next], onclick: () => goTo(r.next) }));
        } catch (e) { row.append(say(e.message, "err")); }
        finally { if (btn) btn.disabled = false; }
      };
      const chips = el("div", { class: "rbtns-row" }, (b.topics || []).map((t) => {
        const x = el("button", { type: "button", class: "chip", text: t.label });
        x.onclick = () => ask({ topic: t.key }, t.label, x);
        return x;
      }));
      const send = el("button", { type: "button", class: "btn", text: "Sor" });
      const fire = () => { const v = q.value.trim(); if (!v) return; q.value = ""; ask({ question: v }, v, send); };
      send.onclick = fire;
      q.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); fire(); } });
      box.append(chips, log, el("div", { class: "agent-ask-in" }, [q, send]));
      return box;
    },
    reviews: (b) => reviewsBox(b.data),
    booking_requests: (b) => bookingRequests(b.data || [], b.slots !== false),
    order_requests: (b) => orderRequests(b.data || []),
    owner_reviews: (b) => ownerReviews(b.data || []),
    plan: (b) => {
      const box = el("div", { class: "card group hot" }, [el("h3", { text: b.title || "Onayın gerekiyor" }),
        el("ul", { class: "summary" }, b.steps.map((t) => el("li", {}, [el("span", { class: "v", text: t })])))]);
      const msg = el("div", { class: "say" });
      const answer = (accept) => async () => {
        for (const x of acts.querySelectorAll("button")) x.disabled = true;
        try {
          const r = await api("POST", `/v1/assistant/plans/${encodeURIComponent(b.plan_id)}`, { accept });
          acts.replaceWith(say(r.reply || "Tamam."));
          if (accept) repaintTool();
        } catch (e) { for (const x of acts.querySelectorAll("button")) x.disabled = false; msg.replaceChildren(say(e.message, "err")); grew(); }
      };
      const acts = el("div", { class: "actions" }, [
        el("button", { type: "button", class: "btn primary", text: "Onayla", onclick: answer(true) }),
        el("button", { type: "button", class: "btn", text: "Vazgeç", onclick: answer(false) })]);
      box.append(acts, msg);
      return box;
    },
  };
  /* Süreli teklif toplama (140): en yüksek teklif, kalan süre, teklif formu; bitince sonucu. Tutarı ve süreyi sunucu denetler;
     ekran açıkken kendini yeniler, saat farkı sunucunun saatine göre düzeltilir. */
  const bidTl = (n) => Number(n || 0).toLocaleString("tr-TR") + " TL";
  const bidEnd = (t) => new Date(t).toLocaleString("tr-TR", { day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" });
  function bidLeft(ms) {
    const s = Math.max(0, Math.floor(ms / 1000)), d = Math.floor(s / 86400), h = Math.floor(s / 3600) % 24, m = Math.floor(s / 60) % 60, two = (n) => String(n).padStart(2, "0");
    return d ? `${d} gün ${h} saat` : h ? `${h} saat ${m} dk` : `${m}:${two(s % 60)}`;
  }
  const bidMoney = (label, value) => {
    const inp = el("input", { type: "text", inputmode: "numeric", autocomplete: "off", class: "money", "aria-label": label, maxlength: 13 });
    const group = () => { const d = inp.value.replace(/\D/g, "").slice(0, 10); inp.value = d ? Number(d).toLocaleString("tr-TR") : ""; };
    inp.addEventListener("input", group);
    inp.num = () => Number(inp.value.replace(/\D/g, ""));
    inp.put = (n) => { inp.value = n ? String(n) : ""; group(); inp.dispatchEvent(new Event("change")); };
    inp.put(value);
    return inp;
  };
  function bidBox(listingId, first) {
    const url = `/v1/listings/${encodeURIComponent(listingId)}/bids`;
    const box = el("section", { class: "card bid", "aria-label": "Teklifler" });
    const label = el("span", { class: "bid-k" }), amount = el("b", { class: "bid-v", "aria-live": "polite" }), count = el("span", { class: "bid-s" });
    const more = el("button", { type: "button", class: "link-btn bid-open", "aria-expanded": "false", onclick: () => openList(list.hidden) }), list = el("div", { class: "bid-list", hidden: true });
    const left = el("b", { class: "bid-left" }), ends = el("span", { class: "bid-s" });
    const guard = el("div", { class: "bid-guard", hidden: true });      // güvenceli ilan: ayrılan depozito ya da sahibine önerisi
    const mine = el("p", { class: "bid-me" }), act = el("div", { class: "bid-act" }), msg = el("div", { class: "say", "aria-live": "polite" });
    let v = null, skew = 0, timer = 0, tick = 0, form = null;
    const now = () => Date.now() + skew;
    const over = () => !v || v.status !== "open";
    const low = () => !!v && v.best === "low";      // ters ihale: tavandan aşağı, en düşük kazanır
    const who = () => (low() ? "Alıcı" : "Satıcı");
    function take(x) {
      const was = v;
      v = x; skew = Date.parse(x.now) - Date.now();
      const open = x.status === "open";
      label.textContent = open ? (x.bids ? (low() ? "En düşük teklif" : "En yüksek teklif") : low() ? "Tavan fiyat" : "Başlangıç fiyatı") : { sold: low() ? "Tamamlandı" : "Satıldı", won: "Kazanan teklif", unsold: low() ? "Teklif gelmedi" : "Satılmadı", cancelled: "İlan kaldırıldı", dropped: x.silent ? (low() ? "Alıcı cevap vermedi" : "Satıcı cevap vermedi") : low() ? "Tamamlanmadı" : "Satış tamamlanmadı" }[x.status];
      amount.textContent = x.bids || open ? bidTl(x.top || x.start) : "";
      amount.hidden = !amount.textContent;
      count.textContent = x.bids ? "" : open ? "Henüz teklif yok" : "Teklif gelmedi";
      count.hidden = !!x.bids;
      more.hidden = !x.bids;
      moreText();
      amount.classList.toggle("go", !!x.bids);
      if (!list.hidden && was && (was.bids !== x.bids || was.status !== x.status)) openList(true);
      ends.textContent = open ? `${bidEnd(x.ends_at)} biter` : `${bidEnd(x.ends_at)} bitti`;
      mine.textContent = x.line || "";
      mine.hidden = !x.line;
      mine.className = "bid-me" + (x.leading || x.won ? " ok" : " warn");
      if (!was || was.status !== x.status || was.leading !== x.leading || was.answer_by !== x.answer_by || was.can_deny !== x.can_deny || was.next_left !== x.next_left || JSON.stringify(was.offer) !== JSON.stringify(x.offer) || JSON.stringify(was.steps) !== JSON.stringify(x.steps) || JSON.stringify(was.talk) !== JSON.stringify(x.talk)) paintAct();
      else if (form) form.raise();
      paintGuard();
      clock();
    }
    async function setGuard(on, kurus, places) { take(await api("POST", url + "/deposit", { on, expected_kurus: kurus || null, places: places || null })); }
    function paintGuard() {
      const g = v.deposit;
      guard.hidden = !g || (!v.own && g.state !== "on");
      if (guard.hidden) return guard.replaceChildren();
      const err = el("span", { class: "small warn" });
      if (g.state === "on") return guard.replaceChildren(el("b", { text: `Güvenceli ilan · ${g.places ? `${g.places} kişilik, ` : ""}${g.amount}` }), el("span", { class: "small", text: g.say }),
        ...(v.own && g.ask && !over() ? [el("button", { type: "button", class: "btn", text: "Depozito ekle", onclick: () => askGuard(g.ask, "Depozito ekliyorsun") })] : []),
        ...(v.own && !v.bids && !over() ? [el("button", { type: "button", class: "link-btn", text: "Depozitodan vazgeç", onclick: async (ev) => {
          ev.target.disabled = true;
          try { await setGuard(false); } catch (e) { ev.target.disabled = false; err.textContent = e.message; }
        } }), err] : []));
      if (g.state !== "offer") return guard.replaceChildren(el("span", { class: "small", text: g.say }));
      guard.replaceChildren(el("b", { text: "Teklif verenlere güven ver" }), el("span", { class: "small", text: `İstersen kişi başı ${g.ask.unit} depozito ayır. İlanında “Güvenceli ilan” yazar, kazanana yazarsan tamamı sana döner.` }),
        el("button", { type: "button", class: "btn", text: "Depozito ayır", onclick: () => askGuard(g.ask, "Depozito ayırıyorsun") }));
    }
    /* Kaç teklif veren için depozito: seçenekler işlem kaydından, tutar kişi başı pay ile çarpılmış gelir. */
    function askGuard(ask, head) {
      const d = dialog(head, v.title);
      let pick = ask.sizes.find((s) => s.enough) || ask.sizes[0];
      const poor = el("div", { class: "bid-poor" }, [el("p", { class: "small warn", text: `Kredin ${ask.available}. Önce kredi yükle, sonra bu sayfaya dön.` }), el("a", { class: "btn", href: "/kredim", target: "_blank", rel: "noopener", text: "Kredi yükle" })]);
      const go = el("button", { type: "button", class: "btn primary", onclick: async () => {
        go.disabled = true;
        try { await setGuard(true, ask.unit_kurus, pick.places); d.close(true); } catch (e) { go.disabled = false; d.err(e.message); }
      } });
      const chips = el("div", { class: "chips", role: "group", "aria-label": "Kaç teklif veren için" }, ask.sizes.map((s) => el("button", { type: "button", class: "chip", text: `${s.places} kişi · ${s.amount}`, onclick: () => { pick = s; paint(); } })));
      const paint = () => {
        [...chips.children].forEach((c, i) => { const on = ask.sizes[i] === pick; c.classList.toggle("on", on); c.setAttribute("aria-pressed", String(on)); });
        poor.hidden = pick.enough;
        go.textContent = `Kabul ediyorum, ${pick.amount} ayır`;
      };
      paint();
      d.body.append(el("b", { text: "Kaç teklif veren için?" }), chips, el("ul", { class: "terms small" }, ask.terms.map((t) => el("li", { text: t }))), poor, go);
    }
    /* Teklifler tek tek: tutar, başlangıçtan farkı, zamanı. İlan sahibine teklif verenin sırası ve tamamladığı iş sayısı da gelir; adı gelmez. */
    const moreText = () => { more.textContent = `${v.bids} teklif · ${v.bidders} kişi · ${list.hidden ? "Ayrıntıları gör" : "Kapat"}`; };
    async function openList(on) {
      list.hidden = !on;
      more.setAttribute("aria-expanded", String(on));
      moreText();
      if (!on) return;
      let rows;
      try { rows = (await api("GET", url + "/all")).bids; }
      catch (e) { return list.replaceChildren(say(e.message, "err")); }
      list.replaceChildren(...rows.map((b, i) => {
        const gap = Math.abs(v.start - b.amount), tag = b.won ? "Kazandı" : i === 0 && !over() ? (low() ? "En düşük" : "En yüksek") : "";
        const who = b.mine ? "Senin teklifin" : b.who ? `${b.who}. teklif veren · numarası doğrulanmış` + (b.done ? ` · burada ${b.done} iş tamamladı` : b.done === 0 ? " · burada henüz iş tamamlamadı" : "")
          + (b.left ? ` · ${b.left} kez kazanıp tamamlamadı` : "") + (b.failed ? ` · ${b.failed} ilan sahibi işin tamamlanmadığını söyledi` : "") : "";
        return el("div", { class: "bid-row" }, [
          el("div", { class: "bid-line" }, [el("span", {}, [el("b", { text: bidTl(b.amount) }), tag ? el("span", { class: "bid-tag", text: tag }) : null].filter(Boolean)), el("span", { class: "bid-s", text: bidEnd(b.at) })]),
          who ? el("span", { class: "bid-s", text: who }) : null,
          b.note ? el("span", { class: "bid-note", text: `Şartı: ${b.note}` }) : null,
          el("span", { class: "bid-s", text: gap ? `${low() ? "Tavan fiyattan" : "Başlangıçtan"} ${bidTl(gap)} ${low() ? "düşük" : "yüksek"}` : low() ? "Tavan fiyattan" : "Başlangıç fiyatından" })].filter(Boolean));
      }), ...(v.bids > rows.length ? [el("span", { class: "bid-s", text: `En iyi ${rows.length} teklif görünüyor.` })] : []));
    }
    amount.addEventListener("click", () => { if (v && v.bids) openList(list.hidden); });
    function clock() {
      left.textContent = over() ? "Süre bitti" : bidLeft(Date.parse(v.ends_at) - now());
      left.classList.toggle("soon", !over() && Date.parse(v.ends_at) - now() < 3600e3);
    }
    async function load() { try { take(await api("GET", url)); } catch (_) { /* eldeki görünüm kalır */ } }
    function plan() {
      clearTimeout(timer);
      if (over()) return;
      const rest = Date.parse(v.ends_at) - now();
      timer = setTimeout(async () => {
        if (!box.isConnected) return;
        if (!document.hidden) await load();
        plan();
      }, Math.max(1500, Math.min(rest < 3e5 ? 4000 : 15000, rest + 1200)));
    }
    function paintAct() {
      form = null;
      msg.replaceChildren();
      if (v.status === "open") {
        if (v.own) return act.replaceChildren(el("p", { class: "muted small", text: `Kendi ilanına teklif veremezsin. Süre bitince en ${low() ? "düşük" : "yüksek"} teklifi verenin adı sana görünür, buradan yazışırsınız.` }));
        if (v.leading) return act.replaceChildren(el("p", { class: "muted small", text: "Biri seni geçerse buradan yeniden teklif verebilirsin." }));
        if (!v.next) return act.replaceChildren(el("p", { class: "muted small", text: "Daha düşük teklif verilemez. Süre bitince en düşük teklif kazanır." }));
        form = bidForm(); return act.replaceChildren(form.node);
      }
      act.replaceChildren(...(v.won && v.steps && v.status === "won" ? [winner()] : [
        v.offer && v.offer.mine ? offered() : null, v.own && (v.next_left || v.offer) ? nextUp() : null,
        v.talk && v.talk.unread ? el("div", { class: "actions" }, [dealButton(v.talk, load)]) : null,
        v.can_deny ? called("İlan sahibi işin seninle tamamlanmadığını söyledi. Doğru değilse 3 gün içinde bildir, senin sözün de kaydolur.") : null].filter(Boolean)));
    }
    function bidForm() {
      const inp = bidMoney("Teklifin (TL)", v.next), chips = el("div", { class: "rbtns-row" }), hint = el("p", { class: "muted small" });
      const fee = el("p", { class: "muted small bid-fee" }), past = el("p", { class: "bid-past" });
      const open = el("button", { type: "button", class: "btn primary" });
      const label2 = () => { open.textContent = inp.num() ? `${bidTl(inp.num())} teklif ver` : "Teklif ver"; };
      inp.addEventListener("input", label2); inp.addEventListener("change", label2);
      const edge = low() ? "En çok" : "En az", bad = () => !inp.num() || (low() ? inp.num() > v.next : inp.num() < v.next);
      const raise = () => {
        hint.textContent = `${edge} ${bidTl(v.next)}` + (low() ? ". En düşük teklif kazanır." : "");
        chips.replaceChildren(...[0, 1, 4].map((n) => v.next + (low() ? -n : n) * v.step).filter((n) => n > 0)
          .map((n) => el("button", { type: "button", class: "chip", text: bidTl(n), onclick: () => inp.put(n) })));
        if (bad() && document.activeElement !== inp) inp.put(v.next);
        fee.textContent = v.fee ? v.fee.say : ""; fee.hidden = !v.fee;
        past.textContent = [v.owner_silent ? `Bu ${low() ? "alıcı" : "satıcı"} daha önce ${v.owner_silent} ilanında kazanana yazmadı.` : "",
          v.owner_quit ? `${v.owner_silent ? "" : `Bu ${low() ? "alıcı" : "satıcı"} daha önce `}${v.owner_quit} ilanında teklif aldıktan sonra vazgeçti.` : "",
          v.owner_failed ? `${v.owner_silent || v.owner_quit ? "" : `Bu ${low() ? "alıcı" : "satıcı"} daha önce `}${v.owner_failed} ilanında anlaştığı işi tamamlamadı.` : "",
          v.owner_denied ? `${v.owner_denied} ilanında kazananla sözleri çelişti.` : ""].filter(Boolean).join(" "); past.hidden = !past.textContent;
        label2();
      };
      open.addEventListener("click", () => {
        if (bad()) return msg.replaceChildren(say(`${edge} ${bidTl(v.next)} yazmalısın.`, "err"));
        msg.replaceChildren();
        send(inp.num());
      });
      raise();
      return { raise, node: el("div", { class: "iform" }, [el("label", { class: "bid-in" }, [el("span", { class: "small", text: "Teklifin" }), el("span", { class: "bid-tl" }, [inp, el("span", { text: "TL" })])]), hint, past, chips, fee, open]) };
    }
    // Son adım ayrı pencerede: tutar bir kez daha görünür, koşullar okunur. Teklif geri alınmaz.
    function send(n) {
      const fee = v.fee || null, due = !!fee && fee.state === "due";      // kişinin gördüğü ücret: sunucu başka bir tutar almaz
      const d = dialog(`${bidTl(n)} teklif veriyorsun`, v.title);
      const name = el("input", { type: "text", maxlength: 60, placeholder: "Adın soyadın", "aria-label": "Adın soyadın", autocomplete: "name" });
      const phone = el("input", { type: "tel", maxlength: 24, placeholder: "05xx xxx xx xx", "aria-label": "Telefonun", autocomplete: "tel" });
      const note = el("textarea", { maxlength: 300, rows: 2, placeholder: low() ? "Şartın (isteğe bağlı): malzeme dahil, 3 günde biter" : "Şartın (isteğe bağlı): cumartesi gelip alırım", "aria-label": "Şartın" });
      const ok = el("input", { type: "checkbox" });
      const go = el("button", { type: "button", class: "btn primary", text: `${bidTl(n)} teklifi gönder` + (due ? ` · ücret ${fee.amount}` : ""), onclick: async () => {
        if (name.value.trim().length < 2 || !phone.value.trim()) return d.err("Adını ve telefonunu yaz.");
        if (!ok.checked) return d.err("Önce koşulları onayla.");
        go.disabled = true;
        try { const x = await api("POST", url, { amount: n, name: name.value.trim(), phone: phone.value.trim(), note: note.value.trim() || null, fee_kurus: due ? fee.amount_kurus : null, consent: true }); d.close(true); take(x); plan(); }
        catch (e) { go.disabled = false; d.err(e.message); load(); }
      } });
      d.body.append(el("ul", { class: "terms small" }, v.terms.map((t) => el("li", { text: t }))), name, phone, note,
        ...(fee ? [el("p", { class: "small bid-fee", text: fee.say })] : []),
        ...(due && !fee.enough ? [el("p", { class: "small warn", text: `Kredin ${fee.available}. Önce kredi yükle, sonra bu sayfaya dön.` }), el("a", { class: "btn", href: "/kredim", target: "_blank", rel: "noopener", text: "Kredi yükle" })] : []),
        el("label", { class: "check small" }, [ok, document.createTextNode(" Koşulları okudum. Kazanırsam tam adım yalnız " + (low() ? "alıcıya" : "satıcıya") + " gösterilsin; numaram kimseye gösterilmesin. Kısaltılmış adımı, tutarımı ve şartımı öteki teklif verenler de görsün.")]), go);
      name.focus();
    }
    // Kazananın sözü: ilan sahibinin dediği doğru değilse bildirir, ikisi de kayda geçer.
    function called(text) {
      return el("div", {}, [el("p", { class: "small", text }), el("div", { class: "actions" }, [
        v.can_deny ? el("button", { type: "button", class: "btn", text: v.status === "won" ? "Bana ulaşmadı" : "Doğru değil", onclick: tell("/talked", { called: false }) }) : null].filter(Boolean))]);
    }
    const tell = (path, body) => async (ev) => {
      ev.target.disabled = true;
      try { take(await api("POST", url + path, body)); } catch (e) { ev.target.disabled = false; msg.replaceChildren(say(e.message, "err")); load(); }
    };
    // Kazananla olmadı: ilan sahibi sıradakine sordurur; sırası gelen kendi tutarıyla kabul eder ya da istemez (145)
    function nextUp() {
      if (v.offer) return el("div", {}, [el("p", { class: "small", text: `Sıradaki teklifin sahibine soruldu: ${bidTl(v.offer.amount)}. ${bidEnd(v.offer.by)} saatine kadar cevap vermezse bir sonrakine sorulur.` }),
        el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: "Sormayı bırak", onclick: tell("/next", { on: false }) })])]);
      return el("div", {}, [el("p", { class: "small", text: `Sırada ${v.next_left} kişi daha var. En iyi teklif ${bidTl(v.next_top)}. Kabul ederse onunla buradan yazışırsınız, istemezse bir sonrakine sorulur.` }),
        el("div", { class: "actions" }, [el("button", { type: "button", class: "btn primary", text: `Sıradakine sor: ${bidTl(v.next_top)}`, onclick: tell("/next", { on: true }) })])]);
    }
    const offered = () => el("div", {}, [el("p", { class: "small", text: `Kabul edersen adın ${low() ? "alıcıya" : "satıcıya"} görünür, buradan yazışırsınız. Yeniden ücret alınmaz; istemezsen kaydına bir şey geçmez.` }),
      el("div", { class: "actions" }, [el("button", { type: "button", class: "btn primary", text: `${bidTl(v.offer.amount)} ile kabul ediyorum`, onclick: tell("/offer", { yes: true }) }),
        el("button", { type: "button", class: "btn", text: "İstemiyorum", onclick: tell("/offer", { yes: false }) })])]);
    function winner() {
      const cur = v.steps.steps.find((s) => s.id === v.steps.current);
      const talk = v.talk && v.talk.ref ? el("div", { class: "actions" }, [dealButton(v.talk, load, true)]) : null;
      if (!cur) return talk || el("span");
      if (cur.provider) return el("div", {}, [el("p", { class: "small", text: `“${cur.label}” onayını verdin. ${who()} da onaylayınca iş kapanır.` }), talk]);
      const answer = (decision) => async (ev) => {
        ev.target.disabled = true;
        try { take(await api("POST", url + "/step", { step: cur.id, decision })); }
        catch (e) { ev.target.disabled = false; msg.replaceChildren(say(e.message, "err")); }
      };
      const no = el("button", { type: "button", class: "btn", text: "Vazgeçiyorum", onclick: () => {
        no.replaceWith(el("button", { type: "button", class: "btn", text: "Evet, vazgeç", onclick: answer("decline") }));
        msg.replaceChildren(say(`${who()} yeniden ilan vermek zorunda kalır. Yine de vazgeçiyor musun?`));
      } });
      const talked = [agreedList(v.talk), talk, ...(v.can_deny ? [called(`${who()} seninle görüştüğünü söyledi. Doğru mu?`)] : [])].filter(Boolean);
      return el("div", {}, [...talked, el("p", { class: "small", text: low() ? "İşi ya da ürünü teslim edip ödemeni alınca buradan onayla." : "Ürünü alıp ödemeyi yapınca buradan onayla." }),
        el("div", { class: "actions" }, [el("button", { type: "button", class: "btn primary", text: "Onayla: " + cur.label, onclick: answer("confirm") }), no])]);
    }
    box.append(el("div", { class: "bid-top" }, [el("div", {}, [label, amount, count, more]), el("div", { class: "bid-time" }, [el("span", { class: "bid-k", text: "Kalan süre" }), left, ends])]), list, mine, guard, act, msg);
    take(first);
    plan();
    tick = setInterval(() => { if (box.dataset.seen && !box.isConnected) return clearInterval(tick); if (box.isConnected) box.dataset.seen = "1"; clock(); }, 1000);
    return box;
  }
  /* Panelde: teklif verdiğim ilanlar */
  function myBids(list) {
    if (!(list || []).length) return null;
    return section("Tekliflerim", list.map((b) => el("a", { class: "plink", href: "/is/" + b.listing_id }, [el("span", { text: b.title }),
      el("span", { class: "muted small", text: b.state + (b.status === "open" ? ` ${bidEnd(b.ends_at)} biter.` : "") })])));
  }
  /* Satıcının koşulları: başlangıç, en az artış, süre. Yayınla düğmesi bunları da gönderir. */
  function bidTerms(s) {
    const low = s.best === "low", tStart = low ? "Tavan fiyat (TL)" : "Başlangıç fiyatı (TL)";
    const start = bidMoney(tStart, s.start), step = bidMoney(low ? "En az düşüş (TL)" : "En az artış (TL)", s.step);
    const days = el("select", { "aria-label": "Süre" }, s.days_options.map((d) => el("option", { value: d, text: `${d} gün`, selected: d === s.days })));
    let own = !!s.saved;      // artışı kendisi yazdıysa başlangıç değişince ezilmez
    step.addEventListener("input", () => { own = true; });
    start.addEventListener("input", () => { if (!own) { const n = start.num() / 20; step.put([1, 5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 25000, 50000, 100000].filter((x) => x <= Math.max(1, n)).pop()); } });
    const live = !!(s.live && s.live.status === "open");
    days.disabled = live;
    const row = (t, x) => el("label", { class: "bid-in" }, [el("span", { class: "small", text: t }), x]);
    const node = el("div", { class: "bid-terms" }, [row(low ? "En çok ne kadar ödersin? (TL)" : tStart, start), row(`Her teklif en az ne kadar ${low ? "düşsün" : "artsın"}? (TL)`, step), row("Kaç gün sürsün?", days),
      el("p", { class: "muted small", text: (low ? "Süre bitince en düşük teklif kazanır; verenle buradan yazışırsın. Teklif gelmezse “Teklif gelmedi” diye kapanır." : "Süre bitince en yüksek teklifi veren alır; onunla buradan yazışırsın. Teklif gelmezse “Satılmadı” diye kapanır.") + (s.extend ? ` Son ${s.extend} dakikada teklif gelirse süre ${s.extend} dakikaya uzar.` : "") + (s.answer_days ? ` Kazanana ${s.answer_days} gün içinde yazmazsan ya da teklif aldıktan sonra vazgeçersen bu, sonraki ilanlarında görünür.` : "") }),
      s.share ? el("p", { class: "muted small", text: s.share }) : null].filter(Boolean));
    return { node, get: () => {
      if (!start.num()) throw new Error(low ? "Tavan fiyatı yaz." : "Başlangıç fiyatını yaz.");
      if (!step.num()) throw new Error(low ? "En az düşüşü yaz." : "En az artışı yaz.");
      return { start: start.num(), step: step.num(), days: Number(days.value) };
    } };
  }

  /* Kendi işin, sohbetin içinde: şu anki durumu ve o an yapılabilecekler. Ne yapılabileceğini sunucu söyler (job_controls.json);
     arkada çalışan iş bitene kadar kart kendini yeniler, dışarı çıkmak gerekmez. */
  const hasJob = (r) => !!(r.screen && r.screen.blocks.some((b) => b.type === "job"));      // yanıt kartın içinde yazar, iki kez söylenmez
  function jobControl(first) {
    const box = el("div", { class: "card group jobc", "data-control": first.intent_id }), base = `/v1/jobs/${encodeURIComponent(first.intent_id)}/control`;
    let timer = 0, asking = null, extra = [];
    const later = (b) => {
      clearTimeout(timer);
      if (b.running) timer = setTimeout(async () => {
        if (!box.isConnected || !box.dataset.control) return;
        if (document.hidden || asking || !box.getClientRects().length) return later(b);
        try { take(await api("GET", base)); } catch (_) { later(b); }
      }, 4000);
    };
    const take = (r) => {      // yeni durum; iş kapandıysa kart yanıtla kapanır
      const kids = (r.screen && r.screen.blocks) || [], b = kids.find((x) => x.type === "job");
      extra.forEach((x) => x.remove());
      if (!b) { clearTimeout(timer); box.replaceChildren(el("b", { text: first.name }), el("p", { class: "small", role: "status", text: r.reply || "Bu iş artık yok." })); return; }
      paint(b);
      extra = renderBlocks(kids.filter((x) => x !== b), { x: {}, tid: null });
      box.after(...extra);
    };
    const moveTo = (key, b) => send(`/v1/jobs/${encodeURIComponent(first.intent_id)}/role`, { role: key }, b);
    const run = (o, b) => send(`${base}/${encodeURIComponent(o.id)}`, {}, b);
    const send = async (path, body, b) => {
      for (const x of box.querySelectorAll("button")) x.disabled = true;
      try { const r = await api("POST", path, body); asking = null; take(r); loadRail(); if (body.role && current === first.intent_id) refresh(); }
      catch (e) { asking = null; paint(b); box.append(say(e.message, "err")); }
    };
    const shelf = async () => {      // ürünler kartın altında açılır, yeniden dokununca kapanır
      if (box.shelf) { box.shelf.remove(); box.shelf = null; return; }
      box.shelf = el("div", { class: "jobc-slot" }, [working("Ürünlerine bakıyorum…")]);
      box.after(box.shelf);
      try { const r = await api("GET", "/v1/goods?job=" + encodeURIComponent(first.intent_id)); box.shelf.replaceChildren(say(r.reply), ...renderBlocks(r.screen ? r.screen.blocks : [], { x: {}, tid: null })); }
      catch (e) { box.shelf.replaceChildren(say(e.message, "err")); }
    };
    const openJob = () => { if (current !== first.intent_id) return Flow.open(first.intent_id); refresh(); scrollTo({ top: 0, behavior: "smooth" }); };
    const paint = (b) => {
      const btn = (text, cls, on) => el("button", { type: "button", class: "btn" + (cls ? " " + cls : ""), text, onclick: on });
      const tap = (o) => () => { if (o.goods) return shelf(); if (o.role) { asking = o; paint(b); return box.querySelector(".jobc-ask button").focus({ preventScroll: true }); } if (o.open) { keepPick(first.intent_id, {}); return openJob(); } if (!o.ask) return run(o, b); asking = o; paint(b); box.querySelector(".jobc-ask button").focus({ preventScroll: true }); };
      const main = b.ops.filter((o) => !o.final), last = b.ops.filter((o) => o.final);
      const foot = asking && asking.role ? el("div", { class: "sugg jobc-ask", role: "group", "aria-label": asking.label }, [el("p", { class: "small", text: "Hangi rolüne taşınsın?" }),
        el("div", { class: "actions" }, [...b.roles.map((r) => btn(r.label, "", () => moveTo(r.key, b))), btn("Vazgeç", "quiet", () => { asking = null; paint(b); later(b); })])])
        : asking ? el("div", { class: "sugg jobc-ask", role: "group", "aria-label": asking.label }, [el("p", { class: "small", text: asking.ask }),
        el("div", { class: "actions" }, [btn("Evet, " + asking.label.charAt(0).toLocaleLowerCase("tr") + asking.label.slice(1), "primary", () => run(asking, b)), btn("Vazgeç", "", () => { asking = null; paint(b); later(b); })])])
        : el("div", { class: "actions" }, [...main.map((o, i) => btn(o.label, i === 0 && o.open ? "primary" : "", tap(o))), btn("İşin ekranını aç", "", openJob), ...last.map((o) => btn(o.label, "quiet", tap(o)))]);
      box.replaceChildren(...[b.done ? el("p", { class: "small jobc-done", text: b.done }) : null, el("div", { class: "jobc-top" }, [el("b", { text: b.name }), b.role ? el("span", { class: "tag", text: b.role }) : null].filter(Boolean)),
        el("p", { class: "small jobc-now", role: "status", text: b.status }), b.running ? el("div", { class: "jobc-run", "aria-hidden": "true" }) : b.progress && b.progress < 100 ? bar(b.progress) : null,
        b.next && !b.running ? el("p", { class: "muted small", text: "Sırada: " + b.next }) : null,
        b.rows.length ? el("ul", { class: "flist" }, b.rows.map((r) => el("li", {}, [el("span", { class: "k", text: r.k }), el("span", { text: r.at ? when(r.at) : r.v || "" })]))) : null, foot].filter(Boolean));
      later(b);
    };
    asking = first.ops.find((o) => o.id === first.ask) || null;
    // Aynı işin sohbetteki eski kartı düğmesiz kalır: eskimiş bir onaya dokunulmaz
    document.querySelectorAll(`.jobc[data-control="${first.intent_id}"]`).forEach((x) => { const run = x.closest(".hn-run"); if (run) run.remove(); else x.old && x.old(); });
    box.old = () => { clearTimeout(timer); box.removeAttribute("data-control"); box.querySelectorAll(".actions, .jobc-ask, .jobc-run").forEach((x) => x.remove()); };
    paint(first);
    return box;
  }
  /* Listedeki iş: dokununca kartı satırın altında açılır; yeniden dokununca kapanır. Tek iş varsa (lone) kartı açık gelir. */
  function jobLink(l, lone) {
    const row = el("a", { class: "plink", href: l.href, "aria-expanded": "false", onclick: async (ev) => {
      if (ev.ctrlKey || ev.metaKey || ev.shiftKey) return;      // yeni sekmede açmak isteyen işin sayfasına gider
      ev.preventDefault();
      const open = row.nextElementSibling && row.nextElementSibling.classList.contains("jobc-slot");
      if (open) { row.nextElementSibling.remove(); row.setAttribute("aria-expanded", "false"); return; }
      const slot = el("div", { class: "jobc-slot" }, [working("Duruma bakıyorum…")]);
      row.after(slot);
      row.setAttribute("aria-expanded", "true");
      try { const r = await api("GET", `/v1/jobs/${encodeURIComponent(l.job)}/control${l.op ? "?op=" + encodeURIComponent(l.op) : ""}`); slot.replaceChildren(...renderBlocks(r.screen.blocks, { x: {}, tid: null })); }
      catch (e) { slot.replaceChildren(say(e.message, "err")); }
    } }, [el("span", { text: l.label }), l.sub ? el("span", { class: "muted small", text: l.sub }) : null].filter(Boolean));
    if (lone) setTimeout(() => row.isConnected && row.click());
    return row;
  }
  function titled(node, title) {
    const h = title && node.querySelector("h3");
    if (h) h.textContent = title;
    return node;
  }
  function renderBlocks(list, ctx) {
    const out = [];
    for (const b of list || []) {
      const f = BLOCKS[b.type] || BLOCKS_EXTRA[b.type];
      if (!f) { console.warn("bilinmeyen blok", b.type); continue; }
      try { const n = f(b, ctx); if (n) { if (n.dataset && !n.dataset.block) n.dataset.block = b.type; out.push(n); } } catch (e) { console.warn("blok çizilemedi", b.type, e); }
    }
    return out;
  }

  /* ---------- Kimlere soralım: platform önerileri + rızayla görünürlük + gelen ilgiler ---------- */
  async function loadMatch(d) {
    const id = d.intent_id;
    const slot = el("div", { class: "match" }, [working("Platformda uygun kişilere bakıyorum…")]);
    // Kişiler, ilgi ve görünürlük işlemleri: canlı ekranın altında katlanır bir bölüm (ekranı model kurar)
    const pick = d.phase === "pick_providers";
    document.querySelectorAll(".lv-tools").forEach((x) => x.remove());
    const fold = el("details", { class: "lv-tools", open: pick && !$("lv-slot") }, [
      el("summary", { text: "Kişiler, ilgi ve görünürlük" }), slot]);
    boardShow($("board-title").textContent || (pick ? "Kimlere soralım" : "Canlı iş panosu"),
      $("board-peek-t").textContent || "Platformda uygun kişiler · bakmak için dokun", [fold], { replace: false });
    let m;
    try { m = await api("GET", `/v1/jobs/${encodeURIComponent(id)}/match?bekle=false`); }
    catch (e) {
      // Platform önerileri isteğe bağlı: alınamazsa rehberden seçim yine çalışır, hata akışı kesmez.
      slot.replaceChildren(say("Platformdaki uygun kişiler şu an getirilemedi. Rehberinden seçerek devam edebilirsin."));
      return;
    }
    if (id !== current) return;
    // Ana yol yayın: satan için ilan, arayan için talep. "Yayınla" (ya da yayındaki kaydı paylaş) ortada en
    // üstte durur; rehberden tanıdıklara teklif bağlantısı göndermek isteğe bağlıdır, altta kapalı katlanır.
    // Böylece özet onayından sonra kişi seçimi zorunlu bir adım gibi görünmez.
    const v = m.visibility || {};
    // Teklif geldiyse ön planda vekilin önerisi durur; yayın kutusu panoya iner.
    const lead = (!v.blocked || v.closed) && (d.phase === "pick_providers" || (d.phase === "awaiting_quotes" && !d.quotes));
    if (lead) {
      const now = $("now");
      // Az önce hazırlanan teklif bağlantıları gönderilmeyi bekliyor: katlanmaz, en üstte açık kalır.
      const ready = now.querySelector(":scope > .sendnow");
      const rest = [...now.childNodes].filter((n) => n !== ready && (!n.classList || !n.classList.contains("lv-lead")));
      const side = rest.length && !v.closed ? el("details", { class: "lv-side" }, [
        el("summary", { text: d.supply ? "İstersen tanıdıklarına da sor (isteğe bağlı)" : "İstersen rehberindeki tanıdıklarına da sor (isteğe bağlı)" }), ...rest]) : null;
      [...now.childNodes].forEach((n) => { if (n !== ready) n.remove(); });
      now.append(...[el("div", { class: "lv-lead" }, [visibilityBox(v, d)]), side].filter(Boolean));
    }
    const closedNone = (t) => v.closed && !t.booking_pages.length && !t.suggestions.length && !((t.local || {}).items || []).length;
    const peopleOf = () => { const t = tenOf(m); if (closedNone(t) && !m.pending) return [el("p", { class: "small", text: "Bu ilde henüz sayfası olan yok. Yeri “Düzenle” ile değiştirip başka illere bakabilirsin." })]; return [interestsBox(m.interests), reviewBar(id, m), sponsoredBox(t.sponsored, id), bookingPagesBox(t.booking_pages, id),
      v.closed && !t.suggestions.length && !t.local ? null : suggestBox(t.suggestions, id, t.local, t.booking_pages, !!v.on), m.pending ? el("p", { class: "hs-note", text: LOOKING }) : null].filter(Boolean); };
    const people = el("div", { class: "finds" }, peopleOf());
    const seen = lead ? null : visibilityBox(m.visibility, d);
    // Pencerede pano kapalıdır: kişiler ve ilgilenenler sohbetin içinde durur, "Ayrıntılar" altında kaybolmaz
    if (Flow.embed || (lead && v.closed)) {      // teklif toplanmayan işte asıl sonuç bu listedir: ortada durur
      document.querySelectorAll("#now > .finds").forEach((x) => x.remove());
      $("now").append(people);
      slot.replaceChildren(...[seen].filter(Boolean));
    } else slot.replaceChildren(...[people, seen].filter(Boolean));
    if (!m.pending) return;
    let f = null;
    try { f = (await api("GET", `/v1/jobs/${encodeURIComponent(id)}/finds`)).finds; } catch (_) { /* eldekiler kalır */ }
    m.pending = false;
    if (f) m.local = f.local;
    if (people.isConnected) people.replaceChildren(...peopleOf());
  }

  /* İş başlar başlamaz öneriler: sorular sürerken (işin içinde) ve pencere kapanınca (sohbette) uyan sayfalar, yayındaki
     kayıtlar ve yerel işletmeler. asksPlace: ekrandaki soru zaten yeri soruyor, ikinci kez sorulmaz. */
  const LOOKING = "Bu iş için kime gidileceğine, yakınındaki işletmelere bakıyorum…";
  function findsSlot(id, asksPlace) {
    const slot = el("div", { class: "finds" });
    const load = async () => {
      let f = null;
      try { f = (await api("GET", `/v1/jobs/${encodeURIComponent(id)}/finds?bekle=false`)).finds; } catch (_) { /* öneri isteğe bağlı */ }
      if (f && f.pending) {
        slot.replaceChildren(el("p", { class: "hs-note", text: LOOKING }));
        try { f = (await api("GET", `/v1/jobs/${encodeURIComponent(id)}/finds`)).finds; } catch (_) { /* eldekiler kalır */ }
      }
      if (!f) return slot.replaceChildren();
      const near = nearList(f.local, id, asksPlace, load);
      const none = !f.booking_pages.length && !f.suggestions.length && !near;
      const ads = sponsoredBox(f.sponsored, id);
      slot.replaceChildren(...(none && !ads && f.side === "supply" ? [] : [reviewBar(id, f), ads, bookingPagesBox(f.booking_pages, id),
        none || near || f.suggestions.length ? suggestBox(f.suggestions, id, null, f.booking_pages, false, { near, head: "Sana uygun olanlar" }) : null].filter(Boolean)));
    };
    load();
    return slot;
  }
  const spot = (x) => (x.km ? `${x.city} · ~${x.km} km` : x.district || x.city);
  const lookAt = (jobId, id, name, cls) => el("button", { type: "button", class: cls || "lr-look", text: "İncele", "aria-label": name + ": incele", onclick: (ev) => { ev.preventDefault(); openReview(jobId, id); } });
  const nearRows = (items, jobId) => items.map((x) => el("div", { class: "sugg local-row plain" }, [el("span", { class: "lr-text" }, [el("b", { text: x.name }),
    el("span", { class: "muted small", text: [x.label, spot(x)].filter(Boolean).join(" · ") })]), lookAt(jobId, x.node_id, x.name)]));

  /* Sağ panelde en çok 10 kayıt: sponsorlular (en çok 3), platformdaki sayfa ve kayıtlar, kalanı yerel işletmeler.
     Sığmayanlar inceleme penceresinde durur. */
  const PANEL_MAX = 10;
  function tenOf(m) {
    const ads = (m.sponsored || []).slice(0, 3), paid = new Set(ads.map((x) => x.listing_id));
    const free = (l) => (l || []).filter((x) => !paid.has(x.listing_id));
    const pages = free(m.booking_pages), shown = new Set(pages.map((p) => p.listing_id));
    const found = free(m.suggestions).filter((x) => !shown.has(x.listing_id));
    const near = (m.local && m.local.items) || [];
    let left = PANEL_MAX - ads.length;
    const spare = Math.min(near.length, 3);                      // yerel işletmeye her zaman yer kalır
    const p = pages.slice(0, Math.max(0, left - spare)); left -= p.length;
    const f = found.slice(0, Math.max(0, left - spare)); left -= f.length;
    return { sponsored: ads, booking_pages: p, suggestions: f, local: m.local ? { ...m.local, items: near.slice(0, left), found: near.length } : m.local };
  }
  function sponsoredBox(list, jobId) {
    if (!(list || []).length) return null;
    countAds(list);
    return el("div", { class: "card group ads" }, list.map((x) => {
      const [row, why] = adRow(x);
      row.append(lookAt(jobId, x.listing_id, x.title));
      return el("div", { class: "sugg" }, [row, why,
        el("div", { class: "local-row plain" }, [x.photo ? el("img", { class: "rv-pic", src: picUrl(x.photo), alt: "", loading: "lazy" }) : null,
          el("span", { class: "lr-text" }, [el("b", { text: x.title }), x.promo ? el("span", { class: "hs-promo", text: "Kampanya · " + x.promo }) : null,
            x.role_label ? el("span", { class: "muted small", text: x.role_label }) : null].filter(Boolean))].filter(Boolean))]);
    }));
  }
  /* Panelin ve pencerenin ortak listesi: aynı sıra, aynı kayıt bir kez */
  function records(m) {
    const out = [], seen = new Set();
    const add = (id, r) => { if (id && !seen.has(id)) { seen.add(id); out.push({ id, ...r }); } };
    for (const x of m.sponsored || []) add(x.listing_id, { name: x.title, sub: x.role_label || "", photo: x.photo, listing: true, ad: x });
    for (const x of m.booking_pages || []) if (!x.own) add(x.listing_id, { name: x.name, sub: [x.type_label, x.where].filter(Boolean).join(" · "), listing: true });
    for (const x of m.suggestions || []) add(x.listing_id, { name: x.title, sub: [x.price, x.side === "supply" ? "Sunuyor" : "Arıyor", whose(x)].filter(Boolean).join(" · "), photo: x.photo, listing: true });
    for (const x of (m.local && m.local.items) || []) add(x.node_id, { name: x.name, sub: [x.label, spot(x)].filter(Boolean).join(" · "), place: x });
    for (const x of m.items || [])      // ana ekrandaki grup (iş soru ya da öneri aşamasında değilse)
      add(x.listing_id || x.node_id, { name: x.title, sub: [x.label, x.where].filter(Boolean).join(" · "), photo: x.photo, listing: !!x.listing_id, place: x.node_id ? x : null, ad: x.sponsored ? x : null });
    return out;
  }
  function reviewBar(jobId, m) {
    const list = records(m);
    if (!list.length) return null;
    const ads = list.filter((x) => x.ad).length;
    return el("div", { class: "rv-bar" }, [
      el("span", { class: "small" }, [el("b", { text: `${list.length} ${list.every((x) => x.place) ? "işletme" : "kayıt"}` }), ads ? el("span", { class: "muted", text: ` · ${ads} sponsorlu` }) : null].filter(Boolean)),
      el("button", { type: "button", class: "btn", text: "Pencerede incele", onclick: () => openReview(jobId) })]);
  }

  /* Cümleyle arama ("sadece mavi renkli bmw 500000 e kadar"): anlaşılan ölçütler, uyan kayıtlar sıralı, yakın olanlar
     neyi tutmadığıyla ayrı. Ölçüte dokununca o ölçüt çıkar; kayda dokununca inceleme penceresi açılır. Hangi ölçüt ve
     bilginin yazacağını sunucu söyler; burada tür ya da işlem adı yoktur. */
  const FOUND_FIRST = 5;
  function foundList(b) {
    const box = el("section", { class: "fd card group", "aria-label": "Aramana uyan kayıtlar" });
    box.found = { q: b.q, drop: b.drop };
    const alts = b.alts || [], svc = b.services || [];
    const all = [...b.items, ...b.near, ...alts];
    const recs = [];
    for (const x of all) if (!recs.some((r) => r.id === x.listing_id))
      recs.push({ id: x.listing_id, name: x.page || x.title, sub: [x.price, ...(x.why || [])].filter(Boolean).join(" · "), photo: x.photo, listing: true });
    const line = (x) => el("li", {}, [el("button", { type: "button", class: "fd-item", onclick: () => openReview(null, x.listing_id, { recs, title: "Aramana uyan kayıtlar", order: b.order }) }, [
      x.photo ? el("img", { class: "rv-pic", src: picUrl(x.photo), alt: "", loading: "lazy" }) : el("span", { class: "rv-pic none", "aria-hidden": "true", text: [...x.title][0] || "·" }),
      el("span", { class: "fd-text" }, [
        el("span", { class: "fd-top" }, [el("b", { text: x.title }), el("b", { class: x.price ? "fd-price" : "fd-price none", text: x.price || "Fiyat yazmıyor" })]),
        (x.why || []).length ? el("span", { class: "fd-why", text: x.why.join(" · ") }) : null,
        x.facts.length ? el("span", { class: "small", text: x.facts.join(" · ") }) : null,
        el("span", { class: "muted small", text: [x.own ? "Senin kaydın" : null, x.page || x.sub, x.where].filter(Boolean).join(" · ") }), docMark(x)].filter(Boolean))]),
      x.buy ? buyHere(x) : null].filter(Boolean));
    // Satışa açık tek ürün tam uyduysa kart hemen açılır; birden çoksa kişi hangisini istediğini seçer
    const buyHere = (x) => (b.items.length === 1 && b.items[0] === x ? buyCard(x.listing_id, { picks: x.picks, inList: true })
      : buyOpen(x, { picks: x.picks }));
    const rows = (list, cls) => {
      const ul = el("ul", { class: "fd-list " + (cls || "") }, list.slice(0, FOUND_FIRST).map(line));
      const rest = list.slice(FOUND_FIRST);
      if (!rest.length) return [ul];
      const more = el("button", { type: "button", class: "link-btn small", text: `${rest.length} kayıt daha göster`, onclick: () => {
        const at = ul.children.length; ul.append(...rest.map(line)); more.remove(); ul.children[at].firstChild.focus(); } });
      return [ul, more];
    };
    const drop = async (key, btn) => {
      btn.disabled = true;
      try {
        const r = await api("POST", "/v1/search", { q: b.q, drop: [...b.drop, key] });
        const told = box.previousElementSibling;
        if (told && told.matches(".bubble.sys")) told.textContent = r.reply;
        const next = r.screen && renderBlocks(r.screen.blocks, { x: {}, tid: null })[0];
        if (next) { box.replaceWith(next); (next.querySelector(".fd-chip, .fd-item") || next).focus(); }
      } catch (e) { btn.disabled = false; msg.replaceChildren(say(e.message, "err")); }
    };
    const msg = el("div", {});
    box.append(...[
      el("div", { class: "fd-chips", role: "group", "aria-label": "Aradığın özellikler" }, b.chips.map((c) => {
        const name = c.label ? `${c.label}: ${c.value}` : c.value;
        return c.fixed ? el("span", { class: "fd-chip on", text: c.value })
          : el("button", { type: "button", class: "fd-chip", "aria-label": `${name}, bu ölçütü çıkar`, title: "Bu ölçütü çıkar", onclick: (ev) => drop(c.key, ev.currentTarget) },
            [el("span", { text: c.label && c.label !== "Fiyat" && c.key[0] === "b" || /^(Evet|Hayır)$/.test(c.value) ? name : c.value }), el("span", { class: "fd-x", "aria-hidden": "true", text: "×" })]);
      })),
      (b.missed || []).length ? el("p", { class: "muted small", text: `“${b.missed.join("”, “")}” hiçbir kayıtta yazmıyor, listeye katılmadı.` }) : null,
      ...(b.items.length ? rows(b.items) : []),
      ...(b.near.length ? [el("p", { class: "fd-h small", text: b.items.length ? "Tam uymayan ama yakın olanlar" : "Yakın olanlar" }), ...rows(b.near, "near")] : []),
      ...(alts.length ? [el("p", { class: "fd-h small", text: "Muadil ürünler: aradığının yerine kullanılabilir" }), ...rows(alts, "near alts")] : []),
      ...(svc.length ? [el("p", { class: "fd-h small", text: "Satın almadan aynı işi görecek hizmet" }),
        el("div", { class: "chips fd-svc" }, svc.map((x) => el("button", { type: "button", class: "chip", text: x.label, "aria-label": `${x.label}: ${x.say}`,
          onclick: () => { followNow(); ask({ text: x.say }); } })))] : []),
      msg,
      b.side === "supply" && b.start ? el("div", { class: "fd-go" }, [el("span", { class: "muted small", text: "Aradığın burada yoksa isteğini iş olarak başlat; yayına alırsan satan ya da sunanlar görür." }),
        el("button", { type: "button", class: "btn", text: "Bu aramayla iş başlat", onclick: () => { followNow(); ask({ text: b.start, start: true }); } })]) : null].filter(Boolean));
    return box;
  }

  /* İnceleme penceresi: solda bütün kayıtlar, sağda seçilenin ayrıntısı ve yapılabilecekler. Yayındaki kaydın sayfası
     sunucunun kurduğu bloklarla (randevu, sipariş, kiralama, mesaj, yorumlar) olduğu gibi gelir; rehberdeki işletmede
     adres, telefon, yol tarifi ve hazır mesaj. Hangi düğmenin çıkacağını kaydın verisi söyler. */
  const picks = new Map();   // panelde teklif istenebilecek işletmeler: node_id → kutucuk (pencere ve panel aynı seçimi gösterir)
  let pickGo = null;
  async function openReview(jobId, startId, given = null) {   // given: işi olmayan liste (cümleyle arama): { recs, title, order }
    document.querySelectorAll(".rv-wrap").forEach((x) => x.remove());
    const back = document.activeElement;
    const list = el("div", { class: "rv-list", role: "listbox", "aria-label": "Kayıtlar" });
    const view = el("div", { class: "rv-view" }, [working("Kayıtlara bakıyorum…")]), main = el("div", { class: "rv-main" }, [view]);
    const count = el("span", { class: "muted small", "aria-live": "polite" });
    const nav = (d, label, text) => el("button", { type: "button", class: "icon-btn", "aria-label": label, title: label, text, onclick: () => pick((at0 + d + recs.length) % recs.length, true) });
    const foot = el("div", { class: "rv-foot" });
    const close = () => { wrap.remove(); document.removeEventListener("keydown", keys); if (back && back.isConnected) back.focus(); };
    const toList = el("button", { type: "button", class: "link-btn small rv-back", text: "‹ Liste", onclick: () => box.classList.remove("one") });
    const title = el("b", { class: "rv-t", text: "İşine uygun kayıtlar" });
    const box = el("section", { class: "rv-box", role: "dialog", "aria-modal": "true", "aria-label": "Önerileri incele", tabindex: "-1" }, [
      el("header", { class: "rv-head" }, [toList, title, count, nav(-1, "Önceki kayıt", "‹"), nav(1, "Sonraki kayıt", "›"),
        el("button", { type: "button", class: "icon-btn", "aria-label": "İnceleme penceresini kapat", title: "Kapat", text: "×", onclick: close })]),
      el("div", { class: "rv-body" }, [list, main]), foot]);
    const wrap = el("div", { class: "rv-wrap", onclick: (e) => { if (e.target === wrap) close(); } }, [box]);
    const side = sidePane(box, main, (id, tid) => openPage(id, tid || jobId));
    const keys = (e) => {
      if (!wrap.isConnected) return document.removeEventListener("keydown", keys);
      if (Flow.isOpen()) return;                           // kaydın sayfası üstte açık
      if (document.querySelector(".pv-wrap")) return;      // üstünde geri bildirim penceresi açık
      if (e.key === "Escape") { e.stopPropagation(); return close(); }
      if (e.key === "Tab") {        // odak pencerede kalır
        const f = [...box.querySelectorAll("a[href], button, input, textarea, select")].filter((x) => !x.disabled && x.offsetParent);
        const edge = e.shiftKey ? f[0] : f[f.length - 1];
        if (!box.contains(document.activeElement) || document.activeElement === edge || document.activeElement === box) {
          e.preventDefault(); (e.shiftKey ? f[f.length - 1] : f[0]).focus();
        }
      } else if (/^Arrow(Up|Down)$/.test(e.key) && list.contains(document.activeElement)) { e.preventDefault(); nav0(e.key === "ArrowDown" ? 1 : -1); }
    };
    const nav0 = (d) => { pick((at0 + d + recs.length) % recs.length, false); list.children[at0].focus(); };
    document.addEventListener("keydown", keys);
    document.body.append(wrap);
    box.focus();

    let recs = [], at0 = 0, seq = 0;
    const here = !given && current === jobId;      // işin ekranındayız: panelin seçimi ve teklif düğmesi pencerede de çalışır
    const paintFoot = () => {
      const n = [...picks.values()].filter((c) => c.checked).length;
      const can = here && pickGo && pickGo.isConnected && picks.size;
      foot.hidden = !can;
      if (can) foot.replaceChildren(el("span", { class: "muted small", text: n ? `${n} işletme seçili` : "Teklif istemek için işletme seç" }),
        el("button", { type: "button", class: "btn primary", text: "Seçilenlere teklif bağlantısı hazırla", disabled: !n, onclick: () => { close(); pickGo.click(); } }));
    };
    async function pick(i, show) {
      at0 = i;
      const r = recs[i], my = ++seq;
      [...list.children].forEach((x, k) => { const on = k === i; x.classList.toggle("on", on); x.setAttribute("aria-selected", String(on)); x.tabIndex = on ? 0 : -1; if (on) x.scrollIntoView({ block: "nearest" }); });
      count.textContent = `${i + 1} / ${recs.length}`;
      if (show) box.classList.add("one");
      view.scrollTop = main.scrollTop = 0;
      view.replaceChildren(working("Bilgileri getiriyorum…"));
      side.load(r.id);
      if (r.ad && show && !r.hit) { r.hit = true; adClick(r.ad); }
      let nodes;
      try { nodes = r.listing ? await listingView(r, jobId) : await placeView(r, jobId, here, paintFoot); }
      catch (e) { nodes = [el("h3", { text: r.name }), say(e.message || "Bu kayıt şu an getirilemedi.", "err")]; }
      if (my === seq) view.replaceChildren(...nodes.filter(Boolean), el("p", {}, [fbLink()]));
    }

    let m = null, g = null;
    if (!given) try { m = (await api("GET", `/v1/jobs/${encodeURIComponent(jobId)}/finds`)).finds; } catch (_) { /* aşağıda grup denenir */ }
    if (!given && (!m || !records(m).length)) {
      try { g = (await api("GET", "/v1/home/suggestions/" + encodeURIComponent(jobId))).group; } catch (_) { /* boş kalır */ }
    }
    recs = given ? given.recs : records(m && records(m).length ? m : g || {});
    if (!wrap.isConnected) return;
    if (!recs.length) return view.replaceChildren(el("p", { class: "muted", text: "Bu iş için şu an gösterecek kayıt kalmamış." }));
    countAds(recs.map((r) => r.ad).filter(Boolean));
    const job = railJobs.find((j) => j.intent_id === jobId);
    if (job || given) title.textContent = given ? given.title : job.title;
    list.replaceChildren(...recs.map((r, i) => el("button", { type: "button", class: "rv-item", role: "option", onclick: () => pick(i, true) }, [
      r.photo ? el("img", { class: "rv-pic", src: picUrl(r.photo), alt: "", loading: "lazy" }) : el("span", { class: "rv-pic none", "aria-hidden": "true", text: [...r.name][0] || "·" }),
      el("span", { class: "lr-text" }, [r.ad ? el("span", { class: "hs-ad", text: "Sponsorlu" }) : null, el("b", { text: r.name }), r.sub ? el("span", { class: "muted small", text: r.sub }) : null].filter(Boolean))])),
      el("p", { class: "muted small rv-rule", text: given ? `Aramana uyanlar önce, ${given.order} sıralı. Ödeme bu sırayı değiştirmez.` : "Sponsorlular etiketli ve en çok üçtür. Kalanlar işine uygunluğa ve yakınlığa göre sıralı; ödeme sıralarını değiştirmez." }));
    paintFoot();
    const at1 = recs.findIndex((r) => r.id === startId);
    pick(Math.max(0, at1), at1 >= 0);
  }
  /* Pencerenin sağ tarafı: açık kaydın ürün ya da hizmetini verenler ve kendi yazdıkları fiyatlar. Birine dokununca ya da
     soldaki "Sayfasını aç" denince bu taraf genişler, kayıt burada açılır; soldaki yerinde durur, ikisi yan yana görünür.
     Her açılan öncekinin üstüne gelir, "Geri" bir öncekine döner. Dar ekranda liste kaydın altına iner, açılan tek başına görünür. */
  const PEERS = { business: "Aynı ürün ve hizmeti verenler", supply: "Benzer ilanlar", demand: "Benzer talepler" };
  function sidePane(box, main, page) {      // main: kaydırılan alan (içinde soldaki kayıt), page(id, talep): kaydın sayfası
    const base = el("div", { class: "sp-in" }), pane = el("aside", { class: "sp", "aria-label": "Aynısını verenler", hidden: true }, [base]);
    const levels = [];      // { node, tops, focus }
    let seq = 0, off = false;
    main.append(pane);
    const paint = () => {
      const top = levels.length ? levels[levels.length - 1].node : base;
      for (const x of pane.children) x.hidden = x !== top;
      pane.hidden = off || (!levels.length && !base.childNodes.length);
      box.classList.toggle("has-side", !pane.hidden);
      box.classList.toggle("side-wide", !off && levels.length > 0);
    };
    function back() {
      const x = levels.pop();
      x.node.remove();
      paint();
      [main.scrollTop, pane.scrollTop] = x.tops;
      if (x.focus && x.focus.isConnected) x.focus.focus({ preventScroll: true });
    }
    async function open(load) {
      const up = el("button", { type: "button", class: "link-btn small rv-up", text: "‹ Geri", onclick: back });
      const node = el("div", { class: "sp-in" }, [up, working("Sayfayı getiriyorum…")]);
      levels.push({ node, tops: [main.scrollTop, pane.scrollTop], focus: document.activeElement });
      pane.append(node);
      paint();
      main.scrollTop = pane.scrollTop = 0;
      up.focus({ preventScroll: true });
      let kids;
      try { kids = await load(); } catch (e) { kids = [say(e.message || "Bu kayıt şu an getirilemedi.", "err")]; }
      node.replaceChildren(up, ...kids.filter(Boolean));
    }
    const line = (x, tur) => {
      const where = [x.label, x.district || x.city].filter(Boolean).join(" · "), star = x.rating ? `★ ${String(x.rating.avg).replace(".", ",")} (${x.rating.count})` : "";
      return el("button", { type: "button", class: "sp-item", onclick: () => open(() => (x.place ? guideView(x.place, tur) : page(x.listing_id))) }, [
        el("b", { text: x.name }), el("span", { class: "muted small", text: [where, star].filter(Boolean).join(" · ") }),
        ...(x.lines.length ? x.lines.map((l) => el("span", { class: "sp-line" }, [l.name ? el("span", { text: l.name }) : null, el("b", { text: l.price })].filter(Boolean)))
          : [el("span", { class: "muted small", text: "Fiyatını yazmamış" })])]);
    };
    async function load(id, tur) {
      const my = ++seq;
      while (levels.length) levels.pop().node.remove();
      paint();
      let r = null;
      try { r = await api("GET", "/v1/peers/" + encodeURIComponent(id) + (tur ? "?tur=" + encodeURIComponent(tur) : "")); } catch (_) { /* sağ taraf boş kalır */ }
      if (my !== seq) return;
      const items = (r && r.items) || [];
      base.replaceChildren(...(items.length ? [el("h4", { text: PEERS[r.kind] || PEERS.supply }), ...items.map((x) => line(x, r.type)),
        el("p", { class: "muted small", text: "Fiyatını yazanlar önce, sonra yakın olanlar. Fiyatları kendileri yazdı; ödeme sırayı değiştirmez." })] : []));
      paint();
    }
    // Penceredeki kayıt bağlantısı ("Sayfasını aç", işletmenin öteki ilanları) da burada açılır
    main.addEventListener("click", (e) => {
      const a = e.target.closest("a[href]"), m = a && !a.target && LISTING_HREF.exec(a.getAttribute("href"));
      if (!m || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
      e.preventDefault();
      open(() => page(m[1], m[2]));
    });
    return { load, hide: (v) => { off = v; paint(); } };
  }
  async function openPage(id, tid) {
    return pageView((await api("GET", "/v1/listings/" + encodeURIComponent(id))).listing, tid);
  }
  /* Rehberdeki işletme sağ tarafta: kendi yayımladıkları, varsa listesi; iş onunla başlatılmak istenirse kendi penceresi açılır */
  async function guideView(id, tur) {
    const p = (await api("GET", "/v1/guide/" + encodeURIComponent(id) + (tur ? "?tur=" + encodeURIComponent(tur) : ""))).place;
    const link = (href, text, out) => (href ? el("a", { class: "btn", href, text, ...(out ? { target: "_blank", rel: "noopener noreferrer nofollow" } : {}) }) : null);
    return [el("h3", { text: p.name }), el("p", { class: "muted small", text: [p.label, [p.district, p.city].filter(Boolean).join(" / ")].filter(Boolean).join(" · ") }),
      el("div", { class: "actions" }, [
        el("button", { type: "button", class: "btn primary", text: "Bu işletmeyi seç", onclick: () => { document.querySelectorAll(".rv-wrap").forEach((x) => x.remove()); document.querySelectorAll(".gw-x").forEach((x) => x.click()); openPlace(p.id, "customer", null, tur || p.type); } }),
        link(/^tel:\+90\d{7,10}$/.test(p.tel || "") ? p.tel : null, "Ara"), link(p.map, "Yol tarifi", true), link(/^https?:\/\//.test(p.website || "") ? p.website : null, "Web sitesi", true),
        p.page ? link("/is/" + encodeURIComponent(p.page), "Sayfasını aç") : null].filter(Boolean)),
      p.address ? el("p", { class: "small", text: p.address }) : null,
      p.own && p.own.items.length ? el("section", { class: "pa-sec" }, [el("h4", { text: "Ürün ve hizmetler" }), offeringList(p.own.items)]) : null,
      reviewsBox(p.reviews),
      el("p", { class: "muted small", text: `${p.claim === "none" || p.claim === "asked" ? "Platform üyesi değil; bilgiler" : "İletişim bilgileri"} açık veriden (${p.source.replace(/^Kaynak: | \(açık veri\)$/g, "")}).` })];
  }
  async function listingView(r, jobId) {
    const x = (await api("GET", "/v1/listings/" + encodeURIComponent(r.id))).listing;
    return [...(r.ad ? adRow(r.ad) : []), ...pageView(x, jobId)];
  }
  const LISTING_HREF = /^\/is\/([0-9a-fA-F-]{36})(?:\?talep=([0-9a-fA-F-]{36}))?$/;
  /* Kaydın sayfası pencerenin içinde: sayfadaki bütün bloklar, altında paylaşma, tam sayfa ve şikâyet */
  function pageView(x, jobId) {
    const scr = x.screen || { head: [], blocks: [] }, ctx = { x, tid: jobId };
    const href = `/is/${encodeURIComponent(x.listing_id)}${jobId ? "?talep=" + encodeURIComponent(jobId) : ""}`;
    const full = el("a", { class: "btn", href, text: "Tam sayfa", onclick: (e) => { if (e.button || e.metaKey || e.ctrlKey || e.shiftKey) return; e.preventDefault(); go(href); } });
    return [el("div", { class: "pvw-page live" }, [...renderBlocks(scr.head, ctx), ...renderBlocks(scr.blocks.filter((b) => b.type !== "action" || b.href !== "/"), ctx)]),
      el("div", { class: "actions rv-share" }, [...docShare({ share_text: x.title }, x.url), full]), x.own_intent_id ? null : reportBox("listing", x.listing_id)].filter(Boolean);
  }
  /* Üstlenilmiş işletmenin sayfasından yalnız ürün, hizmet ve yapılabilenler (randevu, kiralama, sipariş, mesaj) */
  function pageParts(x, jobId) {
    const scr = x.screen || { head: [], blocks: [] }, ctx = { x, tid: jobId };
    const kids = renderBlocks([...scr.head.filter((b) => b.type === "offerings"), ...scr.blocks.filter((b) => ["booking", "rental", "order", "message"].includes(b.type))], ctx);
    return [kids.length ? el("div", { class: "pvw-page live" }, [kids[0].dataset.block === "offerings" ? el("h4", { class: "pa-t", text: "Ürün ve hizmetler" }) : null, ...kids].filter(Boolean)) : null,
      el("div", { class: "actions" }, [el("a", { class: "btn", href: `/is/${encodeURIComponent(x.listing_id)}?talep=${encodeURIComponent(jobId)}`, text: "Sayfasını aç" })])];
  }
  async function placeView(r, jobId, here, repaint) {
    const path = `/v1/jobs/${encodeURIComponent(jobId)}/places/${encodeURIComponent(r.id)}`;
    const p = (await api("GET", path)).place;
    // Kendi sayfası varsa ürünleri, fiyatları ve randevu/kiralama/sipariş alanı oradan, olduğu gibi gelir
    let page = null;
    if (p.page) try { page = (await api("GET", "/v1/listings/" + encodeURIComponent(p.page))).listing; } catch (_) { /* süresi dolmuş olabilir */ }
    const link = (href, text, cls, out) => (href ? el("a", { class: "btn" + (cls ? " " + cls : ""), href, text, ...(out ? { target: "_blank", rel: "noopener noreferrer" } : {}) }) : null);
    const row = (k, v) => (v ? el("li", {}, [el("span", { class: "k", text: k }), typeof v === "string" ? el("span", { text: v }) : v]) : null);
    const wa = typeof p.wa_link === "string" && p.wa_link.startsWith("https://wa.me/") ? p.wa_link : null;
    const tel = /^tel:\+90\d{10}$/.test(p.tel || "") ? p.tel : null;
    const web = /^https?:\/\//.test(p.website || "") ? p.website : null;
    const label = (r.place && r.place.label) || "";
    // Teklif istenecekler: paneldeki kutucukla aynı seçim
    const cb = here && picks.has(r.id) && picks.get(r.id).isConnected ? picks.get(r.id) : null;
    const pickText = () => (cb.checked ? "✓ Teklif istenecekler arasında" : "Teklif istenecekler arasına ekle");
    const choose = cb && !cb.disabled ? el("button", { type: "button", class: "btn primary", "aria-pressed": String(cb.checked), text: pickText(), onclick: () => {
      cb.click(); choose.textContent = pickText(); choose.setAttribute("aria-pressed", String(cb.checked)); repaint();
    } }) : null;
    // Yoksa türünde sık sunulanlar ve gün: seçilen, hazır mesaja ve teklif bağlantısına yazılır (13.18 g)
    let next = null, busy = false;
    const msg = el("div", { class: "say pa-msg", "aria-live": "polite" });
    async function keep(a) {
      next = a;
      if (busy) return;
      busy = true;
      if (waBtn) waBtn.classList.add("wait");
      msg.replaceChildren();
      while (next) {
        const body = Object.fromEntries(Object.entries(next).filter(([, x]) => x));
        next = null;
        try {
          const q = (await api("POST", path + "/ask", body)).place;
          if (waBtn && typeof q.wa_link === "string" && q.wa_link.startsWith("https://wa.me/")) waBtn.href = q.wa_link;
        } catch (e) { if (!next) msg.replaceChildren(say(e.message, "err")); }
      }
      busy = false;
      if (waBtn) waBtn.classList.remove("wait");
    }
    const opt = p.options || { items: [], when: null };
    const waBtn = link(wa, "WhatsApp'tan yaz", "wa", true);
    if (waBtn) waBtn.addEventListener("click", (e) => { if (busy) e.preventDefault(); });
    const offers = page ? pageParts(page, jobId) : [
      p.phone && (wa || !p.asked) && (opt.items.length || opt.when) ? askBox(opt.items, opt.when, p.ask, "Bu türde sık sunulanlar; işletme kendi listesini henüz eklemedi. İşaretlediklerin " + (p.asked ? "hazır mesaja yazılır." : wa ? "hazır mesaja ve teklif bağlantısına yazılır." : "teklif bağlantısına yazılır."), keep) : null,
      msg,
      p.claim === "none" ? ownerCall(opt.when && opt.when.hold, () => { document.querySelectorAll(".rv-wrap").forEach((x) => x.remove()); openPlace(r.id, "owner", null, p.type); }) : null];
    const jobLink = (text) => el("a", { href: "/is/" + encodeURIComponent(jobId), text, onclick: (ev) => { if (ev.button || ev.metaKey || ev.ctrlKey) return; document.querySelectorAll(".rv-wrap").forEach((x) => x.remove()); inWindow(jobId)(ev); } });
    return [
      el("h3", { text: p.name }), el("p", { class: "muted small", text: [label, [p.district, p.city].filter(Boolean).join(" / "), r.place && r.place.km ? `yaklaşık ${r.place.km} km` : null].filter(Boolean).join(" · ") }),
      el("div", { class: "actions rv-acts" }, [choose, waBtn, link(tel, "Ara"), link(p.map, "Yol tarifi", "", true), link(web, "Web sitesi", "", true)].filter(Boolean)),
      el("ul", { class: "flist rv-info" }, [row("Telefon", String(p.phone || "").replace(/^\+90(\d{3})(\d{3})(\d{2})(\d{2})$/, "0$1 $2 $3 $4")), row("Adres", p.address), row("Web", web ? el("a", { href: web, target: "_blank", rel: "noopener noreferrer nofollow", text: web.replace(/^https?:\/\/(www\.)?|\/$/g, "") }) : null),
        row("Puan", p.rating ? `★ ${String(p.rating.avg).replace(".", ",")} (${p.rating.count} doğrulanmış yorum)` : null),
        row("Neden burada", r.place && r.place.wanted ? "Bu işi onun penceresinden başlattın." : label ? `İşin için ${label} aradım; ${r.place && r.place.km ? "yakınında olmadığı için en yakın illerden" : "işinin yerindekilerden"} biri.` : null)].filter(Boolean)),
      ...offers,
      p.asked ? el("p", { class: "small", text: "Bu işletme için teklif bağlantısı hazırladın." })
        : !here || !p.can_ask ? el("p", { class: "small muted" }, [el("span", { text: p.can_ask ? "Fiyatını yazacağı bir teklif bağlantısı için " : p.phone && !p.no_quote ? "İşin bilgileri tamamlanınca fiyatını yazacağı bir teklif bağlantısı da hazırlarım. " : "" }), p.phone && !here ? jobLink("işi aç") : null].filter(Boolean)) : null,
      wa ? el("p", { class: "muted small", text: "WhatsApp mesajı işinin bilgileriyle hazır gelir; istediğin gibi değiştirip sen gönderirsin." }) : null,
      el("p", { class: "muted small", text: `${p.claim === "other" ? "İletişim bilgileri" : "Platform üyesi değil; bilgiler"} açık veriden (${p.source.replace(/^Kaynak: | \(açık veri\)$/g, "")}).` })];
  }

  function nearList(local, id, asksPlace, again) {
    if (!local) return null;
    const p = local.place || {};
    if (local.needs_place) return el("div", { class: "local" }, asksPlace
      ? [el("p", { class: "small", text: `Yeri seçince yakınındaki ${local.trade} önerileri burada görünür.` })]
      : [el("p", { class: "small", text: `Yakınındaki ${local.trade} önerilerini göstereyim. Nerede?` }), placePicker(id, null, again)]);
    const change = el("button", { type: "button", class: "link-btn small", text: "Konumu değiştir", onclick: () => change.replaceWith(placePicker(id, p.city, again)) });
    const items = (local.items || []).slice(0, 5);
    return el("div", { class: "local" }, [
      el("p", { class: "small" }, [el("b", { text: localLine(local) })]),
      p.by === "job" ? el("p", { class: "muted small", text: "Yeri önceki işinden aldım." }) : null,
      ...nearRows(items, id),
      items.length ? el("p", { class: "muted small", text: `Platform üyesi değiller; bilgiler açık veriden (${local.source.replace(/^Kaynak: | \(açık veri\)$/g, "")}). Sorular bitince istediklerine buradan sorabilirsin.` }) : null,
      el("div", { class: "actions" }, [items.length && local.href
        ? el("a", { class: "btn", href: local.href, target: "_blank", rel: "noopener", text: "Adres ve telefonlarını gör" }) : null, change].filter(Boolean)),
    ].filter(Boolean));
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
          docMark(x.from),
          fieldList(x.from && x.from.fields),
          x.note ? el("span", { text: "“" + x.note + "”" }) : null,
          x.unread != null ? el("div", { class: "actions" }, [talkButton("interest", x)])
            : wa ? el("a", { class: "btn wa", href: wa, target: "_blank", rel: "noopener noreferrer", text: "WhatsApp'tan dön" }) : null,
        ]);
      }),
      el("p", { class: "muted small", text: "Buradan yazışırsınız, numaranız birbirinize görünmez. Dönmek senin kararın." }),
    ]);
  }

  // Kontrol edilmiş mesleki belge (138): yalnız ne olduğu yazar, üstünlük ya da sıra bildirmez
  const docMark = (x) => ((x && x.documents) || []).length ? el("span", { class: "small doc-ok", text: "✓ Belgesi kontrol edildi: " + x.documents.join(", ") }) : null;
  // Kaydın kimden olduğu: satıcısı doğrulanmışsa adı, değilse sahibinin rolü
  const whose = (x) => (x.seller ? "Satıcı: " + x.seller : x.role_label);
  // "Satın al": dokununca yerine sipariş kartı gelir (arama listesi ve işin içindeki öneri aynı düğme)
  const buyOpen = (x, opt) => el("button", { type: "button", class: "btn fd-buy", text: "Satın al", "aria-label": x.title + " satın al",
    onclick: (ev) => (ev.currentTarget.closest(".sugg > .actions") || ev.currentTarget).replaceWith(buyCard(x.listing_id, { inList: true, ...opt })) });
  function suggestBox(list, intentId, local, pages, live, early) {
    const head = el("h3", { text: early ? early.head : "Platformda uygun kişiler" });
    // Randevu sayfaları üstteki "Hemen randevu alabileceğin işletmeler" bloğunda zaten varsa tekrar gösterilmez
    const shown = new Set((pages || []).map((p) => p.listing_id));
    const rows = (list || []).filter((x) => !shown.has(x.listing_id)).map((x) => {
      const box = el("div", { class: "sugg" }, [
        x.photo ? el("img", { class: "sugg-foto", src: picUrl(x.photo), alt: "", loading: "lazy" }) : null,
        el("span", { class: "rhead" }, [el("b", { text: x.title }),
          el("span", { class: "tag" + (x.match ? " shared" : ""), text: x.side === "supply" ? "Sunuyor" : "Arıyor" })]),
        x.price ? el("b", { class: "fd-price", text: x.price }) : null,
        el("span", { class: "muted small", text: [whose(x), x.age_days ? x.age_days + " gün önce" : "bugün"].filter(Boolean).join(" · ") }),
        docMark(x),
        fieldList(x.price ? (x.fields || []).filter((f) => f.value !== x.price) : x.fields),
      ].filter(Boolean));
      if (x.booking || x.business) box.append(el("div", { class: "actions" }, [el("a", { class: "btn primary",
        href: `/is/${x.listing_id}?talep=${intentId}`, text: x.booking ? "Randevu al" : "Sayfasını aç" }), lookAt(intentId, x.listing_id, x.title, "btn")]));
      else if (x.buy) box.append(el("div", { class: "actions" }, [buyOpen(x, { intentId }), lookAt(intentId, x.listing_id, x.title, "btn")]));
      else if (x.interested) box.append(el("span", { class: "muted small", text: "İlgilendiğini bildirdin." }), ...(x.talk ? [el("div", { class: "actions" }, [talkButton("interest", { id: x.talk, unread: 0 })])] : []));
      else box.append(el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: "İlgileniyorum", onclick: (ev) => {
        ev.target.remove(); box.append(interestForm(x, intentId, box));
      } }), lookAt(intentId, x.listing_id, x.title, "btn")]));
      return box;
    });
    const near = early ? early.near : localBlock(local, intentId);
    if (!rows.length && !near) return el("div", { class: "card group" }, [head,
      el("p", { class: "muted small", text: live ? "Şu an bu konuda başka bir kayıt yok. Seninki yayında; ilgilenenler sana ulaşır." : "Şu an bu konuda yayında bir kayıt yok. Yayınlarsan ilgilenenler sana ulaşır." })]);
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
  function localLine(local) {
    const p = local.place || {}, items = local.items || [];
    const where = p.district ? `${p.district} / ${at(p.city)}` : at(p.city);
    if (!items.length) return `${where} bu iş için kayıtlı ${local.trade} bulamadım.`;
    // Hepsi doğrudan o işi yapıyorsa "5 boyacı", genel kategoriden gelen varsa "5 uygun işletme".
    const what = items.every((x) => x.label === local.trade) ? local.trade : "uygun işletme";
    if (local.far && local.far === items.length) return `${at(p.city)} ${local.trade} bulamadım; en yakın illerdekileri getirdim.`;
    if (local.far) return `${at(p.city)} ${items.length - local.far} uygun işletme var; en yakın illerden de ekledim.`;
    if (local.widened && !local.count_here) return `${at(p.district)} ${local.trade} bulamadım; ${p.city} genelinde ${items.length} uygun işletme var.`;
    if (local.widened) return `${where} ${local.count_here} uygun işletme bulundu; ${p.city} genelinden de ekledim.`;
    return `${where} ${items.length} ${what} bulundu.`;
  }
  function localBlock(local, intentId) {
    if (!local) return null;
    const box = el("div", { class: "local" });
    if (local.needs_place) {
      box.append(el("p", { class: "small", text: `Yakındaki ${local.trade} işletmelerini göstereyim. İş nerede?` }), placePicker(intentId));
      return box;
    }
    const p = local.place || {};
    const items = local.items || [];
    const change = el("button", { type: "button", class: "link-btn small", text: "Konumu değiştir", onclick: () => {
      change.replaceWith(placePicker(intentId, p.city));
    } });
    // Yer bu iş için söylenmedi, önceki işten geldi: işletme seçilmeden önce sorulur; onaylanınca işe yazılır
    if (p.by === "job") {
      const where = p.district ? `${p.district} / ${at(p.city)}` : at(p.city);
      const yes = el("button", { type: "button", class: "btn primary", text: "Evet, orada", onclick: async () => {
        yes.disabled = true;
        try {
          await api("POST", `/v1/jobs/${encodeURIComponent(intentId)}/place`, { city: p.city, district: p.district || null });
          refresh();
        } catch (e) { yes.disabled = false; box.append(say(e.message, "err")); }
      } });
      box.append(el("p", { class: "small" }, [el("b", { text: `Bu iş de ${where} ${where.endsWith("e") ? "mi" : "mı"}?` })]),
        el("p", { class: "muted small", text: "Yeri önceki işinden aldım. Onaylarsan aşağıdakilerden seçip teklif isteyebilirsin." }),
        el("div", { class: "actions" }, [yes, change]), ...nearRows(items.slice(0, 5), intentId));
      return box;
    }
    if (!items.length) {
      box.append(el("p", { class: "small", text: localLine(local) }), change);
      return box;
    }
    box.append(el("p", { class: "small" }, [el("b", { text: localLine(local) })]));

    const MAX = 5;
    const checks = [];
    picks.clear();
    let pre = 0;
    const want = items.some((x) => x.wanted && x.reach && !x.asked);   // iş bir işletmenin penceresinden başladı: yalnız o seçili gelir
    for (const x of items) {
      const can = !!x.reach && !x.asked;
      const cb = el("input", { type: "checkbox", "aria-label": x.name });
      cb.disabled = !can;
      if (can && pre < MAX && (!want || x.wanted)) { cb.checked = true; pre++; }
      cb.addEventListener("change", () => {
        if (checks.filter((c) => c.cb.checked).length > MAX) { cb.checked = false; box.append(say(`En çok ${MAX} işletme seçebilirsin.`, "err")); }
      });
      checks.push({ cb, x });
      picks.set(x.node_id, cb);
      const how = x.asked ? "bağlantı hazırlandı" : x.reach === "whatsapp" ? "WhatsApp" : x.reach === "phone" ? "sabit hat" : "telefon yok";
      box.append(el("label", { class: "sugg check local-row" }, [cb, el("span", { class: "lr-text" }, [
        el("b", { text: x.name }),
        el("span", { class: "muted small", text: [x.wanted ? "senin seçtiğin" : null, x.label, spot(x), how, x.rating ? `★ ${String(x.rating.avg).replace(".", ",")} (${x.rating.count})` : null].filter(Boolean).join(" · ") }),
      ]), lookAt(intentId, x.node_id, x.name)]));
    }
    const go = el("button", { type: "button", class: "btn primary", text: "Bunlara teklif bağlantısı hazırla", onclick: async () => {
      const ids = checks.filter((c) => c.cb.checked).map((c) => c.x.node_id);
      if (!ids.length) return box.append(say("Önce en az bir işletme seç.", "err"));
      go.disabled = true;
      try { await pickProviders(intentId, { places: ids }); }
      catch (e) { go.disabled = false; box.append(say(e.message, "err")); }
    } });
    pickGo = go;
    if (checks.some((c) => !c.cb.disabled)) box.append(el("div", { class: "actions" }, [go]));
    box.append(
      el("p", { class: "muted small", text: `Bu işletmeler platform üyesi değil; bilgiler açık veriden (${local.source.replace(/^Kaynak: | \(açık veri\)$/g, "")}). Mesajı sen gönderirsin, ben kimseye kendiliğimden yazmam.` }),
      change);
    return box;
  }

  function placePicker(intentId, city, done = refresh) {
    const pf = placeFields(city ? { city } : null, { label: "İşin yeri" });
    const go = el("button", { type: "button", class: "btn", text: "Göster" });
    const box = el("div", { class: "iform" }, [...pf.nodes, go]);
    go.addEventListener("click", async () => {
      const p = pf.get();
      if (!p.city) return box.append(say("Önce il seç.", "err"));
      go.disabled = true;
      try {
        await api("POST", `/v1/jobs/${encodeURIComponent(intentId)}/place`,
          { city: p.city, district: p.district || null, neighborhood: p.neighborhood || null });
        done();
      } catch (e) { go.disabled = false; box.append(say(e.message, "err")); }
    });
    return box;
  }

  function interestForm(x, intentId, box, told) {      // told: kimin göreceği kartta zaten yazıyor
    const note = el("input", { type: "text", maxlength: 280, placeholder: "Ne sormak istersin? (isteğe bağlı)", "aria-label": "Not" });
    const go = el("button", { type: "button", class: "btn primary", text: "Bildir", onclick: async () => {
      go.disabled = true;
      try {
        const r = await api("POST", `/v1/listings/${encodeURIComponent(x.listing_id)}/interest`, { note: note.value.trim(), intent_id: intentId, consent: true });
        box.replaceChildren(...[el("b", { text: x.title }), el("span", { class: "muted small",
          text: r.duplicate ? "Bunu daha önce bildirmiştin." : "Bildirdim. Cevap gelince ana ekranda görürsün." }),
          r.talk ? el("div", { class: "actions" }, [talkButton("interest", { id: r.talk, unread: 0 })]) : null].filter(Boolean));
        // Misafirin cevabı yalnız bu tarayıcıda görünür: kaçırmasın diye numarasını doğrulayabilir
        if (r.talk && !(await memberNow())) {
          const keep = el("div", { class: "card group warn" }, [el("span", { class: "small", text: "Misafirsin, cevabı yalnız bu tarayıcıda görürsün. Telefonunla kaydedersen her yerden görürsün; numaran karşı tarafa gitmez." }),
            el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: "Telefonla kaydet", onclick: async () => { if (await memberNow() || await verifyPhone()) keep.remove(); } })])]);
          box.append(keep);
        }
      } catch (e) { go.disabled = false; form.append(say(e.message, "err")); }
    } });
    const form = el("div", { class: "iform" }, [note, el("p", { class: "muted small", text: told ? "Notunla birlikte işinin bilgileri de gider." : "Kaydın sahibiyle buradan yazışırsın; numaran görünmez, yalnız notun ve işinin bilgileri gider." }), go]);
    return form;
  }

  /* Onaylanmış (yayındaki) işin bilgilerini düzenleme: aynı sorular, verilen cevaplar seçili gelir. Kaydedince iş ve
     yayındaki kayıt güncellenir; teklifler, bağlantı ve süre aynı kalır. */
  const editButton = (id) => el("button", { type: "button", class: "btn", text: "Düzenle", onclick: () => openEdit(id) });
  const KEY_PICK = "n3_sec";     // katalog sohbetten açılırken: formda işaretli gelecek söz
  const keepPick = (id, pick) => { try { sessionStorage.setItem(KEY_PICK, JSON.stringify({ id, pick: pick || {} })); } catch (_) { /* form elle açılır */ } };
  function takePick(id) {
    try { const x = JSON.parse(sessionStorage.getItem(KEY_PICK) || "null"); if (!x || x.id !== id) return null; sessionStorage.removeItem(KEY_PICK); return x.pick; } catch (_) { return null; }
  }
  const KEY_EDIT = "n3_edit";   // iş başka bir yerden açılırken: açılınca formu göster
  function wantEdit(id) {
    try {
      if (sessionStorage.getItem(KEY_EDIT) !== id) return false;
      sessionStorage.removeItem(KEY_EDIT);
      return true;
    } catch (_) { return false; }
  }
  async function openEdit(id) {
    if (document.querySelector(".edit-wrap")) return;
    let r;
    try { r = await api("POST", `/v1/jobs/${encodeURIComponent(id)}/edit`, {}); }
    catch (e) { const m = say(e.message, "err"); $("thread").append(m); m.scrollIntoView({ block: "nearest" }); return; }
    let saved = null;
    const w = dialog(r.card.title, r.card.subtitle);
    w.body.closest(".pv-wrap").classList.add("edit-wrap");
    const paint = (card) => {
      w.body.replaceChildren(render({ ...card, title: "", subtitle: null }, { onAction: async (c, action, answers) => {
        const x = await api("POST", "/v1/cards/answer", { card_id: c.card_id, answers, action: action.kind });
        if (x.reply) saved = x;
        if (x.card) paint(x.card); else w.close(true);
      } }));
      w.body.closest(".pv-wrap").scrollTop = 0;
    };
    paint(r.card);
    await w.done;
    if (saved && id === current) { refresh({ reply: saved.reply }); loadRail(); }
  }

  /* İlan / talep metni: vekil verilen cevaplardan yazar, eksik bilgi metnin içinde boşluk olarak durur; dokununca
     tamamlanır. "Bunu kullan" denmeden yayına girmez. t: sunucudaki hali (listing_text.view); onFields: cevap eklenince. */
  function listingText(t, id, what, onFields, own, onSearch) {
    const box = el("div", { class: "anl" });
    let open = null, before = null;            // seçili boşluk · yanıttan önceki cümleler (yenisi işaretlenir)
    // own: metin sunucuda değil formda durur (sayfa tanıtımı): { send, max, bare }
    const send = own ? own.send : (body) => api("POST", `/v1/jobs/${encodeURIComponent(id)}/text`, body);
    const link = (text, fn) => el("button", { type: "button", class: "link-btn", text, onclick: fn });
    async function run(body, busy) {
      box.classList.add("busy");
      box.setAttribute("aria-busy", "true");
      if (busy) box.querySelector(".anl-say").textContent = busy;
      try {
        t = await send(body);
        if (t.preview) onFields(t.preview);
        if (t.search && onSearch) onSearch(t.search);
        paint();
      } catch (e) {
        if (body.op === "suggest") t.want = false;   // öneri isteğe bağlı: alınamazsa yayın adımı aynen sürer
        paint();
        if (body.op !== "suggest") box.append(say(e.message, "err"));
      }
      box.classList.remove("busy");
      box.removeAttribute("aria-busy");
      if (t.want) run({ op: "suggest" }, t.text ? "Metni yeni bilgiyle yeniden yazıyorum…" : "Cevaplarından bir metin yazıyorum…");
    }
    const answer = (g, value) => { before = t.lines || []; open = null; run({ op: "answer", field: g.id, value }); };
    function gapForm(g) {
      const kids = [el("b", { text: /\?$/.test(g.label) ? g.label : g.label + "?" })];
      const skip = el("button", { type: "button", class: "chip esc", text: "Bunu geç", onclick: () => answer(g, null) });
      if (g.type === "number") {
        const i = el("input", { type: "text", inputmode: "decimal", maxlength: 14, "aria-label": g.label });
        const ok = () => {
          const raw = i.value.trim().replace(/\./g, "").replace(",", ".");
          if (!raw || !Number.isFinite(Number(raw))) return i.focus();
          answer(g, Number(raw));
        };
        i.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); ok(); } });
        kids.push(el("div", { class: "row" }, [i, g.unit ? el("span", { class: "unit", text: g.unit }) : null,
          el("button", { type: "button", class: "btn", text: "Ekle", onclick: ok }), skip].filter(Boolean)));
      } else {
        const multi = g.type === "multi_select";
        const c = window.N3Cards.chips(g.options, multi, null, g.max_select, () => { if (!multi && c.get()) answer(g, c.get()); });
        c.node.append(...[multi ? el("button", { type: "button", class: "btn", text: "Ekle", onclick: () => { if (c.get().length) answer(g, c.get()); } }) : null, skip].filter(Boolean));
        kids.push(c.node);
      }
      return el("div", { class: "anl-q" }, kids);
    }
    function edit() {
      const a = el("textarea", { maxlength: own ? own.max : 600, rows: 5, "aria-label": what + " metni" });
      a.value = t.text || "";
      box.replaceChildren(head("Sen yazıyorsun"), a, el("div", { class: "actions" }, [
        el("button", { type: "button", class: "btn primary", text: "Kaydet", onclick: async (ev) => {
          ev.target.disabled = true;
          box.querySelectorAll(".say").forEach((x) => x.remove());
          try { t = await send({ op: "write", text: a.value }); paint(); }
          catch (e) { ev.target.disabled = false; box.append(say(e.message, "err")); }
        } }), link("Vazgeç", paint)]));
      a.focus();
    }
    const head = (tag, ok) => el("div", { class: "anl-h" }, [el("span", { text: what + " metnin" }),
      el("span", { class: "tag" + (ok ? " shared" : ""), text: tag })]);
    function paint() {
      const on = t.state === "on", gaps = t.gaps || [];
      if (!gaps.some((g) => g.id === open)) open = gaps.length ? gaps[0].id : null;
      box.classList.toggle("ok", on);
      const status = el("span", { class: "anl-say muted small", "aria-live": "polite" });
      if (t.state === "off" || (t.state === "none" && !gaps.length && !t.want)) {
        box.replaceChildren(head("İsteğe bağlı"), status, el("div", { class: "actions" }, [
          t.state === "off" ? link("Vekilim yazsın", () => run({ op: "on" })) : null, link("Kendim yazayım", edit)].filter(Boolean)));
        return;
      }
      const chip = (g) => el("button", { type: "button", class: "gap" + (g.id === open ? " on" : ""), text: g.label.replace(/\s*\?$/, "") + "?",
        "aria-pressed": g.id === open ? "true" : "false", onclick: () => { open = g.id; paint(); } });
      const say1 = t.by !== "user" && t.lines ? t.lines.flatMap((x, i) => [i ? " " : "",
        before && t.lines.some((y) => before.includes(y)) && !before.includes(x) ? el("mark", { text: x }) : x]) : [t.text || (gaps.length ? "Şunları da eklersen karşı taraf daha kolay karar verir:" : "")];
      const p = el("p", {}, [...say1, ...gaps.flatMap((g) => [" ", chip(g)])].map((x) => (typeof x === "string" ? document.createTextNode(x) : x)));
      const now = gaps.find((g) => g.id === open);
      box.replaceChildren(...[head(on ? (t.by === "user" ? "Sen yazdın" : "Onayladın") : "Vekilinin önerisi", on), p,
        t.note ? el("p", { class: "muted small", text: t.note }) : null, now ? gapForm(now) : null, status,
        el("div", { class: "actions" }, [
          !on && t.text ? el("button", { type: "button", class: "btn primary", text: "Bunu kullan", disabled: !!t.want, onclick: () => run({ op: "use", text: t.text }) }) : null,
          t.redo ? link("Vekilim yeniden yazsın", () => { before = null; run({ op: "again" }, "Metni yeniden yazıyorum…"); }) : null,
          link(t.text ? "Kendim düzelteyim" : "Kendim yazayım", edit), link("Metin olmasın", () => run({ op: "off" }))].filter(Boolean)),
        !on && t.text ? el("span", { class: "muted small", text: "Yalnız verdiğin bilgilerden yazdım. " + (own ? own.bare : `Kullanmazsan ${what.toLocaleLowerCase("tr")} metinsiz yayınlanır.`) }) : null].filter(Boolean));
    }
    paint();
    if (t.want) run({ op: "suggest" }, "Cevaplarından bir metin yazıyorum…");
    return box;
  }

  /* Ürün ilanının başı: ad, fiyat, seçenekler (beden, renk). Alıcı seçer, seçimi bıraktığı nota yazılır; sahibi
     adı ve fiyatı burada düzeltir (edit). Hangi alanın ne olduğu türün kaydından gelir. */
  function productOptions(options, onPick) {
    const chosen = new Map();
    return el("div", { class: "pr-opts" }, options.map((o) => {
      const vals = o.values.map((t) => (onPick ? el("button", { type: "button", class: "chip", text: t, "aria-pressed": "false", onclick: (e) => {
        const on = chosen.get(o.label) !== t;
        if (on) chosen.set(o.label, t); else chosen.delete(o.label);
        for (const b of vals) b.setAttribute("aria-pressed", String(on && b === e.currentTarget));
        for (const b of vals) b.classList.toggle("on", on && b === e.currentTarget);
        onPick([...chosen].map(([k, x]) => `${k}: ${x}`).join(", "), chosen);
      } }) : el("span", { class: "pr-val", text: t })));
      return el("div", { class: "pr-opt", role: "group", "aria-label": o.label }, [el("span", { class: "pr-k", text: o.label }), el("div", { class: "pr-vals" }, vals)]);
    }));
  }
  function productHead(pv, own, edit) {
    const p = pv.product, price = p.price || {};
    const link = (text, fn, label) => el("button", { type: "button", class: "link-btn small", text, "aria-label": label, onclick: fn });
    const nameRow = el("div", { class: "pr-name" }), priceRow = el("div", { class: "pr-price" });
    const form = (row, input, unit, read, back) => {
      const msg = el("div", { "aria-live": "polite" });
      const go = el("button", { type: "button", class: "btn", text: "Kaydet", onclick: async () => {
        const body = read(input.value.trim());
        if (!body) return input.focus();
        go.disabled = true; msg.replaceChildren();
        try { await edit(body); } catch (e) { go.disabled = false; msg.replaceChildren(say(e.message, "err")); }
      } });
      input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); go.click(); } });
      row.replaceChildren(el("div", { class: "pr-form" }, [input, unit ? el("span", { class: "unit", text: unit }) : null, go,
        back ? link("Vazgeç", back) : null].filter(Boolean)), msg);
    };
    const editName = () => {
      const i = el("input", { type: "text", maxlength: 80, "aria-label": "Ürünün adı", placeholder: "Ürünün adı" });
      i.value = pv.title;
      form(nameRow, i, null, (t) => (t ? { own: t } : null), showName);
      i.focus(); i.select();
    };
    const editPrice = (focus) => {
      const i = el("input", { type: "text", inputmode: "decimal", maxlength: 14, "aria-label": own.price.label });
      if (price.amount) i.value = String(price.amount).replace(".", ",");
      form(priceRow, i, "TL", (t) => { const n = Number(t.replace(/\./g, "").replace(",", ".")); return n > 0 && Number.isFinite(n) ? { price: n } : null; }, showPrice);
      if (focus) i.focus();
    };
    const showName = () => nameRow.replaceChildren(...[el("h4", { text: pv.title }), own ? link("Adı değiştir", editName) : null].filter(Boolean));
    const showPrice = () => priceRow.replaceChildren(...[
      el("b", { class: price.amount ? "pr-money" : "pr-none", text: price.value || "Fiyat yazılmamış" }),
      own && own.price ? link(price.amount ? "Değiştir" : "Fiyat yaz", () => editPrice(true), price.amount ? "Fiyatı değiştir" : "Fiyat yaz") : null].filter(Boolean));
    showName(); showPrice();
    const nouns = own && (own.nouns || []).length ? el("div", { class: "pr-ask" }, [el("b", { text: "Ürün ne?" }),
      el("div", { class: "pr-vals" }, [...own.nouns.map((n) => el("button", { type: "button", class: "chip", text: n, onclick: async (e) => {
        const b = e.currentTarget; b.disabled = true;
        try { await edit({ noun: n }); } catch (x) { b.disabled = false; nameRow.append(say(x.message, "err")); }
      } })), el("button", { type: "button", class: "chip esc", text: "Kendim yazayım", onclick: editName })])]) : null;
    return el("div", { class: "pr-head" }, [el("span", { class: "tag", text: p.tag }), nameRow, nouns, priceRow].filter(Boolean));
  }

  /* Kaydın Google'da ve paylaşım önizlemesinde görüneceği hal. Metin, ad, fiyat ya da yer değiştikçe yenilenir.
     Yeri olmayan kayda il eklenir: arayan "Samsun kadın tişört" yazar. */
  function searchPreview(id, onSet) {
    const box = el("div", { class: "gg" });
    const paint = (s) => {
      const link = el("button", { type: "button", class: "link-btn small", text: s.place ? "Yeri değiştir" : "İl ekle", onclick: () => {
        const pf = window.N3Cards.placeFields(s.place, { label: "İlanın yeri" }), msg = el("div", { "aria-live": "polite" });
        const go = el("button", { type: "button", class: "btn", text: "Kaydet", onclick: async () => {
          const p = pf.get();
          if (!p || !p.city) return msg.replaceChildren(say("Önce ili seç.", "err"));
          go.disabled = true;
          try { onSet(await api("POST", `/v1/jobs/${encodeURIComponent(id)}/text`, { op: "place", city: p.city, district: p.district || null })); }
          catch (e) { go.disabled = false; msg.replaceChildren(say(e.message, "err")); }
        } });
        foot.replaceChildren(...pf.nodes, el("div", { class: "actions" }, [go, el("button", { type: "button", class: "link-btn", text: "Vazgeç", onclick: () => paint(s) })]), msg);
      } });
      const foot = el("div", { class: "gg-f" }, [el("span", { class: "muted small", text: s.place ? [s.place.district, s.place.city].filter(Boolean).join(", ")
        : "Yer yazmıyor. İl eklersen o ilde arayanlar da bulur." }), link]);
      box.replaceChildren(el("span", { class: "gg-k", text: "Google'da böyle görünür" }), el("div", { class: "gg-s" }, [
        el("span", { class: "gg-u", text: location.host }), el("b", { class: "gg-t", text: s.title }), el("span", { class: "gg-d", text: s.description })]), foot);
    };
    box.paint = paint;
    return box;
  }

  function visibilityBox(v, d) {
    const box = visibilityCard(v, d);
    return v.order ? el("div", { class: "vis-sale" }, [box, saleBox(v.order, d)]) : box;
  }
  function visibilityCard(v, d) {
    const supply = (v.preview || {}).side === "supply";
    // Yayındaysa "yayınla" çağrısı gösterilmez; başlık durumu söyler.
    if (v.closed) return el("div", { class: "card group" }, [el("h3", { text: v.closed.title }), el("p", { class: "small", text: v.closed.text }),
      d.editable ? el("div", { class: "actions" }, [editButton(d.intent_id)]) : null].filter(Boolean));
    const prod = (v.preview || {}).product;
    const title = prod ? prod.tag + (v.on ? " ilanın yayında" : " ilanın")
      : v.on ? (supply ? "İlanın yayında" : "Talebin yayında") : (supply ? "İlan olarak yayınla" : "Talebini yayınla");
    const box = el("div", { class: "card group" }, [el("h3", { text: title })]);
    if (v.blocked) {
      box.append(el("p", { class: "muted small", text: v.blocked }));
      if (d.editable) box.append(el("div", { class: "actions" }, [editButton(d.intent_id)]));
      return box;
    }
    const pv = v.preview || {};
    let fields = fieldList(pv.fields);
    // Resimler ilandaki yerinde, en üstte durur: metnin ve bilgilerin altında kalınca görülmüyordu
    const search = v.text && v.text.search ? searchPreview(d.intent_id, (t) => { v.text = t; onPlace(t); }) : null;
    if (search) search.paint(v.text.search);
    const onSearch = (s) => search && search.paint(s);
    let onPlace = () => refresh();
    const photosNode = photoField(d.intent_id, pv.photos, (l) => { pv.photos = l; });
    const productShown = () => {
      const box = el("div", { class: "sugg preview pr" });
      let head, opts, facts, text;
      const parts = (p, own) => {
        head = productHead(p, own, async (body) => {
          const r = await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/product`, body);
          Object.assign(pv, r.preview); v.product = r.product; v.text = r.text; onSearch(r.text.search);
          text = textBox(); parts(pv, v.product); lay();
        });
        opts = (p.product.options || []).length ? productOptions(p.product.options) : null;
        facts = fieldList(p.product.facts);
      };
      const textBox = () => (v.text ? listingText(v.text, d.intent_id, "İlan", (p) => { Object.assign(pv, p); parts(pv, v.product); lay(); }, null, onSearch) : null);
      onPlace = (t) => { Object.assign(pv, t.preview); onSearch(t.search); text = textBox(); parts(pv, v.product); lay(); };
      const lay = () => box.replaceChildren(...[photosNode, head, opts, text, facts, search,
        el("span", { class: "muted small", text: "Satıcı: " + pv.role_label + " (adın görünmez)" })].filter(Boolean));
      text = textBox(); parts(pv, v.product); lay();
      return box;
    };
    const shown = prod ? productShown() : el("div", { class: "sugg preview" }, [
      photosNode,
      el("span", { class: "rhead" }, [el("b", { text: pv.title }),
        el("span", { class: "tag", text: pv.side === "supply" ? "Sunuyor" : "Arıyor" })]),
      el("span", { class: "muted small", text: pv.role_label }),
      v.text ? listingText(v.text, d.intent_id, supply ? "İlan" : "Talep", (l) => {
        const now = fieldList(l.fields);
        if (fields && now) fields.replaceWith(now);
        fields = now;
      }, null, onSearch) : null,
      fields, search,
    ].filter(Boolean));
    // Ücretli adım (işlem sözlüğü): tutar çekirdekten gelir, onayda yalnız "hâlâ aynı mı" denetimi için geri gider
    const fee = v.fee || null, due = !!fee && fee.state === "due";
    const bid = v.bidding || null, tender = !!bid && bid.best === "low", bidForm = bid && !(bid.live && bid.live.bids) ? bidTerms(bid) : null;
    const saveBid = () => api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/bidding`, bidForm.get());
    const post = async (body, btn) => {
      btn.disabled = true;
      if (body.on && due) body = { ...body, expected_kurus: fee.amount_kurus };
      try { if (body.on && bidForm && bid.needed) await saveBid(); await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/visibility`, body); refresh(); loadRail(); }
      catch (e) { btn.disabled = false; box.append(say(e.message, "err")); }
    };
    const bidCard = (title, text, label) => {
      const go = el("button", { type: "button", class: "btn primary", text: label, onclick: async () => {
        go.disabled = true;
        try { await saveBid(); refresh(); loadRail(); } catch (e) { go.disabled = false; card.append(say(e.message, "err")); }
      } });
      const card = el("div", { class: "bid-set" }, [el("b", { text: title }), text ? el("p", { class: "small", text }) : null, bidForm.node, el("div", { class: "actions" }, [go])].filter(Boolean));
      return card;
    };
    if (v.on) {
      if (bid && bid.live) {
        box.append(bidBox(v.listing_id, bid.live));
        if (bidForm) box.append(el("details", { class: "bid-more" }, [el("summary", { text: tender ? "Tavan fiyatı ya da düşüşü değiştir" : "Başlangıç fiyatını ya da artışı değiştir" }), bidCard("Koşullar", "İlk teklif gelene kadar değiştirebilirsin.", "Kaydet")]));
      } else if (bidForm) box.append(bidCard("İlanın şu an teklif almıyor", (tender ? "Ters ihale" : "Açık artırma") + " için üç bilgiyi onayla; süre hemen başlar.", "Teklif almaya başla"));
      const until = v.until ? new Date(v.until).toLocaleDateString("tr-TR", { day: "numeric", month: "long" }) : "";
      box.append(el("p", { class: "small", text: `${until ? until + " tarihine kadar yayında" : "Yayında"}. ` +
        (bid && bid.live ? "Teklifler ve sorular buraya düşer." : supply ? "İlgilenenler buraya düşer." : "İlgilenen ya da teklif veren olunca burada ve İşler listesinde görünür; başka bir şey yapman gerekmiyor.") }), shown);
      const off = el("button", { type: "button", class: "btn", text: "Yayından kaldır", onclick: () => {
        if (bid && bid.live && bid.live.bids && !off.dataset.sure) {
          off.dataset.sure = "1"; off.textContent = "Evet, kaldır";
          return box.append(say(`${bid.live.bids} teklif geldi. Kaldırırsan hepsi düşer ve ${tender ? "ters ihale" : "satış"} iptal olur, ücretleri geri döner. Bu, sonraki ilanlarında “teklif aldıktan sonra vazgeçti” diye görünür.`));
        }
        post({ on: false }, off);
      } });
      const acts = el("div", { class: "actions" }, d.editable ? [editButton(d.intent_id)] : []);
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
    if (bid && bid.last) box.append(bidBox(bid.last.listing_id, bid.last));
    box.append(el("p", { class: "small", text: "Aynı konuyla ilgilenen kullanıcılar şunu görür:" }), shown);
    if (d.editable) box.append(el("div", { class: "actions" }, [editButton(d.intent_id)]));
    if (bidForm && !bid.needed) box.append(bidCard(tender ? "Ters ihaleyle al" : "Açık artırmayla sat", null, tender ? "Ters ihale yap" : "Açık artırma yap"));
    else if (bidForm && due && !fee.enough) box.append(bidCard(tender ? "Ters ihale koşulları" : "Açık artırma koşulları", bid.saved ? null : "Ödemeden önce kaydet.", "Kaydet"));
    else if (bidForm) box.append(el("div", { class: "bid-set" }, [el("b", { text: tender ? "Ters ihale koşulları" : "Açık artırma koşulları" }), bidForm.node]));
    if (fee) box.append(feeStep(fee, d.intent_id));
    if (due && !fee.enough) return box;                       // kredi yetmiyor: ücret ödeme ekranında, şartlar da orada
    const goText = due ? `${fee.amount} öde ve yayınla` : "Yayınla";
    if (v.terms_needed) {
      const ok = el("input", { type: "checkbox" });
      const go = el("button", { type: "button", class: "btn primary", text: goText, onclick: () => {
        if (!ok.checked) return box.append(say("Önce şartları onaylaman gerekiyor.", "err"));
        post({ on: true, accept_terms: true }, go);
      } });
      box.append(
        el("b", { class: "small", text: `“${v.role_label}” rolün için şartlar (bir kez onaylarsın)` }),
        el("ul", { class: "terms small" }, (v.terms || []).map((t) => el("li", { text: t }))),
        el("label", { class: "check small" }, [ok, document.createTextNode(" Şartları okudum, onaylıyorum.")]),
        el("div", { class: "actions" }, [go]));
    } else {
      const go = el("button", { type: "button", class: "btn primary", text: goText, onclick: () => post({ on: true }, go) });
      box.append(el("p", { class: "muted small", text: `“${v.role_label}” rolün için şartları daha önce onayladın.` }),
        el("div", { class: "actions" }, [go]));
    }
    return box;
  }

  // Yayından önceki ücret adımı. Kredi yetiyorsa krediden düşer; yetmiyorsa paket gerekmez, yalnız bu ücret ödenir ve
  // ödeme gelince ilan yayına girer. Havale bekleniyorsa bilgisi burada durur. Fiyat açılmadıysa adım ücretsiz görünür.
  function feeStep(f, intentId) {
    const row = (k, t) => el("div", { class: "row" }, [el("span", { class: "unit", text: k }), el("b", { text: t })]);
    const box = el("div", { class: "fee-step" + (f.state === "due" ? "" : " ok") }, [el("b", { text: f.state === "due" ? f.label : f.short })]);
    if (f.state === "free") box.append(el("span", { class: "small", text: f.note }));
    else if (f.state === "paid") box.append(el("span", { class: "small", text: `${f.waived ? "Ücretsiz hakkınla yayınlandı." : "Ödendi."} ${longDate(f.paid_until)} tarihine kadar yeniden ücret alınmaz.` }));
    else {
      box.append(row("Tutar", f.amount), ...(f.enough ? [row("Kredin", f.available)] : []));
      if (f.limit_note) box.append(el("span", { class: "small", text: f.limit_note }));
      if (f.enough) box.append(el("span", { class: "muted small", text: `Onaylayınca kredinden düşülür ve ${f.words.then}. Ücret ${f.days} günü kapsar.` }));
      else {
        if (!f.topup_open) { box.append(say("Ödeme şu an kapalı.", "sys")); return box; }
        const href = "/kredim?is=" + encodeURIComponent(intentId);
        if (f.waiting) {
          box.append(el("span", { class: "small", text: `Havalen bekleniyor. Para hesaba geçip onaylanınca ${f.words.then}.` }),
            transferBox(f.waiting.merchant_oid, f.waiting.transfer, () => refresh(), f.words),
            el("a", { class: "small", href, text: "Başka bir yolla öde" }));
          return box;
        }
        box.append(el("span", { class: "muted small", text: `Yalnız bu ücreti ödersin, paket almana gerek yok. Ödeme gelince ${f.words.then}. Ücret ${f.days} günü kapsar.` }));
        if (!f.payment_ready) box.append(say("Ödeme altyapısı onay sürecinde. Adımları görebilirsin; şimdilik ödeme alınmaz.", "sys"));
        box.append(el("div", { class: "actions" }, [el("a", { class: "btn primary", text: `${f.amount} öde ve ${f.words.verb}`, href })]));
      }
    }
    return box;
  }

  /* İş yanlış rolde açıldıysa: kartı burada açılır, taşınacağı rol seçilir. Başka rolü yoksa söylenir */
  function roleButton(d) {
    const b = el("button", { type: "button", class: "btn", text: "Rolünü değiştir", onclick: async () => {
      b.disabled = true;
      try { const r = await api("GET", `/v1/jobs/${encodeURIComponent(d.intent_id)}/control?op=rol_degistir`); b.replaceWith(...(r.screen.blocks[0].ask ? renderBlocks(r.screen.blocks, { x: {}, tid: null }) : [say("Bu işi taşıyabileceğin başka bir rolün yok.")])); }
      catch (e) { b.replaceWith(say(e.message, "err")); }
    } });
    return b;
  }

  function paintJobCard(d) {
    const known = (d.known || []).map((k) => el("li", {}, [
      el("span", { class: "k", text: k.label.charAt(0).toLocaleUpperCase("tr") + k.label.slice(1) }),
      el("span", { class: "v" }, [document.createTextNode(k.value),
        k.source === "understood" ? el("span", { class: "tag", text: "anladığım" })
          : k.shared ? el("span", { class: "tag shared", text: "karşı tarafa gider" }) : null]),
    ]));
    // İşin bilinenleri panonun parçası; plan sohbette tek satırlık kartta (planCard).
    if (d.closed) {
      $("board-info").replaceChildren(...[equationBox(d), el("div", { class: "jobinfo" }, [
        el("h3", { class: "ji-h", text: "Bu iş" }),
        el("span", { class: "jc-status", text: "Sonuçlandı: " + d.result.label + " · " + longDate(d.result.at) }),
        el("p", { class: "muted small", text: "Sonuçlanan iş salt okunurdur; değiştirmek için yeni bir iş başlat." }),
        d.work && d.talk_erased ? null : eraseButton(d),
        d.work ? eraseRecordButton(d) : null,
      ].filter(Boolean))].filter(Boolean));
      return;
    }
    $("board-info").replaceChildren(...[equationBox(d), el("div", { class: "jobinfo" }, [
      el("h3", { class: "ji-h", text: "Bu iş" }),
      el("span", { class: "jc-status", text: d.status }),
      bar(d.progress),
      known.length ? el("ul", { class: "summary" }, known)
        : d.route === "offer_booking" ? null : el("p", { class: "muted", text: "Söylediklerin burada birikecek." }),
      el("button", { type: "button", class: "btn", text: "Başka bir işlem başlat", onclick: startFlow }),
      d.route === "offer_booking" ? null : roleButton(d),
      closeButton(d.intent_id),
      eraseButton(d),
    ].filter(Boolean))].filter(Boolean));   // null düğüm "null" yazısı olur
  }

  /* İşin denklemi: Aktör × Rol × Tür × İşlem = Sonuç. Adlar sözlüklerden gelir (sunucu: equation);
     sonuca giden yol çekirdeğin plan adımlarıdır, olası sonuçlar işlemin sözlükteki sonuçları. */
  function equationBox(d) {
    const e = d.equation;
    if (!e) return null;
    const unknown = d.closed ? "belirtilmedi" : "henüz belli değil";
    const terms = [["aktor", "Aktör", actingName || "Sen"], ["rol", "Rol", e.role || "Kişisel"], ["tur", "Tür", e.type || unknown],
      ["islem", "İşlem", e.action || unknown], ["sonuc", "Sonuç", e.result || "?"]];
    const outs = d.closed ? [] : (e.outcomes || []);   // sonuçlanmış işte olası sonuçlar değil, sonucun kendisi
    const steps = d.plan || [];
    return el("section", { class: "eqbox", "aria-label": "Bu işin denklemi" }, [
      el("h3", { class: "eq-h", text: "Bu işin denklemi" }),
      el("dl", { class: "eq" }, terms.flatMap(([k, label, v]) => [
        el("dt", { class: "eq-" + k }, [el("span", { class: "eqdot", "aria-hidden": "true" }), el("span", { text: label })]),
        el("dd", { class: "eq-" + k + (v === unknown ? " muted" : ""), text: v })])),
      steps.length ? el("h3", { class: "eq-h", text: "Sonuca giden yol" }) : null,
      steps.length ? el("ol", { class: "eqpath" }, steps.map((x) => el("li", { class: "s-" + x.status }, [
        el("span", { class: "dot", "aria-hidden": "true" }), el("span", { text: x.label }),
        el("span", { class: "sr", text: " (" + ({ done: "tamamlandı", now: "şimdi", next: "sırada" }[x.status] || x.status) + ")" })]))) : null,
      outs.length ? el("h3", { class: "eq-h", text: "Bu iş nasıl kapanabilir" }) : null,
      outs.length ? el("ul", { class: "eqouts" }, outs.map((o) => el("li", { text: o }))) : null,
      outs.length ? el("p", { class: "muted small", text: "İş açık kalmaz: bunlardan biriyle kapanır." }) : null,
    ].filter(Boolean));
  }

  const longDate = (iso) => { try { return new Date(iso).toLocaleDateString("tr-TR", { day: "numeric", month: "long", year: "numeric" }); } catch (_) { return ""; } };
  /* Sonuçlanmış işin özeti (salt okunur): sonucun sözlükteki adı ve tarihi; aynı türden yeni iş tek dokunuş. */
  function closedCard(d) {
    const r = d.result || {};
    return el("section", { class: "donecard " + (r.matched ? "ok" : "no"), "aria-label": "Bu işin sonucu" }, [
      el("span", { class: "dc-k", text: "Sonuç" }),
      el("b", { class: "dc-v", text: r.label || "Sonuçlandı" }),
      el("span", { class: "dc-s", text: longDate(r.at) + " · Bu iş kapandı; sohbet salt okunur." }),
      el("div", { class: "actions" }, [
        el("button", { type: "button", class: "btn", text: "Benzer bir iş başlat", onclick: () => {
          if (Flow.embed) { history.replaceState(null, "", "/?pencere=1"); route(); } else go("/");
          const inp = $("ask-input");
          inp.value = d.title || "";
          inp.focus();
        } }),
      ]),
      // Puan sonuçtan doğar: rehberden seçilen işletmeyle tamamlanan iş (13.18)
      d.review && d.review.can ? reviewButton("match", d.intent_id, `★ ${d.review.name} için puan ver`) : null,
      d.review && d.review.done ? el("span", { class: "dc-s", text: `${d.review.name} için puanını verdin.` }) : null,
    ]);
  }

  /* Adımlı iş (137): çözüm adımlara bölünür. Sistemin payı sırayla kendiliğinden yazılır, kişinin adımı onun
     dokunuşunu bekler, başkasının yapacağı adım ilan ya da teklif işini açar. Hepsi bitince ihtiyaç karşılandı mı diye sorulur. */
  const STEP_WHO = { system: "Ben yaparım", me: "Sen", other: "Başkası" };
  const stepText = (t) => el("div", { class: "st-out" }, String(t || "").split("\n").filter((x) => x.trim()).map((x) =>
    /^- /.test(x) ? el("p", { class: "li", text: x.slice(2) }) : el("p", { text: x })));
  function stepsCard(d, now) {
    const id = d.intent_id, url = "/v1/jobs/" + encodeURIComponent(id) + "/steps";
    const box = el("section", { class: "card stepc", "aria-label": "Adımlar" }, [working("Adımlara bakıyorum…")]);
    const opened = new Set();
    let v = null, busy = null, err = "", failedRun = null;
    now.append(box);
    const here = () => id === current && box.isConnected;
    const type = (hint) => { const i = $("add-input"); i.placeholder = hint; i.focus(); };
    async function send(op, step, note) {
      busy = { op, step }; err = ""; paint();
      try {
        const r = await api("POST", url, { op, ...(step ? { step } : {}), ...(note ? { note } : {}) });
        busy = null;
        if (!here()) return;
        if (r.opened) Flow.open(r.opened.intent_id);
        if (r.closed || ["plan", "failed", "unmet"].includes(op)) {
          await refresh();
          if (op === "unmet") type("Eksik kalan ne? Yaz, adımları yenileyeyim…");
          return;
        }
        if (op === "redo" || (op === "run" && !opened.size)) opened.add(step);   // ilk hazırlanan açık durur, sonrakiler ekranı uzatmaz
        v = r;
        side();
      } catch (e) {
        busy = null; err = e.message;
        if (op === "run") failedRun = step;
        if (op === "plan") failedRun = "plan";
        if (e.status === 409 && here()) { try { v = await api("GET", url); } catch (_) { /* eldeki görünüm kalır */ } }
      }
      if (here()) { paint(); next(); }
    }
    /* Yan panel ve iş listesi de aynı adımı göstersin */
    function side() {
      api("GET", "/v1/jobs/" + encodeURIComponent(id)).then((j) => { if (here() && !j.closed) { shownJob = j; paintJobBar(j); paintJobCard(j); } }).catch(() => {});
      loadRail();
    }
    /* Sistemin sırası gelen adımı beklemeden yapılır; biri olmazsa durur, düğmesi görünür */
    function next() {
      if (busy || !v) return;
      if (!v.planned) { if (failedRun !== "plan") send("plan"); return; }
      if (v.run && !failedRun) send("run", v.run);
    }
    const act = (label, op, x, primary) => el("button", { type: "button", class: "btn" + (primary ? " primary" : ""), text: label, disabled: !!busy,
      onclick: () => { if (op === "license") return showLicense(x); if (op === "run") failedRun = null; send(op, x && x.id); } });
    // Belge adımı: kart adımın içinde açılır; belge onaylanınca adım kendiliğinden biter
    const papers = {};
    const showLicense = (x) => { papers[x.id] = papers[x.id] || licenseCard({ trade: x.trade }); paint(); };
    function row(x, n) {
      const mine = busy && busy.step === x.id;
      const facts = [x.by && x.who === "other" ? x.by : x.who === "system" && x.state === "done" ? "Ben yaptım" : STEP_WHO[x.who], x.due && x.state === "todo" ? "son gün " + longDate(x.due) : null,
        x.waits.length ? "önce: " + x.waits.join(", ") : null].filter(Boolean);
      const kids = [
        el("div", { class: "st-t" }, [el("b", { text: x.what }), el("span", { class: "muted small", text: facts.join(" · ") })]),
        x.how && x.state === "todo" && !mine ? el("p", { class: "st-how", text: x.how }) : null,
        mine && ["run", "redo"].includes(busy.op) ? el("p", { class: "st-how typing", text: "Hazırlıyorum…" }) : null,
        x.result ? resultOf(x) : null,
        x.child ? el("button", { type: "button", class: "btn", text: "İşi aç: " + x.child.title, onclick: () => Flow.open(x.child.intent_id) }) : null,
        x.state === "todo" && x.ops.length && !mine && !(x.who === "system" && !failedRun)
          ? el("div", { class: "actions" }, x.ops.map((o) => act(x.who === "system" ? "Yeniden dene" : o.label, o.id, x, o.primary))) : null,
        x.state === "todo" && papers[x.id] ? papers[x.id] : null,
        x.state === "done" && x.ops.some((o) => o.id === "undo") ? el("button", { type: "button", class: "link-btn", text: "Geri al", disabled: !!busy, onclick: () => send("undo", x.id) }) : null,
      ];
      const cls = x.state === "done" ? "done" : x.state === "failed" ? "no" : x.ready || x.child ? "now" : "wait";
      return el("li", { class: "st " + cls }, [el("span", { class: "st-n", "aria-label": x.state === "done" ? "bitti" : x.state === "failed" ? "olmadı" : "adım " + n,
        text: x.state === "done" ? "✓" : x.state === "failed" ? "×" : String(n) }), el("div", { class: "st-b" }, kids)]);
    }
    function resultOf(x) {
      if (x.who !== "system") return el("p", { class: "st-how", text: x.result });
      const copy = el("button", { type: "button", class: "btn", text: "Kopyala", onclick: async () => {
        try { await navigator.clipboard.writeText(x.result); copy.textContent = "Kopyalandı"; } catch (_) { copy.textContent = "Metni seçip kopyala"; }
      } });
      const det = el("details", { class: "st-res", open: opened.has(x.id) }, [el("summary", { text: "Hazırladığımı gör" }), stepText(x.result),
        (x.links || []).length ? el("p", { class: "small" }, ["Dayanak: ", ...x.links.flatMap((l, i) => [i ? ", " : "",
          el("a", { href: l.href, target: "_blank", rel: "noopener", text: l.label })])]) : null,
        el("div", { class: "actions" }, [copy, act("Yeniden yaz", "redo", x)])]);
      det.addEventListener("toggle", () => { if (det.open) opened.add(x.id); else opened.delete(x.id); });
      return det;
    }
    function paint() {
      if (!v || !v.planned) {
        box.replaceChildren(...(err ? [say(err, "err"), el("div", { class: "actions" }, [el("button", { type: "button", class: "btn primary", text: "Yeniden dene",
          onclick: () => { failedRun = null; send("plan"); } })])] : [working("Çözümü adımlara bölüyorum…")]));
        return;
      }
      const n = v.items.filter((x) => x.state === "done").length;
      box.replaceChildren(el("div", { class: "jobc-top" }, [el("b", { text: v.goal || v.title }), el("span", { class: "muted small", text: `${n}/${v.items.length}` })]),
        bar(v.items.length ? 100 * n / v.items.length : 0),
        el("ol", { class: "stlist" }, v.items.map((x, i) => row(x, i + 1))),
        ...(err ? [say(err, "err")] : []),
        v.done ? el("div", { class: "st-end" }, [el("b", { text: "İhtiyacın karşılandı mı?" }), el("div", { class: "actions" }, [
          act("Evet, karşılandı", "met", null, true), act("Hayır, eksik var", "unmet", null)])])
          : el("p", { class: "muted small", text: "Bir adımı değiştirmek ya da eklemek için aşağıya yazman yeter." }));
    }
    api("GET", url).then((r) => { if (here()) { v = r; paint(); next(); } }).catch((e) => { if (here()) box.replaceChildren(say(e.message, "err")); });
  }

  /* Vekilin planı sohbette tek satır: "Plan · 3/5 · Şimdi: …"; dokununca adımlar açılır */
  const planOpen = {};
  function planCard(d) {
    const steps = d.plan || [];
    const done = steps.filter((x) => x.status === "done").length;
    const now = steps.find((x) => x.status === "now");
    const st = jobState(d);
    const box = el("details", { class: "plancard" }, [
      el("summary", {}, [
        el("span", { class: "pc-l" }, [el("b", { text: "Planım" }), el("span", { class: "pc-n", text: `${done}/${steps.length}` }),
          now ? el("span", { class: "pc-now", text: now.label }) : null]),
        statePill(st),
      ]),
      // Tik işareti CSS ile çizilir (metin değil): kopyalanınca ayrı madde gibi düşmez.
      el("ol", { class: "plan" }, steps.map((x) => el("li", { class: "step s-" + x.status }, [
        el("span", { class: "dot", "aria-hidden": "true" }), el("span", { class: "lbl", text: x.label }),
        el("span", { class: "sr", text: " (" + ({ done: "tamamlandı", now: "şimdi", next: "sırada" }[x.status] || x.status) + ")" }),
      ]))),
    ]);
    if (planOpen[d.intent_id]) box.open = true;
    box.addEventListener("toggle", () => { planOpen[d.intent_id] = box.open; });
    return box;
  }

  /* Üst çubuk: rol etiketi, işin adı ve canlı durum */
  function paintJobBar(d) {
    $("jobbar").hidden = false;
    $("jb-role").textContent = d.role || "Kişisel";
    $("jb-role").hidden = !d.role;
    $("jb-title").textContent = d.title;
    $("jb-out").replaceChildren(...[outBadge(d)].filter(Boolean));
    const st = jobState(d);
    $("jb-live-t").textContent = st.label;
    $("jb-live").className = "jb-live " + st.cls;
    $("jb-live").title = d.status || "";
  }

  const hhmm = (iso) => { try { return new Date(iso).toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit" }); } catch (_) { return ""; } };
  function traceLine(text, hot, at) {
    return el("div", { class: "trace" + (hot ? " hot" : "") }, [el("span", { class: "tl", "aria-hidden": "true" }),
      el("span", { text: text + (at ? " · " + hhmm(at) : "") })]);
  }

  /* Sohbet: kayıtlı olaylardan (mesaj, kart cevabı, iz). Bekleyen kartın başlığı kartta zaten görünür. */
  function paintThread(items, d, card, turn) {
    const out = [];
    const list = items.slice();
    if (card && list.length && list[list.length - 1].card_id === card.card_id) list.pop();
    let run = [];
    const flush = () => {
      // Uzun ilerleme tek satıra katlanır; dokununca açılır
      if (run.length >= 3) {
        const last = run[run.length - 1];
        out.push(el("details", { class: "trace-fold" + (run.some((x) => x.hot) ? " hot" : "") }, [
          el("summary", {}, [el("span", { class: "tl", "aria-hidden": "true" }),
            el("span", { text: `${run.length} adım · son: ${last.text}` + (last.at ? " · " + hhmm(last.at) : "") })]),
          ...run.map((x) => traceLine(x.text, x.hot, x.at)),
        ]));
      } else out.push(...run.map((x) => traceLine(x.text, x.hot, x.at)));
      run = [];
    };
    for (const it of list) {
      if (it.who === "trace") { run.push(it); continue; }
      flush();
      if (it.who === "me") out.push(el("div", { class: "msg me", text: it.text }));
      else out.push(el("div", { class: "msg ai" }, [el("span", { text: it.text }),
        it.sub ? el("span", { class: "msg-sub", text: it.sub }) : null]));
    }
    flush();
    if (d.talk_erased) out.unshift(traceLine(d.closed ? "Bu işin sohbetini sildin; işin kaydı duruyor" : "Bu işin sohbetini sildin; iş kaldığı yerden sürüyor"));
    if (!out.length && d.title) out.push(el("div", { class: "msg me", text: d.title }));
    const lastAi = [...list].reverse().find((x) => x.who === "ai");
    if (turn && turn.notice) out.push(el("div", { class: "msg ai", text: turn.notice }));
    if (turn && turn.reply && (!lastAi || lastAi.text !== turn.reply)) out.push(el("div", { class: "msg ai", text: turn.reply }));
    if (d.parent) out.unshift(el("div", { class: "trace" }, [el("span", { class: "tl", "aria-hidden": "true" }),
      Flow.embed ? el("span", { text: `“${d.parent.title}” sohbetinden başladı; ondan bağımsız ilerler` })
        : el("span", {}, ["Şu işin sohbetinden başladı: ", el("a", { href: "/is/" + d.parent.intent_id, text: d.parent.title })])]));
    if ((d.plan || []).length && d.phase !== "steps") out.push(planCard(d));   // adımlı işte adımların kendisi kartta
    out.push(el("section", { id: "kids", class: "kids", "aria-label": "Bu sohbetten başlayan işlemler", hidden: true }));
    $("thread").replaceChildren(...out);
    paintKids(d);
  }

  /* Bu sohbetten başlayan başka işlemler: her biri bağımsız bir iştir, dokununca pencerede kaldığı yerden sürer. */
  function paintKids(d) {
    const box = $("kids"), kids = d.children || [];
    if (!box) return;
    box.hidden = !kids.length;
    box.replaceChildren(...(kids.length ? [el("h3", { text: "Buradan başlayan işlemler" }), ...kids.map((k) =>
      el("button", { type: "button", class: "kid", onclick: () => Flow.open(k.intent_id) }, kidBody(k)))] : []));
  }
  const kidBody = (k) => [el("span", { class: "kid-t" }, [el("b", { text: k.title }),
    el("span", { class: "muted small", text: k.closed ? "Sonuçlandı" : k.status || "" })]), statePill(jobState(k))];
  /* Pencere kapandı (ya da öndeki işlem değişti): bu sayfadaki yarım seçim bozulmadan yalnız alt işlemler yenilenir. */
  async function refreshKids(said) {
    const id = current;
    if (said) { const m = say(said); (id ? $("thread") : $("home-say")).append(m); m.scrollIntoView({ block: "nearest" }); }
    if (!id) {
      const cards = [...$("home-say").querySelectorAll(".kid[data-job]")];
      cards.forEach(paintStarted);
      $("home-say").querySelectorAll(".finds").forEach((x) => x.remove());
      if (cards.length) cards[cards.length - 1].after(findsSlot(cards[cards.length - 1].dataset.job));
      if (cards.length) cards[cards.length - 1].scrollIntoView({ block: "center" });   // yazma kutusunun altında kalmasın
      return openHomeLists();
    }
    try { const d = await api("GET", "/v1/jobs/" + encodeURIComponent(id)); if (id === current) paintKids(d); }
    catch (_) { /* kart eski haliyle kalır */ }
  }
  const startFlow = () => Flow.open(null, { parent: current });

  /* İşi sonuçlandır: "Bu iş ne oldu?" kartı panoda açılır; sonuç seçilince iş kapanır (030).
     Sunucuda sonuç kaydı yoksa eski iki adımlı kapatma: ilk dokunuş sorar, ikincisi kapatır. */
  function closeButton(id) {
    let armed = false;
    const b = el("button", { type: "button", class: "link-btn close", text: "Bu işi sonuçlandır", onclick: async () => {
      if (!armed) {
        try {
          const r = await api("GET", `/v1/jobs/${encodeURIComponent(id)}/outcome`);
          boardShow("Bu işi sonuçlandır", "Sonuç", [render(r.card, { onAction: closeWith, escapes: false })]);
          boardOpen("pano");   // düğme Bağlam sekmesinde: kart Pano'da açılır
          return;
        } catch (e) {
          if (e.status !== 409) { $("now").prepend(say(e.message, "err")); return; }
        }
        armed = true; b.textContent = "Emin misin? Kapatmak için tekrar dokun"; return;
      }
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

  /* Bu sohbeti sil (085): işlem sohbetten bağımsızdır. Yalnız konuşma silinir; iş ve kayıtları durur, iş sürer.
     Henüz iş doğmamış taslak yalnız sohbettir, o tamamen gider. Neyin silinip neyin kaldığı pencerede yazar. */
  function eraseButton(d) {
    return el("button", { type: "button", class: "link-btn close", text: "Bu sohbeti sil", onclick: () => {
      const w = dialog("Bu sohbeti sil", d.work
        ? "Yalnız konuşma silinir. İş durur: aşaması, seçtiğin bilgiler, ilanın, teklifler, randevular ve belgeler olduğu gibi kalır."
        : "Bu sohbetten henüz bir iş doğmadı. Silersen taslak da listenden kalkar.");
      confirmIn(w, "Sohbeti sil", async () => {
        const r = await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/erase`, {});
        w.close(true);
        loadRail();
        if (r.kept) refresh(); else go("/");
      });
    } });
  }
  /* Kapanmış işin kaydını silmek ayrı bir istektir; sohbet silmeyle karışmaz. */
  function eraseRecordButton(d) {
    return el("button", { type: "button", class: "link-btn close", text: "Bu işin kaydını sil", onclick: () => {
      const w = dialog("Bu işin kaydını sil", "Sonuçlanan bu iş listenden kalkar; başlığı, bilgileri ve gelen teklifler silinir. " +
        "Randevu, sipariş, belge ve ödeme kayıtların ayrıdır, durur. Geri alınmaz.");
      confirmIn(w, "Kaydı sil", async () => {
        await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/erase-record`, {});
        w.close(true);
        loadRail();
        go("/");
      });
    } });
  }
  function confirmIn(w, label, run) {
    const b = el("button", { type: "button", class: "btn primary", text: label, onclick: async () => {
      b.disabled = true;
      try { await run(); } catch (e) { b.disabled = false; w.err(e.message); }
    } });
    w.body.append(b);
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
    if (d.quotes) acts.append(el("button", { type: "button", class: "btn primary", text: "Hepsini yan yana gör", onclick: () => showQuotes(d.intent_id) }));
    else acts.append(el("button", { type: "button", class: "btn", text: "Şimdi kontrol et", onclick: () => refresh() }));
    box.append(acts);
    return box;
  }

  /* Eşleşme sonrası adımlar (035): teklif seçimi işi kapatmaz. Adımlar işlem sözlüğünden gelir;
     her adımı onu isteyen taraf(lar) onaylar. Ustaya bağlantıyı kullanıcı kendisi WhatsApp'tan gönderir. */
  /* Anlaşmanın konuşması: düğme okunmamış sayısını gösterir; kapanınca ekran yenilenir (iş konuşmanın içinde ilerlemiş olabilir). */
  function dealButton(t, after, first) {
    const b = talkButton("deal", { id: t.ref, unread: t.unread || 0 }, after);
    if (first) b.classList.add("primary");
    return b;
  }
  const agreedList = (t) => (t && (t.agreed_lines || []).length ? el("ul", { class: "flist" }, t.agreed_lines.map((x) => el("li", {}, [el("span", { class: "k", text: x.label }), el("span", { text: x.value })]))) : null);
  function matchPanel(d, fresh) {
    const m = d.match;
    const who = (m.quote && m.quote.provider) || "Karşı taraf";
    const id = d.intent_id;
    const cur = (m.steps || []).find((s) => s.id === m.current);
    const mine = cur && (cur.confirm === "self" || cur.confirm === "both") && !cur.requester;
    const tender = !!m.quote && m.quote.best === "low";
    const bid = !!(m.quote && m.quote.listing_id);      // açık artırmanın kazananı: kendi ekranından onaylar, bağlantı gönderilmez
    const theirs = cur && (cur.confirm === "counterpart" || cur.confirm === "both") && !cur.provider;
    const price = m.quote && m.quote.price != null ? " · " + Number(m.quote.price).toLocaleString("tr-TR") + " TL" : "";
    const list = el("ol", { class: "msteps" }, (m.steps || []).map((s) => {
      const wait = [];
      if (!s.done && (s.confirm === "self" || s.confirm === "both") && !s.requester) wait.push("sen");
      if (!s.done && (s.confirm === "counterpart" || s.confirm === "both") && !s.provider) wait.push(who);
      return el("li", { class: s.done ? "done" : (s.id === m.current ? "now" : "next") }, [
        el("b", { text: s.label }),
        el("span", { class: "muted small", text: s.done ? "tamam" : (wait.length ? "onay: " + wait.join(", ") : "") })]);
    }));
    const acts = el("div", { class: "actions" });
    const err = el("div", { class: "bubble err", hidden: true });
    const fail = (e) => { err.textContent = e.message; err.hidden = false; };
    if (mine) acts.append(el("button", { type: "button", class: "btn primary", text: "Onayla: " + cur.label, onclick: async (ev) => {
      ev.target.disabled = true;
      try {
        const r = await api("POST", `/v1/jobs/${encodeURIComponent(id)}/steps/${encodeURIComponent(cur.id)}`, {});
        if (r.state && r.state.closed) return matchDone(r.reply);
        refresh({ reply: r.reply });
      } catch (e) { ev.target.disabled = false; fail(e); }
    } }));
    const send = (link) => el("a", { class: "btn" + (mine ? "" : " primary"), href: link.wa, target: "_blank", rel: "noopener",
      text: "Onay bağlantısını WhatsApp'tan gönder" });
    const who2 = el("div", { class: "bid-win" });
    if (bid) api("GET", `/v1/jobs/${encodeURIComponent(id)}/bidding`).then((v) => {
      // İletişim sitede: numara görünmez, yazışma işin kaydıdır ve sırayı o belirler (147)
      const w = v.winner || {}, t = v.talk;
      who2.replaceChildren(...[w.note ? el("span", { class: "small", text: `Şartı: ${w.note}` }) : null, agreedList(t),
        t && t.say ? el("p", { class: "small", text: t.say }) : null,
        v.denied ? el("p", { class: "small warn", text: `${w.name || "Kazanan"} ona ulaşmadığını söyledi. Buradan yaz.` }) : null,
        t && t.ref ? el("div", { class: "actions" }, [dealButton(t, refresh, t.turn && t.turn.why === "write")]) : null].filter(Boolean));
    }).catch(() => {});
    if (bid) { /* bağlantı yok */ }
    else if (fresh && fresh.wa && theirs) acts.append(send(fresh));
    else if (theirs) acts.append(el("button", { type: "button", class: "btn" + (mine ? "" : " primary"), text: "Onay bağlantısını gönder", onclick: async (ev) => {
      ev.target.disabled = true;
      try {
        const r = await api("POST", `/v1/jobs/${encodeURIComponent(id)}/match/link`, {});
        ev.target.replaceWith(send(r));
      } catch (e) { ev.target.disabled = false; fail(e); }
    } }));
    if (cur && !(m.steps[0] && m.steps[0].provider)) acts.append(el("button", { type: "button", class: "btn", text: bid ? (tender ? "Cevap vermiyor ya da işi yapmadı" : "Cevap vermiyor, almadı ya da ödemedi") : "Başka teklife geç", onclick: async (ev) => {
      if (bid && !ev.target.dataset.sure) {
        ev.target.dataset.sure = "1"; ev.target.textContent = tender ? "Evet, vazgeç" : "Evet, satışı bırak";
        return fail(new Error((tender ? "İş bu kişiyle" : "Satış bu alıcıyla") + " tamamlanmamış sayılır. Sonra sıradaki teklife geçebilir ya da yeniden yayınlayabilirsin."));
      }
      ev.target.disabled = true;
      try { await api("POST", `/v1/jobs/${encodeURIComponent(id)}/match/leave`, {}); refresh(); }
      catch (e) { ev.target.disabled = false; fail(e); }
    } }));
    // Kendisi vazgeçtiyse kazananı suçlamasın: ayrı düğme, kazananın kaydına bir şey geçmez (146)
    if (bid && cur) acts.append(el("button", { type: "button", class: "link-btn", text: "Ben vazgeçtim", onclick: async (ev) => {
      if (!ev.target.dataset.sure) {
        ev.target.dataset.sure = "1"; ev.target.textContent = "Evet, işi kapat";
        return fail(new Error("İş kimseyle sürmez, sıradakine de sorulmaz. Teklif verenlere haber gider, ücretleri döner. Bu, sonraki ilanlarında “teklif aldıktan sonra vazgeçti” diye görünür."));
      }
      ev.target.disabled = true;
      try { await api("POST", `/v1/jobs/${encodeURIComponent(id)}/close`, {}); refresh(); }
      catch (e) { ev.target.disabled = false; fail(e); }
    } }));
    return el("div", { class: "card" }, [
      el("h3", { text: bid ? (tender ? "Ters ihale bitti: " : "Açık artırma bitti: ") + who + " kazandı" + price : who + " ile devam ediyorsun" + price }),
      el("p", { class: "sub", text: bid ? (tender ? "Kazananla" : "Alıcıyla") + " buradan yazış; günü, yeri ve değişen tutarı konuşmada öner, öteki onaylasın. Ödeme aranızdadır, biz para almayız. İkiniz de onaylayınca " + (tender ? "iş" : "satış") + " tamamlanır." : theirs && !mine
        ? "Sıradaki adımı " + who + " kendi bağlantısından onaylayacak. Bağlantıyı sen gönderirsin; onaylayınca burada görünür."
        : "Adımlar iki tarafın onayıyla ilerler; son adım tamamlanınca iş kapanır." }),
      who2, list, err, acts]);
  }

  /* İş sohbeti (038): teklif istenen her kişiyle ayrı bir konuşma. Liste sohbet akışında durur, konuşma panoda
     açılır. Kişiler birbirini görmez; numaralar gizlidir. */
  function roomsCard(d) {
    const id = d.intent_id;
    const list = el("div", { class: "room-list" });
    const box = el("div", { class: "card rooms", hidden: true }, [
      el("h3", { text: "Konuşmalar" }),
      el("p", { class: "sub", text: "Teklif istediğin kişilerle buradan yazışabilirsin. Numaran gizli kalır." }), list]);
    const draw = (rs) => {
      box.hidden = !rs.length;
      list.replaceChildren(...rs.map((r) => el("button", { type: "button", class: "room-row" + (r.unread ? " new" : ""),
        onclick: () => openRoom(id, r, load) }, [
        el("span", { class: "room-av", text: (r.name || "?").slice(0, 1).toUpperCase() }),
        el("span", { class: "room-row-t" }, [
          el("b", { text: r.name + (r.matched ? " · devam ediyorsun" : "") }),
          el("span", { class: "muted small", text: r.blocked ? "Konuşma kapatıldı"
            : r.last ? (r.last.side === "requester" ? "Sen: " : "") + r.last.text
            : r.quoted ? "Teklif verdi" : r.opened ? "Bağlantını açtı" : "Bağlantını henüz açmadı" })]),
        r.unread ? el("span", { class: "room-badge", text: String(r.unread), "aria-label": r.unread + " yeni mesaj" }) : null,
      ])));
    };
    async function load() {
      try { draw((await api("GET", `/v1/jobs/${encodeURIComponent(id)}/rooms`)).rooms || []); }
      catch (_) { box.hidden = true; }
    }
    load();
    const t = setInterval(() => {
      if (!box.isConnected) return clearInterval(t);
      if (document.visibilityState === "visible" && current === id) load();
    }, 20000);
    return box;
  }

  function openRoom(id, r, onChange) {
    const host = el("div", { class: "room-host" });
    boardShow("Konuşma", "Konuşma · " + r.name, [host]);
    boardOpen("pano");
    N3Room.mount(host, {
      side: "requester", counterpart: r.name,
      base: `/v1/jobs/${encodeURIComponent(id)}/rooms/${encodeURIComponent(r.room)}`,
      onStep: (step) => api("POST", `/v1/jobs/${encodeURIComponent(id)}/steps/${encodeURIComponent(step)}`, {}),
      onChange: () => onChange && onChange(),
    });
  }

  function matchDone(text) {
    Flow.tell("done", { label: "Tamamlandı" });
    document.body.classList.remove("board-full");
    boardShow("Sonuç kaydedildi", "Sonuç", [el("div", { class: "card" }, [
      el("h3", { text: "İş tamamlandı" }),
      el("p", { text: text || "Sonuç kaydedildi." }),
      el("div", { class: "actions" }, [el("button", { type: "button", class: "btn primary", text: HOME_LABEL, onclick: () => go("/") })]),
    ])]);
    stopPoll();
    $("now").replaceChildren(say(text || "İş tamamlandı."), el("a", { class: "btn", href: "/", text: HOME_LABEL }));
  }

  /* Sonuç kartlarının cevabı (teklif seçimi, "ne oldu?"): iş kapanır, sonuç panoda yazılır.
     Eşleşme adımları olan işte seçim işi kapatmaz: iş ekranı adımlarla yenilenir (035). */
  async function closeWith(card, action, answers) {
    const r = await api("POST", "/v1/cards/answer", { card_id: card.card_id, answers, action: action.kind });
    if (r.result && r.result.match) {
      document.body.classList.remove("board-full");
      return refresh({ reply: r.reply, link: r.result.link, wa: r.result.wa });
    }
    document.body.classList.remove("board-full");
    if (Flow.embed) { stopPoll(); return refresh(); }   // pencerede: işin sonucu (salt okunur) yerinde görünür
    boardShow("Sonuç kaydedildi", "Sonuç", [el("div", { class: "card" }, [
      el("h3", { text: "İş kapandı" }),
      el("p", { text: r.reply || "Sonuç kaydedildi." }),
      el("div", { class: "actions" }, [el("button", { type: "button", class: "btn primary", text: HOME_LABEL, onclick: () => go("/") })]),
    ])]);
    stopPoll();
  }

  async function showQuotes(intentId) {
    document.body.classList.add("board-full");
    boardShow("Teklifler yan yana", "Teklifler", [working("Teklifler getiriliyor…")]);
    try {
      const r = await api("GET", `/v1/intents/${encodeURIComponent(intentId)}/quotes`);
      const pickable = (r.card.components || []).some((c) => c.type === "comparison");
      boardShow("Teklifler yan yana", "Teklifler", [render(r.card, pickable ? { onAction: closeWith, escapes: false } : { hideActions: true }),
        el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: "Yenile", onclick: () => showQuotes(intentId) })])]);
    } catch (e) {
      boardShow("Teklifler", "Teklifler", [say(e.message, "err")]);
    }
  }

  function startPoll(d) {
    stopPoll();
    // Teklif sayısı, aşama ya da eşleşme adımları değişince iş yenilenir (usta adımı onayladı/reddetti)
    const sig = (x) => JSON.stringify([x.quotes, x.bids, x.phase, x.match && (x.match.steps || []).map((s) => [s.requester, s.provider])]);
    const seen = sig(d);
    poll = setInterval(async () => {
      if (document.visibilityState !== "visible" || current !== d.intent_id) return;
      try {
        const n = await api("GET", "/v1/jobs/" + encodeURIComponent(d.intent_id));
        if (sig(n) !== seen) { refresh(); loadRail(); }
      } catch (e) {
        // Eşleşmede son onayı karşı taraf verince iş kapanır ve listeden düşer
        if (e.status === 404 && d.phase === "fulfil") matchDone("Son adım iki tarafça onaylandı; iş kapandı.");
      }
    }, POLL_MS);
  }
  function stopPoll() { if (poll) clearInterval(poll); poll = null; }

  async function onAction(card, action, answers, contacts) {
    if (contacts) return pickProviders(card.intent_id, { contacts });
    const now = $("now");
    now.append(working());
    try {
      const r = await api("POST", "/v1/cards/answer", { card_id: card.card_id, answers, action: action.kind });
      if (r.result && (r.result.plan || r.result.doc)) { now.lastChild && now.lastChild.remove(); return planDone(r); }
      if (r.result && r.result.draft) { now.replaceChildren(docDraft(r.result.draft, r.reply)); return; }
      await refresh(r);
    } catch (e) {
      now.lastChild && now.lastChild.remove();
      if (e.status === 410) return refresh({ notice: e.message }); // süresi dolan kart: yenisi gelir
      throw e;
    }
  }

  /* Plan: katılımcılara bağlantı gönderildi, yanıtlar bekleniyor. Paylaşmayı kullanıcı yapar (WhatsApp / kopyala);
     yanıtlar (kim katılıyor, hangi seçenek) burada birikir; sonucu kullanıcı kesinleştirir ve iş kapanır. */
  async function planGather(d) {
    const id = d.intent_id;
    const box = el("div", { class: "card approve plan-gather" });
    let v;
    try { v = await api("GET", `/v1/jobs/${encodeURIComponent(id)}/plan`); }
    catch (e) { box.append(say(e.message, "err")); return box; }
    const text = v.share_text || v.title;
    const copy = el("button", { type: "button", class: "btn", text: v.url ? "Bağlantıyı kopyala" : "Metni kopyala", onclick: async () => {
      try { await navigator.clipboard.writeText(text); copy.textContent = "Kopyalandı"; } catch (_) { /* pano yok */ }
    } });
    const relink = v.linked ? el("button", { type: "button", class: "link-btn", text: "Yeni bağlantı oluştur (eskisi çalışmaz)", onclick: async () => {
      relink.disabled = true;
      try { await api("POST", `/v1/jobs/${encodeURIComponent(id)}/plan/link`, {}); if (id === current) refresh(); }
      catch (e) { relink.disabled = false; box.append(say(e.message, "err")); }
    } }) : null;
    const t = v.tally || { yes: 0, no: 0, options: {}, people: [] };
    const opts = v.options || [];
    const pick = opts.length ? chips(opts.map((o) => ({ id: o, label: `${o} · ${t.options[o] || 0} oy` })), false,
      opts.slice().sort((a, b) => (t.options[b] || 0) - (t.options[a] || 0))[0] || null, null) : null;
    const fin = el("button", { type: "button", class: "btn primary", text: "Sonucu kesinleştir", onclick: async () => {
      fin.disabled = true;
      try {
        const r = await api("POST", `/v1/jobs/${encodeURIComponent(id)}/plan/finalize`, { option: pick ? pick.get() : null });
        if (id === current) planDone({ result: r.result, reply: "Plan kesinleşti. Son hâlini katılımcılarla paylaşabilirsin." });
      } catch (e) { fin.disabled = false; box.append(say(e.message, "err")); }
    } });
    const people = (t.people || []).slice(-12).map((x) => el("li", {}, [
      el("span", { class: "k", text: x.name }),
      el("span", { class: "v", text: (x.attend ? "Katılıyor" : "Katılamıyor") + (x.option ? " · " + x.option : "") })]));
    box.append(...[
      el("h3", { text: v.title }),
      (v.lines || []).length ? el("ul", { class: "summary" }, v.lines.map((x) => el("li", { text: x }))) : null,
      el("p", { class: "sub", text: v.url ? "Bu bağlantıyı katılımcılara gönder; yanıtları burada görürsün." : "Özeti katılımcılarla paylaş." }),
      el("div", { class: "actions" }, [
        el("a", { class: "btn wa primary", href: v.wa || "https://wa.me/?text=" + encodeURIComponent(text), target: "_blank", rel: "noopener noreferrer", text: "WhatsApp'ta gönder" }),
        copy, relink].filter(Boolean)),
      el("h4", { text: `Yanıtlar · ${t.yes} katılıyor, ${t.no} katılamıyor` }),
      people.length ? el("ul", { class: "summary" }, people) : el("p", { class: "muted small", text: "Henüz yanıt yok." }),
      pick ? el("div", {}, [el("b", { class: "small", text: "Hangi seçenekte karar kıldınız?" }), pick.node]) : null,
      el("div", { class: "actions" }, [fin]),
    ].filter(Boolean));
    return box;
  }

  /* Plan onaylandı ya da belge hazırlandı: iş sonuçla kapandı (teklif ya da ilan yok). Özet ortada; paylaşmayı
     kullanıcı kendisi yapar. */
  function planDone(r) {
    const doc = !r.result.plan;
    const p = r.result.plan || r.result.doc;
    if (doc && p.number) return docDone(r, p);
    const done = r.result.label || (doc ? "Hazırlandı" : "Plan yapıldı");
    const text = p.share_text || p.title;
    Flow.tell("done", { label: done });
    const copy = el("button", { type: "button", class: "btn", text: "Metni kopyala", onclick: async () => {
      try { await navigator.clipboard.writeText(text); copy.textContent = "Kopyalandı"; } catch (_) { /* pano yok */ }
    } });
    $("add-form").hidden = true;
    $("jb-live-t").textContent = done;
    $("jb-live").className = "jb-live live";
    $("now").replaceChildren(el("div", { class: "card approve" }, [
      el("h3", { text: p.title }),
      (p.lines || []).length ? el("ul", { class: "summary" }, p.lines.map((x) => el("li", { text: x }))) : null,
      el("p", { class: "sub", text: r.reply || (doc ? "Belgen hazır." : "Planın hazır.") }),
      el("div", { class: "actions" }, [
        el("a", { class: "btn wa primary", href: "https://wa.me/?text=" + encodeURIComponent(text), target: "_blank", rel: "noopener noreferrer", text: "WhatsApp'ta paylaş" }),
        copy,
        el("a", { class: "btn", href: "/", text: HOME_LABEL }),
      ]),
    ].filter(Boolean)));
    // Plan kartı ve pano artık bekleyen adım göstermez: iş sonuçla kapandı
    document.querySelectorAll("#thread .plancard").forEach((x) => x.remove());
    boardShow(done, done, [el("div", { class: "card" }, [
      el("h3", { text: p.title }), el("p", { class: "sub", text: "İş kapandı. Kimseden teklif istenmedi, ilan açılmadı." })])]);
    loadRail();
  }

  /* ---------- Belge (062): belge akışındaki işin sonucu; numaralı, değişmez, yalnız iptal edilir ---------- */
  // Belgenin kâğıdı: sahip, bağlantıyla bakan ve yazdırma aynı görünümü kullanır (hesabı çekirdek yaptı)
  function docSheet(d) {
    const rows = (xs) => el("ul", { class: "summary" }, xs.map((x) => el("li", { class: x.sum ? "sum" : "" }, [
      el("span", { class: "k", text: x.label }), el("b", { class: "v", text: x.value })])));
    const calc = (d.calc || []).map((c) => ({ label: c.label, value: c.amount || (c.qty != null ? String(c.qty).replace(".", ",") : ""), sum: !!c.sum }));
    const disc = (d.items || []).some((i) => i.discount);
    return el("article", { class: "docsheet" + (d.voided ? " voided" : "") }, [
      el("header", {}, [el("h2", { text: d.title }), el("span", { class: "muted small", text: `No ${d.number} · ${d.date}` })]),
      d.voided ? el("p", { class: "tag unverified", text: "İptal edildi" + (d.void_reason ? ": " + d.void_reason : "") }) : null,
      d.issuer || d.recipient ? el("div", { class: "docparties" }, [["issuer", "Düzenleyen"], ["recipient", "Alıcı"]].filter(([k]) => d[k]).map(([k, t]) =>
        el("div", { class: "docp" }, [el("span", { class: "muted small", text: t }), el("b", { text: d[k].name }),
          ...[d[k].tax_office && d[k].tax_id ? `${d[k].tax_office} · ${d[k].tax_id}` : (d[k].tax_office || (d[k].tax_id ? "No " + d[k].tax_id : "")), d[k].address, d[k].phone, d[k].email]
            .filter(Boolean).map((x) => el("span", { class: "small", text: x }))]))) : null,
      (d.fields || []).length ? rows(d.fields) : null,
      d.due || (d.currency && d.currency !== "TRY") ? el("p", { class: "small docmeta-v", text: [d.due ? "Vade: " + d.due : "",
        d.currency && d.currency !== "TRY" ? "Para birimi: " + d.currency + (d.fx ? ` · Kur: ${d.fx.rate} TL` : "") : ""].filter(Boolean).join(" · ") }) : null,
      (d.items || []).length ? el("table", { class: "docitems-t" }, [
        el("thead", {}, [el("tr", {}, ["Ürün / hizmet", "Miktar", "Birim fiyat", ...(disc ? ["İskonto"] : []), "Oran", "Tutar"].map((t) => el("th", { text: t })))]),
        el("tbody", {}, d.items.map((i) => el("tr", {}, [el("td", { text: i.name }),
          el("td", { text: String(i.qty).replace(".", ",") + (i.unit ? " " + i.unit : "") }), el("td", { text: i.price }),
          ...(disc ? [el("td", { text: i.discount ? "%" + String(i.discount).replace(".", ",") : "-" })] : []),
          el("td", { text: i.rate ? "%" + i.rate : "-" }), el("td", { text: i.amount })])))]) : null,
      calc.length ? rows(calc) : null,
      d.words && (d.items || []).length ? el("p", { class: "small docwords", text: d.words }) : null,
      d.fx && d.fx.total ? el("p", { class: "muted small", text: `TL karşılığı: ${d.fx.total}` }) : null,
      d.remarks ? el("p", { class: "small docremarks", text: d.remarks }) : null,
      d.note ? el("p", { class: "muted small", text: d.note }) : null,
    ].filter(Boolean));
  }

  // Paylaşma düğmeleri: bağlantı (varsa), WhatsApp, metni kopyala. Platform kimseye göndermez.
  function docShare(d, url) {
    const text = d.share_text + (url ? "\n" + url : "");
    const copy = (label, value) => {
      const b = el("button", { type: "button", class: "btn", text: label, onclick: async () => {
        try { await navigator.clipboard.writeText(value); b.textContent = "Kopyalandı"; }
        catch (_) { b.replaceWith(el("input", { type: "text", value, readonly: "readonly", "aria-label": label })); }
      } });
      return b;
    };
    return [el("a", { class: "btn wa", href: "https://wa.me/?text=" + encodeURIComponent(text), target: "_blank", rel: "noopener noreferrer", text: "WhatsApp'ta paylaş" }),
      url ? copy("Bağlantıyı kopyala", url) : copy("Metni kopyala", text)];
  }

  function docDone(r, d) {
    Flow.tell("done", { label: r.result.label || "Hazırlandı" });
    const done = r.result.label || "Hazırlandı";
    liveSeq++;   // yolda olan canlı ekran (onaydan önceki özet) artık çizilmez
    document.querySelectorAll("#thread .lv-inline").forEach((x) => x.remove());
    $("add-form").hidden = true;
    $("jb-live-t").textContent = done;
    $("jb-live").className = "jb-live live";
    $("now").replaceChildren(el("div", { class: "card" }, [
      el("p", { class: "sub", text: r.reply || "Belgen kesildi." }),
      docSheet(d),
      el("div", { class: "actions noprint" }, [
        el("a", { class: "btn primary", href: "/belgeler/" + encodeURIComponent(d.id), text: "Aç ve yazdır" }),
        ...docShare(d, d.url),
        el("a", { class: "btn", href: "/belgeler", text: "Belgelerim" }),
      ]),
    ]));
    document.querySelectorAll("#thread .plancard").forEach((x) => x.remove());
    boardShow(done, done, [el("div", { class: "card" }, [
      el("h3", { text: `${d.title} · No ${d.number}` }), el("p", { class: "sub", text: "İş kapandı. Belge Belgelerim'de durur; kimseye bir şey gönderilmedi." })])]);
    loadRail();
  }

  /* Belge taslağı (064): düzenleyen, alıcı, kalemler. Kullanıcı yazar ya da sayfasındaki kalemlerden seçer;
     önizleme yalnız gösterir, hesabı kesince çekirdek yapar. */
  const PARTY_FIELDS = [["name", "Ad / unvan", 120], ["tax_office", "Vergi dairesi", 60], ["tax_id", "Vergi no (10) / TC kimlik no (11)", 11],
    ["address", "Adres", 300], ["phone", "Telefon", 20], ["email", "E-posta", 120]];
  function partyForm(title, v, extra) {
    const inputs = {};
    const rows = PARTY_FIELDS.map(([k, label, max]) => {
      inputs[k] = el("input", { type: k === "tax_id" ? "text" : "text", inputmode: k === "tax_id" || k === "phone" ? "numeric" : k === "email" ? "email" : null,
        maxlength: String(max), value: (v || {})[k] || "", placeholder: label, "aria-label": `${title}: ${label}` });
      return inputs[k];
    });
    return { node: el("fieldset", { class: "docparty" }, [el("legend", { text: title }), ...rows, extra].filter(Boolean)),
      get: () => Object.fromEntries(Object.entries(inputs).map(([k, i]) => [k, i.value.trim()])) };
  }
  function docDraft(d, reply) {
    const box = el("div", { class: "card docdraft" });
    const msg = el("div");
    const kids = [el("h3", { text: d.title }),
      el("p", { class: "sub", text: reply || "Bilgileri doldur ve belgeyi kes. Hesabı ben yaparım; kesilen belge numaralanır ve değişmez." })];
    if ((d.fields || []).length) kids.push(el("ul", { class: "summary" }, d.fields.map((f) =>
      el("li", {}, [el("span", { class: "k", text: f.label }), el("b", { class: "v", text: f.value })]))));
    const parts = d.parts || [];
    const lab = (text, input) => el("label", { class: "docf" }, [el("span", { class: "muted small", text }), input]);
    // Belgenin künyesi: tarih, vade, para birimi ve kur (kuru kullanıcı yazar)
    const issued = el("input", { type: "date", value: d.today || "", "aria-label": "Belge tarihi" });
    const due = el("input", { type: "date", "aria-label": "Vade tarihi" });
    const cur = el("select", { "aria-label": "Para birimi" }, (d.currencies || ["TRY"]).map((c) => el("option", { value: c, text: c === "TRY" ? "TL" : c })));
    const fx = el("input", { type: "text", inputmode: "decimal", placeholder: "ör. 35,20", "aria-label": "Kur (1 birim kaç TL)" });
    const fxBox = lab("Kur (1 birim = ? TL, isteğe bağlı)", fx); fxBox.hidden = true;
    const meta = el("div", { class: "docmeta" }, [lab("Belge tarihi", issued), lab("Vade (isteğe bağlı)", due), lab("Para birimi", cur), fxBox]);
    kids.push(meta);
    // İşlemin formda sorduğu diğer sorular (tarih, metin, düşülen oran): model tanımladı, kullanıcı yazar
    const asks = (d.asks || []).map((a) => {
      const i = el("input", { type: a.kind === "date" ? "date" : "text", inputmode: a.kind === "rate" ? "decimal" : null, maxlength: "300",
        value: a.value || "", placeholder: a.kind === "rate" ? "%" : "", "aria-label": a.label });
      return { id: a.id, i, node: lab(a.label + (a.kind === "rate" ? " (%)" : ""), i) };
    });
    if (asks.length) kids.push(el("div", { class: "docmeta" }, asks.map((a) => a.node)));
    const remember = el("input", { type: "checkbox", checked: "checked" });
    const iss = parts.includes("issuer") ? partyForm("Düzenleyen (sen)", d.issuer,
      el("label", { class: "check small" }, [remember, d.issuer_saved ? " Değişiklikleri hatırla" : " Sonraki belgeler için hatırla"])) : null;
    const rec = parts.includes("recipient") ? partyForm("Alıcı", d.recipient) : null;
    if (iss || rec) kids.push(el("div", { class: "docparties" }, [iss && iss.node, rec && rec.node].filter(Boolean)));
    let itemsBox = null, rows = [], included = null, preview = null, rlIn = null, withhold = null, exempt = null;
    const num = (x) => { const s = String(x).trim(); if (!s) return NaN; const n = parseFloat(s.replace(/\./g, "").replace(",", ".")); return Number.isFinite(n) ? n : NaN; };
    if (parts.includes("items")) {
      rlIn = el("input", { type: "text", maxlength: "30", value: d.rate_label || "Vergi", "aria-label": "Oranın adı", class: "rl" });
      const rl = () => rlIn.value.trim() || "Vergi";
      itemsBox = el("div", { class: "docitems" });
      preview = el("div", { class: "docprev muted small" });
      included = el("input", { type: "checkbox" }); if (d.included) included.checked = true;
      withhold = el("select", { "aria-label": "Oran kesintisi" }, [el("option", { value: "", text: "Kesinti yok" }),
        ...[1, 2, 3, 4, 5, 7, 9, 10].map((k) => el("option", { value: String(k * 10), text: `${k}/10 kesilir` }))]);
      exempt = el("input", { type: "text", maxlength: "200", placeholder: "Oran sıfırsa sebebi (isteğe bağlı)", "aria-label": "Oran uygulanmama sebebi" });
      const unit = () => (cur.value === "TRY" ? "TL" : cur.value);
      const fmt = (k) => TL.format(Math.round(k) / 100) + " " + unit();
      const calc = () => {
        let gross = 0, disc = 0, net = 0, taxSum = 0; const tax = {};
        for (const r of rows) {
          const q = num(r.q.value), p = num(r.p.value), t = r.r.value.trim() === "" ? 0 : num(r.r.value), dc = r.d.value.trim() === "" ? 0 : num(r.d.value);
          if (!(q > 0) || !(p >= 0) || !(t >= 0) || !(dc >= 0 && dc <= 100)) continue;
          let g = Math.round(q * p * 100), ds = Math.round(g * dc / 100), n, x;
          if (included.checked && t > 0) { n = Math.round((g - ds) * 100 / (100 + t)); x = g - ds - n; ds = Math.round(ds * 100 / (100 + t)); g = n + ds; }
          else { n = g - ds; x = Math.round(n * t / 100); }
          gross += g; disc += ds; net += n; taxSum += x; tax[t] = (tax[t] || 0) + x;
        }
        const taxes = Object.entries(tax).filter(([t]) => +t > 0);
        let total = net + taxSum;
        const out = [];
        if (disc > 0) out.push(`Brüt ${fmt(gross)}`, `İskonto -${fmt(disc)}`);
        out.push(`Ara toplam ${fmt(net)}`, ...taxes.map(([t, v]) => `${rl()} %${t} ${fmt(v)}`));
        const w = Number(withhold.value || 0);
        if (w > 0 && taxSum > 0) { const k = Math.round(taxSum * w / 100); out.push(`${rl()} kesintisi -${fmt(k)}`); total -= k; out.push(`Ödenecek ${fmt(total)}`); }
        else out.push(`Toplam ${fmt(total)}`);
        preview.textContent = rows.length ? out.join(" · ") + " (kesince çekirdek hesaplar)" : "";
        hd.r.textContent = rl() + " %";
        for (const r of rows) r.r.placeholder = rl() + " %";
      };
      const addRow = (v) => {
        const r = { q: el("input", { type: "text", inputmode: "decimal", value: v.qty != null ? String(v.qty).replace(".", ",") : "1", "aria-label": "Miktar", class: "q" }),
          u: el("input", { type: "text", maxlength: "12", value: v.unit || "", placeholder: "adet, saat…", "aria-label": "Birim", class: "u" }),
          n: el("input", { type: "text", maxlength: "120", value: v.name || "", placeholder: "Ürün ya da hizmet", "aria-label": "Kalem adı", class: "n" }),
          p: el("input", { type: "text", inputmode: "decimal", value: v.price != null && v.price !== "" ? String(v.price).replace(".", ",") : "", placeholder: "Birim fiyat", "aria-label": "Birim fiyat", class: "p" }),
          r: el("input", { type: "text", inputmode: "decimal", value: String(v.rate != null ? v.rate : (d.rate != null ? d.rate : "")).replace(".", ","), placeholder: rl() + " %", "aria-label": "Oran", class: "r" }),
          d: el("input", { type: "text", inputmode: "decimal", value: v.discount ? String(v.discount).replace(".", ",") : "", placeholder: "İsk. %", "aria-label": "İskonto", class: "d" }) };
        r.node = el("div", { class: "docrow" }, [r.n, r.q, r.u, r.p, r.r, r.d,
          el("button", { type: "button", class: "icon-btn", "aria-label": "Kalemi çıkar", text: "×", onclick: () => { rows = rows.filter((x) => x !== r); r.node.remove(); calc(); } })]);
        for (const i of [r.q, r.p, r.r, r.d]) i.addEventListener("input", calc);
        rows.push(r); itemsBox.append(r.node); calc();
      };
      const hd = { r: el("span", { text: "%" }) };
      const head = el("div", { class: "docrow head muted small" }, [el("span", { text: "Ürün / hizmet" }), el("span", { text: "Miktar" }), el("span", { text: "Birim" }),
        el("span", { text: "Birim fiyat" }), hd.r, el("span", { text: "İsk. %" }), el("span")]);
      (d.items && d.items.length ? d.items : [{}]).forEach(addRow);
      for (const x of [included, withhold, cur]) x.addEventListener("change", calc);
      rlIn.addEventListener("input", calc);
      const offers = (d.offerings || []).length ? el("div", { class: "chips" }, [el("span", { class: "muted small", text: "Sayfandan ekle:" }),
        ...d.offerings.map((o) => el("button", { type: "button", class: "chip", text: `${o.name} · ${TL.format(o.price)} TL`,
          onclick: () => { const empty = rows.find((x) => !x.n.value.trim() && !x.p.value.trim()); if (empty) { empty.n.value = o.name; empty.p.value = String(o.price); calc(); } else addRow({ name: o.name, price: o.price, qty: 1 }); } }))]) : null;
      kids.push(el("fieldset", { class: "docparty" }, [el("legend", { text: "Kalemler" }), head,
        itemsBox, el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: "+ Kalem ekle", onclick: () => addRow({}) })]),
        offers,
        el("div", { class: "docmeta" }, [lab("Oranın adı", rlIn), lab("Kesinti (tevkifat)", withhold), lab("Oran sıfırsa sebebi", exempt)]),
        el("label", { class: "check small" }, [included, " Fiyatlara oran dahil"]), preview].filter(Boolean)));
    }
    cur.addEventListener("change", () => { fxBox.hidden = cur.value === "TRY"; });
    // Kullanıcının eklediği alanlar (ör. sipariş no) ve açıklama
    const extras = el("div", { class: "docextras" });
    let extraRows = [];
    const addExtra = () => {
      if (extraRows.length >= 6) return;
      const x = { l: el("input", { type: "text", maxlength: "80", placeholder: "Alan adı (ör. Sipariş no)", "aria-label": "Alan adı" }),
        v: el("input", { type: "text", maxlength: "300", placeholder: "Değeri", "aria-label": "Alan değeri" }) };
      x.node = el("div", { class: "docextra" }, [x.l, x.v, el("button", { type: "button", class: "icon-btn", "aria-label": "Alanı çıkar", text: "×",
        onclick: () => { extraRows = extraRows.filter((y) => y !== x); x.node.remove(); } })]);
      extraRows.push(x); extras.append(x.node); x.l.focus();
    };
    const remarks = el("textarea", { maxlength: "500", rows: "2", placeholder: "Açıklama / not (isteğe bağlı)", "aria-label": "Açıklama" });
    kids.push(el("fieldset", { class: "docparty" }, [el("legend", { text: "Ek bilgiler" }), extras,
      el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: "+ Alan ekle", onclick: addExtra })]), remarks]));
    if (d.note) kids.push(el("p", { class: "muted small", text: d.note }));
    const go = el("button", { type: "button", class: "btn primary", text: "Belgeyi kes", onclick: async () => {
      msg.replaceChildren();
      const items = rows.filter((r) => r.n.value.trim() || r.p.value.trim()).map((r) => ({ name: r.n.value.trim(), qty: num(r.q.value),
        unit: r.u.value.trim(), price: num(r.p.value), rate: r.r.value.trim() === "" ? null : num(r.r.value), discount: r.d.value.trim() === "" ? 0 : num(r.d.value) }));
      const bad = items.find((i) => !i.name || !(i.qty > 0) || !(i.price >= 0) || (i.rate != null && !(i.rate >= 0 && i.rate <= 100)) || !(i.discount >= 0 && i.discount <= 100));
      if (bad) { msg.append(say("Her kalemde ad, miktar ve birim fiyat olmalı; oran ve iskonto 0-100 arası.", "err")); return; }
      if (parts.includes("items") && !items.length) { msg.append(say("En az bir kalem yaz: ad, miktar ve birim fiyat.", "err")); return; }
      const fields = extraRows.map((x) => ({ label: x.l.value.trim(), value: x.v.value.trim() })).filter((f) => f.label && f.value);
      if (exempt && exempt.value.trim()) fields.push({ label: `${rlIn.value.trim() || "Vergi"} uygulanmama sebebi`, value: exempt.value.trim() });
      const body = { items, fields, save_issuer: remember.checked, ...(included ? { included: included.checked } : {}),
        answers: Object.fromEntries(asks.map((a) => [a.id, a.i.value.trim()])), currency: cur.value,
        ...(issued.value ? { issued_on: issued.value } : {}), ...(due.value ? { due_on: due.value } : {}),
        ...(remarks.value.trim() ? { remarks: remarks.value.trim() } : {}) };
      if (cur.value !== "TRY" && fx.value.trim()) { const f = num(fx.value); if (!(f > 0)) { msg.append(say("Kur bir sayı olmalı.", "err")); return; } body.fx_rate = f; }
      if (rlIn) { body.rate_label = rlIn.value.trim() || null; if (withhold.value) body.withhold = Number(withhold.value); }
      if (iss) body.issuer = iss.get();
      if (rec) body.recipient = rec.get();
      go.disabled = true;
      try { const r = await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/document`, body); planDone(r); }
      catch (e) { go.disabled = false; msg.append(say(e.message, "err")); }
    } });
    kids.push(el("div", { class: "actions" }, [go]), msg);
    box.replaceChildren(...kids);
    return box;
  }

  async function openDocuments() {
    let v;
    try { v = await api("GET", "/v1/documents"); }
    catch (e) { $("panel").replaceChildren(el("div", { class: "card" }, [say(e.message, "err")])); return; }
    const docs = v.documents || [];
    const parts = [el("div", { class: "phead" }, [el("h1", { text: "Belgelerim" })]),
      el("p", { class: "muted small", text: "Sohbette hazırladığın belgeler. Kesilen belge değişmez; yanlışsa iptal edip yenisini hazırlarsın. Bunlar resmî belge yerine geçmez." })];
    if (!docs.length) parts.push(el("div", { class: "card" }, [el("p", { class: "small", text: "Henüz belgen yok. Sohbette \"fatura kesmek\", \"makbuz hazırlamak\" gibi yazman yeter." }), el("a", { class: "btn", href: "/", text: "Sohbete dön" })]));
    else parts.push(section("Belgeler", docs.map((d) => el("a", { class: "lv", href: "/belgeler/" + encodeURIComponent(d.id) }, [
      el("b", { text: `${d.title} · No ${d.number}` + (d.voided ? " · iptal" : "") }),
      el("span", { class: "muted small", text: [d.date, d.total, (d.fields[0] || {}).value].filter(Boolean).join(" · ") })]))));
    $("panel").replaceChildren(...parts);
  }

  async function openDocument(id) {
    let d;
    try { d = await api("GET", "/v1/documents/" + encodeURIComponent(id)); }
    catch (e) { $("panel").replaceChildren(el("div", { class: "card" }, [say(e.message, "err")])); return; }
    const share = el("div", { class: "actions" });
    const msg = el("div");
    const link = el("button", { type: "button", class: "btn", text: d.linked ? "Yeni paylaşım bağlantısı" : "Paylaşım bağlantısı al", onclick: async () => {
      link.disabled = true; msg.replaceChildren();
      try { const x = await api("POST", `/v1/documents/${encodeURIComponent(id)}/link`, {}); share.replaceChildren(...docShare(x, x.url));
        msg.append(el("p", { class: "muted small", text: "Bağlantıyı sen paylaşırsın. Yeni bağlantı alırsan eskisi çalışmaz." })); }
      catch (e) { link.disabled = false; msg.append(say(e.message, "err")); }
    } });
    // İptal iki adımlı: önce sorulur, sonra yapılır (geri alınamaz)
    const voidBox = el("div", { class: "actions" });
    const askVoid = () => {
      const reason = el("input", { type: "text", maxlength: "120", placeholder: "Neden? (isteğe bağlı)", "aria-label": "İptal nedeni" });
      const yes = el("button", { type: "button", class: "btn danger", text: "Evet, iptal et", onclick: async () => {
        yes.disabled = true;
        try { await api("POST", `/v1/documents/${encodeURIComponent(id)}/void`, { reason: reason.value.trim() || null }); openDocument(id); }
        catch (e) { yes.disabled = false; msg.append(say(e.message, "err")); }
      } });
      voidBox.replaceChildren(el("span", { class: "small", text: "İptal geri alınmaz; belge silinmez, iptal olarak görünür." }), reason, yes,
        el("button", { type: "button", class: "btn", text: "Vazgeç", onclick: () => voidBox.replaceChildren(voidBtn) }));
    };
    const voidBtn = el("button", { type: "button", class: "btn", text: "İptal et", onclick: askVoid });
    if (!d.voided) voidBox.append(voidBtn);
    $("panel").replaceChildren(
      el("div", { class: "phead noprint" }, [el("h1", { text: d.title }), el("a", { class: "chip", href: "/belgeler", text: "Belgelerim" })]),
      docSheet(d),
      el("div", { class: "actions noprint" }, [
        el("button", { type: "button", class: "btn primary", text: "Yazdır / PDF", onclick: () => window.print() }),
        link, d.intent_id ? el("a", { class: "btn", href: "/is/" + encodeURIComponent(d.intent_id), text: "İşe git" }) : null].filter(Boolean)),
      el("div", { class: "noprint" }, [share, voidBox, msg]));
  }

  // Bağlantıyla bakan (oturum gerekmez): yalnız belge ve yazdırma
  async function openDocumentPublic(token) {
    let d;
    try {
      const r = await fetch("/v1/b/" + encodeURIComponent(token), { credentials: "omit" });
      d = await r.json().catch(() => null);
      if (!r.ok) throw new Error((d && typeof d.detail === "string" && d.detail) || "Bir sorun oldu.");
    } catch (e) { $("panel").replaceChildren(el("div", { class: "card" }, [say(e.message, "err")])); return; }
    $("panel").replaceChildren(docSheet(d),
      el("div", { class: "actions noprint" }, [el("button", { type: "button", class: "btn primary", text: "Yazdır / PDF", onclick: () => window.print() })]),
      el("p", { class: "muted small noprint", text: "Bu belgeyi hazırlayan kişi paylaştı. Bilgileri o yazdı; platform doğrulamaz." }));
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
    const send = el("div", { class: "card approve sendnow" }, [
      el("h3", { text: "Tek bir onayın lazım" }),
      el("p", { class: "sub", text: "Her kişi için düğmeye bas, mesajı WhatsApp'ta sen gönder. Ben kimseye kendiliğimden mesaj atmam." }),
      el("div", { class: "links" }, rows),
    ]);
    $("now").prepend(send);
    followNow();      // sıradaki adım bu: panelden seçen de görsün
  }

  async function addInfo() {
    const text = $("add-input").value.trim();
    if (!text || !current) return;
    $("add-input").value = "";
    const wait = working();
    $("thread").append(el("div", { class: "msg me", text }), wait);
    wait.scrollIntoView({ block: "nearest" });
    try {
      const r = await api("POST", "/v1/chat", { message: text, intent_id: current, ...lastSeen(current) });
      if (r.said) wait.previousElementSibling.textContent = r.said;
      if (r.leave) {   // "pencereyi kapat": iş açılmaz, pencere kapanır (tam sayfadaysa ana ekrana dönülür)
        wait.previousElementSibling.remove(); wait.remove();
        const kept = r.intent_id ? r.reply : null;      // yayındaki işte "kapat": iş sürüyor, ne olduğu ana ekranda yazar
        if (Flow.embed) return Flow.tell("close", kept ? { say: kept } : {});
        go("/");
        if (kept) { const box = $("home-say"); box.replaceChildren(say(kept)); box.dataset.chat = "1"; box.dataset.turns = "0"; $("home").classList.add("talking"); }
        return;
      }
      if (r.pick) {   // katalog: yazdığı kategoriler kartta işaretlenir, onayı yine kendisi verir
        const me = wait.previousElementSibling;
        wait.replaceWith(say(r.reply));
        await supplyPick(r.pick);
        nowTouched = current;
        pinned = false;      // sonuç kartın başında: sona kaymaz, yazdığı söz ve yanıtın yanına gelir
        me.style.scrollMarginTop = $("jobbar").offsetHeight + 72 + "px";
        me.scrollIntoView({ block: "start" });
        return;
      }
      if (r.closed) {
        // Vazgeçti, iş henüz boştu ve kapandı: modelin yanıtıyla ana ekrana (penceredeyse pencere kapanır)
        if (Flow.embed) return Flow.tell("close", { say: r.reply });
        go("/");
        const box = $("home-say");
        box.replaceChildren(say(text, "me"), say(r.reply));
        box.dataset.chat = "1"; box.dataset.turns = "1";
        $("home").classList.add("talking");
        loadRail();
        return;
      }
      const closeRow = (id) => {   // kapatmak geri alınamaz, kullanıcı seçer
        const row = el("div", { class: "chips" }, [
          el("button", { type: "button", class: "chip esc", text: "İşi kapat", onclick: async () => {
            try { await api("POST", `/v1/jobs/${encodeURIComponent(id)}/close`, {}); loadRail(); go("/"); }
            catch (e) { $("thread").append(say(e.message, "err")); }
          } }),
          el("button", { type: "button", class: "chip", text: "Devam edelim", onclick: () => row.remove() }),
        ]);
        return row;
      };
      if (r.ask_close && !r.screen && !(r.spawned || []).length) {
        // Vazgeçti ama işte ilerleme var
        wait.remove();
        const row = closeRow(current);
        pinned = false;      // adımların kartı sohbetin altında: soru ekran dışında kalmasın
        $("thread").append(say(r.reply), row);
        row.scrollIntoView({ block: "center" });
        return;
      }
      // Başka bir işlem başladı (ya da benzeri zaten açık): bu sohbet yerinde kalır, o işlem pencerede ilerler
      const other = (r.spawned || [])[0] || (r.intent_id && r.intent_id !== current ? r : null)
        || (r.resume && r.resume.intent_id !== current ? r.resume : null);
      if (other) {
        if (other.pick) keepPick(other.intent_id, other.pick);
        if (other.edit) try { sessionStorage.setItem(KEY_EDIT, other.intent_id); } catch (_) { /* form elle açılır */ }
        loadRail();
        await answerInJob({ reply: r.reply, notice: r.notice }, wait);
        if (r.ask_close) $("thread").append(closeRow(current));
        refreshKids();
        Flow.open(other.intent_id);
        return;
      }
      // Kart değişmese de (konu dışı söz) yanıt sohbete düşer, bekleyen kart yerinde kalır
      const edit = !!(r.resume && r.resume.edit), id = current;
      await answerInJob(r, wait);
      if (id === current && !r.card) {   // sorunun cevabı: okunan kayıtlar ve hazır sorular sohbette, bekleyen kart yerinde
        const more = [...(r.multi && (r.multi.pending || []).length ? [multiView(r.multi)] : []), ...(r.screen ? renderBlocks(r.screen.blocks, { x: {}, tid: id }) : []),
          (r.suggestions || []).length ? el("div", { class: "chips" }, r.suggestions.slice(0, 4).map((t) =>
            el("button", { type: "button", class: "chip", text: t, onclick: () => { $("add-input").value = t; addInfo(); } }))) : null].filter(Boolean);
        const last = [...$("thread").querySelectorAll(".msg.ai")].pop();
        if (r.ask_close) more.push(closeRow(id));       // hem vazgeçti hem başka bir şey istedi: o cevaplandı, bu işi kapatmak onun kararı
        if (last && more.length) last.after(...more);
        for (const x of more) for (const y of x.querySelectorAll(".jobc-done")) if (y.textContent === r.reply) y.remove();      // aynı cümle iki kez yazmasın
        answered($("thread"), true);
        followNow();
      }
      if (edit) openEdit(id);
    } catch (e) {
      wait.remove();
      $("thread").append(say(e.message, "err"));
    }
  }

  /* ---------- Randevu sayfası (işletme) ----------
   * "Randevu vereceğim" bir talep değil: işletme sahibi hizmetlerini, sürelerini, çalışma saatlerini seçer,
   * sayfayı yayınlar ve gelen randevu isteklerini onaylar. Kurallar sunucuda yeniden denetlenir. */
  const TL = new Intl.NumberFormat("tr-TR");
  const DAY_LABELS = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"];
  const STATUS_TR = { pending: "Onay bekliyor", confirmed: "Onaylandı", declined: "Reddedildi", cancelled: "İptal edildi", expired: "Süresi doldu" };

  function times(from, to, step) {
    const out = [];
    for (let m = from; m <= to; m += step) out.push(String(Math.floor(m / 60)).padStart(2, "0") + ":" + String(m % 60).padStart(2, "0"));
    return out;
  }
  function timeSelect(label, value, list) {
    const s = el("select", { "aria-label": label }, list.map((t) => el("option", { value: t, text: t })));
    s.value = list.includes(value) ? value : list[0];
    return s;
  }
  function when(iso) {
    const d = new Date(iso);
    return d.toLocaleDateString("tr-TR", { weekday: "short", day: "numeric", month: "long", timeZone: "Europe/Istanbul" }) +
      " · " + d.toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit", timeZone: "Europe/Istanbul" });
  }
  function dayText(iso) {
    return new Date(iso).toLocaleDateString("tr-TR", { weekday: "short", day: "numeric", month: "long", timeZone: "Europe/Istanbul" });
  }
  /* Randevu: gün · saat. Kiralama: ilk gün – son gün (bitiş anı ertesi gün 00:00'dır). */
  function bkWhen(b) {
    if (b.kind !== "rental") return when(b.starts_at);
    const last = new Date(new Date(b.ends_at).getTime() - 3600e3).toISOString();
    return (b.days > 1 ? `${dayText(b.starts_at)} – ${dayText(last)}` : dayText(b.starts_at)) + ` (${b.days} gün)`;
  }
  function svcText(s) {
    return [s.name, s.minutes ? `${s.minutes} dk` : null,
      s.price_try != null ? `${TL.format(s.price_try)} TL` + (s.unit ? ` / ${s.unit}` : "") + wasText(s) : null].filter(Boolean).join(" · ");
  }
  /* Kampanya (063): fiyat zaten kampanyalı gelir; liste fiyatı yanında yazılır. */
  function wasText(o) { return o && o.list_price_try != null ? ` (${TL.format(o.list_price_try)} TL yerine)` : ""; }
  function priceNode(o, tail) {
    if (o.price_try == null) return null;
    return el("span", { class: o.list_price_try != null ? "promo-price" : "" }, [
      o.list_price_try != null ? el("s", { class: "muted", text: `${TL.format(o.list_price_try)} TL` }) : null,
      o.list_price_try != null ? " " : null, `${TL.format(o.price_try)} TL` + (tail || "")].filter(Boolean));
  }
  /* İşletme sayfasında sunulanlar: ad, fiyat/birim, süre, seçenekler (her seçenek kendi fiyatıyla) */
  function offeringList(list) {
    if (!(list || []).length) return null;
    return el("ul", { class: "summary offerings" }, list.map((o) => el("li", { class: [o.call ? "has-call" : "", o.photo ? "has-photo" : ""].join(" ").trim() }, [
      o.photo ? el("img", { class: "of-photo", src: o.photo_src || picUrl(o.photo), alt: o.photo_alt || o.name, loading: "lazy" }) : null,
      el("span", { class: "k", text: o.name }),
      el("span", { class: "v" }, o.price_try == null && !o.minutes ? (o.no_price ? [] : ["Fiyat sorulur"]) : [
        priceNode(o, o.unit ? ` / ${o.unit}` : ""), o.price_try != null && o.minutes ? " · " : null, o.minutes ? `${o.minutes} dk` : null].filter(Boolean)),
      (o.variants || []).length ? el("span", { class: "muted small", text: o.variants.map((x) => [x.name,
        x.price_try != null ? `${TL.format(x.price_try)} TL` + wasText(x) : null, x.minutes ? `${x.minutes} dk` : null].filter(Boolean).join(" ")).join(" · ") }) : null,
      (o.specs || []).length ? el("span", { class: "muted small specs", text: o.specs.map(specText).join(" · ") }) : null,
      o.call ? el("button", { type: "button", class: "chip small of-call", text: o.call.label, "aria-label": `${o.name}: ${o.call.label}`,
        onclick: (e) => callTo(e.currentTarget, o.call.to, o.name) }) : null,
    ])));
  }
  /* Kalem özelliği tek satır: "Oda sayısı: 3+1", "Beden: S, M", "Brüt alan: 120 m²" (alanlar türün kaydından) */
  function specText(x) {
    const v = Array.isArray(x.v) ? x.v.join(", ") : String(x.v ?? "");
    return `${x.label}: ${v}` + (x.unit ? ` ${x.unit}` : "");
  }
  function sec(title, help, kids) {
    return el("fieldset", { class: "comp bk-sec" }, [el("legend", { class: "label", text: title }),
      help ? el("span", { class: "help", text: help }) : null, ...kids]);
  }

  async function bookingOwner(d) {
    const now = $("now");
    let v;
    try { v = await api("GET", `/v1/jobs/${encodeURIComponent(d.intent_id)}/booking`); }
    catch (e) { now.replaceChildren(say(e.message, "err")); return; }
    if (d.intent_id !== current) return;
    const parts = [];
    if (v.moderation) parts.push(moderationCard(v.moderation));
    if (v.renew) parts.push(renewCard(d, v.renew, v));
    if (v.published) parts.push(bookingLive(d, v));
    if (v.published && v.fees && v.fees.form && v.fees.form.locked) parts.push(formLocked(d, v.fees.form));
    const caps0 = v.setup.capabilities || ["booking"];
    const shut = !!(v.fees && v.fees.form && v.fees.form.locked) && !(v.requests || []).length;   // form kapalı ve eski istek yok
    if (v.published && !shut && (caps0.includes("booking") || caps0.includes("rental"))) parts.push(bookingRequests(v.requests || [], caps0.includes("booking"), { calendar: v.listing_id }));
    if (v.published && (v.setup.capabilities || []).includes("order")) parts.push(orderRequests(v.orders || []));
    const orv = ownerReviews(v.reviews);
    if (orv) parts.push(orv);
    const inq = interestsBox(v.inquiries || []);
    if (inq) parts.push(inq);
    // Rehberden üstlenilen işletme (13.18): gizlediyse buradan geri açar
    const kayit = v.guide && el("div", { class: "card group" }, [el("span", { class: "small", text: v.guide.hidden ? "Rehberdeki kaydın gizli; arayanlar görmüyor." : "Rehberdeki kaydın bu sayfaya bağlı." }),
      el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: "Rehberdeki kaydım", onclick: (ev) => openPlace(v.guide.id, "owner", ev.target) })])]);
    const form = bookingForm(d, v);
    if (v.published) parts.unshift(draftBar(d, v, form));
    parts.push(form);
    if (kayit) parts.push(kayit);
    now.replaceChildren(...parts);
    if (v.saved) pagePreview(d, v.setup);
    if (v.published) {
      const tc = await teamCard(d);
      if (d.intent_id !== current) return;
      now.append(tc);
      if (new URLSearchParams(location.search).get("bolum") === "ekip") tc.scrollIntoView({ block: "start" });
    }
  }

  function bookingLive(d, v) {
    const box = el("div", { class: "card group hot" }, [el("h3", { text: "Sayfan yayında" })]);
    const until = v.until ? new Date(v.until).toLocaleDateString("tr-TR", { day: "numeric", month: "long" }) : "";
    box.append(el("p", { class: "small", text: (until ? until + " tarihine kadar yayında. " : "") +
      "Bağlantıyı müşterilerine, WhatsApp durumuna veya Instagram profiline koy; istekler buraya düşer." }));
    // Arama motoru onayı: onaydan önce yayınlanan sayfa kapalı; tek dokunuşla açılır
    if (v.search_on === false && !v.link_only) {
      const note = el("p", { class: "small", text: "Sayfan Google'da ve diğer arama motorlarında görünmüyor. Açarsan seni arayan müşteriler bulur; telefonun ve adresin yalnız sayfanda açtıysan görünür." });
      const on = el("button", { type: "button", class: "btn primary", text: "Google'da görünsün", onclick: async () => {
        on.disabled = true;
        try { await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/booking/search`, { on: true }); refresh(); }
        catch (e) { on.disabled = false; box.append(say(e.message, "err")); }
      } });
      box.append(note, el("div", { class: "actions" }, [on]));
    } else if (v.search_on && !v.link_only) {
      const off = el("button", { type: "button", class: "link-btn small", text: "Google'da görünmesin", onclick: async () => {
        off.disabled = true;
        try { await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/booking/search`, { on: false }); refresh(); }
        catch (e) { off.disabled = false; box.append(say(e.message, "err")); }
      } });
      box.append(el("p", { class: "small" }, [document.createTextNode("Google ve diğer arama motorlarına açık. "), off]));
    }
    const form = (v.fees && v.fees.form) || null;
    if (form && form.state === "open" && form.until) box.append(el("p", { class: "small", text: `${form.short} ${longDate(form.until)} tarihine kadar açık.` }));
    if (typeof v.url === "string" && /^https?:\/\//.test(v.url)) {
      box.append(el("p", { class: "muted small share" }, [document.createTextNode("Bağlantı: "),
        el("a", { href: v.url, target: "_blank", rel: "noopener", text: v.url })]));
      const name = (v.setup && v.setup.business_name) || "İşletmem";
      const caps = (v.setup && v.setup.capabilities) || ["booking"];
      const shareText = caps.includes("booking") && !(form && form.locked) ? "online randevu al" : ((((v.catalog || []).find((c) => c.key === (v.setup || {}).business_type) || {}).limits || {}).closed || []).includes("quote") ? "bilgiler ve mesaj" : "fiyatlar ve teklif";
      // Paylaşılan bağ "kendi linkin" işaretini taşır (k=p): bu bağdan gelen kişi için tanıtım ücreti doğmaz.
      const own = (typeof v.share_url === "string" && /^https?:\/\//.test(v.share_url)) ? v.share_url : v.url;
      const copy = el("button", { type: "button", class: "btn", text: "Bağlantıyı kopyala", onclick: async () => {
        try { await navigator.clipboard.writeText(own); copy.textContent = "Kopyalandı"; } catch (_) { copy.textContent = own; }
      } });
      const off = el("button", { type: "button", class: "btn", text: "Yayından kaldır", onclick: async () => {
        off.disabled = true;
        try { await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/booking/off`, {}); refresh(); }
        catch (e) { off.disabled = false; box.append(say(e.message, "err")); }
      } });
      box.append(el("div", { class: "actions" }, [
        el("a", { class: "btn wa", target: "_blank", rel: "noopener noreferrer",
          href: "https://wa.me/?text=" + encodeURIComponent(`${name}: ${shareText} ${own}`), text: "WhatsApp'ta paylaş" }),
        copy, off]));
    }
    return box;
  }

  /* Yayın süresi doldu ya da dolmak üzere (084): iletişim ve formlar süreyle birlikte kapanır; tek dokunuşla yenilenir. */
  function renewCard(d, n, v) {
    const ended = n.state === "ended", f = n.fee, due = !!f && f.state === "due";
    const box = el("div", { class: "card group" + (ended ? " warn" : "") }, [
      el("h3", { text: ended ? "Sayfanın yayın süresi doldu" : n.days_left ? `Sayfanın süresi ${n.days_left} gün sonra bitiyor` : "Sayfanın süresi bugün bitiyor" }),
      el("p", { class: "small", text: ended
        ? `Müşterin sayfanı açınca ne sunduğunu görür ama telefonunu, adresini ve istek formlarını göremez. ${longDate(n.open_until)} tarihine kadar yenilersen aynı adres ve yorumlarla yeniden açılır.`
        : `Süre bitince telefonun, adresin ve istek formların sayfada kapanır. Şimdi uzatırsan ${n.days} gün kalan sürene eklenir.` })]);
    if (f) box.append(el("p", { class: "small", text: due ? `Ücreti ${f.amount} (${n.days} gün).` : f.state === "paid" ? "Ödediğin süre devam ediyor, yeniden ücret alınmaz." : f.note }));
    if (due && !f.enough) {
      const pay = !f.topup_open ? null : el("a", { class: "btn primary", href: ended ? `/kredim?is=${encodeURIComponent(d.intent_id)}` : "/kredim", text: ended ? `${f.amount} öde ve yeniden yayınla` : "Kredi yükle" });
      box.append(pay ? el("div", { class: "actions" }, [pay]) : say("Ödeme şu an kapalı.", "sys"));
      return box;
    }
    // Şartlar değiştiyse biten sayfa yeni şartlarla açılır; süresi uzatılan sayfa olduğu gibi kalır
    const ok = ended && v.terms_needed ? el("input", { type: "checkbox" }) : null;
    if (ok) box.append(el("details", {}, [el("summary", { class: "small", text: "Sayfa şartları yenilendi, oku" }), el("ul", { class: "terms small" }, (v.terms || []).map((t) => el("li", { text: t })))]),
      el("label", { class: "check small" }, [ok, document.createTextNode(" Şartları okudum, onaylıyorum.")]));
    const go = el("button", { type: "button", class: "btn primary", text: (due ? `${f.amount} öde ve ` : "") + (ended ? (due ? "yeniden yayınla" : "Yeniden yayınla") : due ? "uzat" : `${n.days} gün uzat`), onclick: async () => {
      if (ok && !ok.checked) return box.append(say("Önce şartları onaylaman gerekiyor.", "err"));
      go.disabled = true;
      try { await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/booking/renew`, { ...(due ? { expected_kurus: f.amount_kurus } : {}), ...(ok ? { accept_terms: true } : {}) }); refresh(); }
      catch (e) { go.disabled = false; box.append(say(e.message, "err")); }
    } });
    box.append(el("div", { class: "actions" }, [go]));
    return box;
  }

  /* Yayındaki sayfanın ücreti ödenmemiş formu (082): müşteri sayfayı görür, gün ve saat seçemez. Kredi yetiyorsa buradan,
     yetmiyorsa ödeme ekranından açılır. */
  function formLocked(d, f) {
    const box = el("div", { class: "card group" }, [el("h3", { text: f.short + " kapalı" }),
      el("p", { class: "small", text: "Müşterin sayfanı görür ama gün ve saat seçip istek gönderemez." }), feeStep(f, d.intent_id)]);
    if (f.state === "due" && !f.enough) return box;           // ödeme düğmesi ücret adımının içinde
    const go = el("button", { type: "button", class: "btn primary", text: f.state === "due" ? `${f.amount} öde ve aç` : "Formu aç", onclick: async () => {
      go.disabled = true;
      try { await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/booking/form`, f.state === "due" ? { expected_kurus: f.amount_kurus } : {}); refresh(); }
      catch (e) { go.disabled = false; box.append(say(e.message, "err")); }
    } });
    box.append(el("div", { class: "actions" }, [go]));
    return box;
  }

  const ORDER_TR = { pending: "Onay bekliyor", accepted: "Onaylandı", declined: "Reddedildi", cancelled: "İptal edildi",
    fulfilled: "Teslim edildi", returned: "İade edildi", expired: "Süresi doldu" };
  const orderState = (o) => (o.return && o.status !== "returned" && o.status !== "cancelled" ? (o.return.rejected ? "İade reddedildi" : "İade bekleniyor")
    : o.shipment && o.status === "accepted" ? "Kargoda" : o.money === "paid" && o.status === "accepted" ? "Ödendi" : ORDER_TR[o.status] || o.status);
  const moneyText = (o) => (o.money && o.money !== "paid" ? el("span", { class: "small", text: o.money_label + (o.money === "refunding" ? ". Kartında görünmesi bankana göre birkaç gün sürebilir." : ".") }) : null);
  const shipText = (o) => (o.shipment ? el("span", { class: "small", text: `Kargo: ${o.shipment.carrier} · takip no ${o.shipment.no}` }) : null);
  const RETURN_TR = { withdraw: "Alıcı siparişten caydı", fault: "Alıcı ürünün kusurlu ya da yanlış olduğunu bildirdi" };
  /* "2 kg Bal", "3 × 100 gr Kuruyemiş", birimi yoksa "2 × Kek" */
  const qtyText = (q, unit) => (unit ? (/^\d/.test(unit) ? `${q} × ${unit}` : `${q} ${unit}`) : `${q} ×`);
  const itemsText = (items) => items.map((i) => `${qtyText(i.qty, i.unit)} ${i.name}`).join(", ");
  const orderSum = (o) => itemsText(o.items) + " · " + o.delivery.label + (o.delivery.city ? ` (${[o.delivery.district, o.delivery.city].filter(Boolean).join(" / ")})` : "") + (o.total_try != null ? ` · ${TL.format(o.total_try)} TL` : "") + (o.choice ? ` · ${o.choice}` : "");

  /* Siparişte bilgi isteyen adım (kargo takip numarası, iade reddi gerekçesi): düğmeye dokununca küçük form açılır. */
  function stepForm(o, label, action, fields, old, done, main) {
    const box = el("div", { class: "ord-step" });
    const open = el("button", { type: "button", class: main ? "btn primary" : "btn", text: label, onclick: () => {
      const ins = fields.map(([k, t, n]) => [k, el("input", { type: "text", maxlength: n, placeholder: t, "aria-label": t, value: old[k] || "" })]);
      const go = el("button", { type: "button", class: "btn primary", text: "Kaydet", onclick: async () => {
        const empty = ins.find(([, i]) => !i.value.trim());
        if (empty) return empty[1].focus();
        go.disabled = true;
        try { await api("POST", `/v1/orders/${encodeURIComponent(o.id)}`, { action, ...Object.fromEntries(ins.map(([k, i]) => [k, i.value.trim()])) }); done(); }
        catch (e) { go.disabled = false; box.append(say(e.message, "err")); }
      } });
      box.replaceChildren(...ins.map(([, i]) => i), go);
      ins[0][1].focus();
    } });
    box.append(open);
    return box;
  }

  /* İşletme: gelen sipariş istekleri (onayla → stoktan düşer, reddet, teslim edildi, iptal) */
  function orderRequests(list, opt = {}) {
    const box = el("div", { class: "card group" }, [el("h3", { text: "Gelen siparişler" })]);
    if (!list.length) { box.append(el("p", { class: "muted small", text: "Henüz sipariş isteği yok. Bağlantını paylaştıkça burada görünecek." })); return box; }
    for (const o of list) {
      const row = el("div", { class: "sugg bk-req" }, [
        el("span", { class: "rhead" }, [el("b", { text: when(o.created_at) }),
          el("span", { class: "tag" + (o.status === "accepted" || o.status === "fulfilled" ? " shared" : o.status === "pending" ? " unverified" : ""), text: orderState(o) })]),
        el("span", { text: orderSum(o) }),
        o.return ? el("p", { class: "small", text: `${RETURN_TR[o.return.kind]} (${when(o.return.at)}).` + (o.return.note ? ` “${o.return.note}”` : "")
          + (o.return.rejected ? ` Reddettin: “${o.return.why}”` : o.can_finish_return ? " Ürün sana ulaşınca 3 iş günü içinde sonuçlandır: iadeyi tamamla ya da gerekçesini yazıp reddet." : "") }) : null,
        shipText(o), o.money && o.money !== "paid" ? el("span", { class: "small", text: o.money === "refunded" ? "Para alıcının kartına döndü." : "Para alıcının kartına dönüyor." }) : null,
        o.contact ? el("span", { class: "muted small", text: [o.contact.name, o.contact.note ? "“" + o.contact.note + "”" : ""].filter(Boolean).join(" · ") }) : null,
      ]);
      const acts = el("div", { class: "actions" });
      const act = (label, action, cls) => el("button", { type: "button", class: "btn" + (cls ? " " + cls : ""), text: label, onclick: async () => {
        for (const x of acts.querySelectorAll("button")) x.disabled = true;
        try { await api("POST", `/v1/orders/${encodeURIComponent(o.id)}`, { action }); afterAct(); }
        catch (e) { for (const x of acts.querySelectorAll("button")) x.disabled = false; row.append(say(e.message, "err")); }
      } });
      if (opt.readOnly) { /* üye: yalnız görüntüleme */ }
      else if (o.status === "pending") acts.append(act("Onayla", "accept", "primary"), act("Reddet", "decline"));
      else if (o.status === "accepted") acts.append(act("Teslim edildi", "fulfill", o.return || (o.can_ship && !o.shipment) ? null : "primary"), act(opt.sale ? "İptal et, para dönsün" : "İptal et", "cancel"));
      if (!opt.readOnly && o.can_finish_return) acts.prepend(act("Ürün geldi, iadeyi tamamla", "return_done", o.return.rejected ? null : "primary"));
      if (!opt.readOnly && o.can_ship && !o.return) acts.append(stepForm(o, o.shipment ? "Kargo bilgisini düzelt" : "Kargoya verdim", "shipped", [["carrier", "Kargo firması", 40], ["tracking", "Takip numarası", 40]], o.shipment ? { carrier: o.shipment.carrier, tracking: o.shipment.no } : {}, afterAct, !o.shipment));
      if (!opt.readOnly && o.can_reject) acts.append(stepForm(o, "İadeyi reddet", "return_reject", [["note", "Neden kabul etmiyorsun? Alıcı bunu görür", 280]], {}, afterAct));
      const phone = o.contact && o.contact.phone;
      if (o.unread == null && typeof phone === "string" && /^\+905\d{9}$/.test(phone)) {      // sitede konuşması varsa oradan yazılır (147)
        const msg = o.status === "accepted" ? `Merhaba, siparişiniz onaylandı: ${itemsText(o.items)}.` : `Merhaba, sipariş isteğiniz hakkında yazıyorum: ${itemsText(o.items)}.`;
        acts.append(el("a", { class: "btn wa", target: "_blank", rel: "noopener noreferrer",
          href: "https://wa.me/" + phone.slice(1) + "?text=" + encodeURIComponent(msg), text: "WhatsApp'tan yaz" }));
      }
      if (!opt.readOnly && o.unread != null) acts.append(talkButton("order", o));
      const give = opt.readOnly ? null : supplyForward(o);
      if (give) row.append(give);
      if (o.address === "open") row.append(addressButton(o, "Teslimat adresini göster"));
      else if (o.address && o.status === "pending") row.append(el("p", { class: "muted small", text: "Açık adresi onayladıktan sonra görürsün." }));
      if (acts.childNodes.length) row.append(acts);
      if (o.result && !opt.readOnly && ((o.status === "accepted" && !opt.sale) || o.status === "fulfilled")) row.append(resultBox(o.result, afterAct));
      box.append(row);
    }
    box.append(el("p", { class: "muted small", text: opt.sale ? "Buradaki siparişlerin parası ödendi. İptal eder ya da iadeyi tamamlarsan para alıcının kartına kendiliğinden döner. Adresi yalnız teslimat için kullan."
      : "Onayladığın sipariş stoktan düşer. Ödemeyi müşteriyle buradan yazışırsın. Adresi yalnız teslimat için kullan. Onaylamadığın istek 24 saat sonra boşa çıkar." }));
    return box;
  }

  /* İşlemin içinden yazışma (115): sipariş, randevu ve kiralamanın iki tarafı aynı konuşmayı açar; oda ayrıca kurulmaz. */
  function openTalk(kind, id) {
    const d = dialog("Konuşma", null, "Kapat");
    const host = el("div", { class: "room-host" });
    d.body.append(host);
    const room = N3Room.mount(host, { account: true, side: "requester", base: `/v1/talks/${kind}/${encodeURIComponent(id)}` });
    d.done.then(() => { room.stop(); loadHeard(); });      // okunan mesajın haberi de düşer
    return d.done;
  }
  function talkButton(kind, x, after) {
    if (x.unread == null) return null;
    const b = el("button", { type: "button", class: "btn talk", onclick: () => { x.unread = 0; paint(); openTalk(kind, x.id).then(after || (() => {})); } });
    const paint = () => b.replaceChildren(document.createTextNode("Mesaj yaz"), ...(x.unread ? [el("span", { class: "room-badge", text: String(x.unread), "aria-label": x.unread + " yeni mesaj" })] : []));
    paint();
    return b;
  }

  function bookingRequests(list, slots = true, opt = {}) {
    const decidePath = opt.decide || ((id) => `/v1/bookings/${encodeURIComponent(id)}/decide`);
    const box = el("div", { class: "card group" }, [el("h3", { text: slots ? "Gelen randevular" : "Gelen kiralama istekleri" })]);
    if (opt.calendar) box.append(el("div", { class: "actions" }, [el("a", { class: "btn", href: "/takvim?sayfa=" + encodeURIComponent(opt.calendar), text: "Takvimi aç" })]));
    if (!list.length) { box.append(el("p", { class: "muted small", text: "Henüz randevu isteği yok. Bağlantını paylaştıkça burada görünecek." })); return box; }
    for (const b of list) {
      const row = el("div", { class: "sugg bk-req" }, [
        el("span", { class: "rhead" }, [el("b", { text: bkWhen(b) }),
          el("span", { class: "tag" + (b.status === "confirmed" ? " shared" : b.status === "pending" ? " unverified" : ""), text: STATUS_TR[b.status] || b.status })]),
        el("span", { text: b.services.join(" + ") + (b.resource ? ` · ${b.resource}` : "") + (b.kind === "rental" ? " · kiralama" : ` · ${b.minutes} dk`) + (b.party > 1 ? ` · ${b.party} kişi` : "") + (b.price_try != null ? ` · ${TL.format(b.price_try)} TL` : "") }),
        b.contact ? el("span", { class: "muted small", text: [b.contact.name, b.contact.note ? "“" + b.contact.note + "”" : ""].filter(Boolean).join(" · ") }) : null,
        ...window.N3Calendar.extras(b),
        b.auto_waits ? el("span", { class: "muted small" }, [document.createTextNode("Kendiliğinden onaylanmadı, çünkü işlem ücreti için iznin yok ya da kredin yetmedi. "), el("a", { href: "/kredim", text: "Kredim › Sormadan alınabilecekler" })]) : null,
      ]);
      const acts = el("div", { class: "actions" });
      const act = (label, path, body, cls) => el("button", { type: "button", class: "btn" + (cls ? " " + cls : ""), text: label, onclick: async (ev) => {
        for (const x of acts.querySelectorAll("button")) x.disabled = true;
        try { await api("POST", path, body); afterAct(); }
        catch (e) { for (const x of acts.querySelectorAll("button")) x.disabled = false; row.append(say(e.message, "err")); }
      } });
      if (b.status === "pending") {
        if (opt.decide !== null) acts.append(act("Onayla", decidePath(b.id), { accept: true }, "primary"),
          act("Reddet", decidePath(b.id), { accept: false }));
        const kin = b.series && !opt.decide ? list.filter((z) => z.series === b.series && z.status === "pending").length : 0;   // düzenli randevu: tek dokunuşla hepsi
        if (kin > 1) acts.append(act(`Hepsini onayla (${kin})`, decidePath(b.id) + "?series=true", { accept: true }));
        if (kin > 1) acts.append(act("Hepsini reddet", decidePath(b.id) + "?series=true", { accept: false }));
      } else if (b.can_cancel) {
        acts.append(act("İptal et", `/v1/bookings/${encodeURIComponent(b.id)}/cancel`, {}));
      }
      const phone = b.contact && b.contact.phone;
      if (b.unread == null && typeof phone === "string" && /^\+905\d{9}$/.test(phone)) {      // elle eklenen müşterinin hesabı yok: yalnız onda
        const what = b.kind === "rental" ? `${b.services[0]} kiralama` : "randevu";
        const msg = b.status === "confirmed" ? `Merhaba, ${bkWhen(b)} ${what} isteğiniz onaylandı.` : `Merhaba, ${bkWhen(b)} ${what} isteğiniz hakkında yazıyorum.`;
        acts.append(el("a", { class: "btn wa", target: "_blank", rel: "noopener noreferrer",
          href: "https://wa.me/" + phone.slice(1) + "?text=" + encodeURIComponent(msg), text: "WhatsApp'tan yaz" }));
      }
      if (b.unread != null) acts.append(talkButton("booking", b));
      if (acts.childNodes.length) row.append(acts);
      if (b.result && b.status === "confirmed") row.append(resultBox(b.result, afterAct));
      box.append(row);
    }
    box.append(el("p", { class: "muted small", text: opt.note || "Ad ve numarayı müşteri yalnız sana bıraktı. Onaylamadığın istek 24 saat sonra boşa çıkar." }));
    return box;
  }

  /* ---------- İşletme alanı: ekip ve yetkiler (sahip) ---------- */
  async function teamCard(d) {
    const box = el("div", { class: "card group", id: "ekip" }, [el("h3", { text: "Ekip ve yetkiler" })]);
    let t;
    try { t = await api("GET", `/v1/jobs/${encodeURIComponent(d.intent_id)}/team`); }
    catch (e) { box.append(say(e.message, "err")); return box; }
    const permLabel = Object.fromEntries((t.perms || []).map((p) => [p.id, p.label]));
    box.append(el("p", { class: "small", text: "İşletmene kişi davet et: yönetici, çalışan ya da muhasebeci. Her kişi yalnız verdiğin izinleri kullanır; istediğin an çıkarırsın." }));
    for (const m of t.members || []) {
      const off = el("button", { type: "button", class: "chip esc", text: "Çıkar", onclick: async () => {
        off.disabled = true;
        try { await api("DELETE", "/v1/members/" + encodeURIComponent(m.id)); box.replaceWith(await teamCard(d)); }
        catch (e) { off.disabled = false; row.append(say(e.message, "err")); }
      } });
      const row = el("div", { class: "bk-sum" }, [el("span", { class: "rhead" }, [
        el("b", { text: m.label + " · " + m.role_label + (m.resource ? ` (${m.resource})` : "") }),
        el("span", { class: "muted small", text: [m.status_label, ...(m.perm_labels || [])].join(" · ") +
          (m.access_until ? " · " + new Date(m.access_until).toLocaleDateString("tr-TR", { day: "numeric", month: "long" }) + "'e kadar" : "") })]),
        off]);
      box.append(row);
    }
    if (!t.published) { box.append(el("p", { class: "muted small", text: "Ekip için önce sayfanı yayınla." })); return box; }
    // Davet kartı: ad → rol → (çalışan: ekipten kim) → (muhasebeci: süre) → izinler (hazır, istersen değiştir)
    const name = el("input", { type: "text", maxlength: 40, placeholder: "Adı (örn: Ayşe)", "aria-label": "Adı" });
    const roleHelp = el("span", { class: "help" });
    const resBox = el("div");
    const daysBox = el("div");
    const permBox = el("div");
    let perms = null, resChips = null, dayChips = null;
    const paint = () => {
      const r = (t.roles || []).find((x) => x.id === roleChips.get());
      roleHelp.textContent = r ? r.help : "";
      resChips = r && r.id === "staff" && (t.resources || []).length
        ? chips(t.resources.map((x) => ({ id: x.key, label: x.name })), false, null, null) : null;
      resBox.replaceChildren(...(resChips ? [el("span", { class: "help", text: "Ekipte kim? (seçersen yalnız kendi randevularını görür)" }), resChips.node] : []));
      dayChips = r && r.id === "accountant" ? chips((t.accountant_days || [30, 90, 365]).map((n) => ({ id: String(n), label: n + " gün" })), false, "30", null) : null;
      daysBox.replaceChildren(...(dayChips ? [el("span", { class: "help", text: "Erişim ne kadar sürsün?" }), dayChips.node] : []));
      perms = r ? chips((t.perms || []).filter((p) => r.id !== "accountant" || p.id.endsWith(".read")).map((p) => ({ id: p.id, label: p.label })), true, r.perms, null) : null;
      permBox.replaceChildren(...(perms ? [el("span", { class: "help", text: "İzinler (hazır; istersen değiştir)" }), perms.node] : []));
    };
    const roleChips = chips((t.roles || []).map((r) => ({ id: r.id, label: r.label })), false, "staff", null, paint);
    paint();
    const out = el("div");
    const send = el("button", { type: "button", class: "btn primary", text: "Davet bağlantısı oluştur", onclick: async () => {
      out.replaceChildren();
      if (name.value.trim().length < 1) return out.append(say("Adını yaz.", "err"));
      if (!roleChips.get()) return out.append(say("Bir rol seç.", "err"));
      send.disabled = true;
      try {
        const x = await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/team`, { label: name.value.trim(), role: roleChips.get(),
          perms: perms ? perms.get() : null, ...(resChips && resChips.get() ? { resource_key: resChips.get() } : {}),
          ...(dayChips && dayChips.get() ? { access_days: Number(dayChips.get()) } : {}) });
        const copy = el("button", { type: "button", class: "btn", text: "Bağlantıyı kopyala", onclick: async () => {
          try { await navigator.clipboard.writeText(x.url); copy.textContent = "Kopyalandı"; } catch (_) { copy.textContent = x.url; } } });
        out.append(el("div", { class: "card group hot" }, [
          el("b", { text: `${name.value.trim()} için davet hazır` }),
          el("span", { class: "small", text: `Bağlantı ${x.expires_days} gün geçerli ve tek kişilik. Kendin gönder; açan kişi numarasını doğrulayıp katılır.` }),
          el("div", { class: "actions" }, [el("a", { class: "btn wa", target: "_blank", rel: "noopener noreferrer",
            href: "https://wa.me/?text=" + encodeURIComponent("İşletmemin ekibine katıl: " + x.url), text: "WhatsApp'ta gönder" }), copy])]));
        name.value = "";
        const list = await teamCard(d); list.append(out); box.replaceWith(list);
      } catch (e) { send.disabled = false; out.append(say(e.message, "err")); }
    } });
    box.append(sec("Kişi davet et", null, [name, roleChips.node, roleHelp, resBox, daysBox, permBox]), el("div", { class: "actions" }, [send]), out);
    return box;
  }

  /* ---------- Kurumlarım (039): tüzel kişilik ve "X adına çalış" ----------
     Kurumun (işletme, kooperatif, dernek, kurum) verisi kişisel hesabından ayrıdır. Sahip, ortak ve yönetici
     "Adına çalış" ile kurumun hesabına geçer; yetki her istekte sunucuda yeniden denetlenir. */
  function pickChips(items, onPick) {
    let cur = null;
    const node = el("div", { class: "chips" }, items.map((x) => el("button", { type: "button", class: "chip", text: x.label,
      onclick: (ev) => { cur = x; node.querySelectorAll(".chip").forEach((c) => c.classList.toggle("on", c === ev.target)); onPick && onPick(x); } })));
    return { node, get: () => cur };
  }

  async function orgAct(id, btn) {
    if (btn) btn.disabled = true;
    try { await api("POST", `/v1/orgs/${encodeURIComponent(id)}/act`, {}); leave("/panelim"); }
    catch (e) { if (btn) { btn.disabled = false; btn.after(say(e.message, "err")); } }
  }
  async function orgSelf(btn) {
    if (btn) btn.disabled = true;
    try { await api("POST", "/v1/orgs/self", {}); leave("/panelim"); } catch (_) { if (btn) btn.disabled = false; }
  }

  // Üstte şerit: kimin adına çalıştığın her ekranda görünür (yalnız kurum adına çalışırken)
  let actingName = null;
  function paintActing(a) {
    actingName = a ? a.name : null;
    let strip = $("acting-strip");
    if (!a) { if (strip) strip.remove(); return; }
    if (!strip) {
      strip = el("div", { id: "acting-strip", class: "acting-strip", role: "status" });
      document.querySelector("header.top").after(strip);
    }
    const back = el("button", { type: "button", class: "link-btn", text: "Kendi hesabıma dön", onclick: () => orgSelf(back) });
    strip.replaceChildren(el("span", { text: `${a.name} adına çalışıyorsun` + (a.role_label ? ` · ${a.role_label}` : "") }), back);
    const foot = document.querySelector(".rail-foot span:last-child");
    if (foot) foot.textContent = `${a.name} · Panelim`;
    if (viewerPainted === false) paintIdentity();
  }

  function orgsBlock(b) {
    const d = b.data || {};
    const rows = (d.list || []).map((o) => {
      const leave = el("button", { type: "button", class: "chip esc", text: "Ayrıl" });
      leave.onclick = async () => {
        if (leave.dataset.sure !== "1") { leave.dataset.sure = "1"; leave.textContent = "Eminim, ayrıl"; return; }
        leave.disabled = true;
        try { await api("POST", `/v1/orgs/${encodeURIComponent(o.id)}/leave`, {}); loadPanel(); }
        catch (e) { leave.disabled = false; leave.after(say(e.message, "err")); }
      };
      const act = o.act_as ? el("button", { type: "button", class: "chip", text: "Adına çalış" }) : null;
      if (act) act.onclick = () => orgAct(o.id, act);
      const movable = o.role === "sahip" && !o.pending ? (d.movable || []) : [];
      const adoptBox = el("div", { class: "org-new", hidden: true });
      const adopt = movable.length ? el("button", { type: "button", class: "chip", text: "İşletmemi buraya taşı",
        onclick: () => { adoptBox.hidden = !adoptBox.hidden; if (!adoptBox.hidden) adoptForm(o, movable, adoptBox); } }) : null;
      const badgeBox = el("div", { class: "org-new", hidden: true });
      const verify = o.manage ? el("button", { type: "button", class: "chip" + (o.pending ? " primary" : ""), text: "Doğrula",
        onclick: () => { badgeBox.hidden = !badgeBox.hidden; if (!badgeBox.hidden) badgeForm(o, badgeBox); } }) : null;
      const seal = (o.badges || []).length ? el("span", { class: "tag shared", text: "✓ " + o.badges.map((x) => x.label).join(", ") }) : null;
      return el("div", { class: "org-wrap" }, [el("div", { class: "org-row" }, [
        el("div", {}, [el("b", { text: o.name }),
          el("span", { class: "muted small", text: ` · ${o.type_label || "Kurum"} · ${o.role_label || ""}` + (o.pending ? " · onay bekliyor" : "") }),
          seal].filter(Boolean)),
        el("div", { class: "rbtns-row" }, [act, verify, adopt, o.role === "sahip" ? null : leave].filter(Boolean))]), badgeBox, adoptBox]);
    });
    const form = el("div", { class: "org-new", hidden: true });
    const APPROVAL = "Bu tür yönetici onayıyla açılır; onaylanana kadar adına çalışılamaz.";
    const open = el("button", { type: "button", class: "chip", text: "+ Kurum kur", onclick: async () => {
      if (!form.hidden) { form.hidden = true; return; }
      form.hidden = false;
      form.replaceChildren(el("p", { class: "muted small", text: "Yükleniyor…" }));
      let x;
      try { x = await api("GET", "/v1/orgs"); } catch (e) { form.replaceChildren(say(e.message, "err")); return; }
      let kind = null;
      const subBox = el("div", {});
      const note = el("p", { class: "muted small" });
      const name = el("input", { type: "text", maxlength: "120", placeholder: "Kurumun adı (ör. Yılmaz Kuaför, Atakum Kadın Kooperatifi)" });
      const tops = pickChips(x.types || [], (t) => {
        kind = t.kinds && t.kinds.length ? null : t;
        note.textContent = t.approval ? APPROVAL : "";
        // Üçüncü düzey (ör. kooperatif -> konut yapı kooperatifi, 049 veri tohumu): seçim listesi, boş bırakılabilir.
        const finer = el("div", {});
        const pickKind = (k) => {
          kind = k; note.textContent = k.approval ? APPROVAL : "";
          if (!(k.kinds && k.kinds.length)) return finer.replaceChildren();
          const sel = el("select", { "aria-label": `${k.label} türü` }, [el("option", { value: "", text: `Hangi ${k.label.toLocaleLowerCase("tr")}? (seçmeden de kurabilirsin)` }),
            ...k.kinds.map((x) => el("option", { value: x.key, text: x.label + (x.authority ? ` · ${x.authority}` : "") }))]);
          sel.onchange = () => {
            const x = k.kinds.find((y) => y.key === sel.value);
            kind = x || k; note.textContent = kind.approval ? APPROVAL : "";
          };
          finer.replaceChildren(sel);
        };
        subBox.replaceChildren(...(t.kinds && t.kinds.length
          ? [el("p", { class: "small", text: "Türü:" }), pickChips(t.kinds, pickKind).node, finer]
          : []));
      });
      const out = el("div", {});
      const go = el("button", { type: "button", class: "btn primary", text: "Kur", onclick: async () => {
        out.replaceChildren();
        if (!kind) return out.append(say("Kurumun türünü seç.", "err"));
        if (name.value.trim().length < 2) return out.append(say("Kurumun adını yaz.", "err"));
        go.disabled = true;
        try { await api("POST", "/v1/orgs", { type: kind.key, name: name.value.trim() }); loadPanel(); }
        catch (e) { go.disabled = false; out.append(say(e.message, "err")); }
      } });
      form.replaceChildren(el("p", { class: "small", text: "Ne kuruyorsun?" }), tops.node, subBox, name, note,
        el("p", { class: "muted small", text: "Kurumun işleri, sayfası ve defteri kişisel hesabından ayrı tutulur. Kuran kişi sahip olur; ortak ve çalışanlarını sonra davet edersin." }),
        el("div", { class: "actions" }, [go]), out);
    } });
    return section(b.title || "Kurumlarım", [
      ...(rows.length ? rows : [el("p", { class: "muted small", text: "İşletmen, kooperatifin ya da derneğin varsa burada kurabilirsin; sonra onun adına çalışırsın." })]),
      el("div", { class: "rbtns-row" }, [open]), form]);
  }

  /* Kurum doğrulama (042): sicil numarası (yönetici inceler) ya da web sitesine konan satır (sistem bakar) */
  async function badgeForm(o, box) {
    const base = `/v1/orgs/${encodeURIComponent(o.id)}/badges`;
    box.replaceChildren(el("p", { class: "muted small", text: "Yükleniyor…" }));
    let x;
    try { x = await api("GET", base); } catch (e) { box.replaceChildren(say(e.message, "err")); return; }
    const reload = () => badgeForm(o, box);
    const twoStep = (text, sure, fn) => {
      const btn = el("button", { type: "button", class: "chip esc", text });
      btn.onclick = async () => {
        if (btn.dataset.sure !== "1") { btn.dataset.sure = "1"; btn.textContent = sure; return; }
        btn.disabled = true;
        try { await fn(); reload(); } catch (e) { btn.disabled = false; btn.after(say(e.message, "err")); }
      };
      return btn;
    };
    const rows = (x.items || []).map((b) => {
      const out = el("div", {});
      const head = el("div", { class: "org-row" }, [
        el("div", {}, [el("b", { text: b.label }),
          b.status_label ? el("span", { class: "tag" + (b.status === "active" ? " shared" : b.status === "rejected" || b.status === "revoked" ? "" : " unverified"), text: b.status_label }) : null,
          b.activates && x.org_pending ? el("span", { class: "muted small", text: " · onaylanınca kurum açılır" }) : null].filter(Boolean))]);
      const parts = [head, el("p", { class: "muted small", text: b.help || "" })];
      const del = (t, sure) => twoStep(t, sure, () => api("DELETE", `${base}/${encodeURIComponent(b.id)}`));
      if (b.status === "active" || b.status === "pending") {
        parts.push(el("p", { class: "small", text: b.value }), el("div", { class: "rbtns-row" }, [
          b.status === "active" ? del("Rozeti kaldır", "Eminim, kaldır") : del("Geri çek", "Eminim, geri çek")]));
      } else if (b.status === "draft") {
        const check = el("button", { type: "button", class: "btn primary", text: "Dosyaya bak" });
        check.onclick = async () => {
          out.replaceChildren();
          check.disabled = true;
          try {
            const r = await api("POST", `${base}/${encodeURIComponent(b.id)}/check`, {});
            if (!r.found) { check.disabled = false; out.append(say(r.text, "err")); return; }
            reload();
          } catch (e) { check.disabled = false; out.append(say(e.message, "err")); }
        };
        parts.push(el("ol", { class: "small steps" }, [
          el("li", {}, [el("span", { text: "Sitende şu adreste bir metin dosyası aç: " }), el("code", { text: b.proof_url })]),
          el("li", {}, [el("span", { text: "İçine yalnız şu satırı yaz: " }), el("code", { text: b.proof })]),
          el("li", { text: "Sonra aşağıdaki düğmeye bas. Dosya bulununca " + (b.review ? "yönetici inceler." : "rozet hemen eklenir.") })]),
          el("div", { class: "actions" }, [check, del("Vazgeç", "Eminim, vazgeç")]));
      } else {
        if (b.reason) parts.push(say(`${b.status_label}: ${b.reason}`, "err"));
        const inp = el("input", { type: "text", maxlength: "253", placeholder: b.hint || "" });
        const send = el("button", { type: "button", class: "btn", text: b.method === "domain" ? "Satırı al" : "Gönder" });
        send.onclick = async () => {
          out.replaceChildren();
          if (!inp.value.trim()) return out.append(say(b.method === "domain" ? "Alan adını yaz." : "Numarayı yaz.", "err"));
          send.disabled = true;
          try { await api("POST", base, { badge: b.key, value: inp.value.trim() }); reload(); }
          catch (e) { send.disabled = false; out.append(say(e.message, "err")); }
        };
        parts.push(el("div", { class: "org-badge-in" }, [inp, send]));
      }
      return el("div", { class: "org-badge" }, [...parts, out]);
    });
    box.replaceChildren(
      ...(x.org_pending ? [el("p", { class: "small", text: "Bu kurum onay bekliyor. “Onaylanınca kurum açılır” yazan kanıtlardan birini gönder; yönetici resmî kayda bakıp karar verir." })] : []),
      ...(rows.length ? rows : [el("p", { class: "muted small", text: "Bu kurum türü için henüz doğrulama yolu yok." })]),
      el("p", { class: "muted small", text: "Sicil numarası sayfanda gösterilmez; yalnız “doğrulandı” işareti görünür. Web sitesi adresi görünür." }));
  }

  /* İşletmeyi kuruma taşı (040): rolü seç → ne taşınacağını gör → onayla (tek seferlik, geri alınmaz) */
  const ADOPT_LABELS = [["intents", "iş"], ["listings", "sayfa ve ilan"], ["bookings", "randevu"], ["orders", "sipariş"],
    ["cashbook", "defter kaydı"], ["stock", "stok kalemi"], ["workorders", "iş emri"], ["packages", "paket"],
    ["members", "ekip üyesi"], ["memories", "hatırlanan bilgi"]];
  function adoptForm(o, movable, box) {
    const info = el("div", {});
    const pick = pickChips(movable, async (r) => {
      info.replaceChildren(el("p", { class: "muted small", text: "Bakılıyor…" }));
      let v;
      try { v = await api("GET", `/v1/orgs/${encodeURIComponent(o.id)}/adopt?role=${encodeURIComponent(r.key)}`); }
      catch (e) { info.replaceChildren(say(e.message, "err")); return; }
      const parts = ADOPT_LABELS.filter(([k]) => v[k]).map(([k, t]) => `${v[k]} ${t}`);
      if (v.blocked) { info.replaceChildren(say(v.blocked_text, "err")); return; }
      const go = el("button", { type: "button", class: "btn primary", text: `“${r.label}” rolünü ${o.name} kurumuna taşı` });
      go.onclick = async () => {
        if (go.dataset.sure !== "1") { go.dataset.sure = "1"; go.textContent = "Eminim, taşı (geri alınmaz)"; return; }
        go.disabled = true;
        try {
          await api("POST", `/v1/orgs/${encodeURIComponent(o.id)}/adopt`, { role: r.key });
          const act = el("button", { type: "button", class: "btn primary", text: `${o.name} adına çalış` });
          act.onclick = () => orgAct(o.id, act);
          info.replaceChildren(el("p", { class: "small", text: `Taşındı. “${r.label}” rolünün işleri ve sayfası artık ${o.name} kurumunun.` }),
            el("div", { class: "actions" }, [act]));
        } catch (e) { go.disabled = false; info.append(say(e.message, "err")); }
      };
      info.replaceChildren(
        el("p", { class: "small", text: "Taşınacak: " + (parts.length ? parts.join(", ") : "rolün kendisi") + "." }),
        el("p", { class: "muted small", text: "Sayfanın adresi, müşterilerin randevuları ve gönderdiğin bağlantılar aynen çalışır; ekibin aynı izinlerle devam eder. Taşıma tek seferliktir, geri alınmaz." }),
        el("div", { class: "actions" }, [go]));
    });
    box.replaceChildren(el("p", { class: "small", text: "Hangi rolün işleri ve sayfası kuruma geçsin?" }), pick.node, info);
  }

  function actingBlock(a) {
    const back = el("button", { type: "button", class: "btn", text: "Kendi hesabıma dön", onclick: () => orgSelf(back) });
    const box = el("div", { class: "card group hot acting-card" }, [
      el("p", { class: "small", text: `Şu an ${a.name} adına çalışıyorsun (${a.role_label || ""}). Açtığın işler, sayfa, randevu, sipariş ve defter kurumun hesabına yazılır; kimin yaptığı ayrıca kaydedilir.` }),
      el("div", { class: "actions" }, [back])]);
    box.append(orgAgent(!!a.manage));
    box.append(orgBranches(!!a.manage));
    box.append(orgLinks(!!a.manage));
    if (a.manage) box.append(orgMembers());
    return box;
  }

  /* Kurumun AI vekili (046): gelenlere öneri ve taslak hazırlar; onaylayan, reddeden ve gönderen üyedir.
   * Mesajı gönderen üyedir: müşterinin hesabı varsa mesaj sitedeki konuşmaya yazılır (147), yoksa üyenin kendi WhatsApp'ı açılır; metin ve kim gönderdiği kayda geçer. */
  const AGENT_TIME = new Intl.DateTimeFormat("tr-TR", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  function orgAgent(manage) {
    const box = el("div", { class: "org-branches org-agent" }, [el("p", { class: "muted small", text: "Vekil yükleniyor…" })]);
    const reload = () => box.replaceWith(orgAgent(manage));
    // Pencere dokunuşla hemen açılır (engellenmesin), adres cevap gelince verilir.
    const viaWhatsApp = async (call, out, btn, talk) => {
      const w = talk ? null : window.open("about:blank", "_blank");
      btn.disabled = true;
      try {
        const r = await call();
        if (r.wa_url) { if (w) w.location = r.wa_url; else leave(r.wa_url); } else if (w) w.close();
        return r;
      } catch (e) { if (w) w.close(); btn.disabled = false; out.replaceChildren(say(e.message, "err")); return null; }
    };
    const use = (it, action, text) => api("POST", `/v1/org/agent/drafts/${encodeURIComponent(it.draft_id)}`,
      text === undefined ? { action } : { action, text });

    const settings = (v, host) => {
      const name = el("input", { type: "text", maxlength: "40", placeholder: "Vekilin adı", value: (v.agent && v.agent.name) || v.default_name });
      const on = el("input", { type: "checkbox" });
      on.checked = !v.agent || v.agent.active;
      const boxes = (v.skills || []).map((s) => {
        const c = el("input", { type: "checkbox", value: s.key });
        c.checked = !!s.on;
        return { s, c, row: el("label", { class: "check small agent-skill" }, [c, el("span", {}, [
          el("b", { text: s.label }), el("span", { class: "muted", text: ` (${s.level})` }),
          el("span", { class: "muted", text: " · " + (s.help || "") })])]) };
      });
      // Pazarlık sınırı: fiyatlı her kalem için "en düşük fiyatım". Vekil bunun altına inen teklif yazamaz (çekirdek reddeder).
      const floorRows = (v.items || []).map((i) => {
        const inp = el("input", { type: "text", inputmode: "numeric", maxlength: "9", placeholder: "boş: indirim yok",
          "aria-label": `${i.item} en düşük fiyat`, value: i.min_try != null ? String(i.min_try) : "" });
        return { i, inp, row: el("label", { class: "small agent-floor" }, [
          el("span", {}, [el("b", { text: i.item }), el("span", { class: "muted", text: ` · ${i.page} · liste ${i.price_try} TL` })]),
          el("span", { class: "agent-floor-in" }, [inp, el("span", { class: "muted", text: " TL" })])]) };
      });
      const floorBox = el("div", { class: "agent-floors" }, [
        el("p", { class: "small", text: "Pazarlıkta en düşük fiyatların" }),
        el("p", { class: "muted small", text: "Müşteri indirim isterse vekil liste fiyatı ile bu sınır arasında bir karşı teklif yazar; sınırın altına inemez. Boş bıraktığın kalemde pazarlığı sana bırakır. Gönderen yine sensin." }),
        ...(floorRows.length ? floorRows.map((f) => f.row) : [el("p", { class: "muted small", text: "Sayfalarında fiyatı yazılı bir kalem yok." })])]);
      const pz = boxes.find((b) => b.s.key === "pazarlik");
      const syncFloors = () => { floorBox.hidden = !(pz && pz.c.checked); };
      if (pz) pz.c.addEventListener("change", syncFloors);
      syncFloors();
      const out = el("div", {});
      const go = el("button", { type: "button", class: "btn primary", text: v.agent ? "Yetkiyi kaydet" : "Vekili aç", onclick: async () => {
        out.replaceChildren();
        const skills = boxes.filter((b) => b.c.checked).map((b) => b.s.key);
        if (!skills.length) return out.append(say("Vekile en az bir iş ver.", "err"));
        go.disabled = true;
        const floors = [];
        for (const f of floorRows) {
          const raw = f.inp.value.trim();
          if (!raw) continue;
          const n = Number(raw.replace(/\./g, ""));
          if (!Number.isInteger(n) || n < 0) { go.disabled = false; return out.append(say(`“${f.i.item}” için en düşük fiyatı TL olarak tam sayı yaz.`, "err")); }
          if (n > f.i.price_try) { go.disabled = false; return out.append(say(`“${f.i.item}” için en düşük fiyat liste fiyatından (${f.i.price_try} TL) yüksek olamaz.`, "err")); }
          floors.push({ listing_id: f.i.listing_id, item: f.i.item, min_try: n });
        }
        try { await api("PUT", "/v1/org/agent", { name: name.value.trim(), skills, active: on.checked, floors }); reload(); }
        catch (e) { go.disabled = false; out.append(say(e.message, "err")); }
      } });
      host.replaceChildren(
        el("p", { class: "small", text: "Vekilin adı" }), name,
        el("p", { class: "small", text: "Ne yapabilsin?" }), ...boxes.map((b) => b.row), floorBox,
        el("label", { class: "check small" }, [on, document.createTextNode(" Vekil açık (kapatınca taslak yazmaz, gelenleri toplamaz)")]),
        el("p", { class: "muted small", text: "Vekil müşteriye kendisi yazmaz, randevu ya da siparişi kendisi onaylamaz; bunları her seferinde sen yaparsın. Para, hukuk ya da sağlık geçen kayıtlarda içerik yazmaz, sana bırakır; pazarlıkta yalnız senin koyduğun sınır içinde teklif yazar. Sayfada cevap işini açarsan ziyaretçiye yalnız sayfanda yazılı bilgiyi söyler (yapay zekâ olduğu görünür). Her değişiklik yetki geçmişine yazılır." }),
        el("div", { class: "actions" }, [go]), out);
    };

    const itemCard = (it) => {
      const out = el("div", {});
      const head = el("div", { class: "org-row" }, [el("div", {}, [
        el("span", { class: "tag", text: it.kind_label }),
        el("b", { text: " " + (it.summary || it.page || "") }),
        el("span", { class: "muted small", text: [it.who && it.kind !== "interest" ? it.who : null, it.page,
          AGENT_TIME.format(new Date(it.at))].filter(Boolean).map((x) => " · " + x).join("") })])]);
      const parts = [head];
      if (it.note) parts.push(el("p", { class: "small agent-note", text: "“" + it.note + "”" }));
      if (it.risk && it.risk.key === "bargain") parts.push(el("p", { class: "small agent-risk", text: "Pazarlık istiyor. Bu kalem için en düşük fiyat koymadığın (ya da vekile pazarlık yetkisi vermediğin) için fiyat söylemez; cevabı sen ver." }));
      else if (it.risk) parts.push(el("p", { class: "small agent-risk", text: `Hassas konu: ${it.risk.label}. Vekil bu konuda bir şey söylemez; asıl cevabı sen ver.` }));
      else if (it.suggest) parts.push(el("p", { class: "small agent-suggest" }, [el("b", { text: "Vekil: " }),
        document.createTextNode(it.suggest.label + (it.suggest.reason ? ". " + it.suggest.reason : ""))]));
      if (it.bargain) {
        const b = it.bargain;
        parts.push(el("ul", { class: "summary agent-bargain" }, [
          ["Liste fiyatı", `${b.list} TL`], ["En düşük fiyatın", `${b.floor} TL`],
          ["Müşterinin dediği", b.asked != null ? `${b.asked} TL` : "fiyat söylemedi"],
          ["Vekilin teklifi", `${b.offer} TL` + ({ accept: " (kabul)", counter: " (karşı teklif)", hold: " (indirim yok)" }[b.kind] || "")],
        ].map(([k, x]) => el("li", {}, [el("span", { class: "k", text: k }), el("span", { class: "v", text: x })]))));
      }
      const draftText = it.texts.reply || it.texts.approve || "";
      const ta = el("textarea", { rows: 4, maxlength: 600, "aria-label": "Mesaj taslağı" });
      ta.value = it.texts.reply || "";
      const by = it.by === "model" ? "Vekilin taslağı (yapay zekâyla yazıldı, sayılar sayfandan)" : "Vekilin taslağı";
      if (it.kind === "interest") {
        const send = el("button", { type: "button", class: "btn primary", text: it.talk ? "Gönder" : "WhatsApp'tan gönder" });
        send.onclick = async () => {
          out.replaceChildren();
          if (!ta.value.trim()) return out.append(say("Mesajı yaz.", "err"));
          if (await viaWhatsApp(() => use(it, "send", ta.value.trim()), out, send, it.talk)) reload();
        };
        const close = el("button", { type: "button", class: "chip esc", text: "Cevap gerekmez, kapat" });
        close.onclick = async () => {
          close.disabled = true;
          try { await use(it, "dismiss"); reload(); } catch (e) { close.disabled = false; out.replaceChildren(say(e.message, "err")); }
        };
        if (!draftText) ta.placeholder = "Cevabını yaz";
        parts.push(el("p", { class: "muted small", text: draftText ? by : "Cevap" }), ta,
          el("div", { class: "actions" }, [send, close]));
      } else {
        const decide = (action) => {
          const b = el("button", { type: "button", class: action === "approve" ? "btn primary" : "btn",
            text: action === "approve" ? "Onayla" : "Reddet" });
          b.onclick = async () => {
            out.replaceChildren();
            b.disabled = true;
            let r;
            try { r = await use(it, action); } catch (e) { b.disabled = false; out.append(say(e.message, "err")); return; }
            // Karar verildi; müşteriye haber vermek ayrı ve isteğe bağlı bir dokunuş.
            if (!r.wa_url && !r.talk) { reload(); return; }
            const msg = el("textarea", { rows: 3, maxlength: 600, "aria-label": "Müşteriye mesaj" });
            msg.value = r.text || "";
            const tell = el("button", { type: "button", class: "btn primary", text: r.talk ? "Mesajı gönder" : "WhatsApp'tan haber ver" });
            tell.onclick = async () => { if (await viaWhatsApp(() => use(it, "send", msg.value.trim()), out, tell, r.talk)) reload(); };
            const skip = el("button", { type: "button", class: "chip esc", text: "Haber vermeden geç", onclick: reload });
            card.replaceChildren(head, el("p", { class: "small", text: action === "approve" ? "Onaylandı." : "Reddedildi." }),
              el("p", { class: "muted small", text: "Müşteriye haber ver (taslağı vekil yazdı, istersen değiştir):" }), msg,
              el("div", { class: "actions" }, [tell, skip]), out);
          };
          return b;
        };
        if (draftText) parts.push(el("p", { class: "muted small", text: "Onaylarsan müşteriye gidecek taslak: “" + draftText + "”" }));
        parts.push(el("div", { class: "actions" }, [decide("approve"), decide("decline")]));
      }
      const card = el("div", { class: "org-branch agent-item" }, [...parts, out]);
      return card;
    };

    (async () => {
      let v;
      try { v = await api("GET", "/v1/org/agent"); } catch (e) { box.replaceChildren(say(e.message, "err")); return; }
      const setBox = el("div", { class: "org-new", hidden: true });
      if (!v.agent) {
        const parts = [el("p", { class: "small", text: "AI vekili" }),
          el("p", { class: "muted small", text: "Kurumun kendi yapay zekâ vekili: mesaj bırakanları, onay bekleyen randevu ve siparişleri toplar, ne yapılacağını önerir ve sayfandaki bilgiden cevap taslağı yazar. Müşteriye gönderen ve onaylayan her zaman sizsiniz." })];
        if (v.manage) { parts.push(setBox); setBox.hidden = false; settings(v, setBox); }
        box.replaceChildren(...parts);
        return;
      }
      const ag = v.agent;
      const head = el("div", { class: "org-row" }, [el("div", {}, [el("b", { text: ag.name }),
        el("span", { class: "tag" + (ag.active ? " shared" : ""), text: ag.active ? "Yapay zekâ vekili · açık" : "Yapay zekâ vekili · kapalı" })]),
        v.manage ? el("button", { type: "button", class: "chip", text: "Yetki", onclick: () => {
          setBox.hidden = !setBox.hidden; if (!setBox.hidden) settings(v, setBox); } }) : null].filter(Boolean));
      const listBox = el("div", {}, [el("p", { class: "muted small", text: "Gelenler yükleniyor…" })]);
      const log = (v.log || []).slice(0, 8).map((x) => el("li", { class: "small", text:
        `${AGENT_TIME.format(new Date(x.at))} · ${x.by} · ${x.kind_label}: ${x.action_label}${x.edited ? " (taslağı değiştirerek)" : ""}` }));
      const hist = (v.history || []).map((h) => el("li", { class: "small", text:
        `${AGENT_TIME.format(new Date(h.at))} · ${h.by} · ${h.active ? "açık" : "kapalı"}: ${h.skills.join(", ")}` }));
      const more = el("details", { class: "small" }, [el("summary", { text: "Kim ne yaptı" }),
        log.length ? el("ul", {}, log) : el("p", { class: "muted small", text: "Henüz bir şey yapılmadı." }),
        el("p", { class: "muted small", text: "Yetki geçmişi" }), el("ul", {}, hist)]);
      const pg = v.page ? el("p", { class: "muted small agent-page", text: (v.page.answered + v.page.redirect + v.page.unknown)
        ? `Sayfada son 7 günde ${v.page.answered} soruya cevap verdi` + (v.page.redirect ? `, ${v.page.redirect} kişiyi para, hukuk, sağlık ya da pazarlık için mesaj bırakmaya yönlendirdi` : "")
          + (v.page.unknown ? `, ${v.page.unknown} sorunun cevabı sayfada yoktu` : "") + "."
        : "Sayfanda ziyaretçilerin sorularını cevaplıyor; henüz soru gelmedi." }) : null;
      box.replaceChildren(...[el("p", { class: "small", text: "AI vekili" }), head, pg, setBox, listBox, more].filter(Boolean));
      let inb;
      try { inb = await api("GET", "/v1/org/agent/inbox"); } catch (e) { listBox.replaceChildren(say(e.message, "err")); return; }
      const items = inb.items || [];
      listBox.replaceChildren(...(items.length ? [el("p", { class: "small", text: `Gelenler (${items.length})` }), ...items.map(itemCard)]
        : [el("p", { class: "muted small", text: ag.active ? "Bekleyen bir şey yok. Mesaj bırakan, randevu ya da sipariş isteyen olunca burada vekilin önerisiyle görünür." : "Vekil kapalı." })]));
    })();
    return box;
  }

  /* Bayiler ve markalar (044): marka bayi davet eder, katalog açar; bayi izin verir, kataloğu görür */
  function orgLinks(manage) {
    const box = el("div", { class: "org-branches" }, [el("p", { class: "muted small", text: "Bayiler yükleniyor…" })]);
    const reload = () => box.replaceWith(orgLinks(manage));
    const endBtn = (l, text) => {
      const c = el("button", { type: "button", class: "chip esc", text });
      c.onclick = async () => {
        if (c.dataset.sure !== "1") { c.dataset.sure = "1"; c.textContent = "Eminim"; return; }
        c.disabled = true;
        try { await api("DELETE", "/v1/org/links/" + encodeURIComponent(l.id)); reload(); }
        catch (e) { c.disabled = false; c.after(say(e.message, "err")); }
      };
      return c;
    };
    (async () => {
      let v;
      try { v = await api("GET", "/v1/org/links"); } catch (e) { box.replaceChildren(say(e.message, "err")); return; }
      const parts = [];
      // Marka tarafı
      const dealers = (v.dealers || []).map((d) => {
        const facts = d.status === "invited" ? [`davet açık (${(d.invite_expires || "").slice(0, 10)} tarihine kadar)`]
          : [d.place, d.sales_30d ? `son 30 gün ${d.sales_30d.orders} sipariş, ${d.sales_30d.fulfilled} teslim` : "satış özeti kapalı"].filter(Boolean);
        return el("div", { class: "org-row" }, [
          el("div", {}, [el("b", { text: d.name || d.label }), el("span", { class: "muted small", text: " · " + [d.name ? d.label : null, ...facts].filter(Boolean).join(" · ") })]),
          manage ? endBtn(d, d.status === "invited" ? "Daveti geri al" : "Bağı bitir") : null].filter(Boolean));
      });
      const inviteBox = el("div", { class: "org-new", hidden: true });
      const invite = manage ? el("button", { type: "button", class: "chip", text: "+ Bayi davet et", onclick: () => {
        inviteBox.hidden = !inviteBox.hidden;
        if (inviteBox.hidden) return;
        const label = el("input", { type: "text", maxlength: "40", placeholder: "Not (ör. Samsun bayisi)" });
        const out = el("div", {});
        const go = el("button", { type: "button", class: "btn primary", text: "Davet bağlantısı oluştur", onclick: async () => {
          out.replaceChildren();
          if (!label.value.trim()) return out.append(say("Kısa bir not yaz.", "err"));
          go.disabled = true;
          try {
            const r = await api("POST", "/v1/org/dealers", { label: label.value.trim() });
            out.append(el("p", { class: "small", text: "Bu bağlantıyı bayine gönder (14 gün geçerli, tek kullanımlık):" }), el("code", { text: r.url }));
          } catch (e) { go.disabled = false; out.append(say(e.message, "err")); }
        } });
        inviteBox.replaceChildren(label, el("div", { class: "actions" }, [go]), out);
      } }) : null;
      const cat = v.catalog || {};
      const catBox = manage && (cat.pages || []).length ? el("div", {}, [
        el("p", { class: "muted small", text: "Bayilere açık katalog (ürünler ve senin önerdiğin fiyatlar):" }),
        pickChips([...cat.pages.map((p) => ({ key: p.id, label: p.title })), { key: null, label: "Kapalı" }], async (o) => {
          try { await api("PUT", "/v1/org/dealer-catalog", { listing_id: o.key }); reload(); }
          catch (e) { catBox.append(say(e.message, "err")); }
        }).node]) : null;
      if (catBox) catBox.querySelectorAll(".chip").forEach((c, i) => {
        const p = cat.pages[i];
        if ((p && p.id === cat.listing_id) || (!p && !cat.listing_id)) c.classList.add("on");
      });
      if (dealers.length || manage) parts.push(el("p", { class: "small", text: "Bayilerim" }),
        ...(dealers.length ? dealers : (v.brands || []).length ? [] : [el("p", { class: "muted small", text: "Ürününü ya da hizmetini başka işletmeler de satıyorsa onları bayi olarak davet et. Bayinin verisi bayide kalır; satış özetini yalnız bayi izin verirse görürsün." })]),
        ...(invite ? [el("div", { class: "rbtns-row" }, [invite]), inviteBox] : []), ...(catBox ? [catBox] : []));
      // Bayi tarafı
      const brands = (v.brands || []).map((b) => {
        const catView = el("div", { hidden: true });
        const share = manage ? el("button", { type: "button", class: "chip" + (b.share_sales ? " on" : ""),
          text: b.share_sales ? "Satış özeti açık" : "Satış özeti kapalı",
          title: "Markanın son 30 günün sipariş sayısını görmesine izin ver", onclick: async () => {
            share.disabled = true;
            try { await api("POST", `/v1/org/links/${encodeURIComponent(b.id)}/share`, { sales: !b.share_sales }); reload(); }
            catch (e) { share.disabled = false; share.after(say(e.message, "err")); }
          } }) : null;
        const look = el("button", { type: "button", class: "chip", text: "Kataloğu", onclick: async () => {
          catView.hidden = !catView.hidden;
          if (catView.hidden) return;
          catView.replaceChildren(el("p", { class: "muted small", text: "Yükleniyor…" }));
          try {
            const c = await api("GET", `/v1/org/links/${encodeURIComponent(b.id)}/catalog`);
            catView.replaceChildren(...(c.items.length ? [el("ul", { class: "summary" }, c.items.map((i) => el("li", {}, [
              el("span", { class: "k", text: i.name + (i.unit ? ` (${i.unit})` : "") }),
              el("span", { class: "v", text: i.price_try != null ? `${i.price_try} TL` : "—" })])))] : []),
              el("p", { class: "muted small", text: c.note }));
          } catch (e) { catView.replaceChildren(say(e.message, "err")); }
        } });
        return el("div", {}, [el("div", { class: "org-row" }, [
          el("div", {}, [el("b", { text: b.name }), el("span", { class: "muted small", text: ` · yetkili bayisisin${b.since ? " · " + b.since.slice(0, 10) + "'den beri" : ""}` })]),
          el("div", { class: "rbtns-row" }, [look, share, manage ? endBtn(b, "Bağı bitir") : null].filter(Boolean))]), catView]);
      });
      if (brands.length) parts.push(el("p", { class: "small", text: "Bayisi olduğum markalar" }), ...brands);
      box.replaceChildren(...parts);
    })();
    return box;
  }

  /* Şubeler (043): kurum içinde adlı yerler; sayfalar şubelere bağlanır (ekip, stok, defter sayfanındır) */
  function orgBranches(manage) {
    const box = el("div", { class: "org-branches" }, [el("p", { class: "muted small", text: "Şubeler yükleniyor…" })]);
    const reload = () => box.replaceWith(orgBranches(manage));
    (async () => {
      let v;
      try { v = await api("GET", "/v1/org/branches"); } catch (e) { box.replaceChildren(say(e.message, "err")); return; }
      const list = v.branches || [];
      const pageRow = (p, cur) => {
        const facts = [p.live ? null : "yayında değil", p.bookings_pending ? `${p.bookings_pending} randevu bekliyor` : null,
          p.orders_pending ? `${p.orders_pending} sipariş bekliyor` : null, p.team ? `ekip ${p.team}` : null].filter(Boolean);
        const moveBox = el("div", { hidden: true });
        const move = manage && list.length ? el("button", { type: "button", class: "chip",
          text: cur ? "Şubesini değiştir" : "Şubeye bağla", onclick: () => {
            moveBox.hidden = !moveBox.hidden;
            if (moveBox.hidden) return;
            const opts = [...list.filter((b) => b.id !== cur).map((b) => ({ key: b.id, label: b.name })),
              ...(cur ? [{ key: null, label: "Şubesiz" }] : [])];
            moveBox.replaceChildren(pickChips(opts, async (o) => {
              try { await api("POST", `/v1/org/pages/${encodeURIComponent(p.id)}/branch`, { branch_id: o.key }); reload(); }
              catch (e) { moveBox.append(say(e.message, "err")); }
            }).node);
          } }) : null;
        return el("div", {}, [el("div", { class: "org-row" }, [
          el("div", {}, [el("a", { href: "/is/" + p.id, text: p.title || "Sayfa" }),
            facts.length ? el("span", { class: "muted small", text: " · " + facts.join(" · ") }) : null].filter(Boolean)),
          move].filter(Boolean)), moveBox]);
      };
      const form = (b, host) => {
        const f = (ph, val, max) => el("input", { type: "text", maxlength: String(max || 60), placeholder: ph, value: val || "" });
        const name = f("Şubenin adı (ör. Atakum)", b && b.name), city = f("İl", b && b.place.city),
          district = f("İlçe", b && b.place.district), hood = f("Mahalle (isteğe bağlı)", b && b.place.neighborhood);
        const out = el("div", {});
        const go = el("button", { type: "button", class: "btn primary", text: b ? "Kaydet" : "Şubeyi aç", onclick: async () => {
          out.replaceChildren();
          if (name.value.trim().length < 2) return out.append(say("Şubenin adını yaz.", "err"));
          go.disabled = true;
          const body = { name: name.value.trim(), city: city.value.trim(), district: district.value.trim(), neighborhood: hood.value.trim() };
          try { await api(b ? "PUT" : "POST", "/v1/org/branches" + (b ? "/" + encodeURIComponent(b.id) : ""), body); reload(); }
          catch (e) { go.disabled = false; out.append(say(e.message, "err")); }
        } });
        host.replaceChildren(name, el("div", { class: "org-place" }, [city, district, hood]), el("div", { class: "actions" }, [go]), out);
      };
      const rows = list.map((b) => {
        const edit = el("div", { class: "org-new", hidden: true });
        const btns = manage ? [
          el("button", { type: "button", class: "chip", text: "Düzenle", onclick: () => { edit.hidden = !edit.hidden; if (!edit.hidden) form(b, edit); } }),
          (() => {
            const c = el("button", { type: "button", class: "chip esc", text: "Kapat" });
            c.onclick = async () => {
              if (c.dataset.sure !== "1") { c.dataset.sure = "1"; c.textContent = "Eminim, kapat"; return; }
              c.disabled = true;
              try { await api("DELETE", "/v1/org/branches/" + encodeURIComponent(b.id)); reload(); }
              catch (e) { c.disabled = false; c.after(say(e.message, "err")); }
            };
            return c;
          })()] : [];
        return el("div", { class: "org-branch" }, [
          el("div", { class: "org-row" }, [el("div", {}, [el("b", { text: b.name + " şubesi" }),
            b.where ? el("span", { class: "muted small", text: " · " + b.where }) : null].filter(Boolean)),
            el("div", { class: "rbtns-row" }, btns)]),
          edit,
          ...(b.pages.length ? b.pages.map((p) => pageRow(p, b.id)) : [el("p", { class: "muted small", text: "Bu şubeye bağlı sayfa yok." })])]);
      });
      const loose = (v.unassigned || []).map((p) => pageRow(p, null));
      const newBox = el("div", { class: "org-new", hidden: true });
      const open = manage ? el("button", { type: "button", class: "chip", text: "+ Şube aç",
        onclick: () => { newBox.hidden = !newBox.hidden; if (!newBox.hidden) form(null, newBox); } }) : null;
      box.replaceChildren(el("p", { class: "small", text: "Şubeler" }),
        ...(rows.length ? rows : [el("p", { class: "muted small", text: "Birden çok yerde hizmet veriyorsan her yer için bir şube aç ve sayfasını bağla. Şubenin ekibi, stoğu ve defteri o sayfanınkidir." })]),
        ...(loose.length ? [el("p", { class: "muted small", text: list.length ? "Şubesiz sayfalar" : "Sayfalar" }), ...loose] : []),
        ...(open ? [el("div", { class: "rbtns-row" }, [open]), newBox] : []));
    })();
    return box;
  }

  function orgMembers() {
    const box = el("div", { class: "org-members" }, [el("p", { class: "muted small", text: "Üyeler yükleniyor…" })]);
    (async () => {
      let v;
      try { v = await api("GET", "/v1/org"); } catch (e) { box.replaceChildren(say(e.message, "err")); return; }
      const rows = (v.members || []).map((m) => {
        const rm = m.can_revoke ? el("button", { type: "button", class: "chip esc", text: m.status === "invited" ? "Daveti geri al" : "Çıkar" }) : null;
        if (rm) rm.onclick = async () => {
          if (rm.dataset.sure !== "1") { rm.dataset.sure = "1"; rm.textContent = "Eminim"; return; }
          rm.disabled = true;
          try { await api("DELETE", `/v1/org/members/${encodeURIComponent(m.id)}`); box.replaceWith(orgMembers()); }
          catch (e) { rm.disabled = false; rm.after(say(e.message, "err")); }
        };
        return el("div", { class: "org-row" }, [
          el("div", {}, [el("b", { text: m.label + (m.me ? " (sen)" : "") }),
            el("span", { class: "muted small", text: ` · ${m.role_label || m.role}` + (m.name && m.name !== m.label ? ` · ${m.name}` : "")
              + (m.status === "invited" ? " · davet gönderildi" : "") + (m.access_until ? ` · ${m.access_until.slice(0, 10)} tarihine kadar` : "") })]),
          rm].filter(Boolean));
      });
      const roles = v.roles || [];
      const label = el("input", { type: "text", maxlength: "40", placeholder: "Kim? (adı ya da görevi)" });
      const help = el("p", { class: "muted small" });
      const daysBox = el("div", {});
      let days = null;
      const rolePick = pickChips(roles, (r) => {
        help.textContent = r.help || ""; days = null;
        daysBox.replaceChildren(...(Array.isArray(r.days) && r.days.length
          ? [el("p", { class: "small", text: "Erişim süresi:" }), pickChips(r.days.map((d) => ({ key: d, label: `${d} gün` })), (d) => { days = d.key; }).node]
          : []));
      });
      const out = el("div", {});
      const send = el("button", { type: "button", class: "btn primary", text: "Davet bağlantısı oluştur", onclick: async () => {
        out.replaceChildren();
        if (!rolePick.get()) return out.append(say("Bir rol seç.", "err"));
        if (!label.value.trim()) return out.append(say("Kimi davet ettiğini yaz.", "err"));
        send.disabled = true;
        try {
          const x = await api("POST", "/v1/org/members", { role: rolePick.get().key, label: label.value.trim(), ...(days ? { access_days: days } : {}) });
          const copy = el("button", { type: "button", class: "btn", text: "Bağlantıyı kopyala", onclick: async () => {
            try { await navigator.clipboard.writeText(x.url); copy.textContent = "Kopyalandı"; } catch (_) { copy.textContent = x.url; } } });
          out.append(el("div", { class: "card group hot" }, [
            el("b", { text: `${label.value.trim()} için davet hazır` }),
            el("span", { class: "small", text: `Bağlantı ${x.expires_days} gün geçerli ve tek kişilik. Kendin gönder; açan kişi numarasını doğrulayıp katılır.` }),
            el("div", { class: "actions" }, [el("a", { class: "btn wa", target: "_blank", rel: "noopener noreferrer",
              href: "https://wa.me/?text=" + encodeURIComponent("Kurumumuza katıl: " + x.url), text: "WhatsApp'ta gönder" }), copy])]));
          send.disabled = false; label.value = "";
        } catch (e) { send.disabled = false; out.append(say(e.message, "err")); }
      } });
      box.replaceChildren(el("h3", { text: "Üyeler" }), ...rows,
        roles.length ? el("details", { class: "org-invite" }, [el("summary", { text: "Kişi davet et" }),
          el("p", { class: "small", text: "Rolü:" }), rolePick.node, help, daysBox, label, el("div", { class: "actions" }, [send]), out]) : null);
    })();
    return box;
  }

  /* Kurum daveti: hangi kurum, hangi rol → Katıl (numara doğrulaması gerekir) */
  async function openOrgInvite(token) {
    const box = el("div", { class: "card" });
    $("panel").replaceChildren(box);
    let x;
    try { x = await api("POST", "/v1/orgs/invites/peek", { token }); }
    catch (e) { box.append(el("h3", { text: "Davet" }), say(e.message, "err")); return; }
    const join = el("button", { type: "button", class: "btn primary", text: "Katıl", onclick: async () => {
      join.disabled = true;
      try { await api("POST", "/v1/orgs/invites/accept", { token }); go("/panelim"); }
      catch (e) { join.disabled = false; box.append(say(e.message, "err")); }
    } });
    box.append(el("h3", { text: `${x.org} seni çağırıyor` }),
      el("p", { class: "small", text: `${x.type_label || "Kurum"} · ${x.label} · ${x.role_label}. ${x.help || ""}` }),
      el("p", { class: "muted small", text: "Katılınca kurum Panelim › Kurumlarım'da görünür. İstediğin an ayrılabilirsin." }),
      el("div", { class: "actions" }, [join, el("a", { class: "btn", href: "/", text: "Vazgeç" })]));
  }

  /* Bayi daveti (044): hangi marka → kendi kurumlarından birini seç → kabul */
  async function openDealerInvite(token) {
    const box = el("div", { class: "card" });
    $("panel").replaceChildren(box);
    let x;
    try { x = await api("POST", "/v1/orgs/dealer-invites/peek", { token }); }
    catch (e) { box.append(el("h3", { text: "Bayi daveti" }), say(e.message, "err")); return; }
    box.append(el("h3", { text: `${x.brand} seni bayisi olmaya çağırıyor` }),
      el("p", { class: "small", text: `${x.type_label || "Kurum"} · ${x.label}` }),
      el("p", { class: "muted small", text: "Bayi olunca müşterilerin, siparişlerin ve defterin sende kalır; marka yalnız senin izin verdiğini görür. Sayfanda “yetkili bayisi” yazar. Bağı istediğin an bitirebilirsin." }));
    if (!(x.orgs || []).length) {
      box.append(say("Bayi olmak için önce Panelim › Kurumlarım'dan kendi işletmeni kur.", "err"),
        el("div", { class: "actions" }, [el("a", { class: "btn primary", href: "/panelim", text: "Panelim" })]));
      return;
    }
    const out = el("div", {});
    let org = x.orgs.length === 1 ? x.orgs[0] : null;
    const join = el("button", { type: "button", class: "btn primary", text: "Bayi ol", onclick: async () => {
      out.replaceChildren();
      if (!org) return out.append(say("Hangi kurumunla bayi olacağını seç.", "err"));
      join.disabled = true;
      try { await api("POST", "/v1/orgs/dealer-invites/accept", { token, org_id: org.id }); await orgAct(org.id); }
      catch (e) { join.disabled = false; out.append(say(e.message, "err")); }
    } });
    if (x.orgs.length > 1) box.append(el("p", { class: "small", text: "Hangi kurumunla?" }),
      pickChips(x.orgs.map((o) => ({ ...o, label: o.name })), (o) => { org = o; }).node);
    else box.append(el("p", { class: "small", text: `Kurumun: ${org.name}` }));
    box.append(el("div", { class: "actions" }, [join, el("a", { class: "btn", href: "/", text: "Vazgeç" })]), out);
  }

  /* Davet bağlantısı: hangi işletme, hangi rol → Katıl (numara doğrulaması gerekir) */
  async function openInvite(token) {
    const box = el("div", { class: "card" });
    $("panel").replaceChildren(box);
    let x;
    try { x = await api("POST", "/v1/invites/peek", { token }); }
    catch (e) { box.append(el("h3", { text: "Davet" }), say(e.message, "err")); return; }
    const join = el("button", { type: "button", class: "btn primary", text: "Ekibe katıl", onclick: async () => {
      join.disabled = true;
      try { const r = await api("POST", "/v1/invites/accept", { token }); go("/ekip/" + r.member_id); }
      catch (e) { join.disabled = false; box.append(say(e.message, "err")); }
    } });
    box.append(el("h3", { text: `${x.business} seni ekibine çağırıyor` }),
      el("p", { class: "small", text: `${x.label} · ${x.role_label}. ${x.help}` }),
      el("p", { class: "muted small", text: "Katılınca işletme yalnız verdiği izinlerle sana iş gösterir. İstediğin an ayrılabilirsin." }),
      el("div", { class: "actions" }, [join, el("a", { class: "btn", href: "/", text: "Vazgeç" })]));
  }

  /* ---------- Kredim: kapalı devre hizmet kredisi (yalnız platform hizmetlerinde; aktarılmaz, nakde çevrilmez) ----------
     Kredi yalnız ödeme kuruluşunun imzalı bildirimiyle yazılır: ödeme formundan dönüş hiçbir şey yazmaz, durumu okur. */
  async function openCredit() {
    const job = new URLSearchParams(location.search).get("is");
    if (job && /^[0-9a-fA-F-]{36}$/.test(job)) return openFee(job);
    let v;
    const want = new URLSearchParams(location.search).get("paket");     // yalnız bağlantıyla satılan paket ancak böyle gelir (091)
    try { v = await api("GET", "/v1/credit" + (want && /^\d{1,8}$/.test(want) ? "?paket=" + want : "")); }
    catch (e) { $("panel").replaceChildren(el("div", { class: "card" }, [say(e.message, "err")])); return; }
    const oid = new URLSearchParams(location.search).get("odeme"), askId = new URLSearchParams(location.search).get("istek");
    const note = creditReturn(oid, () => openCredit());      // ödeme sayfasından dönüş
    if (note && oid === "dogrulanamadi") history.replaceState(null, "", "/kredim");
    $("panel").replaceChildren(...[el("div", { class: "phead" }, [el("h1", { text: "Kredim" }), el("span", { class: "tag", text: v.available })]), note,
      creditView(v, { open: want ? "topup" : null, want, askId, jump: true, again: () => openCredit() }),
      el("p", { class: "muted small" }, [CREDIT_ABOUT, " ", el("a", { href: "/fiyatlar", text: "Paketler ve fiyatlar" }), " · ",
        el("a", { href: "/teslimat-iade-ve-iptal", text: "Teslimat, iade ve iptal" }), " · ",
        el("a", { href: "/mesafeli-satis-sozlesmesi", text: "Mesafeli satış sözleşmesi" })])].filter(Boolean));
  }
  const CREDIT_ABOUT = "Hizmet kredisi yalnız platformun kendi hizmetlerinde (ilan, sponsorlu yer, sonuç başına tanıtım) kullanılır. 1 kredi = 1 TL, KDV dahil. Başkasına aktarılmaz, nakde çevrilmez. Faturan yüklemede kesilir.";

  // Ödeme kuruluşundan dönüş: durum yalnız bildirimden gelir, burada okunur
  function creditReturn(oid, again) {
    if (oid === "dogrulanamadi") return say("Ödeme sonucu henüz doğrulanamadı. Ödeme alındıysa kredin birkaç dakika içinde kendiliğinden yüklenir; alınmadıysa kartından para çekilmez.", "sys");
    if (!oid || !/^[A-Za-z0-9]{8,64}$/.test(oid)) return null;
    const note = el("div");
    api("GET", "/v1/credit/payments/" + encodeURIComponent(oid)).then((s) => {
      if (s.transfer) return note.replaceChildren(transferBox(oid, s.transfer, again, s.words));
      if (s.intent_id && s.status === "succeeded") return note.replaceChildren(...feePaid(s));
      const txt = s.status === "succeeded" ? `Ödeme alındı, ${s.amount} kredin yüklendi.`
        : s.status === "created" ? "Ödeme kuruluşunun onayı bekleniyor. Onay gelince kredin kendiliğinden yüklenir."
        : s.status === "review" ? "Ödemen inceleniyor. Sonuçlanınca kredin yüklenir ya da ödemen iade edilir."
        : "Ödeme tamamlanmadı; kartından para çekilmedi.";
      note.replaceChildren(say(txt, s.status === "failed" || s.status === "expired" ? "err" : "sys"),
        s.status === "created" ? el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: "Durumu yenile", onclick: again })]) : "");
      if (s.status !== "created" && location.pathname === "/kredim") history.replaceState(null, "", "/kredim");
    }).catch(() => api("GET", "/v1/deals/" + encodeURIComponent(oid), null, true).then((s) => note.replaceChildren(   // kredi değil, satın alma ödemesi
      say(s.status === "paid" ? "Ödemen alındı, siparişin kesinleşti." : `Ödemenin durumu: ${s.status_label.toLocaleLowerCase("tr")}.`, "sys"),
      el("div", { class: "actions" }, [el("a", { class: "btn", href: "/panelim", text: "Siparişlerim" })])))).catch(() => {});
    return note;
  }

  /* Kredinin konuşan hâli: önce bakiye, sonra "ne yapalım?"; dokunulan ya da yazılan bölüm yerinde açılır, gerisi durmaz.
     Kredim ekranında ve sohbette aynısıdır. o: {open: açık gelecek bölüm, want: istenen paket (kuruş), askId, jump, again} */
  function creditView(v, o) {
    const again = o.again;
    const top = [section("Bakiye", [
      el("div", { class: "lv" }, [el("b", { text: "Kullanılabilir: " + v.available }),
        v.held_kurus ? el("span", { class: "muted small", text: v.held + " sonuca bağlı ayrıldı (sonuç doğrulanmazsa geri döner)" }) : null].filter(Boolean)),
      ...v.holds.map((h) => el("div", { class: "lv" }, [el("b", { text: `${h.label} · ${h.amount}` }),
        el("span", { class: "muted small", text: "Ayrıldı · en geç " + h.until + " kapanır" })]))])];
    if (v.rights.length) top.push(section("Paket haklarım", [
      el("p", { class: "muted small", text: "Yayınlarken ya da öne çıkarırken kendiliğinden kullanılır; hakkın varken kredin düşmez." }),
      ...v.rights.map((x) => el("div", { class: "lv" }, [el("b", { text: x.text }),
        el("span", { class: "muted small", text: [x.package, `toplam ${x.total}`, x.until ? "son kullanım " + x.until : "süresiz"].filter(Boolean).join(" · ") })]))]));
    if (v.gift && v.gift.given) {
      const out = el("div");
      const off = el("button", { type: "button", class: "chip", text: "İznimi geri al", onclick: async () => {
        off.disabled = true;
        try { await api("DELETE", "/v1/credit/gift"); again(); }
        catch (e) { off.disabled = false; out.replaceChildren(say(e.message, "err")); }
      } });
      top.push(section("Hediye gönderimi", [el("p", { class: "muted small", text: `İznin ${v.gift.given} tarihinde alındı; adın, telefonun ve adresin yalnız hediye göndermek için şifreli saklanıyor. Geri alırsan silinir.` }),
        el("div", { class: "chips" }, [off]), out]));
    }
    if ((v.requests || []).length || (o.askId && /^[0-9a-fA-F-]{36}$/.test(o.askId))) top.push(creditRequests(v, o.askId, again));
    const openTransfer = (ref) => {
      const slot = el("div");
      const b = el("button", { type: "button", class: "chip", text: "Havale bilgilerini aç", onclick: async () => {
        b.disabled = true;
        try { const s = await api("GET", "/v1/credit/payments/" + encodeURIComponent(ref)); if (!s.transfer) return again(); slot.replaceChildren(transferBox(ref, s.transfer, again, s.words)); b.hidden = true; }
        catch (e) { slot.replaceChildren(say(e.message, "err")); }
        b.disabled = false;
      } });
      return [el("div", { class: "chips" }, [b]), slot];
    };
    const none = (t) => el("p", { class: "muted small", text: t });
    const mp = v.prices.filter((p) => p.mandate);
    const kinds = [
      ["topup", "Kredi yükle", () => (v.topup_open ? creditTopup(v, o) : section("Kredi yükle", [none("Kredi yükleme henüz açık değil.")]))],
      ["moves", "Neye harcandı?", () => section("Hareketler", v.statement.length ? v.statement.map((s) => el("div", { class: "lv" }, [
        el("b", { text: `${s.kind_label} · ${s.amount}` }),
        el("span", { class: "muted small", text: [s.on, s.label, s.reason].filter(Boolean).join(" · ") })])) : [none("Henüz hareket yok.")])],
      ["payments", "Faturalarım", () => section("Ödemelerim ve faturalarım", v.payments.length ? v.payments.map((p) => el("div", { class: "lv" }, [
        el("b", { text: `${p.label ? p.label + " · " : ""}${p.amount} · ${p.status_label}` }),
        el("span", { class: "muted small", text: [p.on, p.invoice, p.invoice_no, p.refunded ? p.refunded + (p.by_transfer ? " hesabına iade edildi" : " karta iade edildi") : null].filter(Boolean).join(" · ") }),
        ...(p.transfer ? openTransfer(p.transfer) : []),
        p.invoice_url ? el("a", { class: "small", href: p.invoice_url, target: "_blank", rel: "noopener", text: "Faturayı aç" }) : null].filter(Boolean)))
        : [none("Henüz ödemen yok. Kredi yükleyince faturan e-postana gelir ve burada durur.")])],
      ["lots", "Yüklemelerim ve iade", () => section("Yüklemelerim", v.lots.length ? v.lots.map((l) => creditLot(l, again)) : [none("Henüz kredi yüklemedin, iade edilecek bir şey yok.")])],
      v.prices.length ? ["prices", "Ne kaça?", () => section("Fiyatlar", v.prices.map((p) => el("div", { class: "lv" }, [
        el("b", { text: `${p.label} · ${p.rule_text}` }), p.description ? el("span", { class: "muted small", text: p.description }) : null].filter(Boolean))))] : null,
      mp.length ? ["mandates", "Sormadan alınabilecekler", () => section("Sormadan alınabilecekler", [
        none("Bazı ücretler yalnız sonuç doğrulanınca alınır (ör. reklamdan gelen müşteriyle iş gerçekleşince). Her seferinde sormamak için bir kez onay verirsin; aylık üst sınırı sen koyarsın, istediğin an kaldırırsın. Fiyat kuralı değişirse onay geçersiz olur, yeniden sorulur."),
        ...mp.map((p) => creditMandate(p, v.mandates.find((m) => m.price_key === p.key), again))])] : null].filter(Boolean);
    // Açılan bölüm kapatılınca silinmez, gizlenir: yarım kalan ödeme formu geri dönünce yerindedir
    const slot = el("div", { class: "kredi-yer" }), made = {};
    const pick = (key) => {
      for (const b of tabs.children) { b.classList.toggle("on", b.dataset.k === key); b.setAttribute("aria-pressed", String(b.dataset.k === key)); }
      if (key && !made[key]) slot.append(made[key] = kinds.find((k) => k[0] === key)[2]());
      for (const [k, n] of Object.entries(made)) n.hidden = k !== key;
    };
    const tabs = el("div", { class: "chips", role: "group", "aria-label": "Kredinle ne yapalım?" }, kinds.map(([k, label]) => el("button", {
      type: "button", class: "chip", "data-k": k, "aria-pressed": "false", text: label, onclick: (e) => pick(e.currentTarget.classList.contains("on") ? null : k) })));
    const box = el("div", { class: "kredi" }, [...top, el("p", { class: "small", text: "Ne yapalım? Seç ya da yaz." }), tabs, slot]);
    if (o.open && kinds.some((k) => k[0] === o.open)) pick(o.open);
    return box;
  }
  // Sohbetteki kredi: "100 lira yükle", "faturam nerede" denince ilgili bölüm açık gelir. ref: burada ödenen siparişin sonucu
  function creditCard(d) {
    const box = el("div", { class: "kredi-s" }, [working("Kredine bakıyorum…")]);
    const load = async (open, ref) => {
      try {
        const v = await api("GET", "/v1/credit");
        box.replaceChildren(...[creditReturn(ref, () => load(null, ref)), creditView(v, { open, want: d.amount_kurus ? String(d.amount_kurus) : null, again: () => load(open) })].filter(Boolean));
      } catch (e) { box.replaceChildren(say(e.message, "err")); }
    };
    load(d.open || null, d.ref);
    return box;
  }
  BLOCKS_EXTRA.credit = (b) => creditCard(b.data || {});

  /* Mesleki belgem (138): her meslekten kişi belgesini yazar, ekibimiz veren kurumun kaydından ücretsiz kontrol eder. Hangi
     belgenin istendiği sunucudan gelir (katalog ya da vekilin önerisi); bilinmiyorsa kişi kendisi yazar. d: {trade} */
  function licenseCard(d) {
    const box = el("div", { class: "kredi-s belge" }, [working("Belgelerine bakıyorum…")]);
    let v = null;
    const load = async () => { try { v = await api("GET", "/v1/me/licenses"); paint(d.trade && !v.items.some((x) => x.state === "pending" || x.state === "active") ? { trade: d.trade } : null); } catch (e) { box.replaceChildren(say(e.message, "err")); } };
    const drop = async (x, b) => { b.disabled = true; try { v = await api("DELETE", "/v1/me/licenses/" + encodeURIComponent(x.id)); paint(); } catch (e) { b.disabled = false; box.append(say(e.message, "err")); } };
    const item = (x) => el("div", { class: "card group" }, [
      el("span", { class: "rhead" }, [el("b", { text: x.label }), el("span", { class: "tag" + (x.state === "active" ? " shared" : ""), text: x.state_label })]),
      el("span", { class: "muted small", text: [x.trade, x.number, x.issuer, x.until ? "son gün " + x.until : null].filter(Boolean).join(" · ") }),
      x.reason ? el("span", { class: "small", text: "Neden: " + x.reason }) : null,
      x.state === "active" ? el("span", { class: "small", text: "Sayfanda, aramada ve tekliflerinde “Belgesi kontrol edildi” yazıyor." }) : null,
      el("div", { class: "actions" }, [["rejected", "revoked", "over"].includes(x.state) ? el("button", { type: "button", class: "btn primary", text: x.state === "over" ? "Yenisini ekle" : "Düzeltip yeniden gönder", onclick: () => paint(x) }) : null,
        el("button", { type: "button", class: "chip esc", text: x.state === "pending" ? "Vazgeç" : "Kaldır", onclick: (ev) => drop(x, ev.currentTarget) })].filter(Boolean))].filter(Boolean));
    // Onaylı hesaba özel ücretli üyelik: tutarı ve hakları yönetici koyar; satışta paket yoksa hiç görünmez
    const member = (p) => { const slot = el("div");
      return el("div", { class: "card group" }, [el("b", { text: p.label }), p.intro ? el("span", { class: "muted small", text: p.intro }) : null,
        el("ul", { class: "rights small" }, [...(p.rights || []), ...(p.terms || [])].map((t) => el("li", { text: t }))),
        el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: "Üyeliği al", onclick: (ev) => { ev.currentTarget.hidden = true; slot.append(creditCard({ open: "topup", amount_kurus: p.amount_kurus })); } })]), slot].filter(Boolean)); };
    function paint(edit) {
      if (!v.open) return box.replaceChildren(say(v.say, "sys"));
      const add = el("button", { type: "button", class: "btn" + (v.items.length ? "" : " primary"), text: v.items.length ? "Başka belge ekle" : "Belge ekle", onclick: () => paint({}) });
      box.replaceChildren(el("p", { class: "small", text: "Mesleğinin ruhsatını, yetki belgesini, oda kaydını ya da sertifikanı yaz; ekibimiz veren kurumun kaydından ücretsiz kontrol etsin. Onaylanınca müşterin bunu sayfanda görür." }),
        ...v.items.map(item), edit ? form(edit) : el("div", { class: "actions" }, [add]),
        ...(v.packages || []).length ? [section("Onaylı hesabına özel üyelik", [el("p", { class: "muted small", text: "Belge onayı ücretsizdir ve üyelik almasan da durur. Üyelik ek hak verir, aramada sıranı değiştirmez." }), ...v.packages.map(member)])] : []);
    }
    function form(x) {
      const inp = (label, value, more) => el("input", { type: "text", "aria-label": label, value: value || "", ...more });
      const trade = inp("Mesleğin", x.trade, { maxlength: 60, placeholder: "örn: emlakçı, elektrikçi, psikolog" }), label = inp("Belgenin adı", x.label, { maxlength: 80 });
      const no = inp("Belge ya da sicil numarası", x.number, { maxlength: 60 }), by = inp("Belgeyi veren kurum", x.issuer, { maxlength: 100 }), until = el("input", { type: "date", "aria-label": "Belgenin son günü" });
      const ok = el("input", { type: "checkbox" }), msg = el("div", { class: "say" }), note = el("span", { class: "muted small", role: "status" });
      const lab = (t, n) => el("label", { class: "afield" }, [el("span", { class: "small", text: t }), n]);
      let asked = "", mine = !!x.label;
      label.addEventListener("input", () => { mine = true; });
      async function ask() {
        const t = trade.value.trim().replace(/\s+/g, " ");
        if (t.length < 2 || t === asked || mine) return;
        asked = t; note.textContent = "Bu meslekte hangi belge olur, bakıyorum…";
        let h = {};
        try { h = await api("GET", "/v1/me/licenses/hint?trade=" + encodeURIComponent(t)); } catch (_) { /* öneri isteğe bağlı */ }
        if (asked !== t || mine) { if (mine) note.textContent = ""; return; }
        label.value = h.label || ""; if (h.by) by.value = h.by; if (h.hint) no.placeholder = h.hint;
        note.textContent = h.label ? "Bu meslekte genelde bu belge olur. Seninki başkaysa değiştir." : "Belgenin adını sen yaz.";
      }
      trade.addEventListener("change", ask);
      const picks = (v.trades || []).filter((t) => t !== x.trade);
      const chips = picks.length ? el("div", { class: "chips", role: "group", "aria-label": "Sayfalarının mesleği" }, picks.map((t) => el("button", { type: "button", class: "chip", text: t, onclick: () => { trade.value = t; mine = false; ask(); } }))) : null;
      const send = el("button", { type: "button", class: "btn primary", text: "Kontrole gönder", onclick: async () => {
        const val = (n) => n.value.trim().replace(/\s+/g, " ");
        const bad = !val(trade) ? "Mesleğini yaz." : !val(label) ? "Belgenin adını yaz." : !/\d/.test(val(no)) ? "Belgenin üzerindeki numarayı yaz." : !val(by) ? "Belgeyi veren kurumu yaz." : !ok.checked ? "Belgenin adının görünmesini onaylaman gerekiyor." : null;
        msg.replaceChildren(...(bad ? [say(bad, "err")] : []));
        if (bad) return;
        send.disabled = true;
        try { v = await api("POST", "/v1/me/licenses", { trade: val(trade), label: val(label), number: val(no), issuer: val(by), ...(until.value ? { until: until.value } : {}), consent: true }); paint(); box.scrollIntoView({ block: "center" }); }      // kart kısalınca ekrandan kaçmasın
        catch (e) { send.disabled = false; msg.replaceChildren(say(e.message, "err")); }
      } });
      ok.addEventListener("change", () => msg.replaceChildren());
      if (x.trade && !x.label) ask();
      return el("div", { class: "card group" }, [lab("Mesleğin", trade), chips, lab("Belgenin adı", label), note, lab("Belge ya da sicil numarası", no),
        el("span", { class: "muted small", text: "T.C. kimlik numaranı yazma. Numarayı yalnız sen ve kontrol eden ekibimiz görür; yapay zekâya gitmez." }),
        lab("Belgeyi veren kurum", by), lab("Son günü (varsa)", until),
        el("label", { class: "check small" }, [ok, document.createTextNode(" Bilgiler doğru. Onaylanınca belgemin adı ve veren kurum sayfamda ve tekliflerimde görünsün.")]), msg,
        el("div", { class: "actions" }, [send, el("button", { type: "button", class: "btn", text: "Vazgeç", onclick: () => paint() })])].filter(Boolean));
    }
    load();
    return box;
  }
  BLOCKS_EXTRA.license = (b) => licenseCard(b.data || {});

  // Ücret ödendi: yayına girdiyse ilana götürür; giremediyse (iş kapandı, fiyat değişti) tutar kredi olarak durur
  function feePaid(s) {
    return [say(s.published ? `Ödeme alındı (${s.amount}). ${s.words.done}`
      : `Ödeme alındı. Ücret düşülemediği için ${s.amount} hesabında kredi olarak duruyor; ${s.words.retry}.`, "sys"),
      el("div", { class: "actions" }, [el("a", { class: "btn primary", href: "/is/" + encodeURIComponent(s.intent_id), text: s.published ? s.words.go : "İşime dön" })])];
  }

  /* İlan ücretini öde (/kredim?is=<iş>): paket seçimi yok, yalnız bu işin ücreti. Ödeme gelince ilanı çekirdek yayınlar.
     Kredim adresindedir, çünkü kuruluşun formu (çerçeve) yalnız bu sayfada açılabilir. */
  async function openFee(id) {
    const back = "/is/" + encodeURIComponent(id);
    const head = (t) => el("div", { class: "phead" }, [el("h1", { text: t })]);
    const home = (t) => el("div", { class: "actions" }, [el("a", { class: "btn", href: back, text: t })]);
    let v;
    try { v = await api("GET", `/v1/jobs/${encodeURIComponent(id)}/pay`); }
    catch (e) { $("panel").replaceChildren(head("Ücret"), el("div", { class: "card" }, [say(e.message, "err"), home("İşime dön")])); return; }
    const f = v.fee, pv = v.preview || {};
    const plain = v.on ? "Bu ücret gerekmiyor; zaten açık." : v.blocked ? v.blocked
      : !f || f.state !== "due" ? "Şu an ücret gerekmiyor. İşine dönüp devam edebilirsin."
      : f.enough ? "Kredin bu ücrete yetiyor. İşine dönüp kredinle ödeyebilirsin." : !f.topup_open ? "Ödeme şu an kapalı." : null;
    if (plain) { $("panel").replaceChildren(head(f ? f.short : "Ücret"), el("div", { class: "card" }, [say(plain, "sys"), home("İşime dön")])); return; }
    const shown = el("div", { class: "sugg preview" + (pv.product ? " pr" : "") }, [(pv.photos || []).length ? el("img", { class: "sugg-foto", src: picUrl(pv.photos[0]), alt: "" }) : null,
      ...(pv.product ? [productHead(pv), (pv.product.options || []).length ? productOptions(pv.product.options) : null]
        : [el("span", { class: "rhead" }, [el("b", { text: pv.title })]), el("span", { class: "muted small", text: pv.role_label })]),
      pv.text ? el("p", { class: "small", text: pv.text }) : null,
      fieldList(pv.product ? pv.product.facts : pv.fields)].filter(Boolean));
    const ok = v.terms_needed ? el("input", { type: "checkbox" }) : null;
    $("panel").replaceChildren(head(f.label), payDetails({
      title: f.short, lead: `Yalnız bu ücreti ödersin: ${f.amount}, KDV dahil. Ödeme gelince ${f.words.then}. Ücret ${f.days} günü kapsar.`,
      billing: v.billing, path: `/v1/jobs/${encodeURIComponent(id)}/pay`, amount: () => f.amount_kurus, extra: ok ? { accept_visibility: true } : {},
      head: [el("span", { class: "help", text: f.words.verb === "aç" ? "Sayfan" : "Yayınlanacak" }), shown,
        ...(ok ? [el("b", { class: "small", text: `“${v.role_label}” rolün için şartlar (bir kez onaylarsın)` }),
          el("ul", { class: "terms small" }, (v.terms || []).map((t) => el("li", { text: t }))),
          el("label", { class: "check small" }, [ok, document.createTextNode(" Şartları okudum, onaylıyorum.")])] : [])],
      check: () => (ok && !ok.checked ? "Önce şartları onaylaman gerekiyor." : null),
      terms: ` okudum, onaylıyorum: ödediğim tutar kredi olarak yüklenir ve bu ücret için hemen kullanılır; ${f.words.once} bu ücret için cayma hakkı kalmaz.`,
      ctx: { name: f.short, back, backText: "İşime dön", fee: f.words,
        paid: (s) => { $("panel").replaceChildren(head(f.short), el("div", { class: "card" }, feePaid(s))); history.replaceState(null, "", "/kredim"); } } }));
  }

  /* Ödeme istekleri (134): yönetici bu numaraya tutar ve açıklamayla gönderir (/kredim?istek=<id>). Tutar istekten gelir;
     fatura bilgisi, koşullar ve ödeme formu kredi yüklemeyle aynıdır. Kart bilgisi bize de yöneticiye de gelmez. */
  function creditRequests(v, want, again) {
    const list = v.requests || [];
    const kids = [el("p", { class: "muted small", text: "Bu numaraya gönderilen ödeme istekleri. Ödediğin tutar kredi olarak yüklenir; faturan e-postana gelir." })];
    if (want && !list.some((r) => r.id === want)) {
      const guest = document.body.classList.contains("guest");
      kids.push(say(guest ? "Ödeme isteğini görmek için isteğin gönderildiği cep numarasıyla giriş yap."
        : "Bu ödeme isteği bu hesapta açık değil. Ödenmiş, süresi geçmiş ya da başka bir numaraya gönderilmiş olabilir.", "sys"));
      if (guest) kids.push(el("div", { class: "actions" }, [el("button", { type: "button", class: "btn primary", text: "Numaramla giriş yap",
        onclick: async () => { if (await verifyPhone()) { loadRail(); again(); } } })]));
    }
    for (const r of list) {
      const slot = el("div");
      const terms = " okudum, onaylıyorum: ödediğim tutar kredi olarak yüklenir ve yalnız platform hizmetlerinde kullanılır; " +
        (v.refund_days ? `kullanılmayan kısmı ${v.refund_days} gün içinde ödediğim karta iade edilebilir; ` : "") +
        "kullanılan kısım için cayma hakkı yoktur (hizmet onayımla hemen başlar).";
      const open = () => {
        if (slot.firstChild) return slot.replaceChildren();
        slot.replaceChildren(payDetails({ title: "Ödeme isteği", lead: `${r.note}: ${r.amount}, KDV dahil. Ödeme şeklini sonraki adımda seçersin. Kart bilgin bize gelmez.`,
          path: `/v1/credit/requests/${encodeURIComponent(r.id)}/pay`, amount: () => r.amount_kurus, head: [], billing: v.billing, extra: {},
          check: () => null, terms, ctx: { name: r.note, back: "/kredim", backText: "Kredime dön" } }));
      };
      const pay = el("button", { type: "button", class: "btn primary", text: `${r.amount} öde`, onclick: open });
      kids.push(el("div", { class: "lv" }, [el("b", { text: `${r.note} · ${r.amount}` }),
        el("span", { class: "muted small", text: "Son gün " + r.until }), el("div", { class: "actions" }, [pay]), slot]));
      if (r.id === want) { open(); requestAnimationFrame(() => slot.scrollIntoView({ block: "start" })); }
    }
    return section("Ödeme isteklerin", kids);
  }

  // Yükleme: paket → fatura bilgisi → koşullar → ödeme adımı
  function creditTopup(v, o) {
    // Fiyatlar sayfasından (/kredim?paket=<kuruş>) ya da sohbetten ("100 lira yükle") gelen tutar seçili açılır; tutarı yine çekirdek denetler
    const want = o.want;
    const buyable = v.packages.filter((p) => !p.block);
    // İstenen tutarda paket yoksa onu karşılayan en küçüğü (o da yoksa en büyüğü) seçilir ve söylenir
    const near = want && buyable.length && !buyable.some((p) => String(p.amount_kurus) === want)
      ? buyable.slice().sort((a, b) => a.amount_kurus - b.amount_kurus).reduce((r, p) => (r && r.amount_kurus >= Number(want) ? r : p), null) : null;
    const star = near || buyable.find((p) => p.highlight) || buyable[1] || buyable[0];
    const pre = buyable.some((p) => String(p.amount_kurus) === want) ? want : star ? String(star.amount_kurus) : null;
    const about = el("div", { class: "lv", "aria-live": "polite" });
    const paint = () => {
      const p = v.packages.find((x) => String(x.amount_kurus) === pack.get());
      about.replaceChildren(...(!p ? [] : [p.badge ? el("span", { class: "rhead" }, [el("span", { class: "tag", text: p.badge })]) : null, p.intro ? el("span", { class: "small", text: p.intro }) : null,
        p.rights.length ? el("span", { class: "small" }, ["Paketin içinde: ", el("b", { text: p.rights.join(", ") })]) : null,
        p.terms.length ? el("span", { class: "muted small", text: p.terms.join(" · ") }) : null].filter(Boolean)));
      about.hidden = !about.childNodes.length;
    };
    const pack = chips(buyable.map((p) => ({ id: String(p.amount_kurus), label: p.label })), false, pre, null, paint);
    paint();
    const shut = v.packages.filter((p) => p.block);
    const head = [near ? el("p", { class: "small", text: `${(Number(want) / 100).toLocaleString("tr-TR")} TL'lik paket yok; en yakını ${(near.amount_kurus / 100).toLocaleString("tr-TR")} TL seçili.` }) : null,
      el("span", { class: "help", text: "Paket" }), pack.node, about,
      ...shut.map((p) => el("span", { class: "muted small", text: `${p.label}: ${p.block}` }))].filter(Boolean);
    if (!buyable.length) return section("Kredi yükle", [el("p", { class: "muted small", text: "Şu an alabileceğin bir paket yok." }), ...head.slice(3)]);
    const box = payDetails({ title: "Kredi yükle", lead: "Ödeme şeklini sonraki adımda seçersin. Kart bilgin bize gelmez.",
      path: "/v1/credit/topup", amount: () => Number(pack.get()), head, billing: v.billing, extra: {},
      check: () => (pack.get() ? null : "Bir paket seç."),
      terms: " okudum, onaylıyorum: kredi yalnız platform hizmetlerinde kullanılır; " + (v.refund_days ? `kullanılmayan kısmı ${v.refund_days} gün içinde ödediğin karta ya da hesaba iade edilebilir; ` : "") + (v.packages.some((p) => p.bonus_kurus) ? "hediye kredi iade edilmez, iade alırsan iptal olur; " : "") + (v.packages.some((p) => p.rights.length) ? "paketteki haklar paraya çevrilmez, iade alırsan kullandıklarının bedeli düşülür ve kalanı iptal olur; " : "") + "kullanılan kısım için cayma hakkı yoktur (hizmet onayınla hemen başlar).",
      ctx: { name: null, back: "/fiyatlar", backText: "Paketlere dön" } });
    if (want && o.jump) requestAnimationFrame(() => box.scrollIntoView({ block: "start" }));
    return el("div", { class: "kredi-b" }, [box]);      // form adım değiştirince kendini değiştirir; bölüm bu kapla açılıp kapanır
  }

  // Ödeme öncesi bilgiler: fatura (bireyde ad; kurumda unvan, VKN, vergi dairesi), telefon, koşullar → ödeme adımı.
  // o: {title, lead, head: üstteki düğümler, billing: son fatura bilgisi, path, amount(), extra, check(), terms, ctx (payStep)}
  function payDetails(o) {
    const was = o.billing || {};
    const kind = chips([{ id: "person", label: "Bireysel" }, { id: "company", label: "Kurumsal (vergi numaralı)" }], false, was.kind === "company" ? "company" : "person", null, () => paintKind(), true);
    const name = el("input", { type: "text", maxlength: 200, placeholder: "Ad soyad", "aria-label": "Fatura adı" });
    const email = el("input", { type: "text", inputmode: "email", autocomplete: "email", maxlength: 100, placeholder: "E-posta (fatura buraya gelir)", "aria-label": "E-posta" });
    const phone = el("input", { type: "text", inputmode: "tel", autocomplete: "tel", maxlength: 20, placeholder: "Cep telefonu (ödeme ve fatura kaydı için)", "aria-label": "Cep telefonu" });
    const address = el("input", { type: "text", autocomplete: "street-address", maxlength: 300, placeholder: "Fatura adresi", "aria-label": "Fatura adresi" });
    const district = el("input", { type: "text", autocomplete: "address-level2", maxlength: 60, placeholder: "İlçe", "aria-label": "İlçe" });
    const city = el("input", { type: "text", autocomplete: "address-level1", maxlength: 60, placeholder: "İl", "aria-label": "İl" });
    const taxId = el("input", { type: "text", inputmode: "numeric", maxlength: 10, placeholder: "Vergi numarası (10 hane)", "aria-label": "Vergi numarası" });
    const taxOffice = el("input", { type: "text", maxlength: 80, placeholder: "Vergi dairesi", "aria-label": "Vergi dairesi" });
    const corp = el("div", {}, [taxId, taxOffice]);
    for (const [i, k] of [[name, "name"], [email, "email"], [address, "address"], [district, "district"], [city, "city"], [phone, "phone"], [taxId, "tax_id"], [taxOffice, "tax_office"]]) if (was[k]) i.value = was[k];
    const paintKind = () => { const c = kind.get() === "company"; corp.hidden = !c; name.placeholder = c ? "Şirket unvanı" : "Ad soyad"; };
    paintKind();
    const terms = el("input", { type: "checkbox" });
    // Hediye izni (139) isteğe bağlıdır: kutu boş gelir, işaretlenmezse ödeme aynen yürür
    const gift = el("input", { type: "checkbox" }), giftRow = el("div");
    api("GET", "/v1/credit/gift", null, true).then((g) => {
      if (g.given) giftRow.append(el("p", { class: "muted small", text: "Hediye gönderimi için iznin kayıtlı. Vazgeçmek istersen Kredim'de “İznimi geri al”a dokun." }));
      else if (g.open) giftRow.append(el("label", { class: "check small" }, [gift, document.createTextNode(" İsteğe bağlı: bana hediye gönderebilirsiniz. Bunun için adım, telefonum ve adresim saklansın ve kargo şirketine verilsin. İstediğim an vazgeçerim.")]));
    }).catch(() => {});
    const msg = el("div");
    const go = el("button", { type: "button", class: "btn primary", text: "Ödeme adımına geç", onclick: async () => {
      msg.replaceChildren();
      const company = kind.get() === "company";
      const why = o.check();
      if (why) return msg.append(say(why, "err"));
      if (name.value.trim().length < 2) return msg.append(say(company ? "Şirket unvanını yaz." : "Adını yaz.", "err"));
      if (company && (!/^\d{10}$/.test(taxId.value.trim()) || taxOffice.value.trim().length < 2)) return msg.append(say("Vergi numarasını (10 hane) ve vergi dairesini yaz.", "err"));
      if (!/^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$/.test(email.value.trim())) return msg.append(say("E-posta adresini yaz; fatura buraya gelir.", "err"));
      if (phone.value.replace(/\D/g, "").length < 10) return msg.append(say("Cep telefonunu yaz.", "err"));
      if (address.value.trim().length < 5 || district.value.trim().length < 2 || city.value.trim().length < 2) return msg.append(say("Fatura adresini, ilçeyi ve ili yaz.", "err"));
      if (!terms.checked) return msg.append(say("Koşulları onayla.", "err"));
      const billing = { kind: company ? "company" : "person", name: name.value.trim(), email: email.value.trim(),
        address: address.value.trim(), district: district.value.trim(), city: city.value.trim() };
      if (company) { billing.tax_id = taxId.value.trim(); billing.tax_office = taxOffice.value.trim(); }
      const ask = { ...o.extra, amount_kurus: o.amount(), billing, phone: phone.value.trim(), accept_terms: true, ...(gift.checked ? { gift_ok: true } : {}) };
      const key = JSON.stringify(ask);
      if (last && last.key === key) return swap(box, last.node);   // bilgi değişmediyse açılmış form yeniden kullanılır
      go.disabled = true;
      try { const r = await api("POST", o.path, ask); last = { key, node: payStep(r, ask, box, { ...o.ctx, path: o.path }) }; swap(box, last.node); }
      catch (e) { msg.append(say(e.message, "err")); }
      go.disabled = false;
    } });
    let last = null;
    const box = el("div", { class: "card pay-step" }, [sec(o.title, o.lead, [
      ...o.head,
      el("span", { class: "help", text: "Fatura" }), kind.node, name, email, address, district, city, corp,
      el("span", { class: "help", text: "Ödeme ve fatura kaydı için" }), phone, giftRow,
      el("label", { class: "small" }, [terms, " ",
        el("a", { href: "/on-bilgilendirme-formu", target: "_blank", rel: "noopener", text: "Ön bilgilendirme formunu" }), " ve ",
        el("a", { href: "/mesafeli-satis-sozlesmesi", target: "_blank", rel: "noopener", text: "mesafeli satış sözleşmesini" }),
        o.terms]),
      el("div", { class: "actions" }, [go]), msg])]);
    return box;
  }

  function swap(from, to) { from.replaceWith(to); to.scrollIntoView({ block: "start" }); to.focus({ preventScroll: true }); }

  /* Doğrudan havale siparişi: alıcı, IBAN, tutar ve siparişe özel kod (kopyalanır), varsa bankanın verdiği karekod.
     "Gönderdim" kredi yüklemez; yöneticiye haber verir. done: sipariş durumu değişince çağrılır. words: bir ücret ödeniyorsa sonucunun anlatımı (sunucudan). */
  function transferBox(oid, t, done, words) {
    const then = words ? words.then : "kredin yüklenir";
    const out = el("div", { "aria-live": "polite" });
    const mark = (sent) => api("POST", `/v1/credit/payments/${encodeURIComponent(oid)}/havale`, { sent });
    const line = (k, text, copy) => {
      const b = copy ? el("button", { type: "button", class: "chip", text: "Kopyala", "aria-label": k + " kopyala", onclick: async () => {
        try { await navigator.clipboard.writeText(copy); b.textContent = "Kopyalandı"; setTimeout(() => { b.textContent = "Kopyala"; }, 2000); }
        catch (_) { getSelection().selectAllChildren(val); }
      } }) : null;
      const val = el("b", { text });
      return el("div", { class: "tline" }, [el("span", { class: "muted small", text: k }), val, b].filter(Boolean));
    };
    if (t.closed) return el("div", { class: "pay-ph" }, [el("b", { text: "Havale ile ödeme şu an kapalı" }),
      el("span", { class: "small", text: `Yeni havale gönderme. ${t.code} koduyla zaten gönderdiysen ödemen yine işlenir.` })]);
    const sent = () => out.replaceChildren(say(`Bildirimin alındı. Para hesaba geçip onaylanınca ${then}; bu sayfayı kapatabilirsin. Durumu Kredim › Ödemelerim bölümünde görürsün.`, "sys"));
    const ok = el("button", { type: "button", class: "btn primary", text: "Havaleyi gönderdim", onclick: async () => {
      ok.disabled = no.disabled = true;
      try { await mark(true); sent(); acts.remove(); }
      catch (e) { ok.disabled = no.disabled = false; out.replaceChildren(say(e.message, "err")); }
    } });
    let armed = false;
    const no = el("button", { type: "button", class: "btn", text: "Vazgeçtim", onclick: async () => {
      if (!armed) { armed = true; no.textContent = "Eminim, para göndermedim"; return; }
      ok.disabled = no.disabled = true;
      try { await mark(false); done(); }
      catch (e) { ok.disabled = no.disabled = false; out.replaceChildren(say(e.message, "err")); }
    } });
    const acts = el("div", { class: "actions" }, [ok, no]);
    if (t.sent) sent();
    return el("div", { class: "tbox" }, [
      el("div", { class: "pay-ph" }, [el("b", { text: "Bu hesaba gönder" }),
        line("Alıcı", t.holder, t.holder), line("IBAN", t.iban, t.iban.replace(/ /g, "")), line("Banka", t.bank), line("Tutar", t.amount, t.amount_plain),
        line("Açıklama", t.code, t.code), line("Gönderen", t.payer),
        el("span", { class: "small", text: "Açıklama alanına yalnız bu kodu yaz; ödemen bu kodla eşleşir. Tutarı da aynen gönder." }),
        t.qr ? el("div", { class: "qr-side" }, [qrImg(t.qr), el("span", { class: "small", text: `Karekodu banka uygulamanla okutursan alıcı ve IBAN dolar; tutarı (${t.amount}) ve açıklamayı (${t.code}) kendin yaz.` })]) : null,
        el("span", { class: "muted small", text: `Sipariş ${t.until} tarihine kadar bekler. Para hesaba geçip onaylanınca ${then}.` })].filter(Boolean)),
      t.sent ? null : acts, out].filter(Boolean));
  }

  /* Ödeme adımı: özet → ödeme şekli (açık kuruluşun ayarından) → kuruluşun formu sayfanın içinde. Kart alanı bizde
     yoktur: form kuruluşun çerçevesidir. Kuruluş hazır değilse yerinde ne isteneceğini anlatan önizleme durur ve
     "Öde" denince sunucunun mesajı görünür. Çerçeve kapanınca sonuç yazılmaz, sunucudan okunur.
     ctx: {path: ödeme ucu, name: ücretin adı (pakette boş), back/backText: çıkış bağlantısı, fee, paid(s): ödeme sonucu} */
  function payStep(r, ask, back, ctx) {
    const s = r.summary, b = ask.billing, forms = {};      // forms: şekil → açılmış form (şekil değişince yeniden açılmaz)
    const row = (k, t) => el("div", { class: "row" }, [el("span", { class: "unit", text: k }), el("b", { text: t })]);
    const area = el("div", { class: "pay-area" });
    const payer = el("input", { type: "text", maxlength: 140, autocomplete: "name", value: b.name.slice(0, 140), "aria-label": "Gönderen hesabın sahibi" });
    const first = r.methods.find((m) => m.ready) || r.methods[0];
    const how = first ? chips(r.methods.map((m) => ({ id: m.id, label: m.label })), false, first.id, null, () => paint(), true) : null;
    const step = el("div", { class: "card pay-step", tabindex: "-1" }, [sec("Ödeme", null, [
      ctx.name ? row("Ne için", ctx.name) : row("Paket", (s.package ? s.package + " · " : "") + s.total.replace(" TL", "") + " kredi" + (s.bonus ? ` + ${s.bonus.replace(" TL", "")} hediye kredi` : "")), ...(s.rights ? [row("Paketin içinde", s.rights.join(", ")), el("span", { class: "muted small", text: s.rights_note })] : []), row("KDV hariç", s.net), row("KDV", s.vat), row("Ödenecek toplam", s.total),
      el("span", { class: "help", text: "Fatura" }),
      el("span", { class: "small", text: [b.name, b.tax_id ? `VKN ${b.tax_id}, ${b.tax_office} V.D.` : null, b.address, b.city, b.email].filter(Boolean).join(" · ") }),
      ...(how ? [el("span", { class: "help", text: "Ödeme şekli" }), how.node, area] : [say("Ödeme şu an alınmıyor. Biraz sonra yeniden dene.", "sys")]),
      el("div", { class: "actions" }, [
        el("button", { type: "button", class: "btn", text: "Bilgileri düzelt", onclick: () => swap(step, back) }),
        el("a", { class: "btn", href: ctx.back, text: ctx.backText })])])]);

    function paint() {
      const m = r.methods.find((x) => x.id === how.get());
      if (!m) return area.replaceChildren();
      if (forms[m.id]) return area.replaceChildren(forms[m.id]);
      if (m.ready && !m.direct) return open(m, null);
      const out = el("div", { "aria-live": "polite" });
      const pay = el("button", { type: "button", class: "btn primary", text: m.direct ? "Hesap bilgilerini göster" : `Öde ${s.total}`, onclick: () => {
        if (m.direct && payer.value.trim().length < 2) { out.replaceChildren(say("Havaleyi gönderecek hesabın sahibini yaz.", "err")); return payer.focus(); }
        open(m, { pay, out });
      } });
      if (m.direct) return area.replaceChildren(el("label", { class: "afield" }, [el("span", { class: "small", text: "Gönderen hesabın sahibi" }), payer,
        el("span", { class: "muted small", text: "Havaleni bu adla ve sana vereceğimiz açıklama koduyla eşleştiririz." })]),
        el("span", { class: "small", text: m.help }), el("span", { class: "muted small", text: "Sonraki ekranda: " + m.asks.map((t) => (/^IBAN/.test(t) ? t : t.charAt(0).toLocaleLowerCase("tr") + t.slice(1))).join(", ") + "." }),
        el("div", { class: "actions" }, [pay]), out);
      area.replaceChildren(el("div", { class: "pay-ph" }, [
        el("b", { text: "Güvenli ödeme formu burada açılacak" }),
        el("span", { class: "muted small", text: "Önizleme. Bu bölüme yazılmaz; formu ödeme kuruluşu gösterir ve şunları ister:" }),
        el("ul", {}, m.asks.map((t) => el("li", { text: t }))),
        el("span", { class: "small", text: m.help })]),
      el("div", { class: "actions" }, [pay]), out);
    }

    async function open(m, ui) {
      if (ui) { ui.pay.disabled = true; ui.out.replaceChildren(); }
      else area.replaceChildren(el("p", { class: "muted small", text: "Güvenli ödeme formu açılıyor…" }));
      let x;
      try { x = await api("POST", ctx.path, { ...ask, method: m.id, ...(m.direct ? { payer: payer.value.trim() } : {}) }); }
      catch (e) {
        if (ui) { ui.pay.disabled = false; ui.out.replaceChildren(say(e.message, "err")); }
        else if (how.get() === m.id) area.replaceChildren(say(e.message, "err"), again(m));
        return;
      }
      if (!x.checkout) {      // kuruluş hazır değil: hiçbir şey yazılmadı
        if (!ui) { m.ready = false; paint(); return; }
        ui.pay.disabled = false; ui.out.replaceChildren(say(x.message, "sys")); return;
      }
      m.ready = true;
      forms[m.id] = x.transfer ? transferBox(x.merchant_oid, x.transfer, () => { delete forms[m.id]; paint(); }, ctx.fee) : form(m, x);
      if (how.get() === m.id) paint();
    }
    const again = (m) => el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: "Yeniden dene", onclick: () => { delete forms[m.id]; open(m, null); } })]);

    function form(m, x) {
      const frame = el("iframe", { class: "pay-frame", src: x.checkout.url, title: `${m.label} ile güvenli ödeme formu`, allow: "payment", referrerpolicy: "strict-origin" });
      const node = el("div", {}, [el("span", { class: "muted small", text: m.help }), frame, m.after ? el("p", { class: "small", text: m.after }) : null].filter(Boolean));
      const finish = (ref) => { stop(); if (!$("panel").contains(step)) return swap(step, creditCard({ ref })); history.replaceState(null, "", "/kredim?odeme=" + encodeURIComponent(ref)); openCredit().then(() => $("panel").scrollIntoView({ block: "start" })); };
      async function check(returned) {
        let st, res;
        try { res = await api("GET", "/v1/credit/payments/" + encodeURIComponent(x.merchant_oid)); st = res.status; } catch (_) { return; }
        if (stopped) return;
        if (st === "succeeded" && ctx.paid) { stop(); return ctx.paid(res); }
        if (st === "failed" || st === "expired") {
          stop(); node.replaceChildren(say("Ödeme tamamlanmadı; senden para alınmadı.", "err"), again(m));
        } else if (st !== "created" || returned) finish(x.merchant_oid);
      }
      const onMsg = (ev) => {
        if (ev.origin !== location.origin || ev.source !== frame.contentWindow || !ev.data || ev.data.n3 !== "odeme-sonuc") return;
        if (ev.data.ref === x.merchant_oid) check(true); else finish("dogrulanamadi");
      };
      let stopped = false, left = 360;      // 30 dakika: formun süresi
      const timer = setInterval(() => {
        if (left-- <= 0 || !step.isConnected && !back.isConnected) return stop();
        if (step.isConnected && !document.hidden) check(false);
      }, 5000);
      function stop() { stopped = true; clearInterval(timer); window.removeEventListener("message", onMsg); }
      window.addEventListener("message", onMsg);
      return node;
    }
    if (how) paint();
    return step;
  }

  // Kalıcı onay: kural ve aylık bütçe; kaldırmak tek dokunuş
  function creditMandate(p, m, done) {
    const msg = el("div");
    const head = [el("b", { text: `${p.label} · ${p.rule_text}` }), p.description ? el("span", { class: "muted small", text: p.description }) : null];
    if (m && !m.price_changed) {
      const end = el("button", { type: "button", class: "chip esc", text: "Onayı kaldır", onclick: async () => {
        end.disabled = true;
        try { await api("DELETE", "/v1/credit/mandates/" + encodeURIComponent(p.key)); done(); }
        catch (e) { end.disabled = false; msg.replaceChildren(say(e.message, "err")); }
      } });
      return el("div", { class: "lv" }, [...head.filter(Boolean),
        el("span", { class: "small", text: `Onaylı · bu ay ${m.used} / ${m.budget}` + (m.until ? ` · ${m.until} tarihine kadar` : "") }),
        el("div", { class: "chips" }, [end]), msg]);
    }
    const budget = chips([10000, 25000, 50000, 100000].map((k) => ({ id: String(k), label: "Ayda en çok " + (k / 100).toLocaleString("tr-TR") + " TL" })), false, "25000", null);
    const ok = el("button", { type: "button", class: "btn primary", text: m ? "Yeni fiyatla yeniden onayla" : "Onayla", onclick: async () => {
      if (!budget.get()) return msg.replaceChildren(say("Aylık üst sınır seç.", "err"));
      ok.disabled = true;
      try { await api("POST", "/v1/credit/mandates", { price_key: p.key, version: p.version, monthly_budget_kurus: Number(budget.get()) }); done(); }
      catch (e) { ok.disabled = false; msg.replaceChildren(say(e.message, "err")); }
    } });
    return el("div", { class: "lv" + (m ? " hot" : "") }, [...head.filter(Boolean),
      m ? el("span", { class: "small", text: "Fiyat kuralı değişti; eski onayın geçmez." }) : null,
      budget.node, el("div", { class: "actions" }, [ok]), msg].filter(Boolean));
  }

  // Yükleme partisi: kalan, fatura; iade süresi içindeyse kalanı karta ya da gönderen hesaba iade (iki adımlı dokunuş)
  function creditLot(l, done) {
    const msg = el("div");
    const kids = [el("b", { text: `${l.topup} yüklendi · ${l.remaining} kaldı` }),
      ...(!l.bonus ? [] : [el("span", { class: "small", text: `${l.bonus} hediye kredi` + (l.bonus_remaining ? ` · ${l.bonus_remaining} kaldı` : " · kalmadı") + (l.refundable && l.bonus_remaining ? " (iade alırsan iptal olur)" : "") })]),
      el("span", { class: "muted small", text: [l.on, l.invoice, l.invoice_no, l.expires ? "son kullanım " + l.expires : null].filter(Boolean).join(" · ") })];
    if (l.refundable) {
      const where = l.transfer ? "hesabıma" : "karta";
      let armed = false;
      const b = el("button", { type: "button", class: "chip", text: `Kalanı ${where} iade et (${l.refundable_until} tarihine kadar)`, onclick: async () => {
        if (!armed) { armed = true; b.textContent = `Eminim, ${l.refund} ${where} iade edilsin`; return; }
        b.disabled = true;
        try { await api("POST", `/v1/credit/lots/${encodeURIComponent(l.id)}/refund`); done(); }
        catch (e) { b.disabled = false; msg.replaceChildren(say(e.message, "err")); }
      } });
      if (l.rights_used) kids.push(el("span", { class: "small", text: `İadede, bu paketten kullandığın hakların bedeli (${l.rights_used}) düşülür; kalan hakların iptal olur.` }));
      kids.push(el("div", { class: "chips" }, [b]), msg);
    }
    return el("div", { class: "lv" }, kids);
  }

  /* ---------- Gelir-gider defteri: işletmenin kendi kaydı (para hareketi değil); yalnız eklenir, düzeltme ters kayıtla ---------- */
  // opts.memberId: izinli üyenin görünümü (muhasebeci yalnız görür). Aynı ekran, aynı uçlar; izni sunucu denetler.
  async function openCashbook(opts) {
    const o = opts || {};
    let v, book, listingId, title;
    const q = new URLSearchParams();
    if (o.month) q.set("month", o.month);
    try {
      if (o.memberId) {
        v = await api("GET", `/v1/memberships/${encodeURIComponent(o.memberId)}/cashbook` + (q.toString() ? "?" + q : ""));
        book = v; listingId = v.listing_id; title = v.business;
      } else {
        if (o.listingId) q.set("listing_id", o.listingId);
        v = await api("GET", "/v1/cashbook" + (q.toString() ? "?" + q : ""));
        book = v.book; listingId = v.listing_id; title = v.name;
      }
    } catch (e) { $("panel").replaceChildren(el("div", { class: "card" }, [say(e.message, "err")])); return; }
    const again = (extra) => openCashbook({ ...o, ...(extra || {}) });
    const parts = [el("div", { class: "phead" }, [el("h1", { text: "Gelir-gider defteri" }),
      book ? el("span", { class: "tag", text: title || "" }) : null].filter(Boolean))];
    if (!book) {
      parts.push(el("div", { class: "card" }, [el("p", { class: "small", text: "Defter işletme sayfana bağlıdır. Önce sayfanı kur." }), el("a", { class: "btn", href: "/", text: "Sayfa kur" })]));
      $("panel").replaceChildren(...parts); return;
    }
    parts.push(el("p", { class: "muted small", text: "Bu senin kaydın; para hareketi değildir, platform para tutmaz. Kayıt silinmez, yanlışı ters kayıtla düzeltirsin. Vergi hesabı yapılmaz: dökümü mali müşavirine ver." }));
    // sayfa (birden çoksa) ve ay
    if (!o.memberId && v.pages && v.pages.length > 1) {
      const pc = chips(v.pages.map((p) => ({ id: p.listing_id, label: p.name + (p.live ? "" : " (yayında değil)") })), false, listingId, null,
        () => { const id = pc.get(); if (id && id !== listingId) again({ listingId: id }); });
      parts.push(pc.node);
    }
    const nav = el("div", { class: "chips" }, [
      el("button", { type: "button", class: "chip", text: "‹ Önceki ay", onclick: () => again({ month: book.prev }) }),
      el("span", { class: "chip on", text: book.month_label }),
      book.next ? el("button", { type: "button", class: "chip", text: "Sonraki ay ›", onclick: () => again({ month: book.next }) }) : null].filter(Boolean));
    parts.push(nav);
    const t = book.totals;
    parts.push(section("Bu ay", [
      el("div", { class: "lv" }, [el("b", { text: "Gelir: " + t.income }), el("span", { class: "muted small", text: (t.by_category.income || []).map((c) => c.category + " " + c.total).join(" · ") || "Kayıt yok" })]),
      el("div", { class: "lv" }, [el("b", { text: "Gider: " + t.expense }), el("span", { class: "muted small", text: (t.by_category.expense || []).map((c) => c.category + " " + c.total).join(" · ") || "Kayıt yok" })]),
      el("div", { class: "lv" + (t.net_kurus < 0 ? " hot" : "") }, [el("b", { text: "Net: " + t.net })]),
      el("div", { class: "actions" }, [el("a", { class: "btn", href: "/v1/cashbook/export?" + new URLSearchParams({ listing_id: listingId, month: book.month }), download: "", text: "Dökümü indir (CSV)" })])]));
    // platformdaki işler: tek dokunuşla deftere (tutar işin kendisinden)
    if (book.can_write && book.pending.length) {
      parts.push(section("Deftere yazılmayı bekleyenler", [
        el("p", { class: "muted small", text: "Tutar işin kendisinden gelir (sayfandaki fiyatlar, yazdığın birim maliyet). Başka tutar aldıysan elle yaz." }),
        ...book.pending.map((c) => {
          const b = el("button", { type: "button", class: "chip", text: "Deftere yaz", onclick: async () => {
            b.disabled = true;
            try { await api("POST", "/v1/cashbook/record", { listing_id: listingId, source: c.source, ref_id: c.ref_id }); again(); }
            catch (e) { b.disabled = false; row.append(say(e.message, "err")); }
          } });
          const row = el("div", { class: "lv" }, [el("b", { text: `${c.kind_label} · ${c.category} · ${c.amount}` }),
            el("span", { class: "muted small", text: [new Date(c.on + "T12:00:00").toLocaleDateString("tr-TR", { day: "numeric", month: "short" }), c.note].filter(Boolean).join(" · ") }),
            el("div", { class: "chips" }, [b])]);
          return row;
        })]));
    }
    if (book.can_write) parts.push(cashForm(book, listingId, () => again()));
    parts.push(section("Kayıtlar", book.entries.length ? book.entries.map((e) => cashRow(e, book.can_write, () => again()))
      : [el("p", { class: "muted small", text: book.month_label + " için kayıt yok." })]));
    if (o.memberId) parts.push(el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: "İşletmeye dön", onclick: () => openMembership(o.memberId) })]));
    $("panel").replaceChildren(...parts);
  }

  function cashRow(e, canWrite, done) {
    const sign = e.kind === "income" ? "+" : "−";
    const amt = e.correction ? e.amount.replace("−", "") + " geri alındı" : sign + e.amount;
    const box = el("div", { class: "lv" }, [
      el("b", { text: `${e.kind_label} · ${e.category} · ${amt}` }),
      el("span", { class: "muted small", text: [new Date(e.on + "T12:00:00").toLocaleDateString("tr-TR", { day: "numeric", month: "short" }),
        e.method_label, e.source !== "manual" ? e.source_label : null, e.note, e.by_owner ? null : "ekipten yazıldı"].filter(Boolean).join(" · ") }),
      e.correction ? el("span", { class: "tag", text: "Ters kayıt (düzeltme)" }) : null,
      e.reversed ? el("span", { class: "tag unverified", text: "Düzeltildi" }) : null].filter(Boolean));
    if (canWrite && !e.correction && !e.reversed) {
      const b = el("button", { type: "button", class: "chip esc", text: "Yanlış, düzelt", onclick: async () => {
        b.disabled = true;
        try { await api("POST", `/v1/cashbook/entries/${encodeURIComponent(e.id)}/reverse`); done(); }
        catch (err) { b.disabled = false; box.append(say(err.message, "err")); }
      } });
      box.append(el("div", { class: "chips" }, [b]));
    }
    return box;
  }

  // Elle kayıt: gelir mi gider mi → kategori (kullandıkların önce) → tutar → gün → (ödeme, not)
  function cashForm(book, listingId, done) {
    const catBox = el("div");
    let cat = null;
    const other = el("input", { type: "text", maxlength: 40, placeholder: "Başka kategori (ör. Kargo)", "aria-label": "Kategori" });
    const kind = chips(book.kinds, false, "expense", null, () => paintCat());
    const paintCat = () => {
      const k = kind.get() || "expense";
      cat = chips((book.categories[k] || []).map((c) => ({ id: c, label: c })), false, null, null);
      catBox.replaceChildren(cat.node, other);
    };
    paintCat();
    const amount = el("input", { type: "text", inputmode: "decimal", maxlength: 16, placeholder: "Tutar (TL), ör. 1.250,50", "aria-label": "Tutar" });
    const t0 = new Date(book.today + "T12:00:00");
    const days = Array.from({ length: 7 }, (_, i) => {
      const d = new Date(t0); d.setDate(t0.getDate() - i);
      const iso = d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
      return { id: iso, label: i === 0 ? "Bugün" : i === 1 ? "Dün" : d.toLocaleDateString("tr-TR", { day: "numeric", month: "short" }) };
    });
    const day = chips(days, false, book.today, null);
    const dayOther = el("input", { type: "date", max: book.today, "aria-label": "Başka gün" });
    const method = chips(book.methods, false, null, null);
    const note = el("input", { type: "text", maxlength: 200, placeholder: "Not (isteğe bağlı)", "aria-label": "Not" });
    const msg = el("div");
    const save = el("button", { type: "button", class: "btn primary", text: "Deftere yaz", onclick: async () => {
      msg.replaceChildren();
      const category = other.value.trim() || (cat && cat.get());
      if (!category) return msg.append(say("Kategori seç ya da yaz.", "err"));
      if (!amount.value.trim()) return msg.append(say("Tutarı yaz.", "err"));
      save.disabled = true;
      try {
        await api("POST", "/v1/cashbook/entries", { listing_id: listingId, kind: kind.get() || "expense", amount: amount.value.trim(), category,
          occurred_on: dayOther.value || day.get() || book.today, ...(method.get() ? { method: method.get() } : {}), ...(note.value.trim() ? { note: note.value.trim() } : {}) });
        done();
      } catch (e) { save.disabled = false; msg.append(say(e.message, "err")); }
    } });
    return el("div", { class: "card" }, [sec("Elle kayıt", "Tutarı sen yazarsın; tahmin edilmez.", [
      el("span", { class: "help", text: "Ne?" }), kind.node,
      el("span", { class: "help", text: "Kategori" }), catBox,
      el("span", { class: "help", text: "Tutar" }), amount,
      el("span", { class: "help", text: "Hangi gün?" }), day.node, dayOther,
      el("span", { class: "help", text: "Nasıl ödendi? (isteğe bağlı)" }), method.node, note,
      el("div", { class: "actions" }, [save]), msg])]);
  }

  /* ---------- İş emirleri: ne yapılacak, kimin için, kim yapacak, kalemler ve tutar, durum; teslim → defter ---------- */
  const dmy = (iso) => new Date(iso + "T12:00:00").toLocaleDateString("tr-TR", { day: "numeric", month: "short" });
  async function openWorkOrders(opts) {
    const o = opts || {};
    let v, b, listingId, canWrite = true, title;
    try {
      if (o.memberId) {
        v = await api("GET", `/v1/memberships/${encodeURIComponent(o.memberId)}/workorders` + (o.closed ? "?closed=true" : ""));
        b = v; listingId = v.listing_id; canWrite = v.can_write; title = v.business;
      } else {
        const q = new URLSearchParams();
        if (o.listingId) q.set("listing_id", o.listingId);
        if (o.closed) q.set("closed", "true");
        v = await api("GET", "/v1/workorders" + (q.toString() ? "?" + q : ""));
        b = v.board; listingId = v.listing_id; title = v.name;
      }
    } catch (e) { $("panel").replaceChildren(el("div", { class: "card" }, [say(e.message, "err")])); return; }
    const again = (extra) => openWorkOrders({ ...o, ...(extra || {}) });
    const parts = [el("div", { class: "phead" }, [el("h1", { text: "İş emirleri" }),
      b && b.overdue ? el("span", { class: "tag unverified", text: b.overdue + " iş gecikti" }) : (title ? el("span", { class: "tag", text: title }) : null)].filter(Boolean))];
    if (!b) {
      parts.push(el("div", { class: "card" }, [el("p", { class: "small", text: "İş emirleri işletme sayfana bağlıdır. Önce sayfanı kur." }), el("a", { class: "btn", href: "/", text: "Sayfa kur" })]));
      $("panel").replaceChildren(...parts); return;
    }
    parts.push(el("p", { class: "muted small", text: "Kalemleri ve fiyatı sen yazarsın. Müşteriye bağlantı verirsen durumu görür ve tutarı onaylar. Teslim ettiğin işin tutarı gelir-gider defterine yazılmayı bekler." }));
    if (!o.memberId && v.pages && v.pages.length > 1) {
      const pc = chips(v.pages.map((p) => ({ id: p.listing_id, label: p.name })), false, listingId, null,
        () => { const id = pc.get(); if (id && id !== listingId) again({ listingId: id }); });
      parts.push(pc.node);
    }
    parts.push(el("div", { class: "chips" }, [
      el("button", { type: "button", class: "chip" + (o.closed ? "" : " on"), text: "Açık işler", onclick: () => again({ closed: false }) }),
      el("button", { type: "button", class: "chip" + (o.closed ? " on" : ""), text: "Kapananlar (60 gün)", onclick: () => again({ closed: true }) })]));
    if (canWrite && !o.closed) {
      const holder = el("div");
      const add = el("button", { type: "button", class: "btn primary", text: "+ Yeni iş emri", onclick: () => {
        add.hidden = true;
        holder.replaceChildren(woForm(b, null, async (body) => { await api("POST", "/v1/workorders", { listing_id: listingId, ...body }); again(); }, () => { add.hidden = false; holder.replaceChildren(); }));
      } });
      parts.push(el("div", { class: "actions" }, [add]), holder);
    }
    parts.push(section(o.closed ? "Kapananlar" : "Açık işler", b.items.length ? b.items.map((w) => woCard(w, b, canWrite, () => again()))
      : [el("p", { class: "muted small", text: o.closed ? "Son 60 günde kapanan iş yok." : "Açık iş yok." })]));
    if (o.memberId) parts.push(el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: "İşletmeye dön", onclick: () => openMembership(o.memberId) })]));
    $("panel").replaceChildren(...parts);
  }

  function woCard(w, b, canWrite, done) {
    const box = el("div", { class: "lv" + (w.overdue ? " hot" : "") });
    const info = [w.customer_name, w.resource, w.due_on ? (w.overdue ? "gecikti · " : "teslim ") + dmy(w.due_on) : null,
      w.total_kurus ? w.total : "tutar yazılmadı"].filter(Boolean).join(" · ");
    box.append(el("b", { text: `#${w.no} ${w.title}` }), el("span", { class: "muted small", text: info }),
      el("div", { class: "chips" }, [el("span", { class: "tag" + (w.status === "done" ? " unverified" : ""), text: w.status_label }),
        w.approved ? el("span", { class: "tag shared", text: "Müşteri onayladı" }) : null].filter(Boolean)));
    if (w.lines.length) box.append(el("span", { class: "muted small", text: w.lines.map((l) => `${l.qty} × ${l.name}` + (l.unit_kurus ? ` (${l.unit})` : "")).join(", ") }));
    if (w.note) box.append(el("span", { class: "muted small", text: "Not: " + w.note }));
    const msg = el("div");
    const acts = [];
    if (canWrite) {
      for (const n of w.next) {
        const btn = el("button", { type: "button", class: "chip" + (n.id === "cancelled" ? " esc" : ""), text: n.label, onclick: async () => {
          btn.disabled = true; msg.replaceChildren();
          try { await api("POST", `/v1/workorders/${encodeURIComponent(w.id)}/status`, { status: n.id }); done(); }
          catch (e) { btn.disabled = false; msg.append(say(e.message, "err")); }
        } });
        acts.push(btn);
      }
      if (!w.closed_at) {
        acts.push(el("button", { type: "button", class: "chip", text: "Düzenle", onclick: () => {
          box.replaceChildren(woForm(b, w, async (body) => { await api("PUT", `/v1/workorders/${encodeURIComponent(w.id)}`, body); done(); }, done));
        } }));
        const lk = el("button", { type: "button", class: "chip", text: w.linked ? "Yeni müşteri bağlantısı" : "Müşteriye bağlantı", onclick: async () => {
          lk.disabled = true; msg.replaceChildren();
          try {
            const r = await api("POST", `/v1/workorders/${encodeURIComponent(w.id)}/link`);
            const copy = el("button", { type: "button", class: "chip", text: "Bağlantıyı kopyala", onclick: async () => {
              try { await navigator.clipboard.writeText(r.url); copy.textContent = "Kopyalandı"; } catch (_) { copy.textContent = r.url; }
            } });
            msg.append(el("div", { class: "chips" }, [r.wa ? el("a", { class: "btn wa", target: "_blank", rel: "noopener noreferrer", href: r.wa, text: "WhatsApp'tan gönder" }) : null, copy].filter(Boolean)),
              el("p", { class: "muted small", text: "Mesajı sen gönderirsin. Yeni bağlantı eskisini geçersiz kılar." }));
          } catch (e) { msg.append(say(e.message, "err")); }
          lk.disabled = false;
        } });
        acts.push(lk);
      }
    }
    const hist = el("button", { type: "button", class: "chip", text: "Geçmiş", onclick: async () => {
      hist.disabled = true;
      try {
        const d = await api("GET", `/v1/workorders/${encodeURIComponent(w.id)}`);
        msg.replaceChildren(...d.history.map((h) => el("span", { class: "muted small", text: [new Date(h.at).toLocaleString("tr-TR", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }),
          h.label, h.text, h.by_customer ? "müşteri" : null].filter(Boolean).join(" · ") })));
      } catch (e) { hist.disabled = false; msg.append(say(e.message, "err")); }
    } });
    acts.push(hist);
    box.append(el("div", { class: "chips" }, acts), msg);
    return box;
  }

  // İş emri kartı: ne yapılacak → kimin için → kim yapacak → kalemler → ne zaman → not
  function woForm(b, w, submit, cancel) {
    const x = w || {};
    const title = el("input", { type: "text", maxlength: 120, placeholder: "Ne yapılacak? (ör. Kombi bakımı)", "aria-label": "İş", value: x.title || "" });
    const cname = el("input", { type: "text", maxlength: 60, placeholder: "Müşterinin adı (isteğe bağlı)", "aria-label": "Müşteri", value: x.customer_name || "" });
    const cphone = el("input", { type: "tel", maxlength: 20, placeholder: "Müşterinin cep numarası (isteğe bağlı)", "aria-label": "Numara", value: x.customer_phone ? "0" + x.customer_phone.slice(3) : "" });
    const who = b.team.length ? chips(b.team.map((t) => ({ id: t.key, label: t.name })), false, x.resource_key || null, null) : null;
    const rows = el("div", { class: "stk-ed" });
    const addRow = (l) => {
      const name = el("input", { type: "text", maxlength: 80, placeholder: "Kalem", "aria-label": "Kalem", value: (l && l.name) || "" });
      const qty = el("input", { type: "text", inputmode: "decimal", maxlength: 8, placeholder: "Adet", "aria-label": "Adet", value: l ? String(l.qty).replace(".", ",") : "1" });
      const price = el("input", { type: "text", inputmode: "decimal", maxlength: 16, placeholder: "Fiyat (TL)", "aria-label": "Birim fiyat",
        value: l && l.unit_kurus ? (l.unit_kurus / 100).toFixed(2).replace(".", ",") : "" });
      const rm = el("button", { type: "button", class: "chip esc", text: "Sil", onclick: () => r.remove() });
      const r = el("div", { class: "chips wo-line" }, [name, qty, price, rm]);
      r._get = () => ({ name: name.value.trim(), qty: qty.value.trim().replace(",", "."), unit_price: price.value.trim() || null });
      rows.append(r);
    };
    (x.lines || []).forEach(addRow);
    if (!(x.lines || []).length) addRow(null);
    const dueC = chips([{ id: "", label: "Teslim günü yok" }, { id: "0", label: "Bugün" }, { id: "1", label: "Yarın" }, { id: "3", label: "3 gün" }, { id: "7", label: "1 hafta" }], false, x.due_on ? null : "", null);
    const dueOther = el("input", { type: "date", min: b.today, "aria-label": "Teslim günü", value: x.due_on || "" });
    const note = el("input", { type: "text", maxlength: 500, placeholder: "İç not (müşteri görmez)", "aria-label": "Not", value: x.note || "" });
    const msg = el("div");
    const save = el("button", { type: "button", class: "btn primary", text: w ? "Kaydet" : "İş emrini aç", onclick: async () => {
      msg.replaceChildren();
      if (!title.value.trim()) return msg.append(say("Ne yapılacağını yaz.", "err"));
      const lines = [...rows.children].map((r) => r._get()).filter((l) => l.name);
      let due = dueOther.value || null;
      const dc = dueC.get();
      if (!due && dc) { const d = new Date(b.today + "T12:00:00"); d.setDate(d.getDate() + Number(dc)); due = d.toISOString().slice(0, 10); }
      save.disabled = true;
      try {
        await submit({ title: title.value.trim(), customer_name: cname.value.trim() || null, customer_phone: cphone.value.trim() || null,
          resource_key: who ? who.get() || null : null, lines, due_on: due, note: note.value.trim() || null });
      } catch (e) { save.disabled = false; msg.append(say(e.message, "err")); }
    } });
    return el("div", { class: "card" }, [sec(w ? `#${w.no} düzenle` : "Yeni iş emri", "Fiyatı sen yazarsın; tahmin edilmez. Kalemleri sonra da ekleyebilirsin.", [
      el("span", { class: "help", text: "İş" }), title,
      el("span", { class: "help", text: "Kimin için?" }), cname, cphone,
      ...(who ? [el("span", { class: "help", text: "Kim yapacak?" }), who.node] : []),
      el("span", { class: "help", text: "Kalemler (adet × birim fiyat)" }), rows,
      el("button", { type: "button", class: "chip", text: "+ Kalem", onclick: () => addRow(null) }),
      el("span", { class: "help", text: "Ne zaman teslim?" }), dueC.node, dueOther,
      note, el("div", { class: "actions" }, [save, el("button", { type: "button", class: "btn", text: "Vazgeç", onclick: cancel })]), msg])]);
  }

  // Plan katılımcısı (oturum gerekmez): katılıyorum / katılamıyorum, seçenek varsa birine oy.
  // Tarayıcıya rastgele bir kimlik yazılır; aynı kişi yeniden yanıtlarsa son yanıtı geçer. Adını yalnız plan sahibi görür.
  async function openPollPublic(token) {
    const KEY_VOTER = "n3_voter";
    let voter = read(KEY_VOTER);
    if (!voter || !/^[A-Za-z0-9_-]{8,40}$/.test(voter)) {
      const a = new Uint8Array(12); crypto.getRandomValues(a);
      voter = [...a].map((x) => x.toString(16).padStart(2, "0")).join("");
      store(KEY_VOTER, voter);
    }
    const KEY_MINE = "n3_vote_" + token.slice(0, 12);
    const call = async (method, body) => {
      const r = await fetch("/v1/oy/" + encodeURIComponent(token), { method, credentials: "omit",
        headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
      const d = await r.json().catch(() => null);
      if (!r.ok) throw new Error((d && typeof d.detail === "string" && d.detail) || "Bir sorun oldu.");
      return d;
    };
    let p;
    try { p = await call("GET"); }
    catch (e) { $("panel").replaceChildren(el("div", { class: "card" }, [say(e.message, "err")])); return; }
    const mine = (() => { try { return JSON.parse(read(KEY_MINE) || "null"); } catch (_) { return null; } })();
    const msg = el("div");
    const t = p.tally || { yes: 0, no: 0, options: {} };
    const kids = [el("div", { class: "phead" }, [el("h1", { text: p.title || "Plan" }),
        el("span", { class: "tag", text: p.open ? `${t.yes} kişi katılıyor` : "Kesinleşti" })]),
      (p.lines || []).length ? el("ul", { class: "summary" }, p.lines.map((x) => el("li", { text: x }))) : null];
    if (!p.open) {
      kids.push(el("p", { class: "small", text: "Bu plan kesinleşti; yanıtlar artık değişmiyor." }));
    } else {
      const name = el("input", { type: "text", maxlength: 40, placeholder: "Adın (isteğe bağlı, yalnız planı yapan görür)",
        "aria-label": "Adın", value: (mine && mine.name) || "" });
      const opts = p.options || [];
      const pick = opts.length ? chips(opts.map((o) => ({ id: o, label: `${o} · ${t.options[o] || 0}` })), false,
        mine && mine.option, null) : null;
      const send = (attend) => async () => {
        msg.replaceChildren();
        if (attend && pick && !pick.get()) return msg.append(say("Bir seçenek seç.", "err"));
        try {
          const body = { voter, name: name.value.trim() || null, attend, option: attend && pick ? pick.get() : null };
          await call("POST", body);
          store(KEY_MINE, JSON.stringify({ attend, option: body.option, name: body.name }));
          openPollPublic(token);
        } catch (e) { msg.append(say(e.message, "err")); }
      };
      if (mine) kids.push(el("p", { class: "small", text: "Yanıtın: " + (mine.attend ? "Katılıyorum" : "Katılamıyorum") + (mine.option ? " · " + mine.option : "") + ". İstersen değiştirebilirsin." }));
      if (pick) kids.push(el("b", { class: "small", text: "Hangisi sana uyar?" }), pick.node);
      kids.push(name, el("div", { class: "actions" }, [
        el("button", { type: "button", class: "btn primary", text: "Katılıyorum", onclick: send(true) }),
        el("button", { type: "button", class: "btn", text: "Katılamıyorum", onclick: send(false) })]), msg);
    }
    kids.push(el("p", { class: "muted small", text: "Bu bağlantıyı planı yapan kişi paylaştı. Kayıt gerekmez; telefon numaran sorulmaz." }));
    $("panel").replaceChildren(...kids.filter(Boolean));
  }

  // Müşteri: işin durumu ve tutarı; gördüğü tutarı onaylar (oturum gerekmez)
  async function openWorkOrderPublic(token) {
    const get = async (method, body) => {
      const r = await fetch("/v1/ie/" + encodeURIComponent(token) + (body ? "/approve" : ""), { method, credentials: "omit",
        headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
      const d = await r.json().catch(() => null);
      if (!r.ok) throw new Error((d && typeof d.detail === "string" && d.detail) || "Bir sorun oldu.");
      return d;
    };
    let w;
    try { w = await get("GET"); }
    catch (e) { $("panel").replaceChildren(el("div", { class: "card" }, [say(e.message, "err")])); return; }
    const msg = el("div");
    const lines = w.lines.map((l) => el("div", { class: "lv" }, [el("b", { text: `${l.qty} × ${l.name}` }), el("span", { class: "muted small", text: l.unit !== "0 TL" ? `${l.unit} · ${l.total}` : "" })]));
    const kids = [el("div", { class: "phead" }, [el("h1", { text: w.business }), el("span", { class: "tag", text: w.status_label })]),
      el("p", { class: "small", text: `İş #${w.no}: ${w.title}` + (w.due_on ? ` · teslim ${dmy(w.due_on)}` : "") }),
      section("Kalemler", lines.length ? [...lines, el("div", { class: "lv" }, [el("b", { text: "Toplam: " + w.total })])]
        : [el("p", { class: "muted small", text: "İşletme henüz kalem yazmadı." })])];
    if (w.approved) kids.push(el("p", { class: "small", text: `${w.total} tutarını onayladın.` }));
    if (w.can_approve) {
      const ok = el("button", { type: "button", class: "btn primary", text: `${w.total} tutarını onaylıyorum`, onclick: async () => {
        ok.disabled = true; msg.replaceChildren();
        try { await get("POST", { total_kurus: w.total_kurus }); openWorkOrderPublic(token); }
        catch (e) { ok.disabled = false; msg.append(say(e.message, "err")); }
      } });
      kids.push(el("div", { class: "actions" }, [ok]), msg);
    }
    kids.push(el("p", { class: "muted small", text: "Fiyatları işletme yazdı. Ödemeyi işletmeyle konuşursun; platform ödeme almaz. Kalemler değişirse onay düşer ve yeniden sorulur." }));
    $("panel").replaceChildren(...kids);
  }

  /* ---------- Abonelik ve paket: tanım (kaç kullanım, kaç gün, fiyat) → satış → kullanım (−1) → yenileme ---------- */
  async function openPackages(opts) {
    const o = opts || {};
    let v, b, listingId, canWrite = true, title;
    try {
      if (o.memberId) {
        v = await api("GET", `/v1/memberships/${encodeURIComponent(o.memberId)}/packages`);
        b = v; listingId = v.listing_id; canWrite = v.can_write; title = v.business;
      } else {
        v = await api("GET", "/v1/packages" + (o.listingId ? "?listing_id=" + encodeURIComponent(o.listingId) : ""));
        b = v.board; listingId = v.listing_id; title = v.name;
      }
    } catch (e) { $("panel").replaceChildren(el("div", { class: "card" }, [say(e.message, "err")])); return; }
    const again = (extra) => openPackages({ ...o, ...(extra || {}) });
    const parts = [el("div", { class: "phead" }, [el("h1", { text: "Abonelik ve paketler" }),
      b && b.renew_soon ? el("span", { class: "tag unverified", text: b.renew_soon + " yenileme yaklaştı" }) : (title ? el("span", { class: "tag", text: title }) : null)].filter(Boolean))];
    if (!b) {
      parts.push(el("div", { class: "card" }, [el("p", { class: "small", text: "Paketler işletme sayfana bağlıdır. Önce sayfanı kur." }), el("a", { class: "btn", href: "/", text: "Sayfa kur" })]));
      $("panel").replaceChildren(...parts); return;
    }
    parts.push(el("p", { class: "muted small", text: "Müşterine sattığın kullanım hakkının kaydı (ör. 10 seans, aylık abonelik). Ödemeyi müşteri sana yapar; platform para tutmaz. Fiyatı sen yazarsın; satış tutarı gelir-gider defterine yazılmayı bekler. Kullanım silinmez, yanlışı geri alırsın." }));
    if (!o.memberId && v.pages && v.pages.length > 1) {
      const pc = chips(v.pages.map((p) => ({ id: p.listing_id, label: p.name })), false, listingId, null,
        () => { const id = pc.get(); if (id && id !== listingId) again({ listingId: id }); });
      parts.push(pc.node);
    }
    // tanımlar
    const planBox = el("div");
    const plans = b.plans.map((p) => {
      const row = el("div", { class: "lv" }, [el("b", { text: p.name }), el("span", { class: "muted small", text: [p.text, p.price].filter(Boolean).join(" · ") })]);
      if (canWrite) {
        const msg = el("div");
        const sell = el("button", { type: "button", class: "chip", text: "Sat", onclick: () => planBox.replaceChildren(pkgSellForm(b, p, async (body) => { await api("POST", "/v1/packages", body); again(); }, () => planBox.replaceChildren())) });
        const edit = el("button", { type: "button", class: "chip", text: "Düzenle", onclick: () => planBox.replaceChildren(pkgPlanForm(b, p, async (body) => {
          await api("PUT", `/v1/packages/plans/${encodeURIComponent(p.id)}`, { listing_id: listingId, ...body }); again(); }, () => planBox.replaceChildren())) });
        const arc = el("button", { type: "button", class: "chip esc", text: "Satıştan kaldır", onclick: async () => {
          arc.disabled = true;
          try { await api("DELETE", `/v1/packages/plans/${encodeURIComponent(p.id)}`); again(); }
          catch (e) { arc.disabled = false; msg.append(say(e.message, "err")); }
        } });
        row.append(el("div", { class: "chips" }, [sell, edit, arc]), msg);
      }
      return row;
    });
    if (canWrite) plans.push(el("div", { class: "actions" }, [el("button", { type: "button", class: "btn" + (b.plans.length ? "" : " primary"), text: "+ Yeni paket tanımı", onclick: () =>
      planBox.replaceChildren(pkgPlanForm(b, null, async (body) => { await api("POST", "/v1/packages/plans", { listing_id: listingId, ...body }); again(); }, () => planBox.replaceChildren())) })]));
    parts.push(section("Sattığın paketler", [...(b.plans.length ? plans : [el("p", { class: "muted small", text: "Henüz paket tanımın yok. Ör. “10 seans pilates”, “Aylık bakım aboneliği”." }), ...plans]), planBox]));
    // satılanlar
    parts.push(section("Müşterilerin paketleri", b.items.length ? b.items.map((i) => pkgCard(i, canWrite, () => again()))
      : [el("p", { class: "muted small", text: "Satılmış paket yok." })]));
    if (o.memberId) parts.push(el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: "İşletmeye dön", onclick: () => openMembership(o.memberId) })]));
    $("panel").replaceChildren(...parts);
  }

  const pkgEnds = (i) => !i.ends_on ? "süresiz" : i.days_left > 0 ? `${dmy(i.ends_on)} bitiyor (${i.days_left} gün)` : i.days_left === 0 ? "bugün bitiyor" : dmy(i.ends_on) + " bitti";
  function pkgCard(i, canWrite, done) {
    const box = el("div", { class: "lv" + (i.low || i.renew_soon ? " hot" : "") });
    const left = i.remaining === null ? "Sınırsız kullanım" : `${i.remaining} / ${i.uses} hak kaldı`;
    box.append(el("b", { text: `${i.customer_name || "Müşteri"} · ${i.name}` }),
      el("span", { class: "muted small", text: [left, pkgEnds(i), i.price, i.last_used ? "son kullanım " + dmy(i.last_used.slice(0, 10)) : null].filter(Boolean).join(" · ") }),
      el("div", { class: "chips" }, [el("span", { class: "tag" + (i.state === "active" ? "" : " unverified"), text: i.state_label }),
        i.renewed ? el("span", { class: "tag shared", text: "Yenilendi" }) : null,
        i.renew_soon ? el("span", { class: "tag unverified", text: "Yenileme yaklaştı" }) : null].filter(Boolean)));
    const msg = el("div");
    const act = (label, cls, fn) => {
      const btn = el("button", { type: "button", class: "chip" + (cls ? " " + cls : ""), text: label, onclick: async () => {
        btn.disabled = true; msg.replaceChildren();
        try { await fn(); } catch (e) { btn.disabled = false; msg.append(say(e.message, "err")); }
      } });
      return btn;
    };
    const acts = [];
    if (canWrite && i.state === "active") acts.push(act("Kullandı (−1)", "", async () => { await api("POST", `/v1/packages/${encodeURIComponent(i.id)}/use`, {}); done(); }));
    if (canWrite && i.renewable) acts.push(act(i.renew_soon || ["expired", "used_up"].includes(i.state) ? "Yenile" : "Şimdiden yenile", "", async () => { await api("POST", `/v1/packages/${encodeURIComponent(i.id)}/renew`); done(); }));
    if (canWrite && i.state !== "cancelled") {
      acts.push(act(i.linked ? "Yeni müşteri bağlantısı" : "Müşteriye bağlantı", "", async () => {
        const r = await api("POST", `/v1/packages/${encodeURIComponent(i.id)}/link`);
        const copy = el("button", { type: "button", class: "chip", text: "Bağlantıyı kopyala", onclick: async () => {
          try { await navigator.clipboard.writeText(r.url); copy.textContent = "Kopyalandı"; } catch (_) { copy.textContent = r.url; }
        } });
        msg.append(el("div", { class: "chips" }, [r.wa ? el("a", { class: "btn wa", target: "_blank", rel: "noopener noreferrer", href: r.wa, text: "WhatsApp'tan gönder" }) : null, copy].filter(Boolean)),
          el("p", { class: "muted small", text: "Mesajı sen gönderirsin. Yeni bağlantı eskisini geçersiz kılar." }));
      }));
    }
    acts.push(act("Kullanımlar", "", async () => {
      const d = await api("GET", `/v1/packages/${encodeURIComponent(i.id)}/uses`);
      const rows = d.uses.map((u) => {
        const r = el("div", { class: "chips" }, [el("span", { class: "muted small", text: [new Date(u.at).toLocaleString("tr-TR", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }),
          u.kind === "undo" ? "geri alındı (ters kayıt)" : "kullandı", u.note, u.reversed ? "düzeltildi" : null].filter(Boolean).join(" · ") })]);
        if (canWrite && u.kind === "use" && !u.reversed) r.append(act("Yanlış, geri al", "esc", async () => { await api("POST", `/v1/packages/uses/${encodeURIComponent(u.id)}/undo`); done(); }));
        return r;
      });
      msg.replaceChildren(...(rows.length ? rows : [el("p", { class: "muted small", text: "Henüz kullanım yok." })]));
    }));
    if (canWrite && ["active", "upcoming"].includes(i.state)) acts.push(act("İptal et", "esc", async () => { await api("POST", `/v1/packages/${encodeURIComponent(i.id)}/cancel`); done(); }));
    box.append(el("div", { class: "chips" }, acts), msg);
    return box;
  }

  // Paket tanımı kartı: ad → kaç kullanım (seçenek) → kaç gün (seçenek) → fiyat (sen yazarsın)
  function pkgPlanForm(b, p, submit, cancel) {
    const x = p || {};
    const name = el("input", { type: "text", maxlength: 80, placeholder: "Paketin adı (ör. 10 seans pilates)", "aria-label": "Paket adı", value: x.name || "" });
    const usesC = chips([{ id: "", label: "Sınırsız" }, ...b.use_choices.map((n) => ({ id: String(n), label: n + " kullanım" }))], false, x.name ? String(x.uses || "") : "10", null);
    const usesOther = el("input", { type: "number", min: 1, max: 1000, placeholder: "Başka sayı", "aria-label": "Kullanım sayısı" });
    const daysC = chips([{ id: "", label: "Süresiz" }, ...b.day_choices.map((n) => ({ id: String(n), label: n === 7 ? "1 hafta" : n === 30 ? "1 ay" : n === 90 ? "3 ay" : n === 180 ? "6 ay" : n === 365 ? "1 yıl" : n + " gün" }))],
      false, x.name ? String(x.days || "") : "30", null);
    const price = el("input", { type: "text", inputmode: "decimal", maxlength: 16, placeholder: "Fiyat (TL), ör. 2.500", "aria-label": "Fiyat",
      value: x.price_kurus ? (x.price_kurus / 100).toFixed(2).replace(".", ",") : "" });
    const msg = el("div");
    const save = el("button", { type: "button", class: "btn primary", text: p ? "Kaydet" : "Tanımı ekle", onclick: async () => {
      msg.replaceChildren();
      if (!name.value.trim()) return msg.append(say("Paketin adını yaz.", "err"));
      const uses = usesOther.value ? Number(usesOther.value) : (usesC.get() ? Number(usesC.get()) : null);
      const days = daysC.get() ? Number(daysC.get()) : null;
      if (!uses && !days) return msg.append(say("Kullanım sayısı ya da süre seç (ikisi birden sınırsız olamaz).", "err"));
      save.disabled = true;
      try { await submit({ name: name.value.trim(), uses, days, price: price.value.trim() || null }); }
      catch (e) { save.disabled = false; msg.append(say(e.message, "err")); }
    } });
    return el("div", { class: "card" }, [sec(p ? p.name + " düzenle" : "Yeni paket tanımı", "Fiyatı sen yazarsın; tahmin edilmez. Değişiklik satılmış paketleri etkilemez.", [
      el("span", { class: "help", text: "Adı" }), name,
      el("span", { class: "help", text: "Kaç kullanım?" }), usesC.node, usesOther,
      el("span", { class: "help", text: "Ne kadar geçerli?" }), daysC.node,
      el("span", { class: "help", text: "Fiyat (isteğe bağlı)" }), price,
      el("div", { class: "actions" }, [save, el("button", { type: "button", class: "btn", text: "Vazgeç", onclick: cancel })]), msg])]);
  }

  // Satış kartı: kime (isteğe bağlı) → ne zaman başlıyor
  function pkgSellForm(b, p, submit, cancel) {
    const cname = el("input", { type: "text", maxlength: 60, placeholder: "Müşterinin adı", "aria-label": "Müşteri" });
    const cphone = el("input", { type: "tel", maxlength: 20, placeholder: "Müşterinin cep numarası (isteğe bağlı)", "aria-label": "Numara" });
    const start = chips([{ id: "0", label: "Bugün başlar" }, { id: "1", label: "Yarın" }, { id: "7", label: "1 hafta sonra" }], false, "0", null);
    const msg = el("div");
    const save = el("button", { type: "button", class: "btn primary", text: "Satışı kaydet", onclick: async () => {
      msg.replaceChildren();
      const d = new Date(b.today + "T12:00:00"); d.setDate(d.getDate() + Number(start.get() || 0));
      const iso = d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
      save.disabled = true;
      try { await submit({ plan_id: p.id, customer_name: cname.value.trim() || null, customer_phone: cphone.value.trim() || null, starts_on: iso }); }
      catch (e) { save.disabled = false; msg.append(say(e.message, "err")); }
    } });
    return el("div", { class: "card" }, [sec(p.name + " sat", [p.text, p.price].filter(Boolean).join(" · ") + ". Ödemeyi müşteri sana yapar.", [
      el("span", { class: "help", text: "Kime?" }), cname, cphone,
      el("span", { class: "help", text: "Ne zaman başlıyor?" }), start.node,
      el("div", { class: "actions" }, [save, el("button", { type: "button", class: "btn", text: "Vazgeç", onclick: cancel })]), msg])]);
  }

  // Müşteri: kalan hak ve bitiş günü (oturum gerekmez; yalnız görür)
  async function openPackagePublic(token) {
    let p;
    try {
      const r = await fetch("/v1/pk/" + encodeURIComponent(token), { credentials: "omit" });
      p = await r.json().catch(() => null);
      if (!r.ok) throw new Error((p && typeof p.detail === "string" && p.detail) || "Bir sorun oldu.");
    } catch (e) { $("panel").replaceChildren(el("div", { class: "card" }, [say(e.message, "err")])); return; }
    const left = p.remaining === null ? "Sınırsız kullanım" : `${p.remaining} hakkın kaldı (${p.used} / ${p.uses} kullanıldı)`;
    $("panel").replaceChildren(
      el("div", { class: "phead" }, [el("h1", { text: p.business }), el("span", { class: "tag" + (p.state === "active" ? "" : " unverified"), text: p.state_label })]),
      el("p", { class: "small", text: p.name }),
      section("Durum", [el("div", { class: "lv" }, [el("b", { text: left }),
        el("span", { class: "muted small", text: (p.ends_on ? `${dmy(p.starts_on)} – ${dmy(p.ends_on)}` : `${dmy(p.starts_on)} başladı · süresiz`) })])]),
      section("Kullandığın günler", p.used_on.length ? [el("p", { class: "small", text: p.used_on.map(dmy).join(", ") })] : [el("p", { class: "muted small", text: "Henüz kullanım yok." })]),
      el("p", { class: "muted small", text: "Bu kaydı işletme tutar. Bir yanlışlık görürsen işletmeye söyle. Ödemeyi işletmeyle konuşursun; platform ödeme almaz." }));
  }

  /* Üyenin işletme ekranı: yalnız izinli bölümler */
  async function openMembership(id) {
    let v;
    try { v = await api("GET", "/v1/memberships/" + encodeURIComponent(id)); }
    catch (e) { $("panel").replaceChildren(el("div", { class: "card" }, [say(e.message, "err")])); return; }
    const m = v.member;
    afterAct = () => openMembership(id);
    const leave = el("button", { type: "button", class: "chip esc", text: "Ekipten ayrıl", onclick: async () => {
      leave.disabled = true;
      try { await api("DELETE", "/v1/members/" + encodeURIComponent(id)); go("/panelim"); } catch (_) { leave.disabled = false; }
    } });
    const parts = [el("div", { class: "phead" }, [el("h1", { text: m.business }), el("span", { class: "tag shared", text: m.role_label + (m.resource ? " · " + m.resource : "") })])];
    if (v.bookings) parts.push(bookingRequests(v.bookings, true, { decide: v.can_decide ? (bid) => `/v1/memberships/${encodeURIComponent(id)}/bookings/${encodeURIComponent(bid)}/decide` : null,
      note: v.can_decide ? "Müşterinin bıraktığı bilgiler yalnız bu işletmenin işi için." : "Yalnız görüntüleme iznin var." }));
    if (v.orders) parts.push(orderRequests(v.orders, { readOnly: true }));
    if (v.leaves) parts.push(memberLeaves(id, v.leaves));
    if (v.workorders) parts.push(section("İş emirleri", [el("div", { class: "actions" }, [
      el("button", { type: "button", class: "btn", text: "İşleri aç", onclick: () => openWorkOrders({ memberId: id }) })])]));
    if (v.packages) parts.push(section("Abonelik ve paketler", [el("div", { class: "actions" }, [
      el("button", { type: "button", class: "btn", text: "Paketleri aç", onclick: () => openPackages({ memberId: id }) })])]));
    if (v.cashbook) parts.push(section("Gelir-gider defteri", [el("div", { class: "actions" }, [
      el("button", { type: "button", class: "btn", text: "Defteri aç", onclick: () => openCashbook({ memberId: id }) })])]));
    parts.push(el("p", { class: "muted small", text: "İzinlerin: " + (m.perm_labels || []).join(", ") + ". " +
      (m.access_until ? new Date(m.access_until).toLocaleDateString("tr-TR", { day: "numeric", month: "long" }) + " tarihine kadar." : "") }), el("div", { class: "actions" }, [leave]));
    $("panel").replaceChildren(...parts);
  }

  /* Sayfa görselleri (086): tarayıcı kırpar, küçültür ve JPEG'e çevirir; fotoğrafın konum ve cihaz bilgisi dosyayla gitmez. */
  const PIC_SIZE = { logo: [320, 320], cover: [1200, 480], item: [800, 600] };
  // Logo bütünüyle sığar (kenarı beyaz kalır); kapak ve kalem görseli çerçeveyi doldurur, taşan kenar kırpılır
  const picBlob = (file, kind) => toJpeg(file, (iw, ih) => {
    const [w, h] = PIC_SIZE[kind];
    return [{ w, h, k: (kind === "logo" ? Math.min : Math.max)(w / iw, h / ih) }];
  });
  function picField(intentId, kind, label, now, set) {
    let id = now || null;
    const file = el("input", { type: "file", accept: "image/*", hidden: true, "aria-label": label });
    const box = el("div", { class: "pic pic-" + kind });
    const msg = el("div");
    const paint = (busy) => box.replaceChildren(...[
      id ? el("img", { src: picUrl(id), alt: label }) : null,
      el("button", { type: "button", class: "chip small", disabled: !!busy, text: busy ? "Yükleniyor…" : id ? `${label}: değiştir` : `+ ${label}`, onclick: () => file.click() }),
      id && !busy ? el("button", { type: "button", class: "chip esc small", text: "Kaldır", "aria-label": `${label}: kaldır`, onclick: () => { id = null; set(null); paint(); } }) : null, file, msg].filter(Boolean));
    file.addEventListener("change", async () => {
      const f = file.files[0];
      file.value = "";
      if (!f) return;
      msg.replaceChildren(); paint(true);
      try {
        const r = await fetch(`/v1/jobs/${encodeURIComponent(intentId)}/booking/image?kind=${kind}`, { method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "image/jpeg" }, body: await picBlob(f, kind) });
        const x = await r.json().catch(() => null);
        if (!r.ok) throw new Error(errorText(r.status, x));
        id = x.id; set(id);
      } catch (e) { msg.append(say(e.message, "err")); }
      paint();
    });
    paint();
    return box;
  }

  const TYPE_ASKED = new Map();   // iş + ad + tanıtım → tür önerileri (form yeniden çizilince modele tekrar sorulmaz)

  function bookingForm(d, v) {
    const s = v.setup || {};
    const cat = {};
    for (const c of v.catalog || []) cat[c.key] = c;
    const MIN = v.minutes || [15, 30, 45, 60, 90, 120];
    // Kalem türleri (045): her kalemin kendi türü ve alanları; alanlar türün kaydından (sunucu), kodda şablon yok
    const IKINDS = Object.assign({}, v.kinds || {});
    const KIND_CHOICES = v.kind_choices || [];
    const kindOf = (k) => (k && (IKINDS[k] || KIND_CHOICES.find((c) => c.key === k))) || null;
    let teamReady = false;   // ekip bölümü kurulunca hizmet işaretleri ekip satırlarını tazeler
    // Formun sözleri sayfa türüne göre sunucudan gelir (işletme: müşteri/hizmet; rol: rolün dili ve konuları)
    const P = Object.assign({ audience: "Müşterilerin", name_hint: "Sayfanın adı", booking_label: "Randevu alınsın",
      quote_label: "Mesaj / teklif isteği bıraksın", offer_title: "Sundukların",
      offer_help: "İşaretle; istersen fiyatını ve birimini yaz, seçenek ekle. Fiyatı yalnız sen belirlersin.",
      add_hint: "Listede yoksa yaz", hours_title: "Çalışma günleri ve saatleri", place_label: "Yer",
      sub: "Birkaç seçim yeter. Her isteği sen yanıtlarsın." }, v.profile || {});
    const form = el("div", { class: "card bk-form" }, [
      el("h3", { text: (v.published ? "Sayfanı düzenle" : "Sayfanı kuralım") + (v.role_label ? ` · ${v.role_label}` : "") }),
      el("p", { class: "sub", text: P.sub }),
      v.link_only ? el("p", { class: "say small", text: "Bu rol özel nitelikli. Sayfan yalnız paylaştığın bağlantıyla açılır; platformda aramada ve eşleşmede çıkmaz." }) : null,
    ].filter(Boolean));

    // 1) İşletme
    const name = el("input", { type: "text", maxlength: 80, placeholder: P.name_hint, "aria-label": "Sayfanın adı", value: s.business_name || "" });
    const intro = el("textarea", { maxlength: 300, rows: 2, placeholder: "Kısa tanıtım (isteğe bağlı)", "aria-label": "Kısa tanıtım" });
    intro.value = s.intro || "";
    let type = cat[s.business_type] ? s.business_type : "diger";
    // Rolün türü belliyse yalnız o tür ve alt türleri gelir; belli değilse (kişisel sayfa) tür yazılanlardan bulunur
    const realTypes = (v.catalog || []).filter((c) => c.key !== "diger");
    const SEC = {};   // adım → bölüm (adımlar sunucudan: v.steps, modül kaydına göre)
    /* Tür: hazır liste yok. Ad, tanıtım ya da sunulanlar yazılınca sunucu katalogdan yakın türleri, uyan yoksa modelin
       tanımladığı yeni türü getirir; kullanıcı bir dokunuşla seçer ya da kendisi yazar. Kişisel sayfada ad tür aramaya
       girmez (bir insanın adıdır). Türü belli rolün sayfası o türle gelir. */
    /* Meslek kısıtı (107): hangi türde neyin kapalı olduğu ve hangi sicil numarasının istendiği sunucudan gelir (cat[k].limits).
       Fiyatın kapalı olduğu türde fiyat alanları (.pr) hiç görünmez, yazılmışsa gönderilmez. */
    const limits = () => (cat[type] || {}).limits || {};
    const shut = (x) => (limits().closed || []).includes(x);
    const licenseIn = el("input", { type: "text", maxlength: 60, value: s.license_no || "" });
    const licenseName = el("span", { class: "help" }), licenseSay = el("div");
    const limitBox = el("div", { class: "bk-limits" });
    function paintLimits() {
      const m = limits(), l = m.license;
      form.classList.toggle("no-price", shut("price"));
      licenseSay.replaceChildren(...(l && l.check && v.license ? [say(v.license.say, v.license.state === "rejected" || v.license.state === "revoked" ? "err" : "sys")]
        : l && l.check ? [say("Kanun, bu belge kontrol edilmeden sayfanın yayınlanmasına izin vermiyor. Numaranı yaz, ekibimiz resmî kayıttan ücretsiz kontrol etsin.", "sys")] : []));
      if (l) { licenseName.textContent = `${l.label} (yayınlamak için gerekli, sayfanda görünür)`; licenseIn.placeholder = l.hint || l.label; licenseIn.setAttribute("aria-label", l.label); }
      limitBox.replaceChildren(...[l ? licenseName : null, l ? licenseIn : null, l && l.check ? licenseSay : null, m.why ? el("p", { class: "muted small", text: m.why }) : null].filter(Boolean));
      if (SEC.offer) { const h = SEC.offer.querySelector(":scope > .help"); if (h) h.textContent = shut("price") ? "İşaretle ya da kendi konunu ekle. Bu meslekte fiyat yazılmaz." : P.offer_help; }
    }
    let typeMine = !!v.saved && type !== "diger";   // işletmenin kendi seçimi: öneri bunu değiştirmez
    let typeShown = realTypes.map((c) => c.key), typeSeq = 0, ownOpen = P.role && P.find_type && !realTypes.length;
    const firstPicks = new Set((s.services || []).map((x) => x.name));
    const typeRow = el("div", { class: "chips" });
    const typeSay = el("div", { class: "say small", role: "status" });
    const ownType = el("input", { type: "text", maxlength: 40, placeholder: "Ne iş yapıyorsun? (örn: kombi servisi)", "aria-label": "İşletme türünü kendin yaz" });
    const ownGo = el("button", { type: "button", class: "chip", text: "Bul", onclick: () => askTypes(ownType.value) });
    const ownRow = el("div", { class: "row add-svc", hidden: true }, [ownType, ownGo]);
    ownType.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); askTypes(ownType.value); } });
    function paintTypes() {
      ownRow.hidden = !ownOpen;
      typeRow.replaceChildren(...[...typeShown.map((k) => el("button", { type: "button", class: "chip" + (k === type ? " on" : ""),
        "aria-pressed": k === type ? "true" : "false", text: cat[k].label,
        onclick: () => { typeMine = true; setType(k === type ? "diger" : k); } })),
      !P.find_type || (ownOpen && !typeShown.length) ? null : el("button", { type: "button", class: "chip esc", text: typeShown.length ? "Başka bir iş" : "Kendim yazayım", "aria-expanded": ownOpen ? "true" : "false",
        onclick: () => { ownOpen = !ownOpen; paintTypes(); if (ownOpen) ownType.focus(); } })].filter(Boolean));
    }
    const H = v.hours;          // boş formun gün ve saatleri (sunucudan)
    let hoursMine = false, setHours = null;   // işletme saatlere dokundu mu; saat adımı çizilince dolar
    function setType(k) {
      if (k !== type) { type = k; paintServices(true); paintLimits(); setCaps(capChips.get()); }
      // Yeni işletme sayfasında türün önerdikleri açılanlara eklenir; kendi seçtiyse ve rol sayfasında yalnız öneri olarak kalır
      const sg = v.saved || capsMine || P.role ? [] : suggestedFor().filter((c) => !capChips.get().includes(c));
      if (sg.length) setCaps([...capChips.get(), ...sg]); else itemsChanged();
      if (!v.saved && !hoursMine && setHours) setHours((cat[k] || {}).hours || H);   // bu türdeki işletmelerin saatleri
      paintTypes(); showType();
      if (teamReady) paintTeam();
    }
    // Bulunan tür, işin denkleminde (sağ panel) hemen görünür; kaydedince sunucudan gelir
    function showType() {
      const dd = document.querySelector(".eqbox dd.eq-tur");
      if (!dd) return;
      const t = type !== "diger" && cat[type];
      dd.textContent = t ? t.label : "henüz belli değil"; dd.classList.toggle("muted", !t);
    }
    async function askTypes(own) {
      const q = { name: P.role ? "" : name.value.trim().replace(/\s+/g, " "), intro: intro.value.trim().replace(/\s+/g, " "), own: (own || "").trim().replace(/\s+/g, " "),
        // sunulanlar yalnız tür bilinmiyorken sorulur (her işaret yeni soru olmasın)
        items: type === "diger" ? [...chosen.keys()].slice(0, 8) : [] };
      if (!P.find_type || Math.max(q.name.length, q.own.length, q.intro.length, ...q.items.map((x) => x.length)) < 2) return;
      const key = d.intent_id + JSON.stringify(q);
      if (key === askTypes.last) return;
      askTypes.last = key;
      const seq = ++typeSeq;
      typeSay.replaceChildren(say("Ne iş yaptığına bakıyorum…"));
      let r = TYPE_ASKED.get(key);
      if (!r) {
        try { r = await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/booking/types`, q); }
        catch (e) { if (seq === typeSeq) { askTypes.last = null; typeSay.replaceChildren(say(e.message, "err")); } return; }
        TYPE_ASKED.set(key, r);
      }
      if (seq !== typeSeq) return;   // bu arada ad değişti: yeni soru yolda
      for (const c of r.types) cat[c.key] = c;
      typeShown = [...new Set([...(typeMine && type !== "diger" ? [type] : []), ...r.types.map((c) => c.key)])];
      // seçtiği hizmet varsa bilinen tür kendiliğinden değişmez; tür hiç yoksa yazdığı kalemler zaten yerinde kalır
      const untouched = type === "diger" || ![...chosen.keys()].some((n) => !firstPicks.has(n));
      typeSay.replaceChildren();
      if (q.own && r.pick) { typeMine = true; ownOpen = false; ownType.value = ""; setType(r.pick); }
      else if (r.pick && !typeMine && untouched) setType(r.pick);
      else { if (type !== "diger" && !typeShown.includes(type)) typeShown.unshift(type); if (r.types.some((c) => c.key === type)) paintServices(false); paintTypes(); }
      if (!r.types.length) typeSay.append(say(P.role ? "Türünü çıkaramadım. Ne yaptığını kendin yazabilir ya da böyle devam edebilirsin." : "Türünü adından çıkaramadım. Yaptığın işi kendin yazabilir ya da böyle devam edebilirsin."));
    }
    let typeTimer = null;
    const typeSoon = () => { clearTimeout(typeTimer); typeTimer = setTimeout(() => askTypes(), 1500); };
    for (const i of [name, intro]) {
      i.addEventListener("input", typeSoon);
      // Alandan çıkaran dokunuş "İleri" olabilir: ekran o anda değişirse düğme yerinden kayar ve dokunuş boşa gider
      i.addEventListener("change", () => { clearTimeout(typeTimer); typeTimer = setTimeout(() => askTypes(), 250); });
    }
    const pics = { logo: s.logo || null, cover: s.cover || null };
    const picShown = () => { if (v.saved) pagePreview(d, collect()); };   // yüklenen görsel önizlemede hemen görünür
    const picBox = v.link_only ? null : el("div", { class: "pics" }, [
      el("span", { class: "help", text: "Logo ve kapak görseli (isteğe bağlı). Kapak, bağlantını paylaşınca da görünür." }),
      el("div", { class: "row" }, [["logo", "Logo"], ["cover", "Kapak"]].map(([k, l]) => picField(d.intent_id, k, l, pics[k], (id) => { pics[k] = id; picShown(); }))),
      el("span", { class: "help", text: "Yalnız kullanma hakkın olan görselleri yükle; birinin yüzü görünüyorsa iznini al." })]);
    SEC.page = sec("Sayfa", null, [name, intro, ...(picBox ? [picBox] : []), ...(P.find_type || realTypes.length > 1
      ? [el("span", { class: "help", text: !P.find_type ? "Tür (isteğe bağlı)" : P.role
        ? "Ne yapıyorsun? Yazarsan sana uyan hizmetleri getiririm (isteğe bağlı)"
        : "Yaptığın iş: adından ve tanıtımından bulunur, istersen değiştir" }), typeRow, ownRow, typeSay] : []), limitBox]);
    paintLimits();

    // 2) Sayfada neler olsun: randevu ve/veya teklif isteği
    const UNITS = [...(v.units || [])];   // öneriler: işlem kaydından, bu türde kullanılanlar önce (081); işletme kendi birimini ekler (083)
    // Seçenekler sunucunun modül kaydından gelir (yeni modül = yeni seçenek; burada sabit liste yok)
    const capOpts = P.modules || [{ id: "booking", label: P.booking_label }, { id: "quote", label: P.quote_label }];
    let capsMine = false;   // işletme bir yeteneğe dokundu mu
    let goodsAsked = false; // hepsi hizmetken de sipariş/kiralama isteyen kendisi açar
    const capTouch = () => { capsMine = true; paintCaps(); };
    /* Seçenekler sunulanlara göre gelir: hizmet sayfasında ürün modülleri (sipariş, kiralama) sorulmaz. Ürün olduğu bilinen
       kalem yoksa ve kalemlerin çoğu hizmetse sayfa hizmet sayfasıdır; ne olduğu bilinmeyen tek kalem bunu değiştirmez.
       Türü bunu öneren, kullanıcının kendi istediği ya da kaydettiği (taslak, yayında, yayından kalkmış) seçenek kalır. */
    const allServices = () => {
      const all = [...chosen.keys()].map(nature);
      return !all.includes(false) && all.filter((x) => x === true).length * 2 > all.length;
    };
    const capAllowed = (o) => !o.goods || goodsAsked || !allServices() || suggestedAll().includes(o.id)
      || (v.saved && (s.capabilities || []).includes(o.id));
    const capList = () => capOpts.filter(capAllowed).map((o) => (o.id === "quote" && shut("quote") ? { ...o, label: "Mesaj bırakabilsin" } : o));
    const suggestedAll = () => ((cat[type] || {}).suggested || v.suggested || []);
    const suggestedFor = () => suggestedAll().filter((k) => capOpts.some((o) => o.id === k));
    let capShown = "";      // çizili seçenekler (değişmediyse yeniden çizilmez)
    let capChips = { node: el("div"), get: () => s.capabilities || ["booking"] };
    const caps = () => { const ok = capList().map((o) => o.id); const on = capChips.get(); return ok.filter((k) => on.includes(k)); };
    function drawCaps(keys) {
      const opts = capList();
      const fresh = chips(opts, true, keys, null, capTouch);
      capChips.node.replaceWith(fresh.node); capChips = fresh; capShown = opts.map((o) => o.id).join();
    }
    function setCaps(keys) { drawCaps(keys); paintCaps(); }
    const hasBooking = () => caps().includes("booking");
    const hasOrder = () => caps().includes("order");
    const hasRental = () => caps().includes("rental");
    // Modül önerisi: türün ve cümlenin önerdiği yetenekler (sunucu, modül kaydından); kullanıcı seçer
    const sugBox = el("div", { class: "sugg-caps" });
    function paintSuggest() {
      const sg = suggestedFor(), cur = caps();
      const same = sg.length === cur.length && sg.every((k) => cur.includes(k));
      const lbl = sg.map((k) => (capOpts.find((o) => o.id === k) || {}).label).filter(Boolean).join(", ");
      const hidden = capOpts.filter((o) => !capAllowed(o));
      sugBox.replaceChildren(...(sg.length && !same ? [el("span", { class: "help", text: (type !== "diger" ? "Bu tür için önerilen: " : "Önerilen: ") + lbl }),
        el("button", { type: "button", class: "chip esc small", text: "Öneriyi uygula", onclick: () => { capsMine = true; setCaps(sg); } })] : []),
      ...(hidden.length ? [el("span", { class: "help", text: "Sundukların hizmet olduğu için ürüne özel seçenekleri sormadım." }),
        el("button", { type: "button", class: "chip esc small", text: "Onları da göster", onclick: () => { goodsAsked = true; itemsChanged(); } })] : []));
    }
    // Sunulanlar ya da tür değişti: seçenekler ve adımlar yeniden hesaplanır (yazılan alan odağını kaybetmez)
    function itemsChanged() {
      if (capList().map((o) => o.id).join() !== capShown) drawCaps(capChips.get());
      paintSuggest();
      if (ready) paintRail();
    }
    let ready = false;      // adımlar kurulunca
    // 3) Sunduklarım: hizmet ya da ürün; birim, isteğe bağlı fiyat, seçenekler (varyant), randevu için süre
    const chosen = new Map((s.services || []).map((x) => [x.name, { minutes: x.minutes ?? null, unit: x.unit || null,
      price_try: x.price_try ?? null, stock: x.stock ?? null, rent_units: x.rent_units ?? null, variants: (x.variants || []).map((y) => ({ ...y })),
      kind: x.kind || null, service: x.service ?? null, photo: x.photo || null, specs: (x.specs || []).map((y) => ({ ...y, v: Array.isArray(y.v) ? [...y.v] : y.v })), seats: x.seats ?? null, when: x.when || null }]));
    const stockInput = (label, val) => {
      const i = el("input", { type: "number", min: 0, max: 100000, step: 1, inputmode: "numeric", placeholder: "Stok", "aria-label": label,
        title: "Boş bırakırsan sınırsız" });
      if (val != null) i.value = String(val);
      return i;
    };
    /* Kalem hizmet mi, ürün mü? Kullanıcının işareti; yoksa sunucunun adından ve türünden bildiği. Kişi ve rol
       sayfasında söylenmedikçe hizmettir (konu). null: belli değil, ürün alanları da sorulabilir. */
    const NATURES = Object.assign({}, v.natures || {});
    const natureKnown = (n) => {
      const st = chosen.get(n);
      if (st && st.service != null) return st.service;
      if (NATURES[n] != null) return NATURES[n];
      for (const c of Object.values(cat)) for (const y of c.services || []) if (y.name === n && y.service != null) return y.service;
      return null;
    };
    const nature = (n) => natureKnown(n) ?? (P.role ? true : null);
    drawCaps(s.capabilities || ["booking"]);
    SEC.caps = sec(`${P.audience} ne yapabilsin?`, "Birden fazlasını açabilirsin.", [capChips.node, sugBox]);
    // Süre (dk) hizmette türün hazır süresi ya da 30; ürün randevusuz başlar. Konularda ortak süre neyse yenisi de odur
    const startMin = (n, def) => (nature(n) === false ? null : (sameDur() || def || 30));
    const list = el("div", { class: "svc-list" });
    const custom = new Set((s.services || []).map((x) => x.name).filter((n) => !((cat[type] || {}).services || []).some((c) => c.name === n)));
    const num = (x) => (x === "" ? null : Math.max(0, Math.round(Number(x))));
    // Türün kaydındaki ya da ayarı bilinen kalemin birimi (sunucu önerir)
    const unitHint = (n) => { for (const c of [cat[type], ...Object.values(cat)]) for (const y of (c || {}).services || []) if (y.name === n && y.unit) return y.unit; return null; };
    // Kısa sözcük: "tabak", "yarım gün", "100 gr"; sunucu da aynı kuralla denetler
    const cleanUnit = (t) => {
      const u = String(t || "").trim().replace(/^\/\s*/, "").replace(/\s+/g, " ").toLocaleLowerCase("tr").replace(/\b(k?m|cm)([23])\b/, (_, a, b) => a + (b === "2" ? "²" : "³"));
      if (!/^([1-9]\d{0,3} ?)?\p{L}{1,10}[²³]?( \p{L}{1,8})?$/u.test(u) || u.length > 12 || /(^| )(tl|try|lira)( |$)/.test(u)) return null;
      return u;
    };
    function svcRow(nameText, defMin) {
      const st = chosen.get(nameText);
      const cb = el("input", { type: "checkbox", "aria-label": nameText });
      cb.checked = !!st;
      let minutes = st ? st.minutes : null;   // süresi, stoğu ve kiralık adedi kendi modülünün adımında sorulur
      const price = el("input", { type: "number", min: 0, max: 1000000, step: 10, inputmode: "numeric", placeholder: "Fiyat", "aria-label": nameText + " fiyatı (isteğe bağlı)" });
      if (st && st.price_try != null) price.value = String(st.price_try);
      // Birim: kaleme göre önerilen seçili gelir; listede yoksa işletme kendi birimini yazar
      const hint = st ? null : unitHint(nameText);
      let unitMine = !!(st && st.unit), lastUnit = (st ? st.unit : hint) || "";
      const unit = el("select", { "aria-label": nameText + " fiyat birimi" });
      const ownUnit = el("input", { type: "text", maxlength: 12, class: "own-unit", placeholder: "örn: tabak", "aria-label": nameText + " kendi birimin", hidden: true });
      const OWN = "+";
      const paintUnit = (u) => {
        lastUnit = u || "";
        if (u && !UNITS.includes(u)) UNITS.push(u);
        unit.replaceChildren(el("option", { value: "", text: "toplam" }), ...UNITS.map((x) => el("option", { value: x, text: "/ " + x })),
          el("option", { value: OWN, text: "Kendi birimim…" }));
        unit.value = lastUnit;
        ownUnit.hidden = true; unit.hidden = false;
      };
      const takeUnit = () => { if (ownUnit.hidden) return; const u = cleanUnit(ownUnit.value); paintUnit(u || lastUnit); ownUnit.value = ""; sync(); };
      paintUnit(lastUnit);
      const vars = el("div", { class: "svc-vars" });
      const variants = st ? st.variants : [];
      // Özellikler: kalemin türü (konut, gömlek, otomobil…) ve o türün alanları; işletme kendi alanını da ekler
      let kindKey = st ? st.kind || null : null;
      const specs = st ? st.specs || [] : [];
      let specsOpen = false, guessed = false;
      const specBox = el("div", { class: "svc-specs" });
      const specSay = el("div", { class: "say small" });
      const specBtn = el("button", { type: "button", class: "chip esc small", text: "+ Özellikler (oda, beden, model…)", onclick: () => {
        specsOpen = !specsOpen;
        if (specsOpen && !kindKey && kindOf(type)) kindKey = type;   // sayfanın türü alanlıysa kalem de o türden başlar
        if (specsOpen && !kindKey) guessKind();
        paintSpecs(); sync();
      } });
      async function guessKind() {
        if (guessed) return;
        guessed = true;
        specSay.replaceChildren(say("Bunun ne olduğuna bakıyorum…"));
        try {
          const r = await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/booking/kind`, { name: nameText });
          specSay.replaceChildren();
          if (r.unit && !unitMine && !unit.value && ownUnit.hidden) { paintUnit(r.unit); sync(); }
          if (r.service != null) { NATURES[nameText] = r.service; paintNature(); itemsChanged(); }
          if (r.kind) { IKINDS[r.kind.key] = r.kind; if (!kindKey) setKind(r.kind.key); }
          else specSay.append(say("Hazır alan bulamadım. Türünü seçebilir ya da kendi özelliğini ekleyebilirsin."));
        } catch (e) { specSay.replaceChildren(say(e.message, "err")); }
      }
      function setKind(k) {
        kindKey = k || null;
        const ids = new Set(((kindOf(kindKey) || {}).fields || []).map((f) => f.id));
        for (let i = specs.length - 1; i >= 0; i--) if (specs[i].k && !ids.has(specs[i].k)) specs.splice(i, 1);   // başka türün alanı düşer
        paintSpecs(); sync();
      }
      const specOf = (id) => specs.find((y) => y.k === id);
      function setSpec(f, val) {
        const empty = val == null || (Array.isArray(val) ? !val.length : !String(val).trim());
        const i = specs.findIndex((y) => y.k === f.id);
        if (empty) { if (i >= 0) specs.splice(i, 1); }
        else {
          const x = { k: f.id, label: f.label, v: Array.isArray(val) ? val : String(val).trim().replace(/\s+/g, " "), ...(f.unit ? { unit: f.unit } : {}) };
          if (i >= 0) specs[i] = x; else specs.push(x);
        }
        sync();
      }
      const MAX_PICKS = 12;      // sunucudaki MAX_SPEC_VALUES
      function fieldNode(f) {
        const cur = specOf(f.id);
        const lbl = el("span", { class: "help", text: f.label + (f.unit ? ` (${f.unit})` : "") });
        // Önerisi olan yazı alanı da seçilir (listede yoksa yazılır)
        if (f.type === "number" || (f.type === "text" && !(f.known || []).length && !Array.isArray((cur || {}).v))) {
          const inp = el("input", { type: "text", maxlength: f.type === "number" ? 14 : 60, inputmode: f.type === "number" ? "decimal" : "text",
            placeholder: f.label, "aria-label": `${nameText}: ${f.label}` });
          inp.value = cur ? String(cur.v) : "";
          inp.addEventListener("input", () => setSpec(f, inp.value));
          return el("label", { class: "spec-f" }, [lbl, inp]);
        }
        // Öneriler seçilir, birden çoğu birlikte olabilir (uzun ve kısa, mavi ve kırmızı); listede yoksa yazılır
        const vals = () => { const c = specOf(f.id); return c ? (Array.isArray(c.v) ? c.v : [c.v]) : []; };
        const put = (xs) => { if (xs.length <= MAX_PICKS) setSpec(f, xs.length === 1 ? xs[0] : xs); };
        const opts = [...new Set([...(f.options || []), ...(f.known || []), ...vals()])];
        const box = el("div", { class: "chips" });
        const paint = () => box.replaceChildren(...opts.map((o) => el("button", { type: "button", class: "chip small" + (vals().includes(o) ? " on" : ""), text: o,
          "aria-pressed": vals().includes(o) ? "true" : "false", onclick: () => {
            const now = vals();
            put(now.includes(o) ? now.filter((x) => x !== o) : [...now, o]);
            paint();
          } })), more);
        const own = el("input", { type: "text", maxlength: 30, placeholder: "Listede yoksa yaz", "aria-label": `${nameText}: ${f.label} (kendi değerin)`, hidden: true });
        const more = el("button", { type: "button", class: "chip esc small", text: "+ Başka", onclick: () => { more.hidden = true; own.hidden = false; own.focus(); } });
        paint();
        const addOwn = () => {
          const o = own.value.trim().replace(/\s+/g, " ");
          if (!o) return;
          if (!opts.includes(o)) opts.push(o);
          put([...new Set([...vals(), o])]);
          own.value = ""; own.hidden = true; more.hidden = false; paint();
        };
        own.addEventListener("change", addOwn);
        own.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); addOwn(); } });
        return el("div", { class: "spec-f" }, [lbl, box, own]);
      }
      function ownNode(x) {
        const ln = el("input", { type: "text", maxlength: 30, placeholder: "Özellik (örn: Manzara)", "aria-label": "Özellik adı", value: x.label || "" });
        const vn = el("input", { type: "text", maxlength: 60, placeholder: "Değeri (örn: Deniz)", "aria-label": "Özellik değeri", value: x.v || "" });
        const upd = () => { x.label = ln.value.trim().replace(/\s+/g, " "); x.v = vn.value.trim().replace(/\s+/g, " "); sync(); };
        ln.addEventListener("input", upd); vn.addEventListener("input", upd);
        return el("div", { class: "var-row" }, [ln, vn, el("button", { type: "button", class: "chip esc", text: "×", "aria-label": "Özelliği sil",
          onclick: () => { specs.splice(specs.indexOf(x), 1); paintSpecs(); sync(); } })]);
      }
      function paintSpecs() {
        specBox.hidden = !specsOpen;
        if (!specsOpen) return;
        const info = kindOf(kindKey);
        // Hizmette ürün türleri (giyim, konut…) seçenek değildir; yalnız kendi türü ya da kendi özellikleri
        const choices = nature(nameText) ? [] : [...KIND_CHOICES];
        if (info && !choices.some((c) => c.key === info.key)) choices.unshift({ key: info.key, label: info.label });
        const sel = el("select", { "aria-label": nameText + " türü" }, [el("option", { value: "", text: "Türü yok: yalnız kendi özelliklerim" }),
          ...choices.map((c) => el("option", { value: c.key, text: c.label }))]);
        sel.value = kindKey || "";
        sel.addEventListener("change", () => setKind(sel.value));
        const find = guessed || kindKey ? null : el("button", { type: "button", class: "chip esc small", text: "Adından bul", onclick: () => guessKind() });
        specBox.replaceChildren(
          el("div", { class: "row spec-kind" }, [el("span", { class: "unit", text: "Türü" }), sel, find].filter(Boolean)), specSay,
          ((info && info.fields) || []).some((f) => f.type !== "number") ? el("span", { class: "help", text: "Her satırda birden çok seçebilirsin: hem uzun hem kısa, hem mavi hem kırmızı." }) : "",
          ...((info && info.fields) || []).map(fieldNode),
          ...specs.filter((y) => !y.k).map(ownNode),
          el("button", { type: "button", class: "chip small", text: "+ Kendi özelliğin", onclick: () => {
            if (specs.length >= 16) return;
            specs.push({ label: "", v: "" }); paintSpecs();
            const last = specBox.querySelector(".var-row:last-of-type input"); if (last) last.focus();
          } }));
      }
      const paintVars = () => vars.replaceChildren(...variants.map((x, k) => {
        const vn = el("input", { type: "text", maxlength: 30, value: x.name, "aria-label": "Seçenek adı" });
        const vp = el("input", { type: "number", min: 0, max: 1000000, step: 10, inputmode: "numeric", class: "pr", placeholder: "Fiyat", "aria-label": "Seçenek fiyatı" });
        if (x.price_try != null) vp.value = String(x.price_try);
        const upd = () => { x.name = vn.value.trim().replace(/\s+/g, " "); x.price_try = num(vp.value); sync(); };
        vn.addEventListener("input", upd); vp.addEventListener("input", upd);
        vp.placeholder = "Fiyat TL";
        return el("div", { class: "var-row" }, [el("span", { class: "unit", text: "↳" }), vn, vp,
          el("button", { type: "button", class: "chip esc", text: "×", "aria-label": "Seçeneği sil", onclick: () => { variants.splice(k, 1); paintVars(); sync(); } })]);
      }));
      const addVar = el("button", { type: "button", class: "chip", text: "+ Seçenek", onclick: () => {
        if (variants.length >= 10) return;
        variants.push({ name: "", price_try: null, minutes: null }); paintVars(); sync();
        const last = vars.querySelector(".var-row:last-child input"); if (last) last.focus();
      } });
      // Kendi yazdığı kalemde tek dokunuş: hizmet mi, ürün mü? Stok, teslim ve kiralama yalnız üründe sorulur
      const natureBox = el("div", { class: "chips svc-nature" });
      const paintNature = () => {
        const now = nature(nameText);
        natureBox.replaceChildren(...[[true, P.role ? "Hizmet / konu" : "Hizmet"], [false, "Ürün"]].map(([val, label]) =>
          el("button", { type: "button", class: "chip small" + (now === val ? " on" : ""), "aria-pressed": now === val ? "true" : "false", text: label, onclick: () => {
            const x = chosen.get(nameText); if (!x) return;
            x.service = val;
            if (val) { x.stock = null; x.rent_units = null; for (const y of variants) y.stock = null; if (!x.minutes) x.minutes = startMin(nameText, defMin); }
            else { x.minutes = null; for (const y of variants) y.minutes = null; }   // ürün randevusuz başlar; süresi istenirse saat adımında seçilir
            minutes = x.minutes;
            paintNature(); paintSpecs(); sync(); itemsChanged();
          } })));
      };
      const sync = () => {
        const old = chosen.get(nameText);
        if (cb.checked) chosen.set(nameText, { minutes: old ? old.minutes : minutes, unit: (unit.value === OWN ? lastUnit : unit.value) || null,
          price_try: num(price.value), stock: old ? old.stock : null, rent_units: old ? old.rent_units : null, variants, kind: kindKey, specs,
          service: old ? old.service ?? null : null, photo, seats: old ? old.seats ?? null : null, when: old ? old.when ?? null : null });
        else chosen.delete(nameText);
        row.classList.toggle("on", cb.checked);
        price.disabled = unit.disabled = addVar.disabled = !cb.checked;
        natureBox.hidden = !cb.checked || !custom.has(nameText);
        vars.hidden = addVar.hidden = !cb.checked || !priced;
        priceBox.hidden = !priced;
        showPrice.hidden = priced || !cb.checked;
        specBtn.hidden = !cb.checked || !!P.role;   // rol sayfasında konular: alan yok
        specBtn.textContent = specsOpen ? "Özellikleri gizle" : (specs.some((y) => y.label && y.v && String(y.v).length) ? `Özellikler (${specs.length})` : nature(nameText) ? "+ Özellikler" : "+ Özellikler (oda, beden, model…)");
        specBox.hidden = !cb.checked || !specsOpen || !!P.role;
        if (pic) pic.hidden = !cb.checked;
      };
      let photo = (chosen.get(nameText) || {}).photo || null;
      const pic = v.link_only ? null : picField(d.intent_id, "item", "Görsel", photo, (id) => { photo = id; sync(); picShown(); });
      cb.addEventListener("change", () => {
        if (cb.checked) minutes = startMin(nameText, defMin);
        sync(); paintNature(); itemsChanged(); typeFromItems();
        if (teamReady) paintTeam();
      });
      price.addEventListener("input", sync); unit.addEventListener("change", () => {
        unitMine = true;
        if (unit.value !== OWN) { lastUnit = unit.value; return sync(); }
        unit.hidden = true; ownUnit.hidden = false; ownUnit.focus();
      });
      ownUnit.addEventListener("blur", takeUnit);
      ownUnit.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); takeUnit(); unit.focus(); } });
      // Rol sayfasında konular çoğunlukla ücretsizdir: fiyat ve seçenek ancak istenirse açılır
      const priceBox = el("span", { class: "price pr" }, [price, el("span", { class: "unit", text: "TL" }), unit, ownUnit]);
      let priced = !P.role || (st && (st.price_try != null || st.unit || (st.variants || []).length));
      const showPrice = el("button", { type: "button", class: "chip esc small pr", text: "+ Fiyat / seçenek", onclick: () => { priced = true; sync(); } });
      const row = el("div", { class: "svc-row" }, [el("label", { class: "check svc-name" }, [cb, el("span", { text: nameText })]),
        priceBox, natureBox, vars, el("div", { class: "chips svc-more" }, [showPrice, addVar, specBtn, pic].filter(Boolean)), specBox]);
      paintVars(); paintSpecs(); sync(); paintNature();
      // Elle eklenen kalem: türü adından bulunur ve özellikleri açılır (sayfanın türü alanlıysa o)
      if (st && st.guess && !P.role) { delete st.guess; specsOpen = true; if (kindOf(type)) { setKind(type); if (kindOf(type).unit && !unit.value) { paintUnit(kindOf(type).unit); sync(); } } else { paintSpecs(); sync(); guessKind(); } }
      return row;
    }
    function paintServices(typeChanged) {
      if (typeChanged) for (const n of [...chosen.keys()]) if (!custom.has(n)) chosen.delete(n);
      const base = (cat[type] || {}).services || [];
      // kendi yazdıkları üstte: tür bulununca gelen önerilerin altında kaybolmaz
      list.replaceChildren(...[...custom].map((n) => svcRow(n, (chosen.get(n) || {}).minutes || 30)), ...base.filter((c) => !custom.has(c.name)).map((c) => svcRow(c.name, c.minutes)));
    }
    // Tür hâlâ belli değilse sunduklarından bulunur (yazma bitince, tek soru)
    const typeFromItems = () => { if (P.find_type && type === "diger" && chosen.size) typeSoon(); };
    const newName = el("input", { type: "text", maxlength: 40, placeholder: P.add_hint, "aria-label": P.add_hint });
    const add = el("button", { type: "button", class: "chip", text: "+ Ekle", onclick: () => {
      const n = newName.value.trim().replace(/\s+/g, " ");
      if (n.length < 2) return;
      custom.add(n); chosen.set(n, { minutes: startMin(n), unit: null, price_try: null, stock: null, rent_units: null, variants: [],
        kind: null, specs: [], service: null, guess: true }); newName.value = ""; paintServices(false);
      const row = [...list.children][[...custom].indexOf(n)]; if (row) row.scrollIntoView({ block: "nearest" }); itemsChanged(); typeFromItems(); if (teamReady) paintTeam();
    } });
    newName.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); add.click(); } });
    paintServices(false);
    SEC.offer = sec(P.offer_title, P.offer_help, [list, el("div", { class: "row add-svc" }, [newName, add])]);
    paintLimits();

    /* Kalemin süresi, stoğu ve kiralık adedi: yalnız o modül açıkken ve onun adımında. Seçenekli kalemde satır seçenektir. */
    const lines = () => [...chosen.entries()].flatMap(([n, x]) => {
      const vs = (x.variants || []).filter((y) => y.name);
      return vs.length ? vs.map((y) => ({ name: n, label: `${n} · ${y.name}`, x, y })) : [{ name: n, label: n, x, y: null }];
    });
    const minOf = (l) => (l.y && l.y.minutes) || l.x.minutes || null;
    const lineRow = (label, input, note) => el("label", { class: "row line-row" }, [el("span", { class: "line-n", text: label }), input,
      note ? el("span", { class: "muted small", text: note }) : null].filter(Boolean));
    // Konularda (rol ve kişi sayfası) süre tek sorudur; hizmetlerin süreleri farklıysa ya da istenirse kalem kalem
    let durEach = false;
    function sameDur() {
      if (!P.role || durEach) return null;
      const ms = [...new Set(lines().map(minOf))];
      return ms.length === 1 && ms[0] ? ms[0] : null;
    }
    const setMin = (l, m) => {
      if (l.y) { for (const y of l.x.variants) y.minutes = y.minutes || l.x.minutes || null; l.x.minutes = null; l.y.minutes = m; }
      else l.x.minutes = m;
    };
    const durBox = el("div", { class: "line-list" });
    function paintDur() {
      const ls = lines(), one = sameDur();
      if (!ls.length) return durBox.replaceChildren();
      if (one) {
        const pick = chips([...new Set([15, 30, 45, 60, 90, one])].sort((a, b) => a - b).map((m) => ({ id: String(m), label: m + " dk" })), false, String(one), null,
          () => { const m = Number(pick.get()) || one; for (const l of lines()) { if (l.y) l.y.minutes = null; l.x.minutes = m; } });
        durBox.replaceChildren(el("span", { class: "help", text: "Bir görüşme ne kadar sürsün?" }), pick.node,
          ls.length > 1 ? el("button", { type: "button", class: "chip esc small", text: "Her biri için ayrı seç", onclick: () => { durEach = true; paintDur(); } }) : "");
        return;
      }
      durBox.replaceChildren(el("span", { class: "help", text: "Her biri ne kadar sürer? Randevuyla verilmeyeni “randevusuz” bırak." }), ...ls.map((l) => {
        const sel = el("select", { "aria-label": l.label + " süresi" }, [el("option", { value: "", text: "randevusuz" }),
          ...MIN.map((m) => el("option", { value: String(m), text: m + " dk" }))]);
        sel.value = minOf(l) ? String(minOf(l)) : "";
        sel.addEventListener("change", () => setMin(l, sel.value ? Number(sel.value) : null));
        return lineRow(l.label, sel);
      }));
    }
    const stockBox = el("div", { class: "line-list" });
    function paintStock() {
      const ls = lines().filter((l) => nature(l.name) !== true || (l.y || l.x).stock != null);
      stockBox.replaceChildren(...(ls.length ? [el("span", { class: "help", text: "Elinde ne kadar var? Boş bırakırsan sınırsız; onayladığın sipariş stoktan düşer." }),
        ...ls.map((l) => {
          const i = stockInput(l.label + " stoğu", (l.y || l.x).stock);
          i.addEventListener("input", () => { (l.y || l.x).stock = num(i.value); });
          return lineRow(l.label, i, l.x.unit && !/^\d/.test(l.x.unit) ? l.x.unit : null);
        })] : []));
    }
    const rentBox = el("div", { class: "line-list" });
    const rentable = () => [...chosen.entries()].filter(([n, x]) => nature(n) !== true || x.rent_units || goodsAsked);
    function paintRent() {
      rentBox.replaceChildren(...rentable().map(([n, x]) => {
        const i = el("input", { type: "number", min: 0, max: 50, step: 1, inputmode: "numeric", placeholder: "Adet", "aria-label": n + " kiralık adedi" });
        if (x.rent_units != null) i.value = String(x.rent_units);
        i.addEventListener("input", () => { x.rent_units = num(i.value) || null; });
        return lineRow(n, i, "adet");
      }));
    }
    // Modül yeni açıldıysa makul başlangıç: her şey 1 adet kiralık, hizmetler 30 dk (işletme değiştirir)
    function startValues() {
      if (hasRental() && ![...chosen.values()].some((x) => x.rent_units)) for (const [, x] of rentable()) x.rent_units = 1;
      if (hasBooking() && !lines().some(minOf)) {
        const some = lines().filter((l) => nature(l.name) !== false);
        for (const l of some.length ? some : lines()) l.x.minutes = 30;
      }
    }
    SEC.rental = sec("Kiralık adetleri", "Kaç tanesi kiralık? Boş bıraktığın kiralanmaz. Yazdığın fiyat günlük sayılır.", [rentBox]);

    // 4) Çalışma günleri ve saatleri; randevunun ayarları ve ekip aynı adımda, kapalı gelir
    const dayChips = chips(DAY_LABELS.map((l, i) => ({ id: String(i + 1), label: l })), true, (s.days || H.days).map(String), null);
    const pickDays = (ds) => { dayChips.clear(); for (const b of dayChips.node.querySelectorAll("button")) if (ds.includes(DAY_LABELS.indexOf(b.textContent) + 1)) b.click(); };
    const quick = (label, ds) => el("button", { type: "button", class: "chip esc", text: label, onclick: () => pickDays(ds) });
    const T = times(5 * 60, 24 * 60 - 30, 30);
    const open = timeSelect("Açılış", s.open || H.open, T), close = timeSelect("Kapanış", s.close || H.close, T);
    const hasBreak = el("input", { type: "checkbox" });
    hasBreak.checked = !!s.break;
    const b0 = timeSelect("Ara başlangıcı", (s.break && s.break.from) || "12:30", T), b1 = timeSelect("Ara bitişi", (s.break && s.break.to) || "13:30", T);
    const breakRow = el("div", { class: "row" }, [b0, el("span", { class: "unit", text: "–" }), b1]);
    const syncBreak = () => { breakRow.hidden = !hasBreak.checked; };
    hasBreak.addEventListener("change", syncBreak); syncBreak();
    setHours = (h) => {
      pickDays(h.days);
      for (const [x, t] of [[open, h.open], [close, h.close]]) if ([...x.options].some((o) => o.value === t)) x.value = t;
      open.dispatchEvent(new Event("change", { bubbles: true }));
      hoursMine = false;
    };
    for (const x of [open, close]) x.addEventListener("change", () => { hoursMine = true; });
    dayChips.node.addEventListener("click", () => { hoursMine = true; });
    const hoursKids = [
      durBox, el("span", { class: "help", text: "Hangi günler, hangi saatler?" }), dayChips.node, el("div", { class: "chips" }, [quick("Hafta içi", [1, 2, 3, 4, 5]), quick("Pzt–Cmt", [1, 2, 3, 4, 5, 6]), quick("Her gün", [1, 2, 3, 4, 5, 6, 7])]),
      el("div", { class: "row" }, [el("span", { class: "unit", text: "Açılış" }), open, el("span", { class: "unit", text: "Kapanış" }), close]),
      el("label", { class: "check small" }, [hasBreak, document.createTextNode(" Öğle arası var")]), breakRow,
    ];

    // 5) Randevu ayarları (yalnız randevu açıkken)
    const step = chips([15, 30, 60].map((m) => ({ id: String(m), label: m + " dk" })), false, String(s.step || H.step), null);
    const capVal = el("b", { class: "cap-val", text: String(s.capacity || 1) });
    let cap = s.capacity || 1;
    const capBtn = (t, dlt) => el("button", { type: "button", class: "chip", text: t, "aria-label": dlt > 0 ? "Artır" : "Azalt", onclick: () => {
      cap = Math.max(1, Math.min(20, cap + dlt)); capVal.textContent = String(cap);
    } });
    const horizon = chips([7, 14, 30, 60].map((n) => ({ id: String(n), label: n + " gün" })), false, String(s.horizon_days || H.horizon_days), null);
    const notice = chips([{ id: "0", label: "Hemen" }, { id: "60", label: "1 saat önce" }, { id: "120", label: "2 saat önce" }, { id: "1440", label: "1 gün önce" }],
      false, String(s.min_notice ?? H.min_notice), null);
    const leave1 = chips([{ id: "0", label: "Her an" }, { id: "120", label: "2 saat kala" }, { id: "1440", label: "1 gün kala" }, { id: "2880", label: "2 gün kala" }], false, String(s.cancel_notice || 0), null, null, true);
    const auto = el("input", { type: "checkbox" });
    auto.checked = !!s.auto;
    const bookingSec = el("details", { class: "bk-more" }, [el("summary", { text: "Randevu ayarları" }),
      el("span", { class: "help", text: "Saatler kaç dakikada bir başlasın?" }), step.node,
      el("span", { class: "help", text: P.role ? "Aynı saatte kaç kişiyle görüşebilirsin?" : "Aynı saatte kaç müşteriye bakabilirsin? (çalışan / koltuk sayısı)" }),
      el("div", { class: "stepper" }, [capBtn("−", -1), capVal, capBtn("+", 1)]),
      el("span", { class: "help", text: "Kaç gün ilerisine randevu alınabilsin?" }), horizon.node,
      el("span", { class: "help", text: "En geç ne kadar önce randevu alınsın?" }), notice.node,
      el("span", { class: "help", text: "Onayladığın randevuyu müşteri en geç ne kadar kala iptal edebilsin ya da değiştirebilsin?" }), leave1.node,
      el("label", { class: "check small" }, [auto, document.createTextNode(" Boş saate gelen randevu kendiliğinden onaylansın. Kapalıyken her isteği sen onaylarsın.")]),
    ]);
    /* Müşteriye sorular (104): kısa soru, istersen seçenekli. Kişisel ve özel nitelikli bilgi sorulamaz, sunucu denetler. */
    const asks = (s.questions || []).map((q) => ({ label: q.label, required: !!q.required, options: (q.options || []).join(", ") }));
    const askList = el("div");
    const addAsk = el("button", { type: "button", class: "chip", text: "+ Soru ekle", onclick: () => { asks.push({ label: "", required: false, options: "" }); paintAsks(); askList.lastChild.querySelector("input").focus(); } });
    function paintAsks() {
      askList.replaceChildren(...asks.map((q, i) => {
        const t = el("input", { type: "text", maxlength: 80, placeholder: "Soru (örn: Kaç kişi geleceksiniz?)", "aria-label": "Soru" }); t.value = q.label;
        const o = el("input", { type: "text", maxlength: 300, placeholder: "Seçenekler, virgülle (boşsa kendisi yazar)", "aria-label": "Seçenekler" }); o.value = q.options;
        const must = el("input", { type: "checkbox" }); must.checked = q.required;
        t.addEventListener("input", () => { q.label = t.value.trim().replace(/\s+/g, " "); }); o.addEventListener("input", () => { q.options = o.value; });
        must.addEventListener("change", () => { q.required = must.checked; });
        return el("div", { class: "bk-q" }, [el("div", { class: "row" }, [t, el("button", { type: "button", class: "chip esc", text: "×", "aria-label": "Soruyu çıkar", onclick: () => { asks.splice(i, 1); paintAsks(); } })]), o,
          el("label", { class: "check small" }, [must, document.createTextNode(" Cevaplaması zorunlu")])]);
      }));
      addAsk.hidden = asks.length >= 5;
    }
    paintAsks();
    const askSec = el("details", { class: "bk-more", open: asks.length > 0 }, [el("summary", { text: "Müşteriye sorular (isteğe bağlı)" }),
      el("span", { class: "help", text: "Randevu alırken cevaplasınlar; cevap isteğin yanında gelir. Ad ve telefon zaten soruluyor. Kimlik ve sağlık bilgisi sorulamaz." }), el("div", { class: "cal-f" }, [askList, addAsk])]);
    /* Çevrim içi görüşme: hangi hizmetler, hangi bağlantı. Bağlantı sayfada görünmez, onaylı randevunun müşterisine gider. */
    const online = new Set(s.online || []), onlineBox = el("div", { class: "chips" });
    const meet = el("input", { type: "text", maxlength: 300, inputmode: "url", placeholder: "Zoom, Google Meet ya da Teams bağlantın", "aria-label": "Görüşme bağlantısı" });
    meet.value = s.meet_url || "";
    function paintOnline() {
      const list = [...new Set(lines().filter(minOf).map((l) => l.name))];
      for (const n of [...online]) if (!chosen.has(n)) online.delete(n);
      onlineBox.replaceChildren(...list.map((n) => el("button", { type: "button", class: "chip" + (online.has(n) ? " on" : ""), text: n, "aria-pressed": online.has(n) ? "true" : "false",
        onclick: () => { if (online.has(n)) online.delete(n); else online.add(n); paintOnline(); } })));
      meet.hidden = !online.size;
    }
    const onlineSec = el("details", { class: "bk-more", open: online.size > 0 }, [el("summary", { text: "Çevrim içi görüşme (isteğe bağlı)" }),
      el("span", { class: "help", text: "Hangileri çevrim içi? Bağlantın sayfada görünmez; yalnız onayladığın randevunun müşterisi görür." }), el("div", { class: "cal-f" }, [onlineBox, meet])]);
    onlineSec.addEventListener("toggle", paintOnline);

    // 5a) Randevunun eklenenleri (105): grup, ek hizmet, özel gün, saate göre fiyat, kapora; ortak ayarlar "Randevu ayarları"nda
    const plus = window.N3Calendar.setup(s, { names: () => [...new Set(lines().filter(minOf).map((l) => l.name))], svc: (n) => chosen.get(n) || {}, open: () => open.value, close: () => close.value });
    bookingSec.append(...plus.base);

    // 5b) Ekip ve kaynaklar (yalnız randevu açıkken): randevuda seçilebilir; her biri aynı saatte tek randevu
    const team = (s.resources || []).map((r) => ({ ...r, skills: [...(r.skills || [])], days: [...(r.days || [])] }));
    const teamList = el("div", { class: "team" });
    const capRow = bookingSec.querySelector(".stepper");
    const capHelp = capRow ? capRow.previousElementSibling : null;
    function paintTeam() {
      if (capRow) capRow.hidden = !!team.length;
      if (capHelp) capHelp.hidden = !!team.length;
      const svcNames = [...chosen.keys()];
      paintOnline(); plus.paint();
      teamList.replaceChildren(...team.map((r, i) => {
        const nm = el("input", { type: "text", maxlength: 40, placeholder: "Ad (örn: Ayşe, Saha 1, Oda 2)", "aria-label": "Ad", value: r.name || "" });
        const tt = el("input", { type: "text", maxlength: 40, placeholder: "Görevi / uzmanlığı (isteğe bağlı)", "aria-label": "Görevi", value: r.title || "" });
        nm.addEventListener("input", () => { r.name = nm.value.trim().replace(/\s+/g, " "); });
        tt.addEventListener("input", () => { r.title = tt.value.trim().replace(/\s+/g, " ") || null; });
        r.skills = r.skills.filter((n) => svcNames.includes(n));
        const sk = el("div", { class: "chips" }, svcNames.map((n) => el("button", { type: "button", class: "chip" + (r.skills.includes(n) ? " on" : ""), text: n,
          onclick: (ev) => { const k = r.skills.indexOf(n); if (k >= 0) r.skills.splice(k, 1); else r.skills.push(n); ev.target.classList.toggle("on", k < 0); } })));
        const dy = el("div", { class: "chips" }, DAY_LABELS.map((l, k) => el("button", { type: "button", class: "chip" + (r.days.includes(k + 1) ? " on" : ""), text: l,
          onclick: (ev) => { const j = r.days.indexOf(k + 1); if (j >= 0) r.days.splice(j, 1); else r.days.push(k + 1); ev.target.classList.toggle("on", j < 0); } })));
        // Kişinin kendi fiyatı: yalnız randevulu ve onun verdiği hizmetler; boşsa sayfanın fiyatı
        r.prices = r.prices || {};
        const priceBox = el("div");
        const paintPrices = () => priceBox.replaceChildren(...lines().filter((l) => minOf(l) && (!r.skills.length || r.skills.includes(l.name))).map((l) => {
          const f = el("input", { type: "number", min: 0, max: 1000000, step: 1, inputmode: "numeric", placeholder: "TL", "aria-label": `${l.label}: bu kişinin fiyatı` });
          if (r.prices[l.label] != null) f.value = String(r.prices[l.label]);
          f.addEventListener("input", () => { const n = num(f.value); if (n == null) delete r.prices[l.label]; else r.prices[l.label] = n; });
          return el("label", { class: "bk-price" }, [f, el("span", { text: l.label })]);
        }));
        paintPrices();
        sk.addEventListener("click", paintPrices);
        const priceSec = el("details", { class: "pr", open: Object.keys(r.prices).length > 0 }, [el("summary", { class: "small", text: "Fiyatı farklıysa yaz" }), priceBox]);
        priceSec.addEventListener("toggle", paintPrices);
        const own = el("input", { type: "checkbox" });
        own.checked = !!(r.open && r.close);
        const ro = timeSelect("Başlangıç", r.open || s.open || H.open, T), rc = timeSelect("Bitiş", r.close || s.close || H.close, T);
        const hrs = el("div", { class: "row" }, [ro, el("span", { class: "unit", text: "–" }), rc]);
        const syncH = () => { hrs.hidden = !own.checked; r.open = own.checked ? ro.value : null; r.close = own.checked ? rc.value : null; };
        own.addEventListener("change", syncH); ro.addEventListener("change", syncH); rc.addEventListener("change", syncH); syncH();
        return el("div", { class: "team-row" }, [
          el("div", { class: "row" }, [nm, el("button", { type: "button", class: "chip esc", text: "×", "aria-label": "Çıkar", onclick: () => { team.splice(i, 1); paintTeam(); } })]),
          tt,
          el("span", { class: "help", text: "Hangi hizmetleri veriyor? (seçmezsen hepsini)" }), sk,
          el("span", { class: "help", text: "Hangi günler? (seçmezsen sayfanın günleri)" }), dy,
          el("label", { class: "check small" }, [own, document.createTextNode(" Saatleri farklı")]), hrs, priceSec,
        ]);
      }));
    }
    teamReady = true;
    const addTeam = el("button", { type: "button", class: "chip", text: "+ Kişi / kaynak ekle", onclick: () => {
      if (team.length >= 20) return;
      team.push({ name: "", title: null, skills: [], days: [] }); paintTeam();
      const last = teamList.querySelector(".team-row:last-child input"); if (last) last.focus();
    } });
    // Kişinin kendi sayfasında ekip sorulmaz (daha önce eklediyse durur)
    const teamSec = P.team === false && !team.length ? null : el("details", { class: "bk-more", open: team.length > 0 }, [el("summary", { text: "Ekip ve kaynaklar (isteğe bağlı)" }),
      el("span", { class: "help", text: "Randevuda seçilebilsin: usta, uzman, saha, oda, araç… Her biri aynı saatte tek randevu alır. Eklemezsen randevu ayarlarındaki kişi sayısı geçerli." }),
      teamList, addTeam]);
    SEC.hours = sec(P.hours_title, null, [...hoursKids, bookingSec, teamSec, ...plus.nodes, askSec, onlineSec].filter(Boolean));
    paintTeam();
    // Saatler yalnız randevu açıkken sorulur; mesaj/istek sayfasında çalışma saati gerekmez
    function paintCaps() { startValues(); paintSuggest(); layout(); }

    // 5c) Teslim şekli (yalnız sipariş açıkken): ücretini işletme yazar; adres platformda toplanmaz
    const KINDS = v.delivery_kinds || [{ kind: "pickup", label: "Gelip alma" }, { kind: "delivery", label: "Adrese teslim" }, { kind: "cargo", label: "Kargo" }];
    const dlv = new Map((s.delivery || [{ kind: "pickup" }]).map((d) => [d.kind, d.fee_try ?? null]));
    const dlvRows = KINDS.map((k) => {
      const cb = el("input", { type: "checkbox", "aria-label": k.label });
      cb.checked = dlv.has(k.kind);
      const fee = el("input", { type: "number", min: 0, max: 100000, step: 5, inputmode: "numeric", placeholder: k.kind === "pickup" ? "Ücret yok" : "Ücret TL (isteğe bağlı)",
        "aria-label": k.label + " ücreti" });
      if (dlv.get(k.kind) != null) fee.value = String(dlv.get(k.kind));
      const sync = () => { if (cb.checked) dlv.set(k.kind, num(fee.value)); else dlv.delete(k.kind); fee.hidden = !cb.checked || k.kind === "pickup"; };
      cb.addEventListener("change", sync); fee.addEventListener("input", sync); sync();
      return el("div", { class: "row dlv-row" }, [el("label", { class: "check" }, [cb, document.createTextNode(" " + k.label)]), fee]);
    });
    const orderSec = sec("Sipariş ve teslim", "Ödemeyi müşteriyle sen konuşursun. Adrese teslim ve kargoda alıcının adresini biz sorarız, sen onaylayınca görürsün.", [stockBox, el("span", { class: "help", text: "Nasıl teslim edersin?" }), ...dlvRows]);
    SEC.delivery = orderSec;

    // 6) Konum
    const pf = placeFields(s.place || null, { label: P.place_label, requireDistrict: true });
    // İletişim: müşterin sana ulaşsın diye. İşletme yazar, sayfada görünüp görünmeyeceğini kendisi seçer (özel nitelikli rolde yok)
    const C = s.contact || {};
    const cPhone = el("input", { type: "tel", maxlength: 24, inputmode: "tel", autocomplete: "tel", placeholder: "Telefon (örn: 0532 123 45 67)", "aria-label": "Sayfadaki telefon" });
    const cAddr = el("input", { type: "text", maxlength: 160, autocomplete: "street-address", placeholder: "Açık adres (cadde, sokak, no)", "aria-label": "Sayfadaki açık adres" });
    cPhone.value = (C.phone || "").replace(/^\+90/, "0"); cAddr.value = C.address || "";
    const cShow = (on, what) => el("input", { type: "checkbox", checked: on !== false, "aria-label": what + " sayfada görünsün" });
    const cPhoneOn = cShow(C.show_phone, "Telefon"), cAddrOn = cShow(C.show_address, "Açık adres");
    const tidy = (i) => i.value.trim().replace(/\s+/g, " ");
    // İşletme sayfasında telefon ve açık adres görünür; evden çalışanın adresi il / ilçe düzeyinde kalır
    const cHome = el("input", { type: "checkbox", checked: !!C.address && C.show_address === false });
    const contact = () => ({ ...(tidy(cPhone) ? { phone: tidy(cPhone), show_phone: v.contact_open || cPhoneOn.checked } : {}),
      ...(tidy(cAddr) ? { address: tidy(cAddr), show_address: v.contact_open ? !cHome.checked : cAddrOn.checked } : {}) });
    const contactShown = () => { const c = contact(); return [c.phone && c.show_phone ? "telefon" : null, c.address && c.show_address ? "açık adres" : null].filter(Boolean); };
    const contactBox = v.link_only ? null : v.contact_open ? el("div", { class: "bk-contact" }, [
      el("span", { class: "help", text: "Müşterin sana nasıl ulaşsın? Yazdığın numara ve açık adres sayfanda görünür." }),
      el("div", { class: "bk-c-row" }, [cPhone]), el("div", { class: "bk-c-row" }, [cAddr]),
      el("label", { class: "check small" }, [cHome, document.createTextNode(" Evden çalışıyorum: açık adresim görünmesin, yalnız il ve ilçem görünsün.")]),
      el("span", { class: "help", text: "Hangi numaranın görüneceğini sen seçersin, istediğin zaman değiştirirsin. Sayfanın yayın süresi bitince iletişim kendiliğinden kapanır." })]) : el("div", { class: "bk-contact" }, [
      el("span", { class: "help", text: P.role ? "Sana nasıl ulaşsınlar? (isteğe bağlı)" : "Müşterin sana nasıl ulaşsın? (isteğe bağlı)" }),
      ...[[cPhone, cPhoneOn], [cAddr, cAddrOn]].map(([i, on]) => el("div", { class: "bk-c-row" }, [i,
        el("label", { class: "check small" }, [on, document.createTextNode(" Sayfamda görünsün")])])),
      el("span", { class: "help", text: "İstediğin zaman değiştirir ya da gizlersin. Sayfanın yayın süresi bitince kendiliğinden kapanır, yenileyince yeniden açılır." })]);
    SEC.place = sec("Konum ve iletişim", "İl, ilçe ve mahalle sayfanda görünür.", [...pf.nodes,
      v.area_source ? el("span", { class: "help", text: v.area_source }) : null, contactBox].filter(Boolean));

    // Şartlar + kaydet
    const ok = el("input", { type: "checkbox" });
    // Arama motorlarında görünürlük: ayrı satırda, işaretli gelir; özel nitelikli rolde hiç sorulmaz
    const searchOk = el("input", { type: "checkbox", checked: !v.link_only && v.setup.search !== false });
    // Aramada görünecek başlık ve açıklama: model önerir, sahibi görür ve düzeltir; boşsa sayfadan kurulur
    const seoTitle = el("input", { type: "text", maxlength: 60, placeholder: "Arama başlığı (boşsa sayfandan kurulur)", "aria-label": "Arama başlığı" });
    const seoDesc = el("textarea", { maxlength: 155, rows: 2, placeholder: "Arama açıklaması (boşsa sayfandan kurulur)", "aria-label": "Arama açıklaması" });
    seoTitle.value = v.setup.seo_title || "";
    seoDesc.value = v.setup.seo_description || "";
    const seoSay = el("div", { class: "say small" });
    const seoGo = el("button", { type: "button", class: "btn", text: "Benim için yaz", onclick: async () => {
      seoSay.replaceChildren();
      seoGo.disabled = true;
      try {
        const x = collect();
        delete x.seo_title; delete x.seo_description;
        const r = await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/booking/seo`, { setup: x });
        seoTitle.value = r.title; seoDesc.value = r.description;
        seoSay.append(say("Önerimi yazdım. Beğenmediğin yeri düzelt; yayınlayınca bu metin aramada görünür."));
      } catch (e) { seoSay.append(say(e.message, "err")); }
      seoGo.disabled = false;
    } });
    const seoBox = el("div", { class: "bk-seo" }, [
      el("b", { class: "small", text: "Google'da nasıl görünsün?" }), seoTitle, seoDesc, seoGo, seoSay]);
    const seoShow = () => { seoBox.hidden = !searchOk.checked; };
    searchOk.addEventListener("change", seoShow);
    seoShow();
    const searchNote = document.createTextNode("");
    /* Tanıtım yazısı (ilan metniyle aynı kutu): her şey seçildikten sonra, formdaki bilgilerden önerilir. Onaylanınca
       formun tanıtım alanına yazılır; sayfa kaydedilince yayına girer. */
    const introSlot = el("div");
    let introLast = { key: "", r: null };   // aynı bilgilerle ikinci kez model çağrılmaz
    const paintIntro = (auto) => {
      if (v.link_only) return;   // özel nitelikli rol: model çağrılmaz
      const now = intro.value.trim(), by = (body, state, who) => ({ state, text: body, by: who || "user", gaps: [] });
      introSlot.replaceChildren(listingText(now ? { ...by(now, "on"), redo: true } : { state: auto ? "none" : "off", want: auto, gaps: [] },
        d.intent_id, "Tanıtım", () => {}, { max: 300, bare: "Kullanmazsan sayfan tanıtım yazısı olmadan yayınlanır.", send: async (b) => {
          if (b.op === "use" || b.op === "write") { intro.value = b.text.trim().replace(/\s+/g, " "); return intro.value ? by(intro.value, "on", b.op === "use" ? "model" : "user") : by("", "off"); }
          if (b.op === "off") { intro.value = ""; return by("", "off"); }
          const x = collect();
          delete x.intro; delete x.seo_title; delete x.seo_description;
          const key = JSON.stringify(x);
          const r = b.op !== "again" && introLast.key === key ? introLast.r
            : await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/booking/intro`, { setup: x });
          introLast = { key, r };
          if (!r.text) { if (b.op === "suggest") return by("", "off"); throw new Error("Şu an bir metin çıkaramadım. İstersen kendin yaz."); }
          return { state: "draft", text: r.text, lines: r.lines, by: "model", gaps: [] };
        } }));
    };
    const review = el("ul", { class: "bk-review small" });
    const feeBox = el("div");
    SEC.publish = sec("Yayınla", "Sayfan böyle görünecek. Değiştirmek istediğin satıra dokun.", [review, introSlot, feeBox,
      v.link_only ? null : el("label", { class: "check small" }, [searchOk,
        el("span", {}, [document.createTextNode("Google ve diğer arama motorlarında görünsün. Sayfan böyle açık yayınlanır; istemezsen işareti kaldır, sonra da kapatabilirsin. "), searchNote])]),
      v.link_only ? null : seoBox,
      v.terms_needed ? el("div", { class: "bk-terms" }, [
        el("b", { class: "small", text: "Sayfa şartları (bir kez onaylarsın)" }),
        el("ul", { class: "terms small" }, (v.terms || []).map((t) => el("li", { text: t }))),
        el("label", { class: "check small" }, [ok, document.createTextNode(" Şartları okudum, onaylıyorum.")])]) : null].filter(Boolean));
    const msg = el("div", { class: "say" });
    // Google kapalıyken arama başlığı sorulmaz ama sahibinin kaydettiği silinmez: yeniden açınca yerindedir
    const seoText = (i, k) => (searchOk.checked ? i.value.trim().replace(/\s+/g, " ") : (v.saved && v.setup[k]) || "");
    const collect = () => {
      const p = pf.get(), noPrice = shut("price");
      return {
        business_name: name.value.trim(), business_type: type, capabilities: caps(),
        ...(limits().license && licenseIn.value.trim() ? { license_no: licenseIn.value.trim().replace(/\s+/g, " ") } : {}),
        ...(intro.value.trim() ? { intro: intro.value.trim().replace(/\s+/g, " ") } : {}),
        services: [...chosen.entries()].map(([n, x]) => ({ name: n,
          ...(hasBooking() && x.minutes ? { minutes: x.minutes } : {}), ...(x.unit ? { unit: x.unit } : {}),
          ...(x.price_try != null && !noPrice ? { price_try: x.price_try } : {}),
          ...(hasOrder() && x.stock != null && !x.variants.filter((y) => y.name).length ? { stock: x.stock } : {}),
          ...(hasRental() && x.rent_units ? { rent_units: x.rent_units } : {}), ...(x.service != null ? { service: x.service } : {}),
          ...(x.kind ? { kind: x.kind } : {}), ...(x.photo ? { photo: x.photo } : {}),
          ...(hasBooking() && x.seats > 1 ? { seats: x.seats } : {}), ...(hasBooking() && x.when ? { when: x.when } : {}),
          ...((x.specs || []).filter((y) => y.label && (Array.isArray(y.v) ? y.v.length : String(y.v ?? "").trim())).length
            ? { specs: x.specs.filter((y) => y.label && (Array.isArray(y.v) ? y.v.length : String(y.v ?? "").trim())).map((y) => ({ ...y })) } : {}),
          ...(x.variants.filter((y) => y.name).length ? { variants: x.variants.filter((y) => y.name).map((y) => ({ name: y.name,
            ...(hasBooking() && y.minutes ? { minutes: y.minutes } : {}), ...(y.price_try != null && !noPrice ? { price_try: y.price_try } : {}),
            ...(hasOrder() && y.stock != null ? { stock: y.stock } : {}) })) } : {}) })),
        delivery: hasOrder() ? [...dlv.entries()].map(([kind, fee]) => ({ kind, ...(fee != null && kind !== "pickup" && !noPrice ? { fee_try: fee } : {}) })) : [],
        days: dayChips.get().length ? dayChips.get().map(Number) : H.days, ...(close.value > open.value ? { open: open.value, close: close.value } : { open: H.open, close: H.close }),
        break: hasBreak.checked ? { from: b0.value, to: b1.value } : null,
        resources: hasBooking() ? team.filter((r) => r.name).map((r) => ({ ...(r.key ? { key: r.key } : {}), name: r.name,
          ...(r.title ? { title: r.title } : {}), skills: r.skills.filter((n) => chosen.has(n)), days: [...r.days].sort(),
          ...(r.open && r.close ? { open: r.open, close: r.close } : {}), ...(!noPrice && Object.keys(r.prices || {}).length ? { prices: r.prices } : {}) })) : [],
        ...(hasBooking() ? { cancel_notice: Number(leave1.get() || 0), auto: auto.checked, ...plus.get(noPrice),
          questions: asks.filter((q) => q.label).map((q) => ({ label: q.label, required: q.required, options: q.options.split(",").map((o) => o.trim().replace(/\s+/g, " ")).filter(Boolean) })),
          ...(online.size ? { online: [...online] } : {}), ...(meet.value.trim() ? { meet_url: meet.value.trim() } : {}) } : {}),
        step: Number(step.get() || 30), capacity: cap, horizon_days: Number(horizon.get() || 14), min_notice: Number(notice.get() ?? 60),
        place: { city: p.city, district: p.district, ...(p.neighborhood ? { neighborhood: p.neighborhood } : {}) },
        ...(!v.link_only && Object.keys(contact()).length ? { contact: contact() } : {}),
        ...(!v.link_only && pics.logo ? { logo: pics.logo } : {}), ...(!v.link_only && pics.cover ? { cover: pics.cover } : {}),
        search: !v.link_only && searchOk.checked,
        ...(!v.link_only && seoText(seoTitle, "seo_title") ? { seo_title: seoText(seoTitle, "seo_title") } : {}),
        ...(!v.link_only && seoText(seoDesc, "seo_description") ? { seo_description: seoText(seoDesc, "seo_description") } : {}),
      };
    };
    // Her adımın kendi denetimi: "İleri" yalnız o adımı, "Yayınla" hepsini sırayla denetler
    const CHECK = {
      page: (x) => (x.business_name.length < 2 ? "Sayfanın adını yaz." : null),      // sicil numarası taslakta boş kalabilir; yayında sunucu ister
      caps: (x) => (!x.capabilities.length ? "Sayfada ne yapılabilsin? En az birini seç." : null),
      offer: (x) => (!x.services.length ? "En az bir hizmet, ürün ya da konu ekle." : null),
      hours: (x) => (!x.services.some((y) => y.minutes || (y.variants || []).some((z) => z.minutes)) ? "Randevu için en az birinin süresini seç."
        : !x.days.length ? "En az bir gün seç." : x.close <= x.open ? "Kapanış saati açılıştan sonra olmalı." : null),
      rental: (x) => (!x.services.some((y) => y.rent_units) ? "En az birinin kiralık adedini yaz ya da kiralamayı kapat." : null),
      delivery: (x) => (!x.delivery.length ? "Sipariş için en az bir teslim şekli seç." : null),
      place: (x) => (!x.place.city || !x.place.district ? "İl ve ilçe seç." : v.contact_open && !(x.contact || {}).phone ? "Müşterinin arayacağı telefonu yaz." : null),
    };
    const check = (x) => { for (const st of visible()) { const e = CHECK[st.id] && CHECK[st.id](x); if (e) return [st.id, e]; } return null; };
    /* Yayın adımının ücretleri (082): sayfa yayını ve randevu formu iki ayrı kalem. Tutar sunucudan gelir; fiyat açık
       değilse ücretsiz görünür. pay: bu düğmeye basınca krediden düşecekler; then: yayından sonra ödeme ekranına geç. */
    let F = v.fees || {};
    const feeState = () => {
      const page = F.page || null, wants = !!F.form && caps().some((k) => (F.form.opens || []).includes(k)), form = wants ? F.form : null;
      const pageDue = !!page && page.state === "due", formDue = !!form && form.state === "due";
      const have = pageDue ? page.available_kurus : formDue ? form.available_kurus : 0;
      const pageOk = !pageDue || page.enough;
      return { page, form, pageDue, formDue, pageOk, formOk: formDue && pageOk && have >= form.amount_kurus + (pageDue ? page.amount_kurus : 0) };
    };
    async function paintFees() {
      const show = () => {
        const s = feeState();
        const row = (f, note) => el("div", { class: "row" }, [el("span", {}, [el("b", { text: f.short }), note ? el("span", { class: "muted small", text: " · " + note }) : null].filter(Boolean)),
          el("b", { text: f.state === "due" ? f.amount : f.state === "paid" ? (f.waived ? "ücretsiz hakkın" : "ödendi") : f.state === "open" ? "açık" : f.free_left ? `ücretsiz (${f.free_left} hakkın var)` : "şu an ücretsiz" })]);
        const rows = [s.page ? row(s.page, s.pageDue ? `${s.page.days} gün` : null) : null, s.form ? row(s.form, s.formDue ? `${s.form.days} gün` : null) : null].filter(Boolean);
        feeBox.replaceChildren(...(rows.length ? [el("div", { class: "fee-step" + (s.pageDue || s.formDue ? "" : " ok") }, [...rows,
          s.formDue ? el("span", { class: "muted small", text: "Formu açmadan da yayınlayabilirsin; müşterin sayfanı görür, gün ve saat seçemez. Formu sonra da açabilirsin." }) : null,
          ...[s.pageDue && s.page.limit_note, s.formDue && s.form.limit_note].filter(Boolean).map((t) => el("span", { class: "small", text: t })),
          s.pageDue || s.formDue ? el("span", { class: "muted small", text: `Kredin: ${(s.pageDue ? s.page : s.form).available}` }) : null].filter(Boolean))] : []));
        paintPub();
      };
      show();
      try {
        const q = /^[a-z][a-z0-9_]{1,63}$/.test(type || "") ? "?type=" + encodeURIComponent(type) : "";
        F = await api("GET", `/v1/jobs/${encodeURIComponent(d.intent_id)}/booking/fees` + q); show();
      } catch (_) { /* tutar okunamadıysa sunucu yayında yine denetler */ }
    }
    const payHref = "/kredim?is=" + encodeURIComponent(d.intent_id);
    const save = async (publish, btn, asDraft, o = {}) => {
      const x = collect();
      const bad = check(x);
      msg.replaceChildren();
      if (bad) { go(bad[0]); return msg.append(say(bad[1], "err")); }
      if (publish && v.terms_needed && !ok.checked) return msg.append(say("Yayınlamak için şartları onaylaman gerekiyor.", "err"));
      btn.disabled = true;
      try {
        const r = await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/booking`, { setup: x, publish,
          accept_terms: publish && ok.checked, ...(asDraft ? { draft: true } : {}), ...(o.fees && Object.keys(o.fees).length ? { fees: o.fees } : {}) });
        if (publish && !r.published && r.waiting) { btn.disabled = false; if (v.license) v.license = { state: "pending", say: r.waiting }; paintLimits(); return msg.append(say("Sayfanı kaydettim. " + r.waiting, "sys")); }
        if (o.then) return go2(o.then);
        refresh();
      } catch (e) { btn.disabled = false; msg.append(say(e.message, "err")); }
    };
    const go2 = leave;   // ödeme formu yalnız Kredim adresinde açılabilir: tam sayfa geçiş
    const pubs = el("span", { class: "pubs" });
    function paintPub() {
      const s = feeState(), fees = (...fs) => Object.fromEntries(fs.map((f) => [f.price_key, f.amount_kurus]));
      const b = (text, cls, fn) => { const x = el("button", { type: "button", class: "btn" + (cls ? " " + cls : ""), text, onclick: () => fn(x) }); return x; };
      if (s.pageDue && !s.pageOk) {       // önce sayfa: taslak kaydedilir, ödeme gelince yayına girer
        pubs.replaceChildren(s.page.topup_open ? b(`${s.page.amount} öde ve yayınla`, "primary", (x) => save(false, x, false, { then: payHref })) : say("Ödeme şu an kapalı.", "sys"));
        return;
      }
      const base = s.pageDue ? [s.page] : [];
      const plain = v.published ? "Değişiklikleri yayınla" : s.pageDue ? `${s.page.amount} öde ve yayınla` : "Kaydet ve yayınla";
      if (!s.formDue) { pubs.replaceChildren(b(plain, "primary", (x) => save(true, x, false, { fees: fees(...base) }))); return; }
      const only = b(s.pageDue ? `Yalnız sayfayı yayınla (${s.page.amount})` : "Yalnız sayfayı yayınla", "", (x) => save(true, x, false, { fees: fees(...base) }));
      const total = s.pageDue ? "Yayınla ve formu aç" : `Yayınla ve formu aç (${s.form.amount})`;
      if (s.formOk) pubs.replaceChildren(b(total, "primary", (x) => save(true, x, false, { fees: fees(...base, s.form) })), only);
      else if (s.form.topup_open) pubs.replaceChildren(b(`Yayınla ve ${s.form.amount} öde`, "primary", (x) => save(true, x, false, { fees: fees(...base), then: payHref })), only);
      else pubs.replaceChildren(only);
    }
    const draft = el("button", { type: "button", class: "btn", text: "Taslak olarak kaydet", onclick: () => save(false, draft) });

    /* Kısa kart adımları. Adımlar ve koşulları sunucudan (modül kaydı): ortak adımlar her zaman, modül adımı
       (saatler ve randevu, kiralık, teslim) yalnız o yetenek açıkken. Yeni sayfa: adım adım ilerler. Yayındaki sayfa:
       adımların tek satır özeti; yalnız değiştirilecek adım açılır. */
    const STEPS = (v.steps && v.steps.length ? v.steps : Object.keys(SEC).map((id) => ({ id, title: id, needs: [] })))
      .filter((st) => SEC[st.id]);
    const visible = () => STEPS.filter((st) => !st.needs.length || st.needs.some((k) => caps().includes(k)));
    let cur = v.published ? null : (STEPS.find((st) => !st.done && st.id !== "publish") || STEPS[0]).id;
    const rail = el("div", { class: "bk-rail" });
    const body = el("div", { class: "bk-step" });
    const nav = el("div", { class: "actions" });
    const summaryOf = (st) => (st.summary ? st.summary : "");
    function go(id) { cur = id; layout(); const f = body.querySelector("input, select, button"); if (f && id !== "publish") try { f.focus({ preventScroll: true }); } catch (_) {} }
    /* Neredeyim: "3/6 · Ne yapabilsin?" ve dokunulabilir ince çubuklar. Ad listesi yok; dar ekranda da taşmaz. */
    function paintRail() {
      if (!cur) return rail.replaceChildren();
      const vis = visible(), i = Math.max(0, vis.findIndex((st) => st.id === cur));
      rail.replaceChildren(el("div", { class: "bk-where small" }, [el("b", { text: `Adım ${i + 1} / ${vis.length}` }),
        i + 1 < vis.length ? el("span", { class: "muted", text: "Sırada: " + vis[i + 1].title }) : null].filter(Boolean)),
      el("div", { class: "bk-bars" }, vis.map((st, k) => el("button", { type: "button", class: "bk-bar" + (k < i ? " done" : k === i ? " on" : ""),
        "aria-current": k === i ? "step" : "false", "aria-label": `${k + 1}. adım: ${st.title}`, title: st.title, onclick: () => go(st.id) }))));
    }
    function layout() {
      if (!ready) return;
      const vis = visible();
      if (cur && !vis.some((st) => st.id === cur)) cur = vis[0].id;
      for (const k of Object.keys(SEC)) SEC[k].hidden = k !== cur;
      if (!cur) {   // yayındaki sayfa: adım özetleri
        rail.replaceChildren();
        body.replaceChildren(el("div", { class: "bk-sums" }, vis.filter((st) => st.id !== "publish").map((st) =>
          el("div", { class: "bk-sum" }, [el("span", { class: "rhead" }, [el("b", { text: st.title }),
            el("span", { class: "muted small", text: summaryOf(st) })]),
            el("button", { type: "button", class: "chip", text: "Değiştir", onclick: () => go(st.id) })]))));
        nav.replaceChildren(); return;
      }
      const i = vis.findIndex((st) => st.id === cur);
      paintRail();
      if (cur === "hours") paintDur(); else if (cur === "delivery") paintStock(); else if (cur === "rental") paintRent();
      body.replaceChildren(SEC[cur]);
      if (cur === "publish") { paintFees(); SEC.publish.insertBefore(introSlot, feeBox); paintIntro(true); }
      intro.hidden = cur === "page" && v.published && !v.link_only;    // yazı alanının yerine kutunun kendisi
      if (cur === "page" && v.published) { SEC.page.insertBefore(introSlot, intro); paintIntro(false); }   // yayındaki sayfada yalnız istenince
      if (cur === "publish") searchNote.textContent = contactShown().length ? `Sayfanda açtığın ${contactShown().join(" ve ")} aramada da görünür.` : "";
      if (cur === "publish") review.replaceChildren(...vis.filter((st) => st.id !== "publish").map((st) => el("li", {}, [
        el("button", { type: "button", class: "rv-go", onclick: () => go(st.id) }, [el("b", { text: st.title }), el("span", { text: liveSummary(st.id) }),
          el("span", { class: "linkish", text: "Değiştir" })])])));
      const back = i > 0 ? el("button", { type: "button", class: "btn", text: "Geri", onclick: () => go(vis[i - 1].id) }) : null;
      // Yayındaki sayfa: değişiklik önce taslağa gider; müşteri "Yayına al"a kadar bugünkü sayfayı görür
      const next = cur !== "publish" ? el("button", { type: "button", class: "btn primary", text: v.published ? "Taslağa ekle" : "İleri", onclick: () => {
        const e = CHECK[cur] && CHECK[cur](collect());
        msg.replaceChildren();
        if (e) return msg.append(say(e, "err"));
        if (v.published) return save(false, next, true);
        go(vis[i + 1].id);
      } }) : null;
      const close = v.published ? el("button", { type: "button", class: "btn", text: "Vazgeç", onclick: () => { cur = null; msg.replaceChildren(); layout(); } }) : null;
      nav.replaceChildren(...[v.published ? null : back, next, cur === "publish" ? pubs : null, !v.published ? draft : null, close].filter(Boolean));
    }
    // Yayın adımındaki gözden geçirme: o anki seçimlerden (kaydetmeden)
    function liveSummary(id) {
      const x = collect();
      const lbl = (k) => (capOpts.find((o) => o.id === k) || {}).label || k;
      if (id === "page") return [x.business_name || "ad yok", type !== "diger" && (cat[type] || {}).label].filter(Boolean).join(" · ");
      if (id === "caps") return x.capabilities.map(lbl).join(", ") || "seçilmedi";
      if (id === "offer") return x.services.map((y) => y.name + (y.price_try != null ? ` (${TL.format(y.price_try)} TL${y.unit ? ` / ${y.unit}` : ""})` : "")).join(", ") || "yok";
      if (id === "hours") return [`${x.days.map((d) => DAY_LABELS[d - 1]).join(", ")} ${x.open}–${x.close}`, x.resources.map((r) => r.name).join(", ")].filter(Boolean).join(" · ");
      if (id === "rental") return x.services.filter((y) => y.rent_units).map((y) => `${y.name} (${y.rent_units})`).join(", ") || "yok";
      if (id === "delivery") return x.delivery.map((dl) => (KINDS.find((k) => k.kind === dl.kind) || {}).label || dl.kind).join(", ");
      if (id === "place") return [[x.place.district, x.place.city].filter(Boolean).join(" / ") || "seçilmedi", v.link_only ? null
        : contactShown().length ? contactShown().join(" ve ") + " görünür" : "telefon ve adres görünmez"].filter(Boolean).join(" · ");
      return "";
    }
    form.append(rail, body, nav, msg);
    ready = true;
    startValues(); paintSuggest(); paintTypes(); layout();
    // Yarım kalan kurulum: adı var ama türü ya da türünün hizmetleri yoksa yeniden bakılır
    if (!v.published && (P.role ? type === "diger" && chosen.size : s.business_name) && !((cat[type] || {}).services || []).length) askTypes();
    form.collect = collect;   // taslak çubuğu ("Yayına al") ve önizleme formun o anki halini kullanır
    form.check = check;
    return form;
  }

  /* Yayındaki sayfanın taslağı: değişenler kalem kalem, Vazgeç ve Yayına al. Taslak yokken kısa bilgi. */
  function draftBar(d, v, form) {
    const ch = (v.draft && v.draft.changes) || [];
    const msg = el("div", { class: "say" });
    if (!v.draft) {
      return el("div", { class: "draftbar idle" }, [el("span", { class: "db-dot", "aria-hidden": "true" }),
        el("span", { class: "small", text: "Yayında. Değişikliklerin önce taslağa gider; sen yayına alana kadar müşterilerin bugünkü sayfayı görür." })]);
    }
    const id = encodeURIComponent(d.intent_id);
    const drop = el("button", { type: "button", class: "btn", text: "Vazgeç", onclick: async () => {
      drop.disabled = true;
      try { await api("POST", `/v1/jobs/${id}/booking/discard`, {}); refresh(); }
      catch (e) { drop.disabled = false; msg.replaceChildren(say(e.message, "err")); }
    } });
    const pub = el("button", { type: "button", class: "btn primary", text: "Yayına al", onclick: async () => {
      const x = form.collect();
      const bad = form.check(x);
      if (bad) return msg.replaceChildren(say(bad[1], "err"));
      if (terms && !terms.checked) return msg.replaceChildren(say("Şartlar yenilendi; yayına almak için onaylaman gerekiyor.", "err"));
      pub.disabled = true;
      try { await api("POST", `/v1/jobs/${id}/booking`, { setup: x, publish: true, ...(terms ? { accept_terms: true } : {}) }); refresh(); }
      catch (e) { pub.disabled = false; msg.replaceChildren(say(e.message, "err")); }
    } });
    const OPS = { "~": "değişti", "+": "yeni", "-": "kalkıyor" };
    // Şartların yeni sürümünü henüz onaylamadıysa (yayındaki eski sayfa) burada okur ve onaylar
    const terms = v.terms_needed ? el("input", { type: "checkbox", "aria-label": "Sayfa şartlarını onaylıyorum" }) : null;
    return el("section", { class: "draftbar", "aria-label": "Taslak" }, [
      el("div", { class: "db-head" }, [
        el("span", { class: "db-dot on", "aria-hidden": "true" }),
        el("b", { text: `Taslak · ${ch.length} değişiklik` }),
        el("span", { class: "db-act" }, [drop, pub])]),
      ch.length ? el("ul", { class: "db-list" }, ch.map((c) => el("li", { class: "op-" + ({ "~": "ch", "+": "add", "-": "del" }[c.op] || "ch") }, [
        el("span", { class: "db-op", "aria-hidden": "true", text: c.op === "-" ? "−" : c.op }),
        el("b", { text: c.label }), el("span", { class: "muted", text: c.detail }),
        el("span", { class: "sr", text: " (" + (OPS[c.op] || "değişti") + ")" })]))) : null,
      el("p", { class: "muted small", text: "Yayına alana kadar müşterilerin eski hali görür. Fiyatları yalnız sen belirlersin." }),
      terms ? el("details", {}, [el("summary", { class: "small", text: "Sayfa şartları yenilendi, oku" }), el("ul", { class: "terms small" }, (v.terms || []).map((t) => el("li", { text: t })))]) : null,
      terms ? el("label", { class: "check small" }, [terms, document.createTextNode(" Şartları okudum, onaylıyorum.")]) : null,
      msg,
    ].filter(Boolean));
  }

  /* Müşterinin gördüğü sayfa (sağ panelde): kayıtlı hali (yayındaysa taslak dahil), yayındaki sayfayla aynı
     bloklarla çizilir. Taslağa her eklemede yenilenir. Dokunulmaz (inert): önizlemeden istek gönderilmez. */
  async function pagePreview(d, setup) {
    let r;
    try { r = await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/booking/preview`, { setup }); }
    catch (_) { return; }   // kurulum henüz eksik (ad, konum...): önizleme yok
    if (d.intent_id !== current) return;
    const x = r.listing, scr = x.screen || { head: [], blocks: [] };
    const page = el("div", { class: "pvw-page", inert: "" }, [...renderBlocks(scr.head, { x, preview: true }), ...renderBlocks(scr.blocks, { x, preview: true })]);
    const box = el("section", { class: "pvw" }, [
      el("div", { class: "pvw-h" }, [el("span", { class: "pvw-k", text: "Müşterinin gördüğü" }),
        el("span", { class: "muted small", text: r.published ? "taslak dahil" : "yayınlayınca" })]), page]);
    boardShow("Önizleme", "Önizleme", [box]);
  }

  /* Eski yol: "randevu vereceğim" talep olarak açılmış. Tek dokunuşla randevu sayfasına çevrilir. */
  function convertBanner(d) {
    const go = el("button", { type: "button", class: "btn primary", text: "Evet, randevu sayfası kur", onclick: async () => {
      go.disabled = true;
      try { await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/booking/convert`, {}); refresh(); }
      catch (e) { go.disabled = false; box.append(say(e.message, "err")); }
    } });
    const box = el("div", { class: "card group warn" }, [
      el("b", { text: "Müşterilerine randevu mu vermek istiyorsun?" }),
      el("span", { class: "small", text: "Bu iş, başka işletmelerden teklif isteyecek şekilde açılmış. İşletme sahibiysen, müşterilerinin hizmet ve saat seçip senden randevu alabileceği bir sayfa kuralım. Hazırlanan teklif bağlantıları iptal edilir." }),
      el("div", { class: "actions" }, [go]),
    ]);
    return box;
  }

  /* ---------- Randevu al (müşteri, yayındaki sayfa) ---------- */
  const leadText = (m) => (m % 1440 ? `${m / 60} saat` : `${m / 1440} gün`);
  function bookingCustomer(x, intentId) {
    const b = x.booking;
    const box = el("div", { class: "card bk-book" }, [el("h3", { text: "Randevu al" })]);
    const sel = new Set();
    /* Adımlar: hizmet → seçenekleri (kalemin kaydında birden çok değer varsa) → kiminle (ekip varsa) → gün ve saat → bilgiler.
       Tek seçimli adımda (kişi, saat) dokununca kendiliğinden ilerler; öncekilere çubuktan ya da seçilenlerden dönülür. */
    let cur = "svc", mins = 0, page = null, asking = 0;
    const picks = new Map();   // hizmet → işaretlenen seçenekler ("Renk: kırmızı"); işletmeye notun başında gider
    const offer = (n) => ((x.business || {}).offerings || []).find((o) => n === o.name || n.startsWith(o.name + " · ")) || {};
    const optsOf = (n) => (offer(n).specs || []).filter((o) => Array.isArray(o.v) && o.v.length > 1)
      .map((o) => ({ label: o.label, values: o.v.map((t) => t + (o.unit ? ` ${o.unit}` : "")) }));
    /* Grup hizmetinde kaç kişi, hizmete eklenen küçük işler (105): ikisi de "Seçenekler" adımında */
    let party = 1, rate = 0;
    const adds = new Set(), EXTRAS = b.extras || [];
    const group = () => b.services.find((z) => sel.has(z.name) && z.seats > 1) || null;
    const extrasOf = () => EXTRAS.filter((e) => !(e.only || []).length || [...sel].some((n) => e.only.includes(n) || e.only.includes(n.split(" · ")[0])));
    const added = () => extrasOf().filter((e) => adds.has(e.name));
    const optNodes = new Map();
    const optBox = el("div", { class: "bk-opts" });
    const steps = () => [{ id: "svc", t: "Hizmet" }, sel.size && ([...sel].some((n) => optsOf(n).length) || group() || extrasOf().length) && { id: "opt", t: "Seçenekler" },
      RES.length && { id: "who", t: "Kiminle?" }, { id: "day", t: "Gün ve saat" }, { id: "me", t: "Bilgilerin" }].filter(Boolean);
    const canOpen = (id) => id === "svc" || (sel.size > 0 && (id === "opt" || id === "who" || ((!RES.length || RES.some(canDo)) && (id === "day" || !!slot))));
    const next = (d) => { const l = steps(); return l[l.findIndex((z) => z.id === cur) + d]; };
    const rail = el("div", { class: "bk-rail bk-crail" });
    const picked = el("div", { class: "bk-picked" });
    const back = el("button", { type: "button", class: "btn", text: "Geri", onclick: () => go(next(-1).id) });
    const fwd = el("button", { type: "button", class: "btn primary", text: "İleri", onclick: () => go(next(1).id) });
    const foot = el("div", { class: "bk-foot" });
    const pages = {};   // adım → bölümü
    const whenText = () => { const [h, m] = slot.split(":").map(Number), e = h * 60 + m + mins;
      return `${dayText} · ${slot}–${String(Math.floor(e / 60) % 24).padStart(2, "0")}:${String(e % 60).padStart(2, "0")}`; };
    let dayText = "";
    function go(id) {
      if (!canOpen(id)) return;
      const moved = id !== cur;
      cur = id;
      if (id === "opt") paintOpts();
      if (id === "day" && !slotsBox.childElementCount) loadSlots();
      if (id === "me") { review.replaceChildren(...reviewRows()); paintRepeat(); }
      if (moved) msg.replaceChildren();
      paintSteps();
      if (moved) { rail.scrollIntoView({ block: "nearest" }); const l = pages[id].querySelector("legend"); l.tabIndex = -1; l.focus({ preventScroll: true }); }
    }
    function paintSteps() {
      const l = steps(), i = l.findIndex((z) => z.id === cur);
      rail.replaceChildren(el("div", { class: "bk-where small" }, [el("b", { text: `Adım ${i + 1} / ${l.length}` }),
        l[i + 1] ? el("span", { class: "muted", text: "Sırada: " + l[i + 1].t }) : null].filter(Boolean)),
      el("div", { class: "bk-bars" }, l.map((z, k) => el("button", { type: "button", class: "bk-bar" + (k < i ? " done" : k === i ? " on" : ""), disabled: !canOpen(z.id),
        "aria-current": k === i ? "step" : "false", "aria-label": `${k + 1}. adım: ${z.t}`, onclick: () => go(z.id) }, [el("span", { text: z.t })]))));
      for (const [id, n] of Object.entries(pages)) n.hidden = id !== cur;
      formBox.hidden = cur !== "me";
      // Seçilenler: dokununca o adıma döner. Son adımda yerini özet alır.
      const wn = who ? (RES.find((z) => z.key === who) || {}).name : null;
      const tag = (text, id) => el("button", { type: "button", class: "bk-pk on", text, title: "Değiştir", onclick: () => go(id) });
      picked.hidden = cur === "svc" || cur === "me";
      picked.replaceChildren(...[...sel].map((n) => tag(n, "svc")), ...(wn ? [tag(wn, "who")] : []), ...(slot ? [tag(whenText(), "day")] : []));
      back.hidden = i === 0;
      fwd.hidden = cur === "me" || (cur === "day" && !slot);   // saate dokununca kendiliğinden ilerler
      foot.classList.toggle("stick", cur === "svc" || cur === "opt");   // uzun listede İleri hep elinin altında
      fwd.disabled = !l[i + 1] || !canOpen(l[i + 1].id);
    }
    function paintOpts() {
      const own = [...sel].filter((n) => optsOf(n).length);
      optBox.replaceChildren(...own.map((n) => {
        if (!optNodes.has(n)) optNodes.set(n, productOptions(optsOf(n), (t) => { if (t) picks.set(n, t); else picks.delete(n); }));
        return el("div", { class: "bk-opt" }, [own.length > 1 ? el("b", { text: n }) : null, optNodes.get(n)].filter(Boolean));
      }));
      const g = group(), changed = () => { reset(); paintSum(); paintOpts(); paintSteps(); };
      if (g) {
        const turn = (d, text, label) => el("button", { type: "button", class: "chip", text, "aria-label": label, disabled: party + d < 1 || party + d > g.seats, onclick: () => { party += d; changed(); } });
        optBox.prepend(el("div", { class: "bk-opt" }, [el("b", { text: "Kaç kişisiniz?" }), el("div", { class: "stepper" }, [turn(-1, "−", "Azalt"), el("b", { class: "cap-val", text: String(party), "aria-live": "polite" }), turn(1, "+", "Artır")])]));
      }
      if (extrasOf().length) optBox.append(el("div", { class: "bk-opt" }, [el("b", { text: "Eklemek istediğin var mı?" }), el("div", { class: "bk-svcs" }, extrasOf().map((e) => el("button", { type: "button", class: "chip bk-svc" + (adds.has(e.name) ? " on" : ""),
        "aria-pressed": String(adds.has(e.name)), disabled: !adds.has(e.name) && added().length >= 5, onclick: () => { if (adds.has(e.name)) adds.delete(e.name); else adds.add(e.name); changed(); } },
      [el("b", { text: e.name }), el("span", { text: [e.minutes ? `+${e.minutes} dk` : null, e.price_try === 0 ? "ücretsiz" : e.price_try != null ? `${TL.format(e.price_try)} TL` : null].filter(Boolean).join(" · ") })])))]));
    }
    const optText = () => { const l = [...sel].filter((n) => picks.has(n)); return l.map((n) => (l.length > 1 ? `${n}: ` : "") + picks.get(n)).join(" · "); };
    const reviewRows = () => [["Hizmet", [...sel].join(" + ")], ["Kişi", group() ? String(party) : ""], ["Ek hizmet", added().map((e) => e.name).join(" + ")], ["Seçenekler", optText()],
      ["Kiminle", RES.length ? (who ? RES.find((z) => z.key === who).name : "Farketmez") : ""], ["Gün ve saat", whenText()],
      ["Süre", `${mins} dk`], ["Tutar", priceText()]].filter(([, v]) => v)
      .map(([k, v]) => el("li", {}, [el("span", { class: "k", text: k }), el("span", { class: "v", text: v })]));
    const review = el("ul", { class: "summary bk-rev" });
    let day = null, slot = null, who = null;   // who: ekipten seçilen kişi/kaynak (null = farketmez)
    const RES = b.resources || [];
    const canDo = (r) => !(r.skills || []).length || [...sel].every((n) => r.skills.includes(n) || r.skills.includes(n.split(" · ")[0]));
    const whoBox = el("div", { class: "bk-svcs" });
    function paintWho() {
      if (!RES.length) return;
      const ok = RES.filter(canDo);
      if (who && !ok.some((r) => r.key === who)) who = null;
      const pick = (k) => { if (who !== k) { who = k; reset(); } paintWho(); paintSum(); go("day"); };
      const row = (k, name, sub) => el("button", { type: "button", class: "chip bk-svc" + (who === k ? " on" : ""), "aria-pressed": String(who === k), onclick: () => pick(k) },
        [el("b", { text: name }), sub ? el("span", { text: sub }) : null].filter(Boolean));
      const cost = (r) => { const l = chosen(); return r.prices && l.some((z) => r.prices[z.name] != null) && l.every((z) => (r.prices[z.name] ?? z.price_try) != null)
        ? `${TL.format(l.reduce((a, z) => a + (r.prices[z.name] ?? z.price_try), 0))} TL` : null; };   // yalnız kendi fiyatı olanda yazar
      whoBox.replaceChildren(row(null, "Farketmez", "O saatte boş olan ilgilenir"),
        ...ok.map((r) => row(r.key, r.name, [r.title, r.days_text, cost(r)].filter(Boolean).join(" · "))));
      if (sel.size && !ok.length) whoBox.append(el("p", { class: "muted small", text: "Seçtiğin hizmetlerin hepsini birlikte yapan kimse yok; birini çıkar." }));
    }
    const reset = () => { rate = 0; day = null; slot = null; page = null; asking++; daysBox.replaceChildren(); slotsBox.replaceChildren(); };   // seçim değişti: saatler yeniden sorulur
    const total = el("span", { class: "help", text: "Bir veya birkaç hizmet seç." });
    // Kişinin kendi fiyatı varsa (işletme yazar) toplam ona göre; kimse seçilmediyse fiyatın değişebileceği yazar
    const priceOf = (z) => { const r = who && RES.find((y) => y.key === who); return r && r.prices && r.prices[z.name] != null ? r.prices[z.name] : z.price_try; };
    const isOnline = (n) => (b.online || []).some((o) => n === o || n.startsWith(o + " · "));
    const varies = () => !who && RES.filter(canDo).some((r) => [...sel].some((n) => r.prices && r.prices[n] != null));
    const svc = el("div", { class: "bk-svcs" }, b.services.map((s) => {
      const pic = offer(s.name).photo;
      const c = el("button", { type: "button", class: "chip bk-svc", "aria-pressed": "false", onclick: () => {
        if (sel.has(s.name)) sel.delete(s.name);
        else { if (s.seats > 1 || group()) sel.clear(); if (sel.size < 5) sel.add(s.name); }   // grup hizmeti tek başına alınır
        party = 1;
        b.services.forEach((z, i) => { const on = sel.has(z.name), n = svc.children[i]; n.classList.toggle("on", on); n.setAttribute("aria-pressed", String(on)); });
        reset(); paintWho(); paintSum(); paintSteps();
      } }, [pic ? el("img", { src: picUrl(pic), alt: "", loading: "lazy" }) : null, el("b", { text: s.name }),
        el("span", { text: svcText({ ...s, name: null }) + (isOnline(s.name) ? " · çevrim içi" : "") + (s.seats > 1 ? ` · en çok ${s.seats} kişi` : "") + (s.when_text ? ` · ${s.when_text}` : "") })].filter(Boolean));
      return c;
    }));
    const chosen = () => b.services.filter((z) => sel.has(z.name));
    // Veritabanındaki hesapla aynı (core.booking_price): hizmete saat farkı, sonra kişi sayısı; ek hizmete saat farkı yok
    const known = () => chosen().every((z) => priceOf(z) != null) && added().every((e) => e.price_try != null);
    const cost = () => (chosen().reduce((a, z) => a + Math.round(priceOf(z) * (100 + rate) / 100), 0) + added().reduce((a, e) => a + e.price_try, 0)) * party;
    const rateText = (n) => (n > 0 ? `%${n} fazla` : `%${-n} indirimli`);
    const priceText = () => (known() ? `${TL.format(cost())} TL` + (rate ? ` (bu saatte ${rateText(rate)})` : "")
      + (varies() ? " (kişiye göre değişebilir)" : "") : "İşletme söyler");
    function paintSum() {
      mins = chosen().reduce((a, z) => a + z.minutes, 0) + added().reduce((a, e) => a + (e.minutes || 0), 0);
      const price = known();
      total.textContent = sel.size ? `Toplam ${mins} dk` + (price ? ` · ${priceText()}` : varies() ? " · fiyat seçtiğin kişiye göre değişebilir" : "") : "Bir veya birkaç hizmet seç.";
    }
    const every = el("button", { type: "button", class: "link-btn small", text: "Bütün hizmetleri göster", hidden: true, onclick: () => only(null) });
    const only = (names) => { b.services.forEach((s, i) => { svc.children[i].hidden = !!names && !names.includes(s.name) && !sel.has(s.name); }); every.hidden = !names; };
    // Sunulanın yanındaki düğme: hizmet seçili gelir; seçenekliyse seçeneğini müşteri işaretler
    box.pick = (name) => {
      const own = b.services.map((s, i) => [s.name, svc.children[i]]).filter(([n]) => n === name || n.startsWith(name + " · "));
      if (!own.length) return;
      if (own.length === 1 && !sel.has(own[0][0])) own[0][1].click();
      if (own.some(([n]) => sel.has(n))) { cur = "svc"; return go(next(1).id); }
      only(own.map(([n]) => n)); go("svc"); paintSteps();
      total.textContent = `${name}: seçeneğini işaretle.`;
    };
    const daysBox = el("div", { class: "chips days bk-cal" });
    const slotsBox = el("div", { class: "bk-slots" });
    const formBox = el("div", { class: "iform", hidden: true });
    const msg = el("div", { class: "say" });

    /* Randevu alınabilen günler takvimde: haftalar alt alta (en çok 5), uzun ufukta "Sonraki günler" */
    function paintDays(list) {
      if (!list.length) return daysBox.replaceChildren();
      const by = new Map(list.map((d) => [d.date, d])), DAY = 864e5, at = (t) => Date.parse(t + "T00:00Z"), iso = (t) => new Date(t).toISOString().slice(0, 10);
      const monday = (t) => t - ((new Date(t).getUTCDay() + 6) % 7) * DAY;
      const from = monday(at(list[0].date)), weeks = (monday(at(list[list.length - 1].date)) - from) / (7 * DAY) + 1, last = Math.ceil(weeks / 5) - 1;
      if (page == null) page = day ? Math.max(0, Math.min(last, Math.floor((at(day) - from) / (35 * DAY)))) : 0;
      const start = from + page * 35 * DAY, n = Math.min(5, weeks - page * 5) * 7;
      const name = (t, o) => new Date(t).toLocaleDateString("tr-TR", { timeZone: "UTC", ...o });
      const a = name(start, { month: "long", year: "numeric" }), z = name(start + (n - 1) * DAY, { month: "long", year: "numeric" });
      const turn = (d, text, label) => el("button", { type: "button", class: "btn", text, "aria-label": label, disabled: page + d < 0 || page + d > last, onclick: () => { page += d; paintDays(list); } });
      daysBox.replaceChildren(el("div", { class: "bk-cal-h" }, [el("b", { text: a === z ? a : `${a} – ${z}` }),
        last ? el("div", { class: "row" }, [turn(-1, "‹", "Önceki günler"), turn(1, "›", "Sonraki günler")]) : null].filter(Boolean)),
      ...["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"].map((t) => el("span", { class: "bk-wd", text: t })),
      ...Array.from({ length: n }, (_, k) => {
        const t = start + k * DAY, dd = by.get(iso(t)), no = new Date(t).getUTCDate();
        const kids = () => [el("b", { text: String(no) }), k === 0 || no === 1 ? el("small", { text: name(t, { month: "short" }) }) : null].filter(Boolean);
        if (!dd) return el("span", { class: "bk-nd" }, kids());
        return el("button", { type: "button", class: "chip" + (dd.date === day ? " on" : "") + (dd.free ? "" : " full"), disabled: !dd.free && !b.waitlist, "aria-pressed": String(dd.date === day),
          "aria-label": `${dd.label}, ${dd.free ? dd.free + " boş saat" : "dolu"}`, title: dd.free ? `${dd.free} boş saat` : "Dolu",
          onclick: () => { day = dd.date; slot = null; rate = 0; paintDays(list); paintSteps(); loadSlots(); } }, kids());
      }));
    }
    async function loadSlots() {
      if (!sel.size) return;
      const mine = ++asking;
      slotsBox.replaceChildren(working("Boş saatlere bakıyorum…"));
      try {
        const q = "services=" + encodeURIComponent([...sel].join("|")) + (day ? "&day=" + day : "") + (who ? "&resource=" + encodeURIComponent(who) : "")
          + (added().length ? "&extras=" + encodeURIComponent(added().map((e) => e.name).join("|")) : "") + (party > 1 ? "&party=" + party : "");
        const r = await api("GET", `/v1/listings/${encodeURIComponent(x.listing_id)}/slots?` + q);
        if (mine !== asking) return;   // bu arada başka gün, kişi ya da hizmet seçildi
        day = r.date;
        dayText = (r.days.find((z) => z.date === day) || {}).label || day || "";
        paintDays(r.days);
        const free = r.slots.filter((t) => t.free).length;
        slotsBox.replaceChildren();
        if (free) slotsBox.append(el("b", { class: "small", text: `${dayText} · ${free} boş saat` }));
        else slotsBox.append(el("p", { class: "muted small", text: r.days.some((d) => d.free) ? "Bu gün için boş saat kalmadı. Takvimden başka bir gün seç." : "Yakın günlerde boş saat yok." }),
          ...(b.waitlist && day && r.slots.length ? [waitForm(day, dayText)] : []),
          ...(who && RES.filter(canDo).length > 1 ? [el("button", { type: "button", class: "btn", text: "Başka kişilere de bak", onclick: () => { who = null; reset(); paintWho(); paintSum(); paintSteps(); loadSlots(); } })] : []));
        for (const [title, lo, hi] of free ? [["Sabah", 0, 12], ["Öğleden sonra", 12, 17], ["Akşam", 17, 24]] : []) {
          const part = r.slots.filter((t) => parseInt(t.time, 10) >= lo && parseInt(t.time, 10) < hi);
          if (!part.length) continue;
          slotsBox.append(el("span", { class: "help", text: title }), el("div", { class: "slots" }, part.map((t) => {
            const c = el("button", { type: "button", class: "slot" + (t.time === slot ? " on" : ""), text: t.time, disabled: !t.free,
              "aria-label": t.free ? t.time + " boş" + (t.left ? `, ${t.left} yer` : "") + (t.rate ? `, ${rateText(t.rate)}` : "") : t.time + " dolu", onclick: () => {
                rate = t.rate || 0; paintSum();
                slot = t.time; for (const o of slotsBox.querySelectorAll(".slot")) o.classList.toggle("on", o === c);
                const wn = who ? (RES.find((z) => z.key === who) || {}).name : null;
                summary.textContent = `${[...sel].join(" + ")}${wn ? " · " + wn : ""} · ${dayText} · ${slot}`;
                go("me");
              } });
            if (t.free && (t.left || t.rate)) c.append(el("small", { text: [t.left ? `${t.left} yer` : null, t.rate ? `${t.rate > 0 ? "+" : "−"}%${Math.abs(t.rate)}` : null].filter(Boolean).join(" · ") }));
            return c;
          })));
        }
      } catch (e) { if (mine === asking) slotsBox.replaceChildren(say(e.message, "err")); }
    }

    /* Dolu güne bekleme listesi: saat tutmaz, yer açılınca iki taraf da görür */
    function waitForm(d, label) {
      const box1 = el("div", { class: "bk-wait" }), out = el("div", { class: "say" });
      const a = el("input", { type: "text", maxlength: 60, "aria-label": "Sıraya girecek kişinin adı", autocomplete: "given-name" }), t = el("input", { type: "tel", maxlength: 24, placeholder: "05xx xxx xx xx", "aria-label": "Sıraya girecek kişinin telefonu", autocomplete: "tel" });
      a.value = nm.value; t.value = phone.value;
      const yes = el("input", { type: "checkbox" });
      const btn = el("button", { type: "button", class: "btn primary", text: "Sıraya gir", onclick: async () => {
        out.replaceChildren();
        if (a.value.trim().length < 2) { a.focus(); return out.append(say("Adını yaz.", "err")); }
        if (!t.value.trim()) { t.focus(); return out.append(say("Telefonunu yaz.", "err")); }
        if (!yes.checked) return out.append(say("Adının ve numaranın işletmeye gitmesini onaylaman gerekiyor.", "err"));
        btn.disabled = true;
        try {
          await api("POST", `/v1/listings/${encodeURIComponent(x.listing_id)}/wait`, { services: [...sel], day: d, name: a.value.trim(), phone: t.value.trim(), ...(who ? { resource: who } : {}), ...(party > 1 ? { party } : {}), consent: true });
          box1.replaceChildren(el("b", { text: "Sıradasın" }), el("p", { class: "small", text: `${label} için yer açılınca Panelim'deki “Beklediğin günler”de görürsün; işletme isterse WhatsApp'tan da yazar.` }), el("a", { class: "btn", href: "/panelim", text: "Beklediğim günler" }));
          loadPanel();
        } catch (e) { btn.disabled = false; out.append(say(e.message, "err")); }
      } });
      const f = el("div", { class: "iform", hidden: true }, [named("Adın", a), named("Telefonun", t), el("label", { class: "check small" }, [yes, document.createTextNode(" Adım ve numaram yalnız bu işletmeye gösterilsin.")]), btn, out]);
      const open1 = el("button", { type: "button", class: "btn", text: "Bu gün için sıraya gir", onclick: () => { open1.hidden = true; f.hidden = false; a.focus(); } });
      box1.append(open1, f);
      return box1;
    }

    /* Düzenli randevu: aynı saat, sonraki haftalarda. Hangi günün dolu olduğu istemeden önce görünür. */
    let every1 = 0, times1 = 0;
    const repDays = el("div", { class: "bk-rep" });
    const counts = [2, 3, 4, 6, 8, 10, 12].filter((n) => n <= (b.repeat_max || 0));
    const repN = counts.length ? chips(counts.map((n) => ({ id: n, label: `${n} randevu` })), false, Math.min(4, b.repeat_max), null, () => paintRepeat(), true) : null;
    const repE = chips([[0, "Bir kez"], [7, "Her hafta"], [14, "2 haftada bir"], [28, "4 haftada bir"]].map(([id, label]) => ({ id, label })), false, 0, null, () => paintRepeat(), true);
    async function paintRepeat() {
      if (!repN) return;
      every1 = repE.get(); times1 = repN.get(); repN.node.hidden = !every1;
      if (!every1 || !slot) return repDays.replaceChildren();
      const key = [day, slot, every1, times1].join();
      repDays.dataset.key = key; repDays.replaceChildren(working("Sonraki günlere bakıyorum…"));
      try {
        const q = new URLSearchParams({ services: [...sel].join("|"), day, time: slot, every: every1, count: times1, party, ...(who ? { resource: who } : {}), ...(added().length ? { extras: added().map((e) => e.name).join("|") } : {}) });
        const r = await api("GET", `/v1/listings/${encodeURIComponent(x.listing_id)}/repeat?` + q);
        if (repDays.dataset.key !== key) return;
        const n = r.days.filter((d) => d.free).length;
        repDays.replaceChildren(el("div", { class: "chips" }, r.days.map((d) => el("span", { class: "tag" + (d.free ? " shared" : ""), text: d.label + (d.free ? "" : " · dolu") }))),
          el("span", { class: "help", text: n < r.days.length ? `${n} randevu istenir, dolu günler atlanır.` : `${n} randevunun hepsi boş, saat ${slot}.` }));
      } catch (e) { if (repDays.dataset.key === key) repDays.replaceChildren(say(e.message, "err")); }
    }
    const repBox = repN ? el("div", { class: "cal-f" }, [el("span", { class: "help", text: "Düzenli gelmek ister misin?" }), repE.node, repN.node, repDays]) : null;
    if (repN) repN.node.hidden = true;
    const depText = !b.deposit ? null : `Randevun onaylanınca ${b.deposit.kind === "percent" ? `bedelin %${b.deposit.value} kadarı` : `${TL.format(b.deposit.value)} TL`} kapora istenir. Doğrudan işletmenin hesabına gönderirsin; site parayı tutmaz. Hesap bilgisini onaydan sonra “Randevularım”da görürsün.`;

    const summary = el("b", { class: "small" });
    const nm = el("input", { type: "text", maxlength: 60, placeholder: "Adın", "aria-label": "Adın", autocomplete: "given-name" });
    myName().then((n) => { if (n && !nm.value) nm.value = n; });   // Bilgilerim'den hazır gelir
    const phone = el("input", { type: "tel", maxlength: 24, placeholder: "05xx xxx xx xx", "aria-label": "Telefonun", autocomplete: "tel" });
    const note = el("input", { type: "text", maxlength: 280, placeholder: "Not (isteğe bağlı)", "aria-label": "Not" });
    const ok = el("input", { type: "checkbox" });
    // İşletmenin soruları: seçenekliyse işaretlenir, değilse yazılır
    const asked = (b.questions || []).map((q) => {
      const multi = (q.options || []).length > 0;
      const c = multi ? chips(q.options.map((o) => ({ id: o, label: o })), false, null) : null;
      const i = multi ? null : el("input", { type: "text", maxlength: 120, "aria-label": q.label });
      return { q, get: () => (multi ? c.get() || "" : i.value.trim()), node: el("div", { class: "cal-f" }, [el("span", { class: "help", text: q.label + (q.required ? "" : " (isteğe bağlı)") }), multi ? c.node : i]) };
    });
    const send = el("button", { type: "button", class: "btn primary", text: b.auto ? "Randevu al" : "Randevu iste", onclick: async () => {
      msg.replaceChildren();
      if (nm.value.trim().length < 2) { nm.focus(); return msg.append(say("Adını yaz.", "err")); }
      if (!phone.value.trim()) { phone.focus(); return msg.append(say("Telefonunu yaz.", "err")); }
      const left = asked.find((a) => a.q.required && !a.get());
      if (left) return msg.append(say(`“${left.q.label}” sorusunu cevapla.`, "err"));
      if (!ok.checked) return msg.append(say("Adının ve numaranın işletmeye gitmesini onaylaman gerekiyor.", "err"));
      const said = [optText(), note.value.trim()].filter(Boolean).join(". ");
      if (said.length > 280) return msg.append(say("Seçeneklerin ve notun birlikte çok uzun oldu. Notunu kısalt ya da birkaç seçeneği kaldır.", "err"));
      send.disabled = true;
      try {
        const answers = asked.map((a) => ({ q: a.q.label, a: a.get() })).filter((a) => a.a);
        const done = await api("POST", `/v1/listings/${encodeURIComponent(x.listing_id)}/book`, { services: [...sel], day, time: slot,
          name: nm.value.trim(), phone: phone.value.trim(), note: said, intent_id: intentId || null,
          ...(who ? { resource: who } : {}), ...(answers.length ? { answers } : {}), ...(party > 1 ? { party } : {}),
          ...(added().length ? { extras: added().map((e) => e.name) } : {}), ...(every1 ? { repeat: { every: every1, count: times1 } } : {}), consent: true });
        const sure = done.status === "confirmed" && !done.waiting;
        box.replaceChildren(el("h3", { text: sure ? "Randevun onaylandı" : "İsteğin iletildi" }),
          el("p", { class: "small", text: sure ? `${summary.textContent}. Takvimine eklemek, saatini değiştirmek ya da iptal etmek için “Randevularım”ı aç.` : `${summary.textContent}. ${x.title} onaylayınca Panelim'deki “Randevularım” bölümünde görürsün; işletmeyle oradan yazışabilirsin.` }),
          done.count ? el("p", { class: "small", text: `${done.count} randevu alındı.` + (done.missed.length ? ` Dolu olduğu için atlanan: ${done.missed.map((d) => d.label).join(", ")}.` : "") }) : "",
          el("ul", { class: "summary bk-rev" }, reviewRows()),
          el("a", { class: "btn", href: "/panelim", text: "Randevularım" }));
        box.scrollIntoView({ block: "nearest" });
        loadPanel();
      } catch (e) {
        send.disabled = false; msg.append(say(e.message, "err"));
        if (e.status === 409) { slot = null; reset(); go("day"); msg.replaceChildren(say(e.message, "err")); }
      }
    } });
    const named = (text, i) => el("label", { class: "cal-f" }, [el("span", { class: "help", text }), i]);
    formBox.append(review, ...(repBox ? [repBox] : []), named("Adın", nm), named("Telefonun", phone), ...asked.map((a) => a.node), named("Notun (isteğe bağlı)", note),
      el("label", { class: "check small" }, [ok, document.createTextNode(" Adım ve numaram yalnız bu işletmeye gösterilsin.")]), ...(depText ? [el("p", { class: "small bk-depnote", text: depText })] : []), send);
    paintWho();
    Object.assign(pages, { svc: sec("Hangi hizmet?", "Birden çok hizmet seçebilirsin.", [svc, every]),
      opt: sec("Nasıl olsun?", "İstediklerini işaretle. Kararsızsan boş geç.", [optBox]),
      ...(RES.length ? { who: sec("Kiminle?", null, [whoBox]) } : {}),
      day: sec("Gün ve saat", null, [el("div", { class: "bk-when" }, [daysBox, slotsBox])]), me: sec("Bilgilerin", null, [formBox]) });
    foot.append(total, back, fwd);
    box.append(rail, picked, el("div", { class: "bk-step" }, Object.values(pages)), msg, foot,
      el("p", { class: "muted small", text: (b.auto ? "Boş saati seçince randevun hemen onaylanır." : "İşletme onaylayana kadar saat en çok 24 saat senin için tutulur.")
        + (b.cancel_notice ? ` Onaylanan randevuyu en geç ${leadText(b.cancel_notice)} kala iptal edebilir ya da değiştirebilirsin.` : "")
        + ((b.online || []).length ? " Çevrim içi görüşmenin bağlantısını onaydan sonra “Randevularım”da görürsün." : "") }));
    paintSteps();
    return box;
  }

  /* ---------- Kirala (müşteri, yayındaki sayfa): şey → ilk gün → son gün → bilgiler ---------- */
  function rentalCustomer(x, intentId) {
    const R = x.rental;
    const box = el("div", { class: "card bk-book" }, [el("h3", { text: "Kirala" })]);
    let item = null, days = [], from = null, to = null;
    const daysBox = el("div", { class: "chips days" });
    const help = el("span", { class: "help" });
    const formBox = el("div", { class: "iform", hidden: true });
    const summary = el("b", { class: "small" });
    const msg = el("div", { class: "say" });
    const it = () => R.items.find((i) => i.name === item) || {};
    const span = () => (from && to ? days.findIndex((d) => d.date === to) - days.findIndex((d) => d.date === from) + 1 : 0);
    function paintDays() {
      const i0 = days.findIndex((d) => d.date === from);
      // Son gün: ilk günden başlayıp araya dolu gün girmeden en çok max_days gün
      let last = -1;
      if (i0 >= 0) for (let k = i0; k < days.length && k - i0 < R.max_days && days[k].free; k++) last = k;
      daysBox.replaceChildren(...days.map((d, k) => el("button", { type: "button",
        class: "chip" + (d.date === from || d.date === to || (from && to && k > i0 && d.date < to) ? " on" : ""),
        text: d.label, disabled: !d.free || (from && !to && (k < i0 || k > last)),
        title: d.free ? "Boş" : "Dolu", onclick: () => {
          if (!from || to) { from = d.date; to = null; } else { to = d.date; }
          paintDays();
        } })));
      const n = span();
      const p = it().price_try;
      help.textContent = !from ? "İlk günü seç." : !to ? "Son günü seç (tek gün için aynı güne bir daha dokun)." :
        `${n} gün` + (p != null ? ` · Toplam ${TL.format(p * n)} TL (günlük ${TL.format(p)} TL)` : " · Tutarı işletme söyler.");
      formBox.hidden = !(from && to);
      if (from && to) summary.textContent = `${item} · ${days.find((d) => d.date === from).label}` + (to !== from ? ` – ${days.find((d) => d.date === to).label}` : "") + ` (${n} gün)`;
    }
    async function load() {
      from = to = null; formBox.hidden = true;
      daysBox.replaceChildren(working("Boş günlere bakıyorum…"));
      try {
        const r = await api("GET", `/v1/listings/${encodeURIComponent(x.listing_id)}/rental?item=` + encodeURIComponent(item));
        days = r.days;
        if (!days.some((d) => d.free)) { daysBox.replaceChildren(el("p", { class: "muted small", text: "Yakın günlerde boş gün yok." })); help.textContent = ""; return; }
        paintDays();
      } catch (e) { daysBox.replaceChildren(say(e.message, "err")); }
    }
    if (R.items.length === 1) item = R.items[0].name;   // tek şey varsa seçili gelir
    const items = chips(R.items.map((i) => ({ id: i.name, label: i.name + (i.price_try != null ? ` · ${TL.format(i.price_try)} TL / gün` + wasText(i) : "") })), false,
      item, null, () => { item = items.get(); if (item) load(); else { days = []; daysBox.replaceChildren(); help.textContent = ""; formBox.hidden = true; } });
    const nm = el("input", { type: "text", maxlength: 60, placeholder: "Adın", "aria-label": "Adın", autocomplete: "given-name" });
    myName().then((n) => { if (n && !nm.value) nm.value = n; });   // Bilgilerim'den hazır gelir
    const phone = el("input", { type: "tel", maxlength: 24, placeholder: "05xx xxx xx xx", "aria-label": "Telefonun", autocomplete: "tel" });
    const note = el("input", { type: "text", maxlength: 280, placeholder: "Not (isteğe bağlı)", "aria-label": "Not" });
    const ok = el("input", { type: "checkbox" });
    const send = el("button", { type: "button", class: "btn primary", text: "Kiralama iste", onclick: async () => {
      msg.replaceChildren();
      const miss = optRows.find((r) => !picks.get(r.p.id));
      if (miss) return msg.append(say(`${miss.p.label} seç.`, "err"));
      if (!ok.checked) return msg.append(say(one ? "Koşulları okuyup onaylaman gerekiyor." : "Adının ve numaranın işletmeye gitmesini onaylaman gerekiyor.", "err"));
      send.disabled = true;
      try {
        await api("POST", `/v1/listings/${encodeURIComponent(x.listing_id)}/rent`, { item, date_from: from, date_to: to,
          name: nm.value.trim(), phone: phone.value.trim(), note: note.value.trim(), intent_id: intentId || null, consent: true });
        box.replaceChildren(el("h3", { text: "Kiralama isteğin iletildi" }),
          el("p", { class: "small", text: `${summary.textContent}. ${x.title} onaylayınca Panelim'deki “Randevularım” bölümünde görürsün; teslim ve ödemeyi oradan yazışırsınız.` }),
          el("a", { class: "btn", href: "/panelim", text: "Randevularım" }));
        loadPanel();
      } catch (e) {
        send.disabled = false; msg.append(say(e.message, "err"));
        if (e.status === 409) load();
      }
    } });
    formBox.append(summary, nm, phone, note,
      el("label", { class: "check small" }, [ok, document.createTextNode(" Adım ve numaram yalnız bu işletmeye gösterilsin.")]), send);
    box.append(sec("1. Ne kiralayacaksın?", null, [items.node]), sec("2. Günler", `En çok ${R.max_days} gün.`, [daysBox, help]), formBox, msg,
      el("p", { class: "muted small", text: "İşletme onaylayana kadar günler en çok 24 saat senin için tutulur. Platform ödeme almaz." }));
    if (item) load();
    box.pick = (name) => {
      const k = R.items.findIndex((i) => i.name === name);
      if (k >= 0 && item !== name) items.node.children[k].click();
    };
    return box;
  }

  /* ---------- Sipariş ver (müşteri, yayındaki sayfa) ---------- */
  function orderCustomer(x, intentId) {
    const o = x.order;
    const qty = new Map();
    const box = el("div", { class: "card bk-book" }, [el("h3", { text: "Sipariş ver" })]);
    const total = el("span", { class: "help" });
    let kind = (o.delivery[0] || {}).kind || "pickup";
    const fee = () => (o.delivery.find((d) => d.kind === kind) || {}).fee_try;
    function paintTotal() {
      const picked = o.items.filter((i) => qty.get(i.name));
      if (!picked.length) { total.textContent = "Miktar seç."; return; }
      const priced = picked.every((i) => i.price_try != null);
      const sum = picked.reduce((a, i) => a + (i.price_try || 0) * qty.get(i.name), 0) + (fee() || 0);
      total.textContent = priced ? `Toplam ${TL.format(sum)} TL` + (fee() ? ` (teslim ${TL.format(fee())} TL dahil)` : "") : "Fiyatı yazılmayan kalem var; tutarı işletme söyler.";
    }
    const add = [];   // sunulanın yanındaki düğme: tek seçenekliyse bir adet eklenir
    box.pick = (name) => {
      const own = add.filter(([n]) => n === name || n.startsWith(name + " · "));
      if (own.length === 1) own[0][1]();
    };
    const rows = o.items.map((i) => {
      const max = i.available != null ? Math.min(999, i.available) : 999;
      const val = el("b", { class: "cap-val", text: "0" });
      const set = (n) => { n = Math.max(0, Math.min(max, n)); if (n) qty.set(i.name, n); else qty.delete(i.name); val.textContent = String(n); paintTotal(); };
      const uText = i.unit ? el("span", { class: "muted small", text: /^\d/.test(i.unit) ? `× ${i.unit}` : i.unit }) : null;
      const price = i.price_try != null ? `${TL.format(i.price_try)} TL` + (i.unit ? ` / ${i.unit}` : "") + wasText(i) : "";
      const left = i.available != null ? (i.available ? `${i.unit && !/^\d/.test(i.unit) ? `${i.available} ${i.unit}` : i.available} kaldı` : "Tükendi") : "";
      add.push([i.name, () => { if (!qty.get(i.name)) set(1); }]);
      return el("div", { class: "ord-row" + (max ? "" : " off") }, [
        el("span", { class: "ord-name" }, [el("span", { text: i.name }), el("span", { class: "muted small", text: [price, left].filter(Boolean).join(" · ") })]),
        el("div", { class: "stepper" }, [
          el("button", { type: "button", class: "chip", text: "−", "aria-label": i.name + " azalt", disabled: !max, onclick: () => set((qty.get(i.name) || 0) - 1) }), val, uText,
          el("button", { type: "button", class: "chip", text: "+", "aria-label": i.name + " artır", disabled: !max, onclick: () => set((qty.get(i.name) || 0) + 1) })].filter(Boolean)),
      ]);
    });
    const dlv = chips(o.delivery.map((d) => ({ id: d.kind, label: d.label + (d.fee_try ? ` · ${TL.format(d.fee_try)} TL` : "") })), false, kind, null, () => {
      kind = dlv.get() || kind; paintTotal(); paintAddr();
    });
    // Adres yalnız teslim şekli istiyorsa sorulur (hangisinin istediği sunucudaki tanımda)
    let addr = null;
    const needs = () => !!(o.delivery.find((d) => d.kind === kind) || {}).needs_address;
    const addrBox = el("div", { class: "iform" });
    function paintAddr() {
      addrBox.hidden = !needs();
      nm.placeholder = needs() ? "Ad soyad" : "Adın";   // kargo ve adrese teslimde alıcının tam adı gerekir
      if (!needs() || addr) return;
      addr = addressFields();
      addrBox.append(el("b", { class: "small", text: "Teslimat adresin" }), addr.node, el("p", { class: "muted small",
        text: `Açık adresin şifreli saklanır. ${x.title} şimdi yalnız il ve ilçeyi, siparişi onaylayınca adresin tamamını görür; teslim için kargoya ya da ürünü gönderen tedarikçisine verebilir. Sipariş kaydıyla birlikte kanunun istediği süre (10 yıl) saklanır.` }));
    }
    const nm = el("input", { type: "text", maxlength: 60, placeholder: "Adın", "aria-label": "Adın", autocomplete: "given-name" });
    myName().then((n) => { if (n && !nm.value) nm.value = n; });   // Bilgilerim'den hazır gelir
    const phone = el("input", { type: "tel", maxlength: 24, placeholder: "05xx xxx xx xx", "aria-label": "Telefonun", autocomplete: "tel" });
    const note = el("input", { type: "text", maxlength: 280, placeholder: "Not (isteğe bağlı; adresini buraya yazma)", "aria-label": "Not" });
    const ok = el("input", { type: "checkbox" });
    const msg = el("div", { class: "say" });
    const send = el("button", { type: "button", class: "btn primary", text: "Sipariş iste", onclick: async () => {
      msg.replaceChildren();
      const items = [...qty.entries()].map(([name, q]) => ({ name, qty: q }));
      if (!items.length) return msg.append(say("En az bir kalemden miktar seç.", "err"));
      const to = needs() ? addr.get() : null;
      if (needs() && !to) return msg.append(say("Teslimat için açık adresini, ilini ve ilçeni yaz.", "err"));
      if (!ok.checked) return msg.append(say("Adının ve numaranın işletmeye gitmesini onaylaman gerekiyor.", "err"));
      send.disabled = true;
      try {
        await api("POST", `/v1/listings/${encodeURIComponent(x.listing_id)}/order`, { items, delivery: kind, name: nm.value.trim(),
          phone: phone.value.trim(), note: note.value.trim(), intent_id: intentId || null, consent: true, ...(to ? { address: to } : {}) });
        if (to) addr.save();
        box.replaceChildren(el("h3", { text: "Sipariş isteğin iletildi" }),
          el("p", { class: "small", text: `${itemsText(items.map((y) => ({ ...y, unit: (o.items.find((z) => z.name === y.name) || {}).unit })))}. ${x.title} onaylayınca Panelim'deki “Siparişlerim” bölümünde görürsün; ${to ? "ödemeyi" : "ödeme ve teslimi"} oradan yazışırsınız.` }),
          el("a", { class: "btn", href: "/panelim", text: "Siparişlerim" }));
        loadPanel();
      } catch (e) { send.disabled = false; msg.append(say(e.message, "err")); }
    } });
    paintTotal();
    box.append(sec("1. Ürünler", null, [...rows, total]), sec("2. Teslim", null, [dlv.node, addrBox]),
      sec("3. Bilgilerin", null, [nm, phone, note,
        el("label", { class: "check small" }, [ok, document.createTextNode(" Adım ve numaram yalnız bu işletmeye gösterilsin.")]), send]), msg,
      el("p", { class: "muted small", text: "İşletme onaylayana kadar ürünler en çok 24 saat senin için tutulur. Platform ödeme almaz." }));
    paintAddr();
    return box;
  }

  /* Müşterinin talebinde: platformda randevu alınabilen işletmeler ("talep gönder"in yanında) */
  function bookingPagesBox(list, intentId) {
    if (!(list || []).length) return null;
    const noQuote = (p) => (p.closed || []).includes("quote");      // teklif toplanmayan meslek (107): mesaj bırakılır
    return el("div", { class: "card group hot" }, [
      el("h3", { text: "Platformdaki işletmeler" }),
      ...list.map((p) => el("div", { class: "sugg" }, [
        el("span", { class: "rhead" }, [el("b", { text: p.name }), el("span", { class: "tag shared",
          text: p.own ? "Senin sayfan" : ((p.capabilities || ["booking"]).includes("booking") ? "Randevu" : (p.capabilities || []).includes("rental") ? "Kiralık" : noQuote(p) ? "Mesaj" : "Teklif") })]),
        el("span", { class: "muted small", text: [p.type_label, p.where, p.days_text, p.hours].filter(Boolean).join(" · ") }),
        el("span", { class: "small", text: (p.services || []).slice(0, 4).map(svcText).join(" · ") }),
        p.own
          ? el("p", { class: "muted small", text: "Bu senin işletme sayfan; kendine randevu ya da teklif isteyemezsin. Müşteri gözüyle denemek için bağlantıyı gizli pencerede veya başka bir telefonda aç." })
          : el("div", { class: "actions" }, [el("a", { class: "btn primary", href: `/is/${p.listing_id}?talep=${intentId}`,
            text: (p.capabilities || ["booking"]).includes("booking") ? "Randevu al" : (p.capabilities || []).includes("rental") ? "Kirala" : noQuote(p) ? "Mesaj bırak" : "Teklif iste" }), lookAt(intentId, p.listing_id, p.name, "btn")]),
      ])),
      el("p", { class: "muted small", text: list.every(noQuote) ? "Sayfasını açıp randevu isteyebilir ya da mesaj bırakabilirsin."
        : "Sayfasını açıp randevu ya da teklif isteyebilir veya aşağıdan başkalarına da sorabilirsin." }),
    ]);
  }

  // Cihazında hareketi azaltan kişide form kayarak değil hemen yerine gelir
  const glide = () => (matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth");

  /* Öde: bir işlemin kartla ödemesi (app/deals.py), bulunduğu kartın içinde. Ne ödendiğini bilmez; formu kuruluş gösterir,
     sonucu sunucudan okur. done(durum): ödeme geçti. again(mesaj): olmadı ya da vazgeçildi, kart yeniden çizilir. */
  function dealPay(box, r, done, again) {
    const frame = el("iframe", { class: "pay-frame", src: r.checkout.url, title: "Kartla güvenli ödeme formu", allow: "payment", referrerpolicy: "strict-origin" });
    const wait = el("p", { class: "small", "aria-live": "polite", text: "Kart bilgilerin bize gelmez, ödeme kuruluşunun güvenli formuna yazılır." });
    box.replaceChildren(el("h3", { tabindex: "-1", text: r.amount + " öde" }), wait, frame,
      el("div", { class: "actions" }, [el("button", { type: "button", class: "btn", text: "Vazgeç", onclick: () => { stop(); again(); } })]));
    box.scrollIntoView({ behavior: glide(), block: "start" });
    async function check() {
      let st;
      try { st = await api("GET", "/v1/deals/" + encodeURIComponent(r.ref), null, true); } catch (_) { return; }
      if (stopped || st.status === "created") return;
      stop();
      if (st.status === "paid") return done(st);
      if (st.status === "review") return box.replaceChildren(el("h3", { text: st.status_label }), el("p", { class: "small", text: "Ödemen geldi ama tutarı doğrulanamadı. Ekibimiz bakıyor; sonucu Panelim'de görürsün." }));
      again(/^refund/.test(st.status) ? "Sen öderken ürün tükendi. Ödediğin para kartına geri dönüyor." : "Ödeme tamamlanmadı; senden para alınmadı.");
    }
    const onMsg = (ev) => {
      if (ev.origin !== location.origin || ev.source !== frame.contentWindow || !ev.data || ev.data.n3 !== "odeme-sonuc") return;
      frame.hidden = true; wait.textContent = "Ödemen doğrulanıyor…"; check();
    };
    let stopped = false, left = 600;      // 30 dakika: formun süresi
    const timer = setInterval(() => { if (left-- <= 0 || !box.isConnected) stop(); else if (!document.hidden) check(); }, 3000);
    function stop() { stopped = true; clearInterval(timer); window.removeEventListener("message", onMsg); }
    window.addEventListener("message", onMsg);
  }

  /* Satın al (7.21): sohbette, ilanda ve incelemede aynı tek kart. Seçenekler cümleden (opt.picks) ya da ilanda seçilenden
     hazır gelir, bilinen ad, numara ve adres sorulmaz; eksik olan sorulur, sonra tek düğme: öde. */
  function buyCard(id, opt = {}) {
    const box = el("section", { class: "card group buy", "aria-label": "Satın al" }, [el("p", { class: "muted small", text: "Hazırlanıyor…" })]);
    const picks = new Map(Object.entries(opt.picks || {}));
    let early = null, st = null;
    box.choose = (m) => { early = m; };
    const load = async () => {
      try {
        const [v, me] = await Promise.all([api("GET", `/v1/listings/${encodeURIComponent(id)}/buy`, null, true),
          api("GET", "/v1/me/buyer", null, true).catch(() => ({}))]);
        st = { v, me, n: 1, kind: v.order.delivery[0].kind };
        draw();
      } catch (e) { box.replaceChildren(say(e.message, "err")); }
    };
    // Satıcının adresi ve telefonu bu yanıtta gelir: kart görünmeden istenmez
    if ("IntersectionObserver" in window) {
      const io = new IntersectionObserver((r) => { if (r.some((e) => e.isIntersecting)) { io.disconnect(); load(); } });
      io.observe(box);
    } else load();

    function draw(warn) {
      const { v, me } = st, o = v.order, it = o.items[0], max = it.available != null ? Math.min(999, it.available) : 999;
      const head = opt.inList ? null : el("div", { class: "buy-head" }, [v.photo ? el("img", { class: "rv-pic", src: picUrl(v.photo), alt: "" }) : null,
        el("span", { class: "lr-text" }, [el("b", { text: v.title }), el("span", { text: `${TL.format(it.price_try)} TL` })])].filter(Boolean));
      if (!max) return box.replaceChildren(...[head].filter(Boolean), el("p", { class: "small", text: "Bu ürün tükendi." }));
      const way = () => o.delivery.find((d) => d.kind === st.kind), sum = () => it.price_try * st.n + (way().fee_try || 0);
      const msg = el("div", { class: "say", "aria-live": "polite" }, warn ? [say(warn, "err")] : []);
      const total = el("p", { class: "ord-sum" }), pay = el("button", { type: "button", class: "btn primary buy-go", onclick: go });
      const paint = () => {
        const fee = way().fee_try;
        total.replaceChildren(el("b", { text: `Toplam ${TL.format(sum())} TL` }), el("span", { class: "muted small", text: fee ? ` ${way().label.toLocaleLowerCase("tr")} ${TL.format(fee)} TL dahil` : ` ${way().label.toLocaleLowerCase("tr")} ücretsiz` }));
        pay.textContent = `${TL.format(sum())} TL öde`;
        addrBox.hidden = !way().needs_address;
      };
      const opts = (o.options || []).map((p) => {
        const c = chips(p.values.map((x) => ({ id: x, label: x })), false, p.values.includes(picks.get(p.id)) ? picks.get(p.id) : null, null, () => { picks.set(p.id, c.get()); msg.replaceChildren(); });
        return { p, c, node: el("div", { role: "group", "aria-label": p.label }, [el("span", { class: "pr-k", text: p.label }), c.node]) };
      });
      box.choose = (m) => { for (const r of opts) { const x = m.get(r.p.label); if (x && r.c.get() !== x) [...r.c.node.children][r.p.values.indexOf(x)].click(); } };
      const count = el("b", { class: "cap-val", text: String(st.n) });
      const step = (d) => { st.n = Math.max(1, Math.min(max, st.n + d)); count.textContent = String(st.n); paint(); };
      const qty = max > 1 ? el("div", { class: "ord-row" }, [el("span", { text: "Adet" }), el("div", { class: "stepper" }, [
        el("button", { type: "button", class: "chip", text: "−", "aria-label": "Adedi azalt", onclick: () => step(-1) }), count,
        el("button", { type: "button", class: "chip", text: "+", "aria-label": "Adedi artır", onclick: () => step(1) })])]) : null;
      const ways = o.delivery.length > 1 ? chips(o.delivery.map((d) => ({ id: d.kind, label: d.label })), false, st.kind, null, () => { st.kind = ways.get() || st.kind; paint(); }) : null;
      st.addr = st.addr || addressFields({ auto: true });
      const addrBox = el("div", { class: "iform" }, [el("b", { class: "small", text: "Teslimat adresin" }), st.addr.node]);
      // Bilinenler tek satırda; yalnız eksik olan sorulur
      const FIELDS = [["name", "Ad soyad", { type: "text", maxlength: 60, autocomplete: "name" }], ["phone", "Cep telefonu", { type: "tel", maxlength: 24, autocomplete: "tel" }],
        ["email", "E-posta", { type: "text", inputmode: "email", maxlength: 100, autocomplete: "email" }]];
      st.who = st.who || Object.fromEntries(FIELDS.map(([k, t, a]) => [k, el("input", { ...a, placeholder: t, "aria-label": t, value: me[k] || "" })]));
      const known = FIELDS.filter(([k]) => me[k]), who = el("div", { class: "iform" });
      const paintWho = (all) => who.replaceChildren(...[known.length && !all ? el("p", { class: "small" }, [document.createTextNode(known.map(([k]) => st.who[k].value).join(" · ") + " "),
        el("button", { type: "button", class: "link-btn small", text: "Değiştir", onclick: () => paintWho(true) })]) : null, ...FIELDS.filter(([k]) => all || !me[k]).map(([k]) => st.who[k])].filter(Boolean));
      paintWho(st.asked);
      st.ok = st.ok || el("input", { type: "checkbox" });
      const agree = el("label", { class: "check small" }, [st.ok, el("span", {}, [document.createTextNode("Satıcıyı, toplamı ve iade koşulunu gördüm; "),
        el("a", { href: "/mesafeli-satis-sozlesmesi", target: "_blank", rel: "noopener", text: "mesafeli satış sözleşmesini" }), document.createTextNode(" kabul ediyorum.")])]);
      async function go() {
        const fail = (t, at) => { msg.replaceChildren(say(t, "err")); if (at) at.focus(); };
        const miss = opts.find((r) => !r.c.get());
        if (miss) return fail(`${miss.p.label} seç.`, miss.c.node.querySelector("button"));
        const to = way().needs_address ? st.addr.get() : null;
        if (way().needs_address && !to) return fail("Açık adresini, ilini ve ilçeni yaz.");
        const blank = FIELDS.find(([k]) => !st.who[k].value.trim());
        if (blank) { paintWho(true); return fail(`${blank[1]} yaz.`, st.who[blank[0]]); }
        if (!st.ok.checked) return fail("Devam etmek için satış koşullarını kabul etmen gerekiyor.", st.ok);
        pay.disabled = true; msg.replaceChildren();
        try {
          const r = await api("POST", `/v1/listings/${encodeURIComponent(id)}/buy`, { qty: st.n, delivery: st.kind, total_try: sum(), choice: Object.fromEntries(picks),
            name: st.who.name.value.trim(), phone: st.who.phone.value.trim(), email: st.who.email.value.trim(), ...(to ? { address: to } : {}), intent_id: opt.intentId || null, consent: true });
          st.asked = false;
          if (to) st.addr.save();
          nameCache = null;
          dealPay(box, r, bought, draw);
        } catch (e) { st.asked = true; pay.disabled = false; paintWho(true); fail(e.message); }
      }
      box.replaceChildren(...[head, ...opts.map((r) => r.node), qty, ways && el("div", { role: "group", "aria-label": "Teslim şekli" }, [ways.node]), addrBox, who,
        el("details", { class: "ord-seller" }, [el("summary", { class: "small", text: `Satıcı, teslim ve iade: ${v.seller.title}` }), BLOCKS.facts({ rows: [...v.seller.rows, ...o.terms] })]),
        total, agree, pay, msg].filter(Boolean));
      paint();
      if (early) { box.choose(early); early = null; }
    }
    function bought() {
      const { v, me } = st, o = v.order, sent = o.delivery.find((d) => d.kind === st.kind).needs_address;
      box.replaceChildren(...[el("h3", { text: "Satın alındı" }),
        el("p", { class: "small", text: [v.title + (picks.size ? ` (${[...picks.values()].join(", ")})` : "") + " için ödemen geçti, satıcı haberi aldı.", sent && o.terms[0] ? o.terms[0].v : null, "Kargo, iptal ve iade Siparişlerim'de."].filter(Boolean).join(" ") }),
        el("div", { class: "actions" }, [el("a", { class: "btn primary", href: "/panelim", text: "Siparişlerim" }),
          me.verified ? null : el("button", { type: "button", class: "btn", text: "Telefonunla hesap aç", onclick: () => signup() })].filter(Boolean)),
        me.verified ? null : el("p", { class: "muted small", text: "Hesap açarsan siparişini her cihazdan görürsün; açmazsan yalnız bu tarayıcıda durur." })].filter(Boolean));
      box.scrollIntoView({ behavior: glide(), block: "center" });
      loadPanel();
    }
    return box;
  }
  const sellerFold = (s) => el("details", { class: "ord-seller" }, [el("summary", { class: "small", text: "Satıcı: " + s.title }), BLOCKS.facts({ rows: [...s.rows, ...s.terms] })]);

  /* Alıcı: cayma ve iade siparişin içinden bildirilir; satıcıya hemen gider ve kaydı tutulur (7.21 c). */
  function returnBox(o) {
    const box = el("div", { class: "ord-seen" });
    const send = async (b, action, note) => {
      b.disabled = true;
      try { await api("POST", `/v1/orders/${encodeURIComponent(o.id)}`, { action, note: note || "" }); loadPanel(); }
      catch (e) { b.disabled = false; box.append(say(e.message, "err")); }
    };
    if (o.return) {
      if (o.status === "returned") return el("span", { class: "small", text: "Ürün satıcıya ulaştı, iaden tamamlandı." });
      if (o.return.rejected) return el("p", { class: "small", text: `Satıcı iadeni kabul etmedi: “${o.return.why}” Haksız buluyorsan ` }, [
        el("a", { href: "/iletisim", text: "bize yaz" }), document.createTextNode(" ya da tüketici hakem heyetine başvur.")]);
      if (!o.can_drop_return) return null;
      box.append(el("p", { class: "small", text: (o.return.kind === "withdraw" ? "Cayma bildirimin" : "İade isteğin") + ` ${when(o.return.at)} satıcıya gitti. Ürünü 14 gün içinde satıcının adresine geri gönder, gönderi belgesini sakla. İade kargosunu satıcı öder. Ürün satıcıya ulaşınca paran kartına kendiliğinden döner.` }),
        el("button", { type: "button", class: "chip esc", text: "Vazgeçtim, iade etmiyorum", onclick: (e) => send(e.currentTarget, "return_drop") }));
      return box;
    }
    const open = el("button", { type: "button", class: "chip", text: "İade et", onclick: () => {
      const can = [["withdraw", "Vazgeçtim, geri göndereceğim"], ["return", "Ürün kusurlu ya da yanlış"]].filter(([k]) => o.can_return.includes(k));
      const why = chips(can.map(([id, label]) => ({ id, label })), false, can.length === 1 ? can[0][0] : null);
      const note = el("input", { type: "text", maxlength: 280, placeholder: "Not (isteğe bağlı)", "aria-label": "İade notu" });
      const go = el("button", { type: "button", class: "btn primary", text: "Satıcıya bildir", onclick: () => (why.get() ? send(go, why.get(), note.value.trim()) : box.append(say("Nedenini seç.", "err"))) });
      box.replaceChildren(el("b", { class: "small", text: "Neden geri veriyorsun?" }), why.node, note, go);
    } });
    box.append(open);
    return box;
  }

  /* Satıcı bilgim (7.21): unvan, vergi ve iletişim bir kez girilir, ekibimiz doğrular. */
  async function sellerEdit() {
    let r;
    const d = dialog("Satıcı bilgim", "Kanun, alıcının ödemeden önce kimden aldığını görmesini istiyor. Unvanın ilanda yazar; adresin, telefonun ve vergi numaran satın alma adımında görünür.");
    try { r = await api("GET", "/v1/me/seller"); } catch (e) { d.err(e.message); return d.done; }
    if (r.state === "closed") { d.err("Satıcı bilgisi henüz alınamıyor."); return d.done; }
    const v = r.values || {}, p = r.values ? {} : (await myProfile()).values.billing || {};
    const inp = (label, value, more) => el("input", { type: "text", maxlength: 160, placeholder: label, "aria-label": label, value: value || "", ...more });
    const lab = (t) => el("b", { class: "small", text: t });
    const title = inp("Unvan", v.title || p.company), office = inp("Vergi dairesi", v.tax_office || p.tax_office, { maxlength: 60 });
    const no = inp("Vergi kimlik no (10 hane)", v.tax_no || p.tax_no, { inputmode: "numeric", maxlength: 13 });
    const tel = inp("Telefon", v.phone ? "0" + v.phone.slice(3) : "", { type: "tel", maxlength: 24, autocomplete: "tel" });
    const line = el("textarea", { rows: 2, maxlength: 300, placeholder: "Açık adres (iade de buraya gelir)", "aria-label": "Açık adres" });
    line.value = v.address || "";
    const pf = placeFields(v.city ? { city: v.city, district: v.district } : null, { label: "Adres", requireDistrict: true });
    const ok = el("input", { type: "checkbox" });
    const save = el("button", { type: "button", class: "btn primary", text: "Kaydet ve onaya gönder", onclick: async () => {
      const a = pf.get();
      d.clear();
      if (!title.value.trim() || !office.value.trim() || !no.value.trim() || !tel.value.trim()) return d.err("Boş alan kalmasın.");
      if (line.value.trim().length < 10 || !a.city || !a.district) return d.err("Açık adresi, ili ve ilçeyi yaz.");
      if (!ok.checked) return d.err("Bilgilerin doğru olduğunu onaylaman gerekiyor.");
      save.disabled = true;
      try {
        const out = await api("POST", "/v1/me/seller", { title: title.value.trim(), tax_office: office.value.trim(), tax_no: no.value.trim(), phone: tel.value.trim(),
          address: line.value.trim(), city: a.city, district: a.district, consent: true });
        d.close(out);
      } catch (e) { save.disabled = false; d.err(e.message); }
    } });
    d.body.replaceChildren(...[sellerState(r), lab("İşletme"), title, office, no,
      el("p", { class: "muted small", text: "Şahıs işletmesiysen vergi levhandaki 10 haneli vergi kimlik numarasını yaz. T.C. kimlik numaranı yazma." }),
      lab("İletişim"), tel, line, ...pf.nodes,
      el("label", { class: "check small" }, [ok, document.createTextNode(" Bilgiler doğru. Alıcıya satın alma adımında gösterilsin. Alıcının ürünü 14 gün içinde iade edebileceğini ve iade kargosunun bana ait olduğunu biliyorum.")]), save].filter(Boolean));
    return d.done;
  }
  function sellerState(r) {
    const t = r.state === "pending" ? (r.open ? "Değişikliğin inceleniyor. O arada eski bilgin geçerli." : "Bilgin inceleniyor. Onaylanınca ilanların satışa açılır.")
      : r.state === "rejected" ? "Onaylanmadı: " + (r.reason || "") : r.state === "revoked" ? "Onay geri alındı: " + (r.reason || "") : r.state === "active" ? "Bilgin doğrulandı." : null;
    return t ? el("p", { class: "small", text: t }) : null;
  }

  /* Ürün ilanının sahibi: ilanı kartla satışa açar, koşulları yazar, ödenmiş siparişleri gönderir (13.16 d). */
  function saleBox(v, d) {
    const box = el("div", { class: "card group", id: "siparis" }), o = v.setup || {}, s = v.seller || {};
    const send = async (b, body) => {
      b.disabled = true;
      try { box.replaceWith(saleBox((await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/order`, body)).order, d)); }
      catch (e) { b.disabled = false; box.append(say(e.message, "err")); }
    };
    const edit = () => {
      const stock = el("input", { type: "number", min: 0, max: 100000, inputmode: "numeric", placeholder: "Boş: sınırsız", "aria-label": "Satılık adet", value: o.on || o.delivery ? (o.stock == null ? "" : String(o.stock)) : "1" });
      const day = el("input", { type: "number", min: 0, max: 30, inputmode: "numeric", "aria-label": "Kaç günde kargoya verirsin", value: String(o.ship_days == null ? 3 : o.ship_days) });
      const ways = v.delivery_kinds.map((k) => {
        const old = (o.delivery || []).find((x) => x.kind === k.id);
        const on = el("input", { type: "checkbox", checked: !!old });
        const fee = el("input", { type: "number", min: 0, max: 100000, inputmode: "numeric", placeholder: "Ücretsiz", "aria-label": k.label + " ücreti (TL)", value: old && old.fee_try ? String(old.fee_try) : "" });
        return { k, on, fee, node: el("div", { class: "ord-row" }, [el("label", { class: "check" }, [on, document.createTextNode(" " + k.label)]), el("span", { class: "ord-fee" }, [fee, el("span", { class: "unit", text: "TL" })])]) };
      });
      const ex = el("select", { "aria-label": "Cayma hakkı" }, [el("option", { value: "", text: "Alıcı cayabilir (çoğu ürün)" }), ...v.exempts.map((e) => el("option", { value: e.id, text: e.label }))]);
      ex.value = o.exempt || "";
      const go = el("button", { type: "button", class: "btn primary", text: o.on ? "Kaydet" : "Satışa aç", onclick: () => send(go, { on: true,
        stock: stock.value === "" ? null : Number(stock.value), ship_days: Number(day.value) || 0, exempt: ex.value || null,
        delivery: ways.filter((w) => w.on.checked).map((w) => ({ kind: w.k.id, fee_try: Number(w.fee.value) || 0 })) }) });
      const lab = (t) => el("b", { class: "small", text: t });
      box.replaceChildren(el("h3", { text: "İlandan sat" }), el("div", { class: "iform" }, [lab("Satılık adet"), stock, lab("Teslim şekli ve ücreti"), ...ways.map((w) => w.node),
        lab("Ödemeden sonra kaç günde kargoya verirsin?"), day,
        lab("Bu ürün geri alınabilir mi?"), ex, el("div", { class: "actions" }, [go, el("button", { type: "button", class: "btn", text: "Vazgeç", onclick: () => box.replaceWith(saleBox(v, d)) })])]));
    };
    const seller = async () => { const r = await sellerEdit(); if (r) { v.seller = r; box.replaceWith(saleBox(v, d)); } };
    const acts = el("div", { class: "actions" });
    box.append(el("h3", { text: "İlandan sat" }));
    const say1 = (t) => box.append(el("p", { class: "small", text: t }));
    if (!v.on) {
      say1("Açarsan alıcı ilanından ya da sohbetten kartla satın alır. Ödeme geçince sipariş kesinleşir ve sana haber gelir; sana kalan kargoya vermek.");
      if (v.price == null) say1("Önce ilana tam lira olarak fiyat yaz.");
      else if (!s.state || s.state === "none") { say1("İlk adım satıcı bilgin: bir kez girersin, bütün ilanların için geçerli olur."); acts.append(el("button", { type: "button", class: "btn primary", text: "Satıcı bilgimi gir", onclick: seller })); }
      else acts.append(el("button", { type: "button", class: "btn primary", text: "Satışa aç", onclick: edit }));
    } else {
      const ways = (o.delivery || []).map((w) => ((v.delivery_kinds.find((k) => k.id === w.kind) || {}).label || w.kind) + (w.fee_try ? ` ${TL.format(w.fee_try)} TL` : " ücretsiz"));
      say1(v.closed ? "Ayarın hazır ama ilanın henüz satışa açılmadı. " + v.closed : v.price == null ? "İlanın fiyatı tam lira değil, bu yüzden satışa kapalı." : "İlanın yayındayken kartla satılır.");
      box.append(fieldList([{ label: "Kalan adet", value: o.stock == null ? "Sınırsız" : String(o.stock) }, { label: "Teslim", value: ways.join(", ") }, { label: "Kargoya verme", value: o.ship_days ? `En geç ${o.ship_days} gün` : "Aynı gün" }]));
      acts.append(el("button", { type: "button", class: "btn", text: "Değiştir", onclick: edit }));
      const off = el("button", { type: "button", class: "btn", text: "Satışı kapat", onclick: () => send(off, { on: false }) });
      acts.append(off);
    }
    const st = s.state && s.state !== "active" ? sellerState(s) : null;
    if (st) box.append(st);
    if (s.state && s.state !== "none") acts.append(el("button", { type: "button", class: "btn", text: "Satıcı bilgim", onclick: seller }));
    if (acts.childNodes.length) box.append(acts);
    if ((v.orders || []).length) box.append(orderRequests(v.orders, { sale: true }));
    return box;
  }

  /* Tedarikçi kataloğu (13.19; 116): bayi bağlantısı bir kez yapıştırılır; kategori, fiyat kuralı ve teslim seçilir, ürünler
     satıcının ilanı olur. Alış fiyatını ve tedarikçiyi yalnız satıcı görür. */
  let supplyTimer = null, supplySeen = null, supplyPick = async () => {};
  async function supplyOwner(d, opt = {}) {
    clearTimeout(supplyTimer);
    const now = $("now"), base = `/v1/jobs/${encodeURIComponent(d.intent_id)}/supply`;
    let v = opt.v;
    if (!v) try { v = await api("GET", base); } catch (e) { if (d.intent_id === current) now.replaceChildren(say(e.message, "err")); return; }
    if (d.intent_id !== current) return;
    const info = document.querySelector("#board-info .jc-status");      // onaylayınca ya da ürünler işlenince sağ bölümdeki cümle de yenilenir
    if (v.status && info) { d.status = v.status; info.textContent = v.status; }
    const again = (r) => supplyOwner(d, { v: r });
    const poll = (ms) => { supplyTimer = setTimeout(() => (document.hidden ? poll(ms) : supplyOwner(d)), ms); };
    // Düğme bir kez çalışır; hata düğmenin kartında yazar
    const run = async (b, path, body, then) => {
      b.disabled = true;
      try { const r = await api("POST", base + path, body || {}); if (r.moved) return go("/is/" + r.moved); (then || again)(r); }
      catch (e) { b.disabled = false; const c = b.closest(".card"); c.querySelectorAll(":scope > .bubble.err").forEach((x) => x.remove()); c.append(say(e.message, "err")); }
    };
    const btn = (text, cls, on) => { const b = el("button", { type: "button", class: "btn" + (cls ? " " + cls : ""), text, onclick: () => on(b) }); return b; };
    if (v.state === "empty" || v.state === "reading") {
      if (v.busy && !v.error) { now.replaceChildren(working(`${v.host || "Tedarikçinin"} ürünleri okunuyor…`)); return poll(2000); }
      now.replaceChildren(supplyLinks(v, run, btn));
      if (v.state === "reading") poll(8000);
      return;
    }
    // Ne satacağını sohbete yazar: "telefon kılıflarını ekle". Form açıksa orada, değilse açılıp işaretlenir
    supplyPick = async (p) => { if (!document.querySelector("#now .supply .sup-cat")) await supplyOwner(d, { edit: true }); const f = document.querySelector("#now .supply"); if (f && f.pick) f.pick(p); };
    const top = v.categories[0] && v.categories[0].name.split(" > ").pop();
    $("add-input").placeholder = top && !isPhone() ? `Vekiline yaz: “${top.slice(0, 40)} ekle”` : "Vekiline yaz…";
    $("add-form").hidden = false;
    // Dosya bu ekran açıkken okundu: işin aşaması da ilerlemiştir, iş bir kez yeniden çizilir
    if (v.state === "setup" && !v.busy && d.phase === "setup" && supplySeen !== d.intent_id) { supplySeen = d.intent_id; return refresh(); }
    if (v.busy && v.state === "setup") { now.replaceChildren(working("Ürünler yeniden okunuyor…")); return poll(2000); }
    const said = takePick(d.intent_id);      // sohbetten geldi: söylediği formda işaretli açılır
    if (said) opt.edit = true;
    if (v.state === "setup" || opt.edit) { now.replaceChildren(supplyForm(d, v, run, btn)); if (said && said.rule) now.querySelector(".supply").pick(said); return; }
    now.replaceChildren(supplyLive(d, v, run, btn), ...(v.orders.length ? [orderRequests(v.orders, { sale: true })] : []), ...[interestsBox(v.interests)].filter(Boolean));
    poll(v.busy || v.orders.some((o) => o.supply && o.supply.send && o.supply.send.busy && ["check", "label", "order"].includes(o.supply.send.state)) ? 3000 : 60000);
  }

  function supplyLinks(v, run, btn, back) {
    const inp = el("textarea", { rows: 3, maxlength: 8000, placeholder: "https://…", "aria-label": "Ürün bağlantısı", autocomplete: "off", spellcheck: "false" });
    return el("div", { class: "card group" }, [el("h3", { text: back ? "Yeni bağlantı" : "Ürün bağlantını yapıştır" }),
      el("p", { class: "small", text: "Tedarikçinin bayi panelinde XML adıyla verilen ürün bağlantısı. Birden çok parçaysa hepsini alt alta yapıştır." }), inp,
      el("p", { class: "muted small", text: "İçindeki bayi anahtarın şifreli saklanır; ekranda ve sohbette görünmez, kimseye verilmez." }),
      v.error ? say(v.error + (v.state === "reading" ? " Kendiliğinden yeniden denenecek; istersen bağlantıyı düzelt." : ""), "err") : null,
      el("div", { class: "actions" }, [btn("Ürünleri oku", "primary", (b) => (inp.value.trim().length < 8 ? inp.focus() : run(b, "/links", { links: inp.value.trim() }))),
        back ? btn("Vazgeç", "", back) : null].filter(Boolean))].filter(Boolean));
  }

  const SUPPLY_FIELD = { name: "Ürün adı", price: "Alış fiyatı", stock: "Stok", sku: "Stok kodu", category: "Kategori" };
  function supplyForm(d, v, run, btn) {
    const lab = (t) => el("b", { class: "small", text: t }), num = (label, value, min, max) => el("input", { type: "number", min, max, inputmode: "numeric", "aria-label": label, value: String(value) });
    const live = v.state !== "setup", r = v.rule;
    const box = el("div", { class: "card group supply" }, [el("h3", { text: live ? "Kataloğu değiştir" : `${TL.format(v.count)} ürün okundu` }),
      live ? null : el("p", { class: "small", text: `${v.host} dosyasından.` + (v.unread ? ` ${TL.format(v.unread)} satırda ad, fiyat ya da stok kodu okunamadı, atlandı.` : "") + " Neyi satacağını ve fiyatını seç, örneklere bak, sonra yayınla." })].filter(Boolean));

    // Kategoriler: satılacaklar işaretlenir; sitedeki karşılığı önerilir, değiştirilebilir
    const cats = v.categories.map((c) => {
      const on = el("input", { type: "checkbox", checked: c.on || (!live && v.categories.length === 1), onchange: () => paint() });
      // Türler satır ekrana gelince doldurulur: yüzlerce kategoride yüzlerce tür telefonu yormasın
      const mine = v.types.find((t) => t.id === c.type) || v.types[0];
      const type = el("select", { "aria-label": `${c.name || "Kategorisiz"}: sitedeki türü` }, [el("option", { value: mine.id, text: mine.label })]);
      const fill = () => { if (type.options.length > 1) return; const x = type.value; type.replaceChildren(...v.types.map((t) => el("option", { value: t.id, text: t.label }))); type.value = x; };
      // Kâr oranı: boşsa genel oran geçer; "telefon kılıfı %40" yazınca ya da buraya yazınca yalnız bu kategorinin olur
      const own = el("input", { type: "number", min: 0, max: 500, inputmode: "numeric", "aria-label": `${c.name || "Kategorisiz"}: kendi kâr oranı`, value: c.percent == null ? "" : String(c.percent), oninput: () => paint() });
      return { c, on, type, fill, own, node: el("div", { class: "ord-row sup-cat" }, [el("label", { class: "check" }, [on, el("span", { text: `${c.name || "Kategorisiz"} (${TL.format(c.count)})` })]), type,
        el("span", { class: "ord-fee sup-own" }, [el("span", { class: "unit", text: "Kâr %" }), own])])};
    });
    const ownPct = (c) => (c.own.value.trim() === "" ? null : Math.min(500, Math.max(0, Math.round(Number(c.own.value) || 0))));
    // Çok kategoride: ana başlığa dokunmak altındakilerin hepsini seçer, gerisi sohbete yazılır ("telefon kılıflarını ekle")
    const FIRST = 8, STEP = 100, list = el("div", {});
    let order = cats, left = 0;
    const more = el("button", { type: "button", class: "link-btn small", onclick: () => show_(STEP) });
    const show_ = (n) => { const at = order.length - left; list.append(...order.slice(at, at + n).map((c) => { c.fill(); return c.node; })); left = Math.max(0, left - n); more.hidden = !left; more.textContent = left > STEP ? `${STEP} kategori daha göster` : `Öbür ${left} kategoriyi göster`; };
    const first = (n, now = new Set()) => { const rank = (c) => (now.has(c.c.name) ? 0 : c.on.checked ? 1 : 2); order = [...cats].sort((a, b) => rank(a) - rank(b)); left = order.length; list.replaceChildren(); show_(Math.max(FIRST, n)); };
    const roots = Object.entries(cats.reduce((t, c) => { const [k, sub] = c.c.name.split(" > "); if (sub) (t[k] = t[k] || []).push(c); return t; }, {})).filter(([, x]) => x.length > 1)
      .map(([k, x]) => ({ x, node: el("button", { type: "button", class: "chip", text: `${k} (${TL.format(x.reduce((t, c) => t + c.c.count, 0))})`, onclick: () => { const to = !x.every((c) => c.on.checked); for (const c of x) c.on.checked = to; first(0); paint(); } }) })).slice(0, 14);
    const many = cats.length > FIRST, picked = el("p", { class: "muted small", "aria-live": "polite" });
    const all = cats.length > 1 ? el("button", { type: "button", class: "link-btn small", onclick: () => { const to = !cats.every((c) => c.on.checked); for (const c of cats) c.on.checked = to; paint(); } }) : null;
    box.append(...[el("div", { class: "rhead" }, [lab("Hangi kategorileri satacaksın?"), all].filter(Boolean)),
      el("p", { class: "muted small", text: "Sağda sitedeki türü yazar. Ben eşledim, yanlışsa değiştir." }),
      many ? el("p", { class: "small", text: `Aşağıya yaz, ben işaretleyeyim: “${cats[0].c.name.split(" > ").pop()} ekle”, “${cats[0].c.name.split(" > ").pop()} %40” ya da “kârı %40 yap”. Kendi oranı olmayan kategoride aşağıdaki genel oran geçer.` }) : null,
      many && roots.length > 1 ? el("div", { class: "chips", role: "group", "aria-label": "Ana başlıklar" }, roots.map((r) => r.node)) : null, picked, list, more].filter(Boolean));
    box.pick = (p) => {
      const on = new Set(p.on), off = new Set(p.off);
      for (const c of cats) c.on.checked = on.has(c.c.name) || (c.on.checked && !p.only && !off.has(c.c.name));
      for (const c of cats) if (p.percents && p.percents[c.c.name] != null) c.own.value = String(p.percents[c.c.name]); else if (p.reset) c.own.value = "";
      for (const [k, i] of [["percent", pct], ["add_try", add], ["min_stock", least]]) if (p.rule[k] != null) i.value = String(p.rule[k]);
      for (const [k, i] of [["ship", shipCost], ["fee", feePct]]) if (p.costs && p.costs[k] != null) i.value = String(p.costs[k]);
      first(Math.min(20, on.size), on);
      paint();
    };

    // Fiyat kuralı: örnekler yazarken değişir; kesin hesabı sunucu aynı kuralla yapar
    const pct = num("Kâr yüzdesi", r.percent, 0, 500), add = num("Sabit ekleme (TL)", r.add_try, 0, 100000), least = num("En az stok", r.min_stock, 1, 1000);
    const vat = chips([[0, "Dahil"], [1, "%1 ekle"], [10, "%10 ekle"], [20, "%20 ekle"]].map(([id, label]) => ({ id: String(id), label })), false, String(r.vat), null, () => paint());
    const round = chips([1, 5, 10, 50].map((n) => ({ id: String(n), label: `${n} TL` })), false, String(r.round_to), null, () => paint());
    const rule = () => ({ percent: Math.round(Number(pct.value) || 0), add_try: Math.round(Number(add.value) || 0), min_stock: Math.max(1, Math.round(Number(least.value) || 1)), vat: Number(vat.get() || 0), round_to: Number(round.get() || 5) });
    const price = (buy, x) => Math.ceil(((Math.round(buy * 100) * (100 + x.vat) * (100 + x.percent)) / 1e6 + x.add_try - 1e-7) / x.round_to) * x.round_to;
    for (const i of [pct, add, least]) i.addEventListener("input", () => paint());
    // Giderler bir kez yazılır: düşünce zarar eden ürün sayısıyla görünür ve onaysız yayınlanmaz
    const shipCost = num("Sipariş başına kargo giderin (TL)", v.costs.ship, 0, 10000), feePct = el("input", { type: "number", min: 0, max: 30, step: "0.01", inputmode: "decimal", "aria-label": "Ödeme komisyonu (%)", value: String(v.costs.fee) });
    const costs = () => ({ ship: Math.min(10000, Math.max(0, Math.round(Number(shipCost.value) || 0))), fee: Math.min(30, Math.max(0, Math.round((Number(feePct.value) || 0) * 100) / 100)) });
    for (const i of [shipCost, feePct]) i.addEventListener("input", () => paint());
    const thin = el("div", { class: "sup-thin", "aria-live": "polite" });
    let thinTimer = 0, thinAsked = "";
    const askThin = () => {
      const c = costs(), b = body(), key = JSON.stringify(b);
      if (!(c.ship || c.fee) || !Object.keys(b.categories).length) { thinAsked = ""; clearTimeout(thinTimer); return thin.replaceChildren(); }
      if (key === thinAsked) return;
      thinAsked = key;
      clearTimeout(thinTimer);
      thinTimer = setTimeout(async () => {
        if (!box.isConnected) { thinAsked = ""; return; }
        try {
          const t = await api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/supply/check`, b);
          if (thinAsked !== key) return;
          thin.replaceChildren(t.thin ? el("p", { class: "small sup-warn", text: `Bu ayarlarla ${TL.format(t.thin)} ürün zarar ediyor (en çok: ${t.worst[0].name}, ${money2(-t.worst[0].left)} TL). Sen onaylamadan yayınlanmazlar.` }) : el("p", { class: "small", text: "Bu ayarlarla zarar eden ürün yok." }));
        } catch (_) { thinAsked = ""; thin.replaceChildren(); }      // bilgi satırı: hata yayını engellemez, sunucu yine denetler
      }, 700);
    };
    const unit = (i, u) => el("span", { class: "ord-fee" }, [i, el("span", { class: "unit", text: u })]);
    const samples = el("ul", { class: "flist sup-sample", "aria-live": "polite" });
    box.append(lab("Satış fiyatın nasıl oluşsun?"),
      el("div", { class: "ord-row" }, [el("span", { text: "Alış fiyatının üstüne" }), unit(pct, "%")]),
      el("div", { class: "ord-row" }, [el("span", { text: "Bir de sabit ekle" }), unit(add, "TL")]),
      el("div", { class: "ord-row" }, [el("span", { text: "Stok şundan azsa satma" }), unit(least, "adet")]),
      el("span", { class: "pr-k", text: "Alış fiyatında KDV" }), vat.node, el("span", { class: "pr-k", text: "Yukarı yuvarla" }), round.node,
      lab("Satınca giderin ne kadar?"),
      el("div", { class: "ord-row" }, [el("span", { text: "Sipariş başına kargo giderin" }), unit(shipCost, "TL")]),
      el("div", { class: "ord-row" }, [el("span", { text: "Ödeme komisyonu" }), unit(feePct, "%")]),
      el("p", { class: "muted small", text: "Fiyatı değiştirmez, yalnız zarar eden ürünü sana gösterir. Kargoyu alıcı ödüyorsa aldığın ücret hesaba katılır; KDV farkı ve gelir vergisi katılmaz." }),
      lab("Örnek ürünler"), samples, thin);

    // Alanlar: örnek yanlış görünüyorsa
    const maps = Object.keys(SUPPLY_FIELD).map((k) => {
      const s = el("select", { "aria-label": SUPPLY_FIELD[k] }, [el("option", { value: "", text: "Yok" }), ...v.fields.map((f) => el("option", { value: f.key, text: f.sample ? `${f.key}: ${f.sample.slice(0, 32)}` : f.key }))]);
      s.value = v.map[k] || "";
      return { k, s };
    });
    const remap = () => (maps.some((m) => m.s.value !== (v.map[m.k] || "")) ? Object.fromEntries(maps.filter((m) => m.s.value).map((m) => [m.k, m.s.value])) : null);
    if (!live) box.append(el("details", {}, [el("summary", { class: "small", text: "Ad, fiyat ya da stok yanlış mı görünüyor?" }), el("div", { class: "iform" }, [
      ...maps.map((m) => el("label", { class: "ord-row" }, [el("span", { text: SUPPLY_FIELD[m.k] }), m.s])),
      btn("Bu alanlarla yeniden oku", "", (b) => { const m = remap(); if (m) run(b, "", { ...body(), map: m }); })])]));

    const day = num("Kaç günde kargoya verirsin", v.ship_days, 0, 30);
    const ways = v.delivery_kinds.map((k) => {
      const old = v.delivery.find((x) => x.kind === k.id), on = el("input", { type: "checkbox", checked: !!old });
      const fee = el("input", { type: "number", min: 0, max: 100000, inputmode: "numeric", placeholder: "Ücretsiz", "aria-label": k.label + " ücreti (TL)", value: old && old.fee_try ? String(old.fee_try) : "" });
      for (const i of [on, fee]) i.addEventListener("input", () => paint());
      return { k, on, fee, node: el("div", { class: "ord-row" }, [el("label", { class: "check" }, [on, document.createTextNode(" " + k.label)]), unit(fee, "TL")]) };
    });
    const ex = el("select", { "aria-label": "Cayma hakkı" }, [el("option", { value: "", text: "Alıcı cayabilir (çoğu ürün)" }), ...v.exempts.map((e) => el("option", { value: e.id, text: e.label }))]);
    ex.value = v.exempt || "";
    box.append(lab("Teslim şekli ve ücreti"), ...ways.map((w) => w.node), el("div", { class: "ord-row" }, [el("span", { text: "Ödemeden sonra kargoya verme" }), unit(day, "gün")]), lab("Bu ürünler geri alınabilir mi?"), ex);

    const body = () => ({ categories: Object.fromEntries(cats.filter((c) => c.on.checked).map((c) => [c.c.name, c.type.value])), rule: rule(), costs: costs(),
      percents: Object.fromEntries(cats.filter((c) => c.on.checked && ownPct(c) != null).map((c) => [c.c.name, ownPct(c)])), ship_days: Number(day.value) || 0, exempt: ex.value || null,
      delivery: ways.filter((w) => w.on.checked).map((w) => ({ kind: w.k.id, fee_try: Number(w.fee.value) || 0 })) });
    const ok = el("input", { type: "checkbox", checked: v.approved });
    const go = btn("", "primary", (b) => run(b, "", { ...body(), publish: true, consent: ok.checked }, () => refresh()));
    const seller = btn("", "", async () => { const out = await sellerEdit(); if (!out) return; supplyOwnerSeller(out); if (!live) api("POST", `/v1/jobs/${encodeURIComponent(d.intent_id)}/supply`, body()).catch(() => null); });   // onay beklerken seçimler kaybolmasın
    // Satıcı bilgisi girilince seçimler durur: yalnız bu bölüm yenilenir
    const foot = el("div", { class: "iform" });
    function supplyOwnerSeller(out) { v.seller = out; v.closed = out.state === "active" ? null : "Satıcı bilgin onaylanınca yayınlayabilirsin."; paintFoot(); }
    function paintFoot() {
      const st = v.seller && v.seller.state !== "active" ? sellerState(v.seller) : null;
      const none = !v.seller || !v.seller.state || v.seller.state === "none";
      seller.textContent = none ? "Satıcı bilgimi gir" : "Satıcı bilgim";
      seller.className = "btn" + (none ? " primary" : "");
      go.disabled = !!v.closed;
      foot.replaceChildren(...[none ? el("p", { class: "small", text: "Alıcı kimden aldığını görür. Satıcı bilgini bir kez girersin, bütün ürünlerin için geçerli olur." }) : st,
        v.closed && !none && !st ? el("p", { class: "small", text: v.closed }) : null,
        el("label", { class: "check small" }, [ok, el("span", { text: "Bayilik sözleşmem bu ürünleri burada satmama ve görsellerini kullanmama izin veriyor. Fiyat ve stok bu kuralla kendiliğinden yenilensin." })]),
        el("div", { class: "actions" }, [go, v.closed || none ? seller : null, live ? btn("Vazgeç", "", () => supplyOwner(d)) : btn("Taslağı kaydet", "", (b) => run(b, "", body(), () => { b.disabled = false; b.textContent = "Kaydedildi"; }))].filter(Boolean))].filter(Boolean));
    }
    function paint() {
      const x = rule(), on = cats.filter((c) => c.on.checked), n = on.reduce((t, c) => t + c.c.count, 0);
      if (all) all.textContent = cats.every((c) => c.on.checked) ? "Hiçbiri" : "Hepsini seç";
      for (const r of roots) { const y = r.x.every((c) => c.on.checked); r.node.classList.toggle("on", y); r.node.setAttribute("aria-pressed", String(y)); }
      for (const c of cats) c.own.placeholder = String(x.percent);
      picked.textContent = cats.length > FIRST && on.length ? `${TL.format(on.length)} kategoride ${TL.format(n)} ürün seçili.` : "";
      go.textContent = live ? "Kaydet ve yayınla" : n ? `${TL.format(Math.min(n, v.max))} ürünü yayınla` : "Yayınla";
      samples.replaceChildren(...v.samples.map((i) => {
        const c = cats.find((y) => y.c.name === i.category), own = c && ownPct(c);
        const p = price(i.buy, own == null ? x : { ...x, percent: own }), cost = i.buy * (100 + x.vat) / 100;
        const g = costs(), fees = ways.filter((w) => w.on.checked && w.k.address).map((w) => Number(w.fee.value) || 0), paid = fees.length ? Math.min(...fees) : 0;
        const rest = p + paid - cost - ((p + paid) * g.fee) / 100 - (fees.length ? g.ship : 0);
        return el("li", {}, [el("span", { class: "k", text: `${i.name} · stok ${i.stock}` + (i.options.length ? ` · ${i.options.join(", ")}` : "") }),
          el("span", {}, [document.createTextNode(`Alış ${money2(i.buy)} TL, satış `), el("b", { text: `${TL.format(p)} TL` }), document.createTextNode(p > cost ? `, aradaki fark ${money2(Math.round((p - cost) * 100) / 100)} TL` : ", alışın altında kalıyor"),
            g.ship || g.fee ? el("span", { class: rest < 0 ? "sup-warn" : "", text: rest < 0 ? `, giderler düşünce ${money2(Math.round(-rest * 100) / 100)} TL zarar` : `, giderler düşünce ${money2(Math.round(rest * 100) / 100)} TL kalır` }) : null].filter(Boolean))]);
      }));
      askThin();
    }
    first(0);
    paint();
    paintFoot();
    box.append(...[v.count > v.max ? el("p", { class: "muted small", text: `Şimdilik bir katalogda en çok ${TL.format(v.max)} ürün yayında olur.` }) : null, foot].filter(Boolean));
    return box;
  }
  const money2 = (n) => n.toLocaleString("tr-TR", { minimumFractionDigits: Number.isInteger(n) ? 0 : 2, maximumFractionDigits: 2 });

  function supplyLive(d, v, run, btn) {
    const on = v.state === "live";
    const box = el("div", { class: "card group supply" }, [
      el("h3", { text: !on ? "Katalog durduruldu" : v.busy ? v.live && v.ready > v.live ? `${TL.format(v.live)} ürün satışta, ${TL.format(Math.min(v.ready, v.max))} olana kadar yayına hazırlanıyor…` : "Ürünlerin yayına hazırlanıyor…" : `${TL.format(v.live)} ürün satışta` }),
      el("p", { class: "small", text: on ? `Stok ve fiyat ${v.host} dosyasından saatte bir yenilenir.` + (v.read_at ? ` Son okuma ${when(v.read_at)}.` : "") : "Ürünler satışta değil. Sürdürünce dosya yeniden okunur." })]);
    if (v.closed) box.append(el("p", { class: "small", text: v.closed }));
    if (v.error) box.append(say(v.error + " Kendiliğinden yeniden denenecek; bir gün boyunca okunamazsa ürünler satıştan çekilir.", "err"));
    if (v.drop) box.append(el("div", { class: "sugg" }, [el("p", { class: "small", text: `Dosyada ${TL.format(v.drop.was)} yerine ${TL.format(v.drop.now)} ürün var. Bir hata olabilir diye değişiklik bekletiliyor.` }),
      btn("Dosya doğru, uygula", "", (b) => run(b, "/drop"))]));
    if (v.jump.length) box.append(el("div", { class: "sugg" }, [el("p", { class: "small", text: "Fiyatı bir anda çok değişen ürünler seni bekliyor:" }),
      el("ul", { class: "flist" }, v.jump.slice(0, 5).map((j) => el("li", {}, [el("span", { class: "k", text: j.name }), el("span", { text: `${TL.format(j.was)} TL yerine ${TL.format(j.now)} TL` })]))),
      btn("Yeni fiyatlarla yayınla", "", (b) => run(b, "/prices"))]));
    const thin = v.held.find((h) => h.id === "thin");
    if (thin) box.append(el("div", { class: "sugg" }, [el("b", { class: "small", text: `${TL.format(thin.count)} ürün zarar edeceği için yayında değil` }),
      el("p", { class: "small", text: `Sipariş başına ${TL.format(v.costs.ship)} TL kargo ve yüzde ${String(v.costs.fee).replace(".", ",")} komisyon düşünce elinde kalan eksiye düşüyor. Fiyatı “Değiştir” ile artırabilirsin.` }),
      el("ul", { class: "flist" }, v.thin.slice(0, 5).map((t) => el("li", {}, [el("span", { class: "k", text: t.name }), el("span", { text: `${TL.format(t.price)} TL satış, ${money2(-t.left)} TL zarar` })]))),
      btn("Zararına da olsa yayınla", "", (b) => run(b, "/loss"))]));
    if (v.texts && on) box.append(...supplyTexts(d, v.texts, run, btn));
    if ((v.twins || []).length) box.append(supplyTwins(v, run, btn));
    if ((v.joined || []).length) box.append(el("details", {}, [el("summary", { class: "small", text: `${TL.format(v.joined.length)} ürün başka tedarikçinde de var, tek ilan` }),
      ...v.joined.map((j) => el("div", { class: "ord-row" }, [el("span", { class: "small", text: `${j.name} · ${j.sells ? "bundan satılıyor" : j.others.join(", ") + " üzerinden satılıyor"}` }),
        btn("Ayır", "", (b) => run(b, "/same", { no: [j.sku] }))]))]));
    if (v.send) box.append(supplySend(d, v, run, btn));
    if (v.held.length) box.append(el("details", {}, [el("summary", { class: "small", text: `${TL.format(v.held.reduce((t, h) => t + h.count, 0))} ürün yayında değil` }), fieldList(v.held.map((h) => ({ label: h.why, value: TL.format(h.count) })))]));
    if (v.new_categories.length) box.append(el("p", { class: "small", text: `Dosyada yeni kategori var: ${v.new_categories.slice(0, 5).join(", ")}. Satmak istersen “Değiştir” ile seç.` }));
    box.append(el("div", { class: "actions" }, [btn("Değiştir", "", () => supplyOwner(d, { v, edit: true })),
      on ? btn("Şimdi yenile", "", (b) => run(b, "/read")) : btn("Sürdür", "primary", (b) => run(b, "/resume")),
      on ? btn("Satışı durdur", "", (b) => run(b, "/pause")) : null,
      btn("Bağlantıyı değiştir", "", () => { clearTimeout(supplyTimer); box.replaceWith(supplyLinks({}, run, btn, () => supplyOwner(d))); })].filter(Boolean)));
    return box;
  }

  /* Siparişi siteden iletme (13.19 m): tedarikçi ve kargo hesabının anahtarı bir kez yapıştırılır; denenir, şifreli saklanır, geri gösterilmez. */
  function supplySend(d, v, run, btn) {
    const s = v.send, by = (list, id) => list.find((x) => x.id === id) || list[0];
    const open = () => { clearTimeout(supplyTimer); const f = supplySendForm(d, v, run, btn); box.closest(".card").replaceWith(f); f.scrollIntoView({ block: "nearest" }); };
    const box = el("div", { class: "sugg" });
    if (s.on) box.append(el("b", { class: "small", text: "Siparişler siteden iletiliyor" }),
      el("p", { class: "small", text: `Ödenen sipariş tutarıyla önüne gelir; onaylayınca ${by(s.suppliers, s.service).label} hesabından geçilir, kargo kodu ${by(s.cargos, s.cargo).label} hesabından alınır. Kargoya verilince müşteriye haber gider.` }),
      el("div", { class: "actions" }, [btn("Hesapları değiştir", "", open), btn("İletmeyi kapat", "", (b) => run(b, "/send/off"))]));
    else box.append(el("b", { class: "small", text: s.known ? "Siparişleri siteden iletebilirsin" : `Tedarikçin ${s.suppliers.map((x) => x.label).join(" ya da ")} ise siparişi siteden iletebilirsin` }),
      el("p", { class: "small", text: "Hesabını bir kez bağlarsın. Sonra her siparişte tutarı görüp tek dokunuşla iletirsin; kargo kodu ve takip kendiliğinden gelir." }),
      el("div", { class: "actions" }, [btn("Hesabımı bağla", s.known ? "primary" : "", open)]));
    return box;
  }

  function supplySendForm(d, v, run, btn) {
    const s = v.send, pick = (list, id, label) => list.length < 2 ? null : el("select", { "aria-label": label }, list.map((x) => el("option", { value: x.id, selected: x.id === id, text: x.label })));
    const who = pick(s.suppliers, s.service, "Tedarikçi"), via = pick(s.cargos, s.cargo, "Kargo hizmeti");
    const shop = s.suppliers.find((x) => x.id === s.service) || s.suppliers[0], cargo = s.cargos.find((x) => x.id === s.cargo) || s.cargos[0];
    const secret = (label, have) => el("input", { type: "password", maxlength: 2000, autocomplete: "off", spellcheck: "false", "aria-label": label, placeholder: have ? "Kayıtlı. Değiştirmek istersen yapıştır" : "Buraya yapıştır" });
    const k1 = secret(`${shop.label} anahtarı`, s.has_key), k2 = secret(`${cargo.label} anahtarı`, s.has_cargo_key);
    const desi = el("input", { type: "number", min: 1, max: 100, step: 1, value: s.desi, inputmode: "numeric", "aria-label": "Bir ürünün desisi" });
    const from = s.senders.length > 1 ? el("select", { "aria-label": "Gönderici adresi" }, [el("option", { value: "", text: "Hesaptaki varsayılan adres" }), ...s.senders.map((x) => el("option", { value: x.id, selected: x.id === s.sender, text: x.name }))]) : null;
    const field = (label, node, help) => el("label", { class: "afield" }, [el("span", { class: "small", text: label }), node, help ? el("span", { class: "muted small" }, help) : null].filter(Boolean));
    const go = btn("Bağla ve dene", "primary", (b) => {
      const a = k1.value.trim(), c = k2.value.trim();
      if (!a && !s.has_key) return k1.focus();
      if (!c && !s.has_cargo_key) return k2.focus();
      run(b, "/send", { service: who ? who.value : shop.id, cargo: via ? via.value : cargo.id, ...(a ? { key: a } : {}), ...(c ? { cargo_key: c } : {}), desi: Math.max(1, Math.round(+desi.value || 1)), sender: from && from.value || null });
    });
    return el("div", { class: "card group supply" }, [el("h3", { text: "Siparişleri siteden ilet" }),
      who ? field("Tedarikçi", who) : null, field(`${shop.label} API anahtarı`, k1, [shop.help]),
      via ? field("Kargo hizmeti", via) : null, field(`${cargo.label} API anahtarı`, k2, [cargo.help + " ", el("a", { href: cargo.site, target: "_blank", rel: "noopener noreferrer", text: "Hesabın yoksa aç" })]),
      field("Bir ürün kaç desi?", desi, ["Bilmiyorsan ortalama yaz; her siparişte ürüne göre düzeltebilirsin. Kargo firması tartınca fark kargo hesabına yansır."]), from ? field("Gönderici adresi", from) : null,
      el("p", { class: "muted small", text: "Anahtarlar şifreli saklanır; ekranda, sohbette ve kayıtta görünmez. Bağlarken sipariş açılmaz, para düşmez." }),
      el("div", { class: "actions" }, [go, btn("Vazgeç", "", () => supplyOwner(d))])].filter(Boolean));
  }

  /* Siparişin iletim durumu: tutar ve onay, engel ve yeniden deneme, geçilmiş siparişin numarası. */
  function supplySendState(o) {
    const s = o.supply.send, box = el("div", { class: "ord-seen" }), tl = (n) => `${money2(n)} TL`;
    const act = (text, path, body) => { const b = el("button", { type: "button", class: "btn primary", text, onclick: async () => {
      b.disabled = true;
      try { await api("POST", `/v1/orders/${encodeURIComponent(o.id)}/supplier/${path}`, typeof body === "function" ? body() : body); setTimeout(afterAct, 1500); } catch (e) { b.disabled = false; box.querySelectorAll(".bubble.err").forEach((x) => x.remove()); box.append(say(e.message, "err")); }
    } }); return b; };
    if (s.error) box.append(say(s.error, "err"));
    if (s.state === "check") box.append(el("p", { class: "small", text: "Fiyat, stok ve kargo ücretine bakılıyor…" }));
    if (s.state === "ask") {
      box.append(el("b", { class: "small", text: "Tedarikçiye iletilmeye hazır" }),
        fieldList([{ label: "Ürün", value: tl(s.buy) }, s.pack ? { label: "Paketleme", value: tl(s.pack) } : null, { label: `Kargo (${s.company}, ${s.unit * o.items[0].qty} desi)`, value: tl(s.cargo) }, { label: "Toplam gider", value: tl(s.total) },
          s.fee ? { label: "Ödeme komisyonu", value: tl(s.fee) } : null, { label: s.left < 0 ? "Zararın" : "Sana kalan", value: tl(Math.abs(s.left)) }].filter(Boolean)),
        el("p", { class: "small" + (s.left < 0 ? " sup-warn" : ""), text: s.left < 0 ? "Bu sipariş zarar ediyor. Yine de iletebilir ya da siparişi iptal edebilirsin." : "Onaylayınca tutar tedarikçi ve kargo hesaplarından düşer; müşterinin adı tedarikçiye, adresi kargoya gider." }),
        el("div", { class: "actions" }, [act(`Onayla ve ilet (${tl(s.total)})`, "send", { total: s.total })]));
      const n = el("input", { type: "number", min: 1, max: 100, step: 1, value: s.unit, inputmode: "numeric", "aria-label": "Bir adedin desisi" });
      const again = act("Yeniden hesapla", "retry", () => ({ desi: Math.min(100, Math.max(1, Math.round(+n.value || 1))) }));
      again.className = "btn";
      box.append(el("details", {}, [el("summary", { class: "small", text: "Desi farklı" }), el("p", { class: "small", text: "Bir adedin desisini yaz. Kargo yeniden hesaplanır, bu ürünün sonraki siparişlerinde de bu kullanılır." }),
        el("div", { class: "ord-row sup-desi" }, [n, again])]));
    }
    if (["label", "order"].includes(s.state) && !s.error) box.append(el("p", { class: "small", text: "Kargo kodu alınıyor, sipariş geçiliyor…" }));
    if (s.state === "held") box.append(el("div", { class: "actions" }, [act("Yeniden dene", "retry", {})]));
    if (s.no) box.append(el("p", { class: "small", text: `Tedarikçideki sipariş numarası ${s.no}. Kargo ${s.company}, barkod ${s.barcode}.` + (s.state === "sent" ? " Kargoya verilince müşteriye haber gider." : "") }));
    return box.childNodes.length ? box : null;
  }

  /* Özgün metinler (13.19 f): arka planda yazılır, satıcı örneklere bakıp hepsini bir kez onaylar. Kart yenilenince bakılan örnekler durur. */
  let supplyRead = {};
  function supplyTexts(d, t, run, btn) {
    const N = (n) => TL.format(n), out = [], ready = t.open + t.alike;
    if (!t.ask) {
      if (t.left > Math.max(20, 0.02 * t.total)) out.push(el("p", { class: "small", text: `Ürünlerine özgün metin yazılıyor: ${N(t.total)} üründen ${N(t.total - t.left)} tanesine bakıldı. Bitince örnekleri görüp hepsini bir kez onaylarsın.` }));
    } else {
      if (supplyRead.id !== d.intent_id) supplyRead = { id: d.intent_id, seed: 0, items: null, off: new Set(), later: t.later };
      const s = supplyRead, list = el("div", { class: "sup-texts" });
      const paint = () => { go.textContent = `${N(ready - s.off.size)} metni onayla`; list.replaceChildren(...(s.items || []).map((i) => {
        const no = s.off.has(i.id);
        return el("div", { class: "sup-text" + (no ? " off" : "") }, [el("b", { class: "small", text: i.name }), el("span", { class: "muted small", text: [i.type, i.open ? "" : "çok benzeri var, Google'a açılmaz"].filter(Boolean).join(" · ") }),
          el("p", { class: "small", text: i.text }), el("button", { type: "button", class: "link-btn small", "aria-pressed": String(no), text: no ? "Kullanılmayacak, geri al" : "Bunu kullanma", onclick: () => { s.off[no ? "delete" : "add"](i.id); paint(); } })]);
      })); };
      const go = btn("", "primary", (b) => run(b, "/texts", { ok: true, later: later.checked, off: [...s.off] }, () => { supplyRead = {}; supplyOwner(d); }));
      const load = async (seed) => {
        try { const r = await api("GET", `/v1/jobs/${encodeURIComponent(d.intent_id)}/supply/texts?seed=${seed}`); s.seed = seed; s.items = r.items; paint(); }
        catch (e) { list.replaceChildren(say(e.message, "err")); }
      };
      paint();
      if (!s.items) load(0);
      const later = el("input", { type: "checkbox", checked: s.later, onchange: () => { s.later = later.checked; } });
      out.push(el("div", { class: "sugg" }, [el("b", { class: "small", text: `${N(ready)} ürünün özgün metni hazır, onayını bekliyor` }),
        fieldList([{ label: "Metni yayınlanır, Google'a açılır", value: N(t.open) }, t.alike ? { label: "Metni yayınlanır, çok benzeri olduğu için Google'a açılmaz", value: N(t.alike) } : null,
          t.none ? { label: "Bilgisi az ya da denetimi geçmedi, tedarikçinin metniyle kalır", value: N(t.none) } : null].filter(Boolean)),
        el("p", { class: "small", text: "Metinler yalnız tedarikçinin dosyasındaki bilgiden, bilgisi az olanlarda ürünün fotoğrafında görünenden yazıldı ve bir kez daha denetlendi. Farklı türlerden örnekler:" }), list,
        el("button", { type: "button", class: "link-btn small", text: "Başka örnekler göster", onclick: () => load(s.seed + 1) }),
        el("label", { class: "check small" }, [later, el("span", { text: "Sonradan gelen ürünlerin metinleri de aynı denetimi geçince bana sormadan yayınlansın." })]),
        el("div", { class: "actions" }, [go])]));
    }
    if (t.used) out.push(el("details", {}, [el("summary", { class: "small", text: `${N(t.used)} ürün özgün metniyle satışta, ${N(t.opened)} tanesi Google'a açık` }),
      el("p", { class: "small", text: "Geri alırsan ürünler satışta kalır, tedarikçinin metnine döner ve Google'a kapanır." }), btn("Özgün metinleri geri al", "", (b) => run(b, "/texts", { ok: false }))]));
    return out;
  }

  /* Aynı ürün başka tedarikçide de var mı (13.19 k): barkod yoksa satıcı bakar; "aynı" deyince tek ilan olur, "farklı" deyince ayrı. */
  function supplyTwins(v, run, btn) {
    const rows = v.twins.map((t) => {
      const on = el("input", { type: "checkbox", checked: t.pic });
      return { t, on, node: el("label", { class: "check sup-twin" }, [on, el("span", {}, [el("span", { text: t.name }), el("span", { class: "muted small", text: `Sitedeki: ${t.with_name}` + (t.pic ? " · resmi de aynı" : "") })])]) };
    });
    const pick = (yes) => rows.filter((r) => r.on.checked === yes).map((r) => r.t.sku);
    const box = el("div", { class: "sugg" }, [el("b", { class: "small", text: `${TL.format(rows.length)} ürün başka tedarikçindeki ürünle aynı olabilir` }),
      el("p", { class: "small", text: "Aynı olanları işaretle: sitede tek ilan olur, stoğu olan en ucuz tedarikçinden satılır. İşaretlemediklerin ayrı ilan olur." }),
      ...rows.map((r) => r.node), el("div", { class: "actions" }, [btn("Onayla", "primary", (b) => run(b, "/same", { yes: pick(true), no: pick(false) }))])]);
    return box;
  }

  /* Katalog ürününün siparişi: tedarikçinin paneline girilecek bilgi hazır gelir; iletince işaretlenir (yalnız satıcı görür). */
  function supplyForward(o) {
    if (!o.supply) return null;
    const box = el("div", { class: "ord-seen" });
    if (o.supply.host) box.append(el("span", { class: "small", text: `Tedarikçi: ${o.supply.host}` }));
    if (o.supply.sent_at) box.append(el("span", { class: "small", text: `Tedarikçiye ilettin (${when(o.supply.sent_at)}).` }));
    const send = o.supply.send && supplySendState(o);
    if (send) box.append(send);
    if (send && !["held", "stop"].includes(o.supply.send.state)) return box;      // site iletiyor: elle iletme yalnız engelde kalır
    if (!o.supply.can_send || (send && o.supply.send.no)) return box.childNodes.length ? box : null;
    const open = el("button", { type: "button", class: "btn" + (o.supply.sent_at || send ? "" : " primary"), text: o.supply.sent_at ? "Sipariş bilgisini aç" : send ? "Panele kendim gireceğim" : "Tedarikçiye ilet", onclick: async () => {
      open.disabled = true;
      try {
        const r = await api("GET", `/v1/orders/${encodeURIComponent(o.id)}/supplier`);
        const text = r.rows.map((x) => `${x.k}: ${x.v}`).join("\n");
        const copy = el("button", { type: "button", class: "btn", text: "Hepsini kopyala", onclick: async () => {
          try { await navigator.clipboard.writeText(text); copy.textContent = "Kopyalandı"; } catch (_) { copy.textContent = "Metni seçip kopyala"; }
        } });
        const done = el("button", { type: "button", class: "btn primary", text: "İlettim", onclick: async () => {
          done.disabled = true;
          try { await api("POST", `/v1/orders/${encodeURIComponent(o.id)}/supplier`, {}); afterAct(); } catch (e) { done.disabled = false; box.append(say(e.message, "err")); }
        } });
        box.replaceChildren(...[el("p", { class: "small", text: `Bu bilgiyi ${r.host || "tedarikçinin"} paneline gir${r.buy ? `; alışın ${money2(r.buy)} TL` : ""}. Sonra “İlettim” de.` }),
          r.enough === false ? say("Tedarikçinin son dosyasında bu kadar stok yok. Göndermeden önce sor.", "err") : null,
          fieldList(r.rows.map((x) => ({ label: x.k, value: x.v }))), el("div", { class: "actions" }, [copy, o.supply.sent_at ? null : done].filter(Boolean))].filter(Boolean));
      } catch (e) { open.disabled = false; box.append(say(e.message, "err")); }
    } });
    box.append(open);
    return box;
  }

  function myOrders(list) {
    if (!(list || []).length) return null;
    return section("Siparişlerim", list.map((o) => el("div", { class: "plink" }, [
      el("span", { text: `${o.business || "İşletme"} · ${when(o.created_at)}` }),
      el("span", { class: "muted small", text: orderSum(o) + " · " + orderState(o) }),
      shipText(o), moneyText(o),
      o.seller ? sellerFold(o.seller) : null,
      o.address ? addressButton(o, "Verdiğim adres") : null,
      o.can_cancel ? el("button", { type: "button", class: "chip esc", text: o.money ? "İptal et, param dönsün" : "İptal et", onclick: async (ev) => {
        ev.target.disabled = true;
        try { await api("POST", `/v1/orders/${encodeURIComponent(o.id)}`, { action: "cancel" }); loadPanel(); } catch (_) { ev.target.disabled = false; }
      } }) : null,
      talkButton("order", o),
      o.can_return || o.return ? returnBox(o) : null,
      o.can_review ? reviewButton("order", o.id) : null,
      o.result && (o.status === "accepted" || o.status === "fulfilled") && !(o.return && !o.return.rejected) ? resultBox(o.result) : null,
    ])));
  }

  /* Sonuç (056): gerçekleşti mi? Her taraf yalnız kendi cevabını görür. Bir taraf cevap verip öteki hatırlatmaya
     rağmen itiraz etmezse sonuç o cevapla kapanır; iki taraf farklı derse incelemeye düşer. */
  function resultBox(r, done) {
    if (!r) return null;
    const box = el("div", { class: "rs-box" });
    const tags = [el("span", { class: "tag" + (r.state === "confirmed" ? " shared" : r.state === "disputed" ? " unverified" : ""), text: r.state_label })];
    if (r.source_label) tags.push(el("span", { class: "tag", text: "Kaynak: " + r.source_label }));
    if (r.new_customer) tags.push(el("span", { class: "tag rec", text: "Yeni müşteri" }));
    box.append(el("span", { class: "rhead" }, tags));
    if (r.my_answer_label) box.append(el("span", { class: "muted small", text: "Cevabın: " + r.my_answer_label }));
    const acts = el("div", { class: "actions" });
    const send = (answer, label, primary) => el("button", { type: "button", class: "btn" + (primary ? " primary" : ""), text: label, onclick: async () => {
      for (const x of acts.querySelectorAll("button")) x.disabled = true;
      try { await api("POST", `/v1/results/${encodeURIComponent(r.result_id)}/attest`, { answer }); (done || loadPanel)(); }
      catch (e) { for (const x of acts.querySelectorAll("button")) x.disabled = false; box.append(say(e.message, "err")); }
    } });
    if (r.can_answer) (r.answers || []).forEach((a, i) => acts.append(send(a.id, a.label, i === 0)));
    if (r.can_withdraw) acts.append(send("withdrawn", "Cevabımı geri al"));
    if (acts.childNodes.length) box.append(acts);
    return box;
  }

  /* Panel: sonucunu bekleyen randevu ve siparişler (en üstte) */
  function resultsPending(list, title) {
    if (!(list || []).length) return null;
    return section(title || "Gerçekleşti mi?", [
      ...list.map((p) => el("div", { class: "sugg" }, [
        el("span", { class: "rhead" }, [el("b", { text: `${p.source_label} · ${p.business || "İşletme"}` }),
          p.opens_at ? el("span", { class: "muted small", text: when(p.opens_at) }) : null]),
        resultBox({ result_id: p.result_id, state: "open", state_label: p.party === "provider" ? "Müşteri geldi mi?" : "Hizmeti aldın mı?",
          can_answer: true, answers: p.answers }),
      ])),
      el("p", { class: "muted small", text: "Bir taraf cevap verip öteki hatırlatmaya rağmen itiraz etmezse sonuç o cevapla kapanır. İki taraf farklı derse ekibimiz bakar." }),
    ]);
  }

  function myBookings(list) {
    if (!(list || []).length) return null;
    return section("Randevularım", list.map((b) => el("div", { class: "plink" }, [
      el("span", { text: `${b.business || "İşletme"} · ${bkWhen(b)}` }),
      el("span", { class: "muted small", text: b.services.join(" + ") + (b.party > 1 ? ` · ${b.party} kişi` : "") + (b.resource ? ` · ${b.resource}` : "") + " · " + (STATUS_TR[b.status] || b.status) }),
      b.can_cancel ? el("button", { type: "button", class: "chip esc", text: "İptal et", onclick: async (ev) => {
        ev.target.disabled = true;
        try { await api("POST", `/v1/bookings/${encodeURIComponent(b.id)}/cancel`, {}); loadPanel(); } catch (_) { ev.target.disabled = false; }
      } }) : null,
      talkButton("booking", b),
      ...window.N3Calendar.mine(b, api, () => loadPanel()),
      b.can_review ? reviewButton("booking", b.id) : null,
      b.result && b.status === "confirmed" ? resultBox(b.result) : null,
    ])));
  }

  /* Doğrulanmış yorum: yalnız tamamlanmış iş için, bir kez. Kimliğin sayfada görünmez. */
  function reviewButton(source, id, label) {
    const wrap = el("div", { class: "rv-box" });
    const open = el("button", { type: "button", class: "chip", text: label || "★ Puan ver", onclick: () => {
      let rating = 0;
      const stars = el("div", { class: "stars", role: "radiogroup", "aria-label": "Puan" });
      const paint = () => stars.replaceChildren(...[1, 2, 3, 4, 5].map((n) => el("button", { type: "button", class: "star" + (n <= rating ? " on" : ""),
        text: "★", "aria-label": n + " puan", "aria-pressed": n === rating ? "true" : "false", onclick: () => { rating = n; paint(); } })));
      paint();
      const note = el("input", { type: "text", maxlength: 200, placeholder: "Kısa not (isteğe bağlı)", "aria-label": "Not" });
      const msg = el("div", { class: "say" });
      const send = el("button", { type: "button", class: "btn primary", text: "Gönder", onclick: async () => {
        msg.replaceChildren();
        if (!rating) return msg.append(say("Bir puan seç.", "err"));
        send.disabled = true;
        try { await api("POST", "/v1/reviews", { source, source_id: id, rating, note: note.value.trim() }); wrap.replaceChildren(el("span", { class: "muted small", text: "Teşekkürler, yorumun sayfada görünüyor." })); }
        catch (e) { send.disabled = false; msg.append(say(e.message, "err")); }
      } });
      wrap.replaceChildren(stars, note, send, msg,
        el("span", { class: "muted small", text: "Adın ve numaran görünmez; yorum “Doğrulanmış müşteri” olarak çıkar." }));
    } });
    wrap.append(open);
    return wrap;
  }

  const starText = (n) => "★".repeat(n) + "☆".repeat(5 - n);
  /* Sayfadaki yorumlar (herkese açık) */
  function reviewsBox(rv) {
    if (!rv || !rv.count) return null;
    return el("div", { class: "card group" }, [
      el("h3", { text: `★ ${String(rv.avg).replace(".", ",")} · ${rv.count} doğrulanmış yorum` }),
      ...rv.items.map((r) => el("div", { class: "sugg" }, [
        el("span", { class: "rhead" }, [el("b", { class: "stars-t", text: starText(r.rating) }),
          el("span", { class: "muted small", text: `Doğrulanmış müşteri · ${r.source}` })]),
        r.note ? el("span", { text: r.note }) : null,
        r.reply ? el("span", { class: "muted small", text: "İşletmenin yanıtı: " + r.reply }) : null,
      ])),
      el("p", { class: "muted small", text: "Yalnız onaylanmış randevu, teslim edilmiş sipariş ya da iki tarafın onayladığı iş sonrası, iş başına bir yorum." }),
    ]);
  }

  /* İşletme: gelen yorumlar ve bir kez yanıt */
  function ownerReviews(list) {
    if (!(list || []).length) return null;
    return el("div", { class: "card group" }, [el("h3", { text: "Yorumlar" }), ...list.map((r) => {
      const row = el("div", { class: "sugg" }, [
        el("span", { class: "rhead" }, [el("b", { class: "stars-t", text: starText(r.rating) }), el("span", { class: "muted small", text: `${r.source} · ${r.date}` })]),
        r.note ? el("span", { text: r.note }) : null,
      ]);
      if (r.reply) row.append(el("span", { class: "muted small", text: "Yanıtın: " + r.reply }));
      else {
        const t = el("input", { type: "text", maxlength: 200, placeholder: "Kısa yanıt (bir kez)", "aria-label": "Yanıt" });
        const b = el("button", { type: "button", class: "chip", text: "Yanıtla", onclick: async () => {
          if (!t.value.trim()) return;
          b.disabled = true;
          try { await api("POST", `/v1/reviews/${encodeURIComponent(r.id)}/reply`, { reply: t.value.trim() }); afterAct(); }
          catch (e) { b.disabled = false; row.append(say(e.message, "err")); }
        } });
        row.append(el("div", { class: "row add-svc" }, [t, b]));
      }
      row.append(reportBox("review", r.id));     // silemez; haksızsa yöneticiye şikayet eder (13.5)
      return row;
    }), el("p", { class: "muted small", text: "Yorumu yalnız işi tamamlanan müşteri bırakır; sen silemezsin, bir kez yanıt yazabilirsin." })]);
  }

  /* ---------- Aydınlatma metni ---------- */
  /* Giriş sayfası ana ekranın içindedir; ana ekran gizliyken (aydınlatma metni okunmadan) aramadan gelen kişi yine de
     sayfayı görür: sayfa tek başına durur; düğmesine dokununca metin pencerede sorulur, okununca iş başlar (pendingStart). */
  const FIRST_PATH = location.pathname;
  function landingTo(place) {
    const page = $("ssr");
    if (!page || !(page.dataset.type || page.dataset.city)) return false;
    if (place === "notice") $("notice").before(page); else $("home").append(page);
    return true;
  }
  function showNotice() {
    document.body.classList.remove("on-visit");
    document.body.classList.add("on-notice");   // alt bilgi (yasal sayfalar) aydınlatma ekranında da görünür
    // Giriş sayfasındayken sayfa görünür; ana ekranda pencerenin arkasında ana ekranın kendisi durur (oturumsuz, sözlükten)
    const atHome = location.pathname === "/";
    const landing = landingTo(location.pathname === FIRST_PATH && !atHome ? "notice" : "home") && !atHome;
    $("notice").hidden = atHome;
    $("home").hidden = !atHome;
    $("job").hidden = true;
    $("panel").hidden = true;
    if (atHome) Eq.show();
    if (!landing || pendingStart) askNotice();
    else if (noticeOpen) noticeOpen.close(false);
  }
  async function askNotice() {
    if (noticeOpen || !await noticeDialog({ title: "Hoş geldin", go: "Başla", alone: true })) {
      if (!noticeOpen) pendingStart = null;
      return;
    }
    noticeRead();
    if (pendingStart) { const t = pendingStart; pendingStart = null; startFromPage(t, pendingTyped, pendingChosen); }
  }
  function noticeRead() {
    document.body.classList.remove("on-notice");
    $("notice").hidden = true;
    landingTo("home");
    route();
  }
  $("notice-open").addEventListener("click", askNotice);
  $("ask-form").addEventListener("submit", (e) => { e.preventDefault(); followNow(); ask(); });

  /* Sohbet kendiliğinden en alta kayar: yeni mesaj, kart ya da yanıt gelince fareyle kaydırmak gerekmez.
     Kullanıcı yukarı kaydırıp eski mesajları okuyorsa yerinde bırakılır; yazınca yeniden en alta bağlanır. */
  let pinned = true, raf = 0, lastY = 0, lastH = 0;
  let moving = 0;     // bizim başlattığımız kaydırma şu ana kadar sürebilir (ms)
  let settling = 0;   // yeni blok geldi: içeriği yerleşene kadar (geç gelen ekran, tablo) boy değişimi de izlenir
  const page = document.documentElement;
  const atBottom = () => innerHeight + scrollY >= (($("job").hidden || onRecord()) && chatting() ? talkEnd() : page.scrollHeight) - 160;
  const chatting = () => (!$("job").hidden && !$("job").dataset.listing) || ($("home").classList.contains("talking") && !$("home").hidden)
    || (!$("panel-ask").hidden && !!$("home-say").childElementCount);
  /* Bağ yalnız kullanıcı yukarı çıkınca kopar. İçerik uzayınca, kısalınca ya da biz kaydırırken gelen olaylar koparmaz. */
  addEventListener("scroll", () => {
    const up = scrollY < lastY - 2, shrunk = page.scrollHeight < lastH;
    lastY = scrollY; lastH = page.scrollHeight;
    if (atBottom()) pinned = true;
    else if (up && !shrunk && performance.now() > moving) pinned = false;
  }, { passive: true });
  function follow() {
    if (!pinned || raf || !chatting()) return;
    raf = requestAnimationFrame(() => {
      raf = 0;
      if (!pinned) return;      // beklerken bağ koptu (katalogda yanıtın yanına gidildi): sona geri çekmez
      const inJob = !$("job").hidden && !onRecord();
      let last = (inJob ? ($("now").lastElementChild ? $("now") : $("thread")) : $("home-say")).lastElementChild;
      const extra = !!last && last.classList.contains("finds") && !!last.previousElementSibling;
      if (extra) last = last.previousElementSibling;
      // Ekranda kalan alan: üstte iş çubuğu, altta yazma kutusu
      const top = inJob ? $("jobbar").offsetHeight : talkTop(), form = inJob ? $("add-form") : $("ask-form");
      const foot = form.offsetHeight + (parseFloat(getComputedStyle(form).bottom) || 0);   // telefonda altında pano şeridi olabilir
      const end = Math.min(page.scrollHeight, inJob ? Infinity : talkEnd()) - innerHeight;
      const send = inJob && $("now").querySelector(":scope > .sendnow");      // gönderilmeyi bekleyen bağlantılar altındakilerden önce gelir
      // Alana sığmayan uzun blok (belge formu, teklif tablosu) başından gösterilir; yoksa sayfanın sonuna inilir
      const found = !inJob && !!last && last.classList.contains("fd") && (last.previousElementSibling || last);   // arama listesi: en uygun kayıt ekranda kalsın
      // Soru ve cevabı: uzun cevap başından okunur, sayfanın sonuna inilmez
      const asked = [...$(inJob ? "thread" : "home-say").querySelectorAll("[data-asked]")].pop();
      const to = Math.max(0, asked ? Math.min(end, asked.getBoundingClientRect().top + scrollY - Math.max(top, 62) - 22) : found ? Math.min(end, found.getBoundingClientRect().top + scrollY - 84) : send ? Math.min(end, send.getBoundingClientRect().top + scrollY - top - 12) : last && last.offsetHeight > innerHeight - top - foot
        ? Math.min(end, last.getBoundingClientRect().top + scrollY - top - 12)
        // Altındaki öneriler soruyu ekrandan itmez: soru görünür kalır, önerilerin başı ucundan görünür
        : extra ? Math.min(end, last.getBoundingClientRect().top + scrollY - top - 12, last.getBoundingClientRect().bottom + scrollY + foot + 120 - innerHeight) : end);
      if (Math.abs(to - scrollY) < 3) return;
      moving = performance.now() + 700;
      scrollTo({ top: to, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    });
  }
  function followNow() { pinned = true; follow(); }
  // Yeni blok eklenince ve o blok yerleşirken; kullanıcı kartta seçim yapmaya başlayınca sayfa oynamaz
  const grew = () => { settling = performance.now() + 4000; follow(); };
  for (const id of ["thread", "now", "home-say"]) new MutationObserver(grew).observe($(id), { childList: true });
  const sizes = new ResizeObserver(() => { if (performance.now() < settling) follow(); });
  for (const id of ["job", "home", "home-say"]) sizes.observe($(id));
  for (const ev of ["pointerdown", "keydown"]) addEventListener(ev, () => { settling = 0; }, { capture: true, passive: true });
  for (const ev of ["wheel", "touchmove"]) addEventListener(ev, () => { settling = 0; moving = 0; }, { capture: true, passive: true });
  $("ask-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); ask(); }
  });
  $("add-form").addEventListener("submit", (e) => { e.preventDefault(); followNow(); addInfo(); });
  $("rail-toggle").addEventListener("click", () => railOpen(!document.body.classList.contains("rail-open")));
  $("rail-scrim").addEventListener("click", () => railOpen(false));
  $("rail-hide").addEventListener("click", () => railHide(true));
  $("ab-login").addEventListener("click", () => loginDialog());
  $("ab-signup").addEventListener("click", () => signup());
  $("ab-biz").addEventListener("click", () => addBusiness());
  $("rail-show").addEventListener("click", () => railHide(false));
  $("board-close").addEventListener("click", () => {
    if (boardTab === "role") store(KEY_ROLEPANE, "1");      // rol seçince kendiliğinden açılmasın
    // Telefonda sayfa şeride iner; masaüstünde panel kapanır (sağ üstteki düğmeyle geri gelir)
    if (isPhone()) document.body.classList.remove("board-full");
    else if (!current) boardAsked = false;   // ana ekranda kapatmak kalıcı tercih değil: panel zaten kapalı başlar
    else { boardOff = true; store(KEY_BOARD, "1"); }
    boardSync();
  });
  $("jb-info").addEventListener("click", boardToggle);
  $("add-flow").addEventListener("click", startFlow);
  Flow.inside({ info: () => { if (current) boardToggle(); }, kids: () => refreshKids() });
  Flow.init({ go, pill: (d) => statePill(jobState(d)), closed: (said) => { loadRail(); refreshKids(said); } });
  $("board-open").addEventListener("click", () => boardOpen());
  $("board-peek").addEventListener("click", () => boardOpen("pano"));
  document.querySelectorAll(".btab").forEach((b) => b.addEventListener("click", () => { setTab(b.dataset.tab); boardSync(); }));
  document.addEventListener("click", (ev) => { if (!$("outmenu").hidden && !ev.target.closest("#outmenu, .obadge")) closeOutputs(); });
  document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") {
    if (Flow.embed && $("outmenu").hidden && !document.querySelector(".pv-wrap")) {
      if (document.body.classList.contains("board-full")) { document.body.classList.remove("board-full"); boardSync(); } else Flow.tell("close");
    }
    closeOutputs(); hideHover();
  } });
  $("rail-search").addEventListener("click", askJobs);
  $("hovercard").addEventListener("mouseenter", () => clearTimeout(hcTimer));
  $("hovercard").addEventListener("mouseleave", () => { hcTimer = setTimeout(hideHover, 160); });
  window.addEventListener("scroll", hideHover, { passive: true });
  matchMedia("(max-width: 899px)").addEventListener("change", boardSync);
  if (read(KEY_RAIL) === "1") railHide(true);
  $("to-home").addEventListener("click", () => boardOpen("jobs"));
  $("to-panel").addEventListener("click", () => go("/panelim"));
  voice($("ask-mic"), $("ask-input"), ask);
  voice($("add-mic"), $("add-input"), addInfo);
  window.addEventListener("hashchange", route); // eski #is-... bağlantıları
  window.addEventListener("popstate", () => { if (!Flow.popped()) { closeLooks(); stepBack = true; route(); } });
  // Uygulama içi bağlantılar sayfayı yeniden yüklemeden açılır (/is/<id>, /panelim, /)
  document.addEventListener("click", (ev) => {
    const a = ev.target.closest && ev.target.closest("a[href]");
    if (Flow.embed && a && !ev.defaultPrevented && ev.button === 0 && !a.target && !a.hasAttribute("download") && a.origin === location.origin
        && !/^(#|\/v1\/)/.test(a.getAttribute("href"))) { ev.preventDefault(); go(a.getAttribute("href")); return; }
    if (!a || ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || a.target) return;
    const href = a.getAttribute("href");
    if (href === "/" || href in TOOLS || /^\/is\/[0-9a-fA-F-]{36}(\?talep=[0-9a-fA-F-]{36})?$/.test(href)) { ev.preventDefault(); go(href); }
  });

  /* Kaynak çerezi izni (056, KVKK Çerez Rehberi): reklam ya da kampanya bağlantısıyla gelene bir kez sorulur.
     "Kabul et" ile hangi bağlantıdan geldiğin 30 gün hatırlanır; "Reddet" yalnız tercihini hatırlar.
     İki düğme eşit ağırlıktadır; sormadan çerez yazılmaz (sunucu da izin çerezi olmadan yazmaz). */
  function consentBar() {
    const q = location.search;
    if (!/[?&](n3c|utm_[a-z]+|gclid|gbraid|wbraid|fbclid|ttclid)=/.test(q)) return;
    if (/(^|;\s*)n3_rz=/.test(document.cookie)) return;
    const bar = el("div", { class: "rz-bar", role: "region", "aria-label": "Çerez tercihi" });
    const pick = async (accept) => {
      for (const b of bar.querySelectorAll("button")) b.disabled = true;
      try {
        await fetch("/v1/attribution/consent", { method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ accept, query: q.slice(0, 2000), referrer: (document.referrer || "").slice(0, 2000) }) });
      } catch (_) { /* tercih kaydedilemedi: yine sorulur, iş akışı etkilenmez */ }
      bar.remove();
    };
    bar.append(
      el("p", { text: "Bu sayfaya bir reklam ya da kampanya bağlantısıyla geldin. İzin verirsen hangi bağlantıdan geldiğini 30 gün hatırlarız; " +
        "böylece işletme müşterisini nereden bulduğunu, biz de hangi reklamın işe yaradığını görürüz. Kimliğin reklam veren tarafla paylaşılmaz." }),
      el("div", { class: "actions" }, [
        el("button", { type: "button", class: "btn", text: "Kabul et", onclick: () => pick(true) }),
        el("button", { type: "button", class: "btn", text: "Reddet", onclick: () => pick(false) }),
      ]));
    document.body.append(bar);
  }

  consentBar();
  route();
  resumePlace();
})();
