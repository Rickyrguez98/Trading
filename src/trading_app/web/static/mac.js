/* Finance Bull desk (the Mac app window): Portafolio, Bolsa, Recomendaciones.
 * Portafolio and Bolsa refresh every 10 s from the app's in-memory live prices
 * (one Yahoo stream on the server side); Recomendaciones shows the last daily run.
 */
(function () {
  "use strict";
  var REFRESH = 10000;
  var tab = "portafolio";
  var last = {};                       // symbol -> last price shown (for the up/down flash)

  function $(id) { return document.getElementById(id); }
  function h(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function num(v, nd) {
    if (v == null || isNaN(v)) return "—";
    return Number(v).toLocaleString("es-MX", { minimumFractionDigits: nd, maximumFractionDigits: nd });
  }
  function price(v) { return v == null ? "—" : "$" + num(v, Math.abs(v) < 10 ? 4 : 2); }
  function usd(v, signed) {
    if (v == null || isNaN(v)) return "—";
    var s = signed ? (v > 0 ? "+" : v < 0 ? "−" : "") : (v < 0 ? "−" : "");
    return s + "$" + num(Math.abs(v), 2);
  }
  function pct(v) { return v == null || isNaN(v) ? "—" : (v > 0 ? "+" : "") + num(v, 2) + "%"; }
  function tone(v) { return v == null ? "" : v > 0 ? "pos" : v < 0 ? "neg" : ""; }
  function nyTime(iso) {
    if (!iso) return "—";
    return new Date(iso).toLocaleString("es-MX", { timeZone: "America/New_York", day: "2-digit", month: "short",
                                                    hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }
  function cell(tr, text, cls) { var td = h("td", cls, text); tr.appendChild(td); return td; }
  function flash(td, symbol, value) {
    var before = last[symbol];
    last[symbol] = value;
    if (before == null || value == null || before === value) return;
    td.classList.add(value > before ? "flash-up" : "flash-down");
    setTimeout(function () { td.classList.remove("flash-up", "flash-down"); }, 900);
  }
  function api(path, opts) {
    return fetch(path, Object.assign({ headers: { "Content-Type": "application/json" } }, opts || {})).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (b) {
        if (!r.ok) throw new Error(b.detail || "HTTP " + r.status);
        return b;
      });
    });
  }

  // ----------------------------------------------------------------- tabs
  Array.prototype.forEach.call(document.querySelectorAll(".desk-tabs button"), function (b) {
    b.addEventListener("click", function () { show(b.getAttribute("data-tab")); });
  });
  function show(name) {
    tab = name;
    try { localStorage.setItem("fb.desk.tab", name); } catch (e) { /* private mode */ }
    Array.prototype.forEach.call(document.querySelectorAll(".desk-tabs button"), function (b) {
      b.classList.toggle("on", b.getAttribute("data-tab") === name);
    });
    Array.prototype.forEach.call(document.querySelectorAll("[data-panel]"), function (p) {
      p.hidden = p.getAttribute("data-panel") !== name;
    });
    refresh();
  }

  // ----------------------------------------------------------- portafolio
  function renderPortfolio(d) {
    var tb = $("pf").tBodies[0];
    tb.textContent = "";
    if (!d.rows.length) {
      var tr0 = h("tr"); cell(tr0, "Aún no hay acciones: importa tus confirmaciones en la app completa (Portfolio).", "cc-name").colSpan = 9;
      tb.appendChild(tr0);
    }
    d.rows.forEach(function (r) {
      var tr = h("tr");
      var name = h("td"); name.appendChild(h("strong", null, r.symbol)); name.appendChild(h("div", "cc-name", r.name || ""));
      tr.appendChild(name);
      cell(tr, num(r.shares, r.shares % 1 ? 4 : 0), "num");
      cell(tr, price(r.avg_cost), "num");
      var p = cell(tr, price(r.price), "num live-price");
      if (r.source && r.source !== "live") p.title = r.source;
      flash(p, r.symbol, r.price);
      cell(tr, pct(r.day_change_pct), "num " + tone(r.day_change_pct));
      cell(tr, usd(r.value), "num");
      cell(tr, usd(r.pl, true), "num strong " + tone(r.pl));
      cell(tr, pct(r.pl_pct), "num strong " + tone(r.pl));
      cell(tr, r.weight_pct == null ? "—" : num(r.weight_pct, 1) + "%", "num");
      tb.appendChild(tr);
    });
    var t = d.totals;
    $("t-value").textContent = usd(t.value);
    $("t-cost").textContent = "costo " + usd(t.cost) + (t.unpriced ? " · " + t.unpriced + " sin precio" : "");
    $("t-pl").textContent = usd(t.pl, true); $("t-pl").className = "value " + tone(t.pl);
    $("t-pl-pct").textContent = pct(t.pl_pct) + " sobre lo invertido";
    $("t-day").textContent = usd(t.day_change, true); $("t-day").className = "value " + tone(t.day_change);
    $("t-count").textContent = t.winners + " ganando · " + t.losers + " perdiendo";
    $("t-real").textContent = usd(t.realized, true); $("t-real").className = "value " + tone(t.realized);
  }

  // ---------------------------------------------------------------- bolsa
  var GROUPS = { index: "Índices y divisas", owned: "Mis acciones", watchlist: "Mi lista de seguimiento" };
  function renderMarket(d) {
    var tb = $("mk").tBodies[0];
    tb.textContent = "";
    ["index", "owned", "watchlist"].forEach(function (g) {
      var rows = d.rows.filter(function (r) { return r.group === g; });
      if (!rows.length) return;
      var head = h("tr", "group-row"); cell(head, GROUPS[g]).colSpan = 8; tb.appendChild(head);
      rows.forEach(function (r) {
        var tr = h("tr");
        cell(tr, r.symbol, "strong");
        cell(tr, r.name || "", "cc-name");
        var p = cell(tr, price(r.price), "num live-price"); flash(p, r.symbol, r.price);
        cell(tr, r.change == null ? "—" : (r.change > 0 ? "+" : "") + num(r.change, Math.abs(r.price || 0) < 10 ? 4 : 2), "num " + tone(r.change));
        cell(tr, pct(r.change_pct), "num " + tone(r.change_pct));
        cell(tr, nyTime(r.time), "cc-name");
        cell(tr, r.source === "live" ? "en vivo" : (r.source || "—").replace("5-minute quote", "cotización 5 min")
                                                                       .replace("(last known)", "(último conocido)"), "cc-name");
        var act = h("td");
        if (g === "watchlist") {
          var rm = h("button", "chip-x", "×"); rm.title = "Quitar de mi lista";
          rm.addEventListener("click", function () { changeList({ remove: r.symbol }); });
          act.appendChild(rm);
        }
        tr.appendChild(act);
        tb.appendChild(tr);
      });
    });
    var f = d.feed || {};
    setStatus(f.connected, f.connected ? "en vivo · " + f.messages + " actualizaciones" : "sin streaming: cotizaciones de 5 min");
  }
  function changeList(body) {
    $("bolsa-msg").hidden = true;
    return api("/api/market/watchlist", { method: "POST", body: JSON.stringify(body) })
      .then(refresh).catch(function (e) { $("bolsa-msg").textContent = e.message; $("bolsa-msg").hidden = false; });
  }
  $("add-symbol").addEventListener("submit", function (ev) {
    ev.preventDefault();
    var v = $("add-input").value.trim();
    if (!v) return;
    changeList({ add: v }).then(function () { $("add-input").value = ""; });
  });

  // ------------------------------------------------------ recomendaciones
  function ticket(o, symbol) {
    var side = o.side === "buy" ? "COMPRAR" : "VENDER";
    var qty = o.shares != null ? num(o.shares, o.shares % 1 ? 8 : 0) + " acciones" : "cantidad: la que decidas";
    var kind = o.type === "limit" ? "orden límite a " + price(o.limit) : "a mercado";
    return side + " " + symbol + " · " + qty + " · " + kind;
  }
  function copyButton(text) {
    var b = h("button", "btn ghost small", "Copiar orden");
    b.addEventListener("click", function () {
      (navigator.clipboard ? navigator.clipboard.writeText(text) : Promise.reject()).then(function () {
        b.textContent = "Copiada ✓"; setTimeout(function () { b.textContent = "Copiar orden"; }, 1500);
      }).catch(function () { window.prompt("Copia la orden:", text); });
    });
    return b;
  }
  var TASK = {
    on: "Tarea diaria del sistema activa: calcula al cierre aunque la app esté cerrada; si la Mac estaba apagada o " +
        "dormida, lo pone al día en cuanto puede (nunca con la bolsa abierta).",
    off: "Tarea diaria del sistema apagada: solo se calcula con la app abierta. " +
         "Para activarla: python -m trading_app.daily_task on",
    missing: "Tarea diaria del sistema aún no instalada: se instala al abrir la app de Mac.",
    elsewhere: "La tarea diaria del sistema apunta a otra carpeta del proyecto: se corrige al abrir la app de Mac."
  };
  function renderRecs(d) {
    var r = d.latest;
    var task = d.daily_task && TASK[d.daily_task.state];
    $("rec-task").hidden = !task;
    $("rec-task").textContent = task || "";
    $("rec-run").disabled = !!d.running;
    $("rec-run").textContent = d.running ? "Calculando…" : "Calcular ahora";
    if (!r) {
      $("rec-sub").textContent = "Aún no hay un cálculo. Se hará solo al cerrar la bolsa de Nueva York, o pulsa Calcular ahora.";
      return;
    }
    $("rec-title").textContent = "Recomendaciones para el " + new Date(r.for_session + "T12:00:00").toLocaleDateString("es-MX",
      { weekday: "long", day: "numeric", month: "long" });
    var why = { "after the close": "automático al cierre", "requested on the page": "pedido en esta página",
                "scheduled": "programado", "command line": "desde la terminal" }[r.reason] || r.reason;
    $("rec-sub").textContent = "Calculadas tras el cierre del " + r.session + " (" + why + ", " + r.seconds + " s) · " +
      r.holdings_reviewed + " lotes revisados";
    var st = $("rec-stale");
    if (r.ranking && (r.ranking.stale || !r.ranking.exists)) {
      st.textContent = "";
      st.appendChild(document.createTextNode(r.ranking.exists
        ? "Tu selección completa tiene " + r.ranking.age_days + " días: las compras se basan en fundamentales viejos. "
        : "No hay selección completa todavía. "));
      var a = h("a", null, "Volver a correr la selección completa (≈35–40 min)"); a.href = "/selection";
      st.appendChild(a); st.hidden = false;
    } else { st.hidden = true; }

    var sells = $("rec-sells"); sells.textContent = "";
    if (!r.sells.length) sells.appendChild(h("div", "empty", "Ninguna acción tuya cumple las condiciones para vender hoy."));
    r.sells.forEach(function (x) {
      var card = h("article", "rec-card " + (x.strength === "sell" ? "sell" : "review"));
      var top = h("div", "rec-top");
      top.appendChild(h("strong", null, x.symbol));
      top.appendChild(h("span", "badge " + (x.strength === "sell" ? "bad" : "warn"), x.strength === "sell" ? "vender" : "revisar"));
      top.appendChild(h("span", "num " + tone(x.pl), usd(x.pl, true) + " (" + pct(x.pl_pct) + ")"));
      card.appendChild(top);
      var ul = h("ul", "ev"); x.reasons.forEach(function (t) { ul.appendChild(h("li", null, es(t))); }); card.appendChild(ul);
      var o = x.order, text = ticket(o, x.symbol);
      var line = h("div", "rec-order"); line.appendChild(h("code", null, text)); line.appendChild(copyButton(text));
      card.appendChild(line);
      if (o.note) card.appendChild(h("small", "cc-name", es(o.note) + (o.stop ? " · stop de protección " + price(o.stop) : "")));
      sells.appendChild(card);
    });

    var buys = $("rec-buys"); buys.textContent = "";
    if (!r.buys.length) buys.appendChild(h("div", "empty", "Sin candidatos (¿hay selección completa?)."));
    r.buys.forEach(function (x) {
      var card = h("article", "rec-card " + (x.skip ? "skip" : "buy"));
      var top = h("div", "rec-top");
      top.appendChild(h("strong", null, "#" + x.rank + " " + x.symbol));
      top.appendChild(h("span", "cc-name", (x.name || "") + (x.sector ? " · " + x.sector : "")));
      top.appendChild(h("span", "badge " + (x.skip ? "" : x.strength === "validated uptrend" ? "ok" : "gold"),
        x.skip ? "descartada" : x.strength === "validated uptrend" ? "tendencia al alza comprobada" : "solo por ranking"));
      card.appendChild(top);
      var ul = h("ul", "ev");
      ul.appendChild(h("li", null, "Calificación " + num(x.score, 1) + " · " + es(x.evidence)));
      ul.appendChild(h("li", null, "Precio " + price(x.price) + " · esperado " + price(x.expected) + " a " + x.expected_label +
        " (" + x.expected_date + ") · se mueve " + num(x.volatility_pct, 0) + "% al año"));
      ul.appendChild(h("li", null, "Años simulados en que pierde la mitad: " + num(x.p_halve_1y * 100, 0) + "%"));
      if (x.skip) ul.appendChild(h("li", "neg", "Descartada: " + es(x.skip)));
      card.appendChild(ul);
      if (!x.skip) {
        var text = ticket(x.order, x.symbol);
        var line = h("div", "rec-order"); line.appendChild(h("code", null, text)); line.appendChild(copyButton(text));
        card.appendChild(line);
        card.appendChild(h("small", "cc-name", "Límite = banda semanal inferior (una baja que ocurre en ~la mitad de las semanas)."));
      }
      buys.appendChild(card);
    });
  }
  // The server writes its reasons in English; the common phrases are translated here.
  var ES = [
    [/vs what it cost you/, "frente a lo que te costó"], [/validated downtrend/, "tendencia a la baja comprobada"],
    [/its trend rule beat holding over two years and is now below the 20-day average/,
     "su regla de tendencia le ganó a mantener en dos años y ahora está debajo de su promedio de 20 días"],
    [/no trend passed its back-test, so no evidence it will recover/, "ninguna tendencia pasó su prueba: no hay evidencia de que se recupere"],
    [/no trend passed its back-test/, "ninguna tendencia pasó su prueba"],
    [/of simulated years see it halve again/, "de los años simulados vuelve a perder la mitad"],
    [/the middle scenario does not get back to your break-even within a year/, "en el escenario medio no regresa a tu precio de equilibrio en un año"],
    [/the trend rule says be out while it stays below its 20-day average/, "la regla de tendencia dice estar fuera mientras siga debajo de su promedio de 20 días"],
    [/no limit adds 0\.5% over today's price/, "ningún precio límite mejora 0.5% al de hoy"],
    [/reached in about (\d+)% of simulations within (.+)$/, "se alcanza en ~$1% de las simulaciones en $2"],
    [/trend right (\d+) of (\d+) times/, "tendencia acertó $1 de $2 veces"],
    [/of simulated years halve/, "de los años simulados pierde la mitad"],
    [/6 months/, "6 meses"], [/a month/, "un mes"]
  ];
  function es(text) { var t = String(text || ""); ES.forEach(function (p) { t = t.replace(p[0], p[1]); }); return t; }
  $("rec-run").addEventListener("click", function () {
    $("rec-run").disabled = true; $("rec-run").textContent = "Calculando…";
    api("/api/recommendations/run", { method: "POST" }).then(function () { setTimeout(loadRecs, 3000); })
      .catch(function (e) { $("rec-sub").textContent = e.message; $("rec-run").disabled = false; });
  });
  function loadRecs() {
    api("/api/recommendations").then(function (d) {
      renderRecs(d);
      if (d.running) setTimeout(loadRecs, 5000);
    }).catch(function (e) { $("rec-sub").textContent = "No se pudo leer: " + e.message; });
  }

  // -------------------------------------------------------------- refresh
  function setStatus(ok, text) {
    var s = $("live-status");
    s.className = "live-status" + (ok ? " ok" : "");
    s.textContent = "";
    s.appendChild(h("i", "dot"));
    s.appendChild(document.createTextNode(" " + text + " · " + new Date().toLocaleTimeString("es-MX")));
  }
  function refresh() {
    if (document.hidden) return;
    if (tab === "portafolio") {
      api("/api/live/portfolio").then(function (d) {
        renderPortfolio(d);
        var live = d.rows.some(function (r) { return r.source === "live"; });
        setStatus(live, live ? "en vivo" : "último precio (bolsa cerrada o sin operaciones)");
      }).catch(function (e) { setStatus(false, "error: " + e.message); });
    } else if (tab === "bolsa") {
      api("/api/live/market").then(renderMarket).catch(function (e) { setStatus(false, "error: " + e.message); });
    } else {
      loadRecs();
    }
  }
  setInterval(function () { if (tab !== "recomendaciones") refresh(); }, REFRESH);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) refresh(); });
  var saved = null;
  try { saved = localStorage.getItem("fb.desk.tab"); } catch (e) { /* private mode */ }
  show(saved && document.querySelector('[data-panel="' + saved + '"]') ? saved : "portafolio");
})();
