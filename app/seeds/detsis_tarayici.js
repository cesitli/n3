// DETSIS ham cevaplarini tarayicidan toplar -> detsis_ham.json (app/seeds/detsis.py --dosya ile okunur).
//
// DETSIS servisi (yetkiliapi.detsis.gov.tr) yurt disi sunuculardan acilmaz; sitenin kendi sayfasi tarayicida
// ayni servisi kullanir. Kullanim: https://www.detsis.gov.tr/ acin, F12 > Console, bu dosyanin tamamini yapistirip
// Enter (Chrome once "allow pasting" yazmanizi isteyebilir). Ilerleme konsola yazilir; bitince detsis_ham.json
// indirilir. Yarida kesmek icin konsola detsisDur() yazin: o ana kadar toplanan dosya indirilir.
//
// Yalniz okuma yapar; giris, form, kisisel veri yok. Ayarlar db/seed/rules/detsis_kurumlar.json ile aynidir
// (tests/test_seeds.py denetler). Logo gibi buyuk alanlar dosyaya yazilmaz.
(async () => {
  const CFG = {
    api: "https://yetkiliapi.detsis.gov.tr/api",
    top: "backoffice/unauthorizedaccessdata/birimler/topmenu/{date}",
    children: "backoffice/unauthorizedaccessdata/homepage/birimler/{date}/{id}",
    detail: "backoffice/unauthorizedaccessdata/birimler",
    only_main: true,
    max_depth: 4,
    page_size: 50,
    gap_seconds: 0.4,
    max_requests: 40000,
  };
  const day = new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  const ham = {};
  let n = 0, stop = false;
  window.detsisDur = () => { stop = true; };
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const slim = (v) => {                       // logo vb. uzun metinler atilir
    if (Array.isArray(v)) return v.map(slim);
    if (v && typeof v === "object") {
      const o = {};
      for (const [k, x] of Object.entries(v)) if (!(typeof x === "string" && x.length > 2000)) o[k] = slim(x);
      return o;
    }
    return v;
  };
  const key = (path, params) => path + (params ? "?" + new URLSearchParams(params).toString() : "");
  async function get(path, params) {
    const k = key(path, params);
    if (k in ham) return ham[k];
    if (n >= CFG.max_requests) throw new Error("istek siniri asildi");
    if (n) await sleep(CFG.gap_seconds * 1000);
    n++;
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        const r = await fetch(CFG.api + "/" + k, { headers: { Accept: "application/json", "Accept-Version": "v1" } });
        if (r.status === 404 || r.status === 400) return (ham[k] = null);
        if (r.ok) return (ham[k] = slim(await r.json()));
        if (attempt === 2) throw new Error("HTTP " + r.status + " " + k);
      } catch (e) {
        if (attempt === 2) throw e;
      }
      await sleep(5000 * (attempt + 1));
    }
  }
  const items = (p) => {
    let data = p && typeof p === "object" && !Array.isArray(p) ? p.data : p;
    let total = p && typeof p === "object" && !Array.isArray(p) ? p.totalCount : null;
    if (data && typeof data === "object" && !Array.isArray(data)) {
      total = data.totalCount ?? total;
      data = data.data || data.items || [];
    }
    return [Array.isArray(data) ? data : [], total ?? null];
  };
  const pick = (d, ...names) => { for (const k of names) { const v = d?.[k]; if (v !== null && v !== undefined && v !== "") return v; } return null; };
  const codeOf = (x) => { const v = String(pick(x, "detsisNo", "detsisNumarasi", "DETSISNo", "detsisno") ?? "").replace(/\D/g, ""); return v.length >= 4 && v.length <= 12 ? v : null; };
  const save = () => {
    const blob = new Blob([JSON.stringify({ kaynak: "detsis", tarih: day, istek: n, ham })], { type: "application/json" });
    const a = Object.assign(document.createElement("a"), { href: URL.createObjectURL(blob), download: "detsis_ham.json" });
    document.body.appendChild(a); a.click(); a.remove();
    console.log("detsis_ham.json indirildi:", n, "istek");
  };
  try {
    const [top] = items(await get(CFG.top.replace("{date}", day)));
    if (!top.length) throw new Error("ust menu bos geldi");
    const queue = top.map((x) => [x, 1]);
    const seen = new Set();
    while (queue.length && !stop) {
      const [x, depth] = queue.shift();
      const uid = pick(x, "id", "birimId");
      if (uid === null || seen.has(String(uid))) continue;
      seen.add(String(uid));
      if (!codeOf(x)) await get(CFG.detail, { birimId: uid, pageSize: 10, page: 1 });
      if (depth >= CFG.max_depth) continue;
      for (let page = 1; !stop; page++) {
        const [kids, total] = items(await get(CFG.children.replace("{date}", day).replace("{id}", uid),
                                              { pageSize: CFG.page_size, page }));
        for (const k of kids) if (!CFG.only_main || k.anaKurumMu !== false) queue.push([k, depth + 1]);
        if (!kids.length || kids.length < CFG.page_size || (total !== null && page * CFG.page_size >= Number(total))) break;
      }
      if (seen.size % 100 === 0) console.log(seen.size, "birim,", n, "istek,", queue.length, "sirada");
    }
    console.log(stop ? "durduruldu" : "bitti", seen.size, "birim");
  } catch (e) {
    console.warn("durdu:", e, "- o ana kadar toplanan dosya indiriliyor");
  }
  save();
})();
