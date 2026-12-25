/* Canlı ekran çizici. Ekranı sunucuda model kurar, çekirdek denetler (app/screens/live.py);
 * burada yalnız parçalar çizilir. Yerleşim (sohbet içi / yan / geniş) ve parçalar her seferinde ekran tanımından gelir.
 * Bilinmeyen parça çizilmez; her metin textContent ile basılır. Düğmeler hiçbir şeyi kendisi yapmaz:
 * ya vekile bir cümle söyler (sohbetle aynı yol) ya da site içi bir sayfaya gider. */
(function () {
  "use strict";
  const { el } = window.N3Cards;

  function head(b, fallback) {
    const t = b.title || fallback;
    return t ? el("h4", { class: "lv-h", text: t }) : null;
  }
  function box(b, kids, cls) {
    return el("section", { class: "lv-blk lv-b-" + b.type + (cls ? " " + cls : "") }, kids);
  }

  const B = {
    choices(b, ctx) {
      const picked = new Set();
      const row = el("div", { class: "lv-chips" });
      const go = el("button", { type: "button", class: "lv-go", text: "Devam", hidden: true,
        onclick: () => ctx.say(b.title + ": " + [...picked].join(", ")) });
      for (const o of b.options) {
        const c = el("button", { type: "button", class: "lv-chip", text: o, "aria-pressed": "false" });
        c.addEventListener("click", () => {
          if (!b.multi) { ctx.say(b.title + ": " + o); return; }
          picked.has(o) ? picked.delete(o) : picked.add(o);
          c.setAttribute("aria-pressed", String(picked.has(o)));
          go.hidden = !picked.size;
        });
        row.append(c);
      }
      return box(b, [head(b), row, b.multi ? go : null]);
    },

    compare(b, ctx) {
      const rows = b.rows.map((r) => el("div", { class: "lv-q" + (r.ref === b.highlight ? " hi" : "") }, [
        el("span", { class: "lv-q-n" }, [el("b", { text: r.name || "Esnaf" }),
          el("span", { class: "lv-tag", text: r.source || "" })]),
        el("span", { class: "lv-q-a", text: r.amount || "Tutar yazılmadı" }),
        r.ref === b.highlight ? el("span", { class: "lv-q-pick", text: "Önerim" }) : null,
      ]));
      // Seçim işin sonucudur (030): çekirdeğin karşılaştırma kartını açar, seçimi orada kullanıcı yapar.
      return box(b, [head(b, "Teklifler"), el("div", { class: "lv-qs" }, rows),
        b.note ? el("p", { class: "lv-note", text: b.note }) : null,
        ctx && ctx.pick ? el("button", { type: "button", class: "lv-btn", text: "Birini seç", onclick: () => ctx.pick() }) : null]);
    },

    people(b) {
      const tone = (x) => x.kind === "interest" ? "new" : x.tone || (x.fit ? "ok" : "");
      const items = b.items.map((x) => {
        const inner = [el("span", { class: "lv-ava", "aria-hidden": "true", text: (x.name || "?").trim().charAt(0).toLocaleUpperCase("tr") }),
          el("span", { class: "lv-p-t" }, [el("b", { text: x.name }),
            el("span", { class: "lv-sub", text: [x.role, x.status].filter(Boolean).join(" · ") })]),
          el("span", { class: "lv-dot " + tone(x), "aria-hidden": "true" })];
        return x.href ? el("a", { class: "lv-p", href: x.href }, inner) : el("div", { class: "lv-p" }, inner);
      });
      return box(b, [head(b), el("div", { class: "lv-ps" }, items)]);
    },

    steps(b) {
      return box(b, [head(b), el("ol", { class: "lv-steps" }, b.items.map((s) =>
        el("li", { class: "s-" + s.state }, [el("span", { class: "lv-sd", "aria-hidden": "true" }), el("span", { text: s.label })])))]);
    },

    timeline(b) {
      return box(b, [head(b), el("ul", { class: "lv-tl" }, b.items.map((x) =>
        el("li", {}, [el("span", { class: "lv-when", text: x.when }), el("span", { text: x.text })])))]);
    },

    facts(b) {
      return box(b, [head(b), el("dl", { class: "lv-facts" }, b.rows.flatMap((r) =>
        [el("dt", { text: r.k }), el("dd", { text: r.v })]))]);
    },

    stats(b) {
      return box(b, [el("div", { class: "lv-stats" }, b.items.map((s) =>
        el("div", { class: "lv-stat" }, [el("b", { text: s.value }), el("span", { text: s.label })])))]);
    },

    meter(b) {
      const fill = el("i");
      fill.style.width = Math.max(0, Math.min(100, b.value)) + "%";   // CSSOM: sayfa ilkesi satır içi stil özniteliğine izin vermez
      const bar = el("span", { class: "lv-bar" }, [fill]);
      return box(b, [el("div", { class: "lv-mh" }, [el("b", { text: b.label }), el("span", { text: b.value + "%" })]), bar,
        b.note ? el("p", { class: "lv-note", text: b.note }) : null]);
    },

    checklist(b) {
      return box(b, [head(b), el("ul", { class: "lv-check" }, b.items.map((x) =>
        el("li", { class: x.done ? "done" : "" }, [el("span", { class: "lv-cb", "aria-hidden": "true" }), el("span", { text: x.text })])))]);
    },

    board(b) {
      return box(b, [head(b), el("div", { class: "lv-cols" }, b.columns.map((c) =>
        el("div", { class: "lv-col" }, [el("span", { class: "lv-col-h", text: `${c.title} · ${c.items.length}` }),
          ...c.items.map((t) => el("span", { class: "lv-card", text: t }))])))], "wide");
    },

    listing(b, ctx) {
      const d = b.data || {};
      const kids = [
        el("span", { class: "lv-tag " + (d.on ? "ok" : ""), text: d.on ? "Yayında" : "Henüz görünmüyor" }),
        el("b", { class: "lv-l-t", text: d.title || "" }),
        el("span", { class: "lv-sub", text: [d.role, d.side === "supply" ? "Sunuyor" : "Arıyor"].filter(Boolean).join(" · ") }),
        (d.fields || []).length ? el("dl", { class: "lv-facts" }, d.fields.flatMap((f) => [el("dt", { text: f.label }), el("dd", { text: f.value })])) : null,
        d.blocked ? el("p", { class: "lv-note", text: d.blocked }) : null,
        d.on && d.url ? el("a", { class: "lv-btn", href: d.url, text: "Kaydı aç" })
          : !d.blocked ? el("button", { type: "button", class: "lv-btn", text: "Görünür yapmayı düşün", onclick: () => ctx.tool("visibility") }) : null,
      ];
      return box(b, [head(b, "Kaydın"), el("div", { class: "lv-listing" }, kids)]);
    },

    note(b) {
      return box(b, [el("p", { text: b.text })], "tone-" + (b.tone || "info"));
    },

    actions(b, ctx) {
      return box(b, [el("div", { class: "lv-acts" }, b.buttons.map((x) => x.do === "edit"
        ? el("button", { type: "button", class: "lv-btn" + (x.primary ? " pri" : ""), text: x.label, onclick: () => ctx.edit && ctx.edit() })
        : x.href
        ? el("a", { class: "lv-btn" + (x.primary ? " pri" : ""), href: x.href, text: x.label })
        : el("button", { type: "button", class: "lv-btn" + (x.primary ? " pri" : ""), text: x.label, onclick: () => ctx.say(x.say) })))], "wide");
    },
  };

  function blocks(list, ctx) {
    const out = [];
    (list || []).forEach((b, i) => {
      const f = B[b && b.type];
      if (!f) return;
      try {
        const n = f(b, ctx);
        if (n) { n.style.animationDelay = (i * 70) + "ms"; out.push(n); }
      } catch (e) { console.warn("canlı parça çizilemedi", b.type, e); }
    });
    return out;
  }

  /* Sohbet içi: vekilin cümlesi + parçalar + söyleyebileceklerin */
  function inline(s, ctx) {
    const kids = blocks(s.inline, ctx);
    const next = (s.next || []).map((t) => el("button", { type: "button", class: "lv-chip ghost", text: t, onclick: () => ctx.say(t) }));
    if (!kids.length && !s.say && !next.length) return null;
    return el("div", { class: "lv-inline" }, [s.say ? el("div", { class: "msg ai", text: s.say }) : null, ...kids,
      next.length ? el("div", { class: "lv-chips" }, next) : null]);
  }

  /* Sahne: yan ya da geniş; parçalar ızgarada akar */
  function stage(s, ctx) {
    if (!s.stage) return null;
    return el("div", { class: "lv-stage " + s.layout }, [
      s.stage.sub ? el("p", { class: "lv-stage-sub", text: s.stage.sub }) : null,
      el("div", { class: "lv-grid" }, blocks(s.stage.blocks, ctx)),
    ]);
  }

  function skeleton(n = 3) {
    return el("div", { class: "lv-skel", "aria-label": "Ekran hazırlanıyor" },
      Array.from({ length: n }, (_, i) => { const x = el("span"); x.style.width = [92, 70, 84, 60][i % 4] + "%"; return x; }));
  }

  window.N3Live = { inline, stage, skeleton };
})();
