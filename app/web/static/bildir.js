/* Ekranın resmi (geri bildirim, 128): kişinin o an gördüğü ekran, tarayıcının içinde JPEG olarak çizilir.
 *
 * Ekran paylaşma izni istenmez, hiçbir yere bağlanılmaz: sayfanın kopyası kendi stil dosyamızla bir SVG'nin içinde yeniden
 * çizilir. Açık işlem penceresi (iframe) de resme girer. Telefon, e-posta, adres ve şifre kutularına yazılan "•••••" olur.
 * Resim kişiye gösterilmeden gönderilmez (chat.js, feedbackDialog). Çizilemezse null döner; kişi kendi resmini ekleyebilir. */
(function () {
  "use strict";
  const XH = "http://www.w3.org/1999/xhtml", MAX_SIDE = 1600, MAX_BYTES = 390 * 1024;
  const PRIVATE = "input[type=tel], input[type=email], input[type=password], input[autocomplete]:not([autocomplete=off]), textarea[autocomplete]:not([autocomplete=off])";
  const SAFARI = /^((?!chrome|android).)*safari/i.test(navigator.userAgent);
  const canvas = (w, h) => Object.assign(document.createElement("canvas"), { width: Math.max(1, Math.round(w)), height: Math.max(1, Math.round(h)) });
  let css = null;

  /* Ekranda görünen resim ya da pencere, o anki hâliyle */
  async function picture(x, box, win) {
    if (x.localName === "iframe") return (await draw(x.contentDocument)).toDataURL("image/png");
    const c = canvas(box.width * 2, box.height * 2), g = c.getContext("2d");
    const iw = x.naturalWidth || x.width, ih = x.naturalHeight || x.height, fit = win.getComputedStyle(x).objectFit;
    if (!iw || !ih) return null;
    const k = fit === "cover" ? Math.max(c.width / iw, c.height / ih) : fit === "contain" ? Math.min(c.width / iw, c.height / ih) : 0;
    const w = k ? iw * k : c.width, h = k ? ih * k : c.height;
    g.drawImage(x, (c.width - w) / 2, (c.height - h) / 2, w, h);
    return c.toDataURL("image/png");
  }

  async function draw(doc) {
    const win = doc.defaultView, w = win.innerWidth, h = win.innerHeight;
    const from = [doc.body, ...doc.body.querySelectorAll("*")];
    const body = document.implementation.createHTMLDocument("").importNode(doc.body, true);   // ayrı belge: hiçbir şey yüklenmez
    const to = [body, ...body.querySelectorAll("*")], drop = [];
    for (let i = 1; i < from.length; i++) {
      const x = from[i], y = to[i], tag = x.localName;
      if (tag === "script" || tag === "noscript" || tag === "template" || tag === "source") { drop.push(y); continue; }
      if (tag === "img" || tag === "iframe" || tag === "canvas") {
        const r = x.getBoundingClientRect(), seen = r.width && r.height && r.bottom > 0 && r.top < h;
        const im = body.ownerDocument.createElement("img");
        im.className = x.className;
        im.hidden = x.hidden;
        if (r.width) { im.style.width = r.width + "px"; im.style.height = r.height + "px"; }
        if (seen) try { const u = await picture(x, r, win); if (u) im.src = u; } catch (_) { /* başka kaynağın resmi: yeri boş kalır */ }
        y.replaceWith(im);
        continue;
      }
      if (tag === "input" || tag === "textarea") {
        const v = x.value && x.matches(PRIVATE) ? "•••••" : x.value;
        if (tag === "textarea") y.textContent = v;
        else if (x.type === "checkbox" || x.type === "radio") y.toggleAttribute("checked", x.checked);
        else if (x.type !== "file") y.setAttribute("value", v);
      } else if (tag === "option") y.toggleAttribute("selected", x.selected);
      if (x.scrollTop && y.firstElementChild) y.firstElementChild.style.marginTop = -x.scrollTop + "px";
    }
    for (const y of drop) y.remove();
    body.style.marginTop = -win.scrollY + "px";
    const text = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;");
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}"><foreignObject x="0" y="0" width="${w}" height="${h}">`
      + `<html xmlns="${XH}" lang="tr"><style>${text(css)}\n*{animation:none!important;transition:none!important}</style>`
      + new XMLSerializer().serializeToString(body) + "</html></foreignObject></svg>";
    const im = new Image();
    im.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg);
    await im.decode();
    if (SAFARI) await new Promise((r) => setTimeout(r, 200));   // içteki resimler orada bir an sonra hazır olur
    const k = Math.min(2, MAX_SIDE / Math.max(w, h)), c = canvas(w * k, h * k), g = c.getContext("2d");
    g.fillStyle = win.getComputedStyle(doc.body).backgroundColor;
    g.fillRect(0, 0, c.width, c.height);
    g.drawImage(im, 0, 0, c.width, c.height);
    return c;
  }

  async function shot() {
    try {
      if (css === null) css = await (await fetch(document.querySelector("link[rel=stylesheet]").href)).text();
      const c = await draw(document);
      for (const q of [0.8, 0.6, 0.4]) {
        const b = await new Promise((r) => c.toBlob(r, "image/jpeg", q));
        if (b && b.size <= MAX_BYTES) return b;
      }
    } catch (_) { /* resimsiz de bildirilir */ }
    return null;
  }
  window.N3Shot = shot;

  /* Sohbeti olmayan sayfa (teklif sohbeti, site metinleri): resim burada alınır, bildirim penceresi ana sayfada açılır.
     Yeni sekmede açılan bağlantıda bu sayfa ve yazılanlar yerinde kalır. */
  document.addEventListener("click", async (e) => {
    const a = !window.N3Feedback && e.target.closest && e.target.closest('a[href="/?bildir=1"]');
    if (!a || e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    const tab = a.target === "_blank" ? window.open("", "_blank") : null;      // beklemeden: sonra açılan sekmeyi tarayıcı engeller
    const at = { t: Date.now(), page: location.pathname, width: innerWidth, height: innerHeight }, b = await shot();
    if (b) at.pic = await new Promise((r) => { const f = new FileReader(); f.onload = () => r(f.result); f.onerror = () => r(null); f.readAsDataURL(b); });
    try { localStorage.setItem("n3_bildirim_resim", JSON.stringify(at)); } catch (_) { /* resimsiz sürer */ }
    (tab || window).location.href = a.href;
  });
})();
