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
    spark.rows = {};
    d.rows.forEach(function (r) {
      spark.rows[r.symbol] = r;
      var tr = h("tr", "clickable"); tr.setAttribute("data-symbol", r.symbol); tr.title = "Ver gráfica, riesgo y noticias";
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
    drawSparks();
    wantSparks(d.rows);
  }

  // Behind each row, the stock's day: the session in 5-minute bars from the server (cached there for
  // 5 minutes) across the row's width from the open to the close, ending at the live price now, so the
  // line grows through the day. Dotted: the previous close. Green above it, red below, like "Hoy".
  var SPARK_AGE = 5 * 60 * 1000, SPARK_RETRY = 5 * 60 * 1000, SVG = "http://www.w3.org/2000/svg";
  var spark = { data: {}, queue: [], busy: false, rows: {}, layer: null };
  function wantSparks(rows) {
    var now = Date.now();
    rows.forEach(function (r) {
      var s = spark.data[r.symbol];
      if (spark.queue.indexOf(r.symbol) >= 0 || (s && now - s.at < (s.error ? SPARK_RETRY : SPARK_AGE))) return;
      spark.queue.push(r.symbol);
    });
    nextSpark();
  }
  function nextSpark() {                           // one at a time: each is a Yahoo request the first time
    if (spark.busy || !spark.queue.length) return;
    var sym = spark.queue.shift();
    spark.busy = true;
    api("/api/desk/spark/" + encodeURIComponent(sym)).then(function (d) {
      spark.data[sym] = { line: d, at: Date.now() };
    }).catch(function (e) {
      var old = spark.data[sym] || {};             // keep the last line drawn; ask again in 5 minutes
      spark.data[sym] = { line: old.line, error: e.message, at: Date.now() };
    }).then(function () { spark.busy = false; drawSparks(); nextSpark(); });
  }
  function svg(tag, attrs) {
    var e = document.createElementNS(SVG, tag);
    Object.keys(attrs).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    return e;
  }
  function sparkLayer() {
    if (spark.layer) return spark.layer;
    var table = $("pf");
    spark.layer = h("div", "spark-layer"); spark.layer.setAttribute("aria-hidden", "true");
    table.parentNode.classList.add("has-sparks");
    table.parentNode.insertBefore(spark.layer, table);
    if (window.ResizeObserver) {
      var queued = false;
      new ResizeObserver(function () {
        if (queued) return;
        queued = true;
        requestAnimationFrame(function () { queued = false; drawSparks(); });
      }).observe(table);
    }
    return spark.layer;
  }
  function shortDate(text) {
    return new Date(text.slice(0, 10) + "T12:00:00").toLocaleDateString("es-MX", { day: "numeric", month: "short" });
  }
  function drawSparks() {
    var layer = sparkLayer(), table = $("pf"), c = window.FBChart.colors();
    layer.textContent = "";
    var W = table.offsetWidth;
    if (!W) return;                                // the tab is hidden: drawn again when it shows
    var box = table.getBoundingClientRect();
    layer.style.left = table.offsetLeft + "px"; layer.style.top = table.offsetTop + "px"; layer.style.width = W + "px";
    Array.prototype.forEach.call(table.tBodies[0].rows, function (tr, i) {
      var sym = tr.getAttribute("data-symbol"), s = sym && spark.data[sym], line = s && s.line;
      if (!line || !line.points.length) return;
      var r = spark.rows[sym] || {}, pts = line.points.slice(), span = line.minutes;
      var live = line.today && r.price != null;
      if (live) {                                  // the live price, at this moment of the session
        var at = Math.min(span, Math.max(pts[pts.length - 1][0], (line.now_minute || 0) + (Date.now() - s.at) / 60000));
        pts.push([at, r.price]);
      }
      // Today: the previous close behind the "Hoy" column (Yahoo's), else the previous session's last bar.
      var prev = live && r.day_change_pct != null ? r.price / (1 + r.day_change_pct / 100) : line.prev_close;
      var now = pts[pts.length - 1][1], vals = pts.map(function (p) { return p[1]; });
      if (prev != null) vals.push(prev);
      var rect = tr.getBoundingClientRect(), H = rect.height, pad = Math.min(9, H * 0.18);
      var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals);
      function y(v) { return hi === lo ? H / 2 : pad + (1 - (v - lo) / (hi - lo)) * (H - 2 * pad); }
      var xy = pts.map(function (p) { return [p[0] / span * W, y(p[1])]; });
      var up = prev == null ? now >= pts[0][1] : now >= prev, col = up ? c.up : c.down, id = "spark-fill-" + i;
      var g = svg("svg", { width: W, height: H, viewBox: "0 0 " + W + " " + H });
      g.style.top = (rect.top - box.top) + "px";
      var grad = svg("linearGradient", { id: id, x1: 0, y1: 0, x2: 0, y2: 1 });
      grad.appendChild(svg("stop", { offset: "0", "stop-color": col, "stop-opacity": "0.16" }));
      grad.appendChild(svg("stop", { offset: "1", "stop-color": col, "stop-opacity": "0" }));
      var defs = svg("defs", {}); defs.appendChild(grad); g.appendChild(defs);
      var path = "M" + xy.map(function (p) { return p[0].toFixed(1) + "," + p[1].toFixed(1); }).join("L");
      var endX = xy[xy.length - 1][0];
      if (prev != null) {
        g.appendChild(svg("line", { x1: 0, x2: W, y1: y(prev).toFixed(1), y2: y(prev).toFixed(1), stroke: c.muted,
                                    "stroke-opacity": "0.45", "stroke-width": "1", "stroke-dasharray": "2 4" }));
      }
      g.appendChild(svg("path", { d: path + "L" + endX.toFixed(1) + "," + H + "L0," + H + "Z", fill: "url(#" + id + ")" }));
      g.appendChild(svg("path", { d: path, fill: "none", stroke: col, "stroke-opacity": "0.55", "stroke-width": "1.5",
                                  "stroke-linejoin": "round", "stroke-linecap": "round" }));
      var end = xy[xy.length - 1];
      g.appendChild(svg("circle", { cx: Math.min(Math.max(end[0], 3), W - 3).toFixed(1), cy: end[1].toFixed(1), r: "2.6",
                                    fill: col, "fill-opacity": "0.9" }));
      layer.appendChild(g);
      var change = prev ? pct((now / prev - 1) * 100) : "—";
      tr.title = (line.today ? "Hoy: " + change + " (cierre anterior " + price(prev) + " → " + price(now) + " ahora)"
                             : "Última sesión, " + shortDate(line.session) + ": " + change + " (cierre anterior " +
                               price(prev) + " → cierre " + price(now) + ")") +
        "\nLínea: velas de 5 minutos desde la apertura (" + line.start + "); punteada: cierre anterior" +
        "\nClic: gráfica, riesgo y noticias";
    });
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
        var tr = h("tr", "clickable" + (r.symbol === ins.symbol ? " sel" : ""));
        tr.setAttribute("data-symbol", r.symbol); tr.title = "Ver gráfica, riesgo y noticias";
        if (r.symbol === ins.symbol && r.price != null) livePrice(r.price, r.change_pct);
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
  function symLink(symbol, text) {
    var b = h("button", "sym-link", text); b.type = "button"; b.title = "Ver gráfica, riesgo y noticias de " + symbol;
    b.addEventListener("click", function () { lookAt(symbol); });
    return b;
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
      top.appendChild(symLink(x.symbol, x.symbol));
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
      top.appendChild(symLink(x.symbol, "#" + x.rank + " " + x.symbol));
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

  // -------------------------------------------------------------- insight
  // One stock, opened from Bolsa (or Portafolio / Recomendaciones): a year of candles with
  // Bollinger bands, the model's outlook in words, risk statistics and a week of news.
  var LC = window.LightweightCharts, FB = window.FBChart;
  var HZ = { 5: "1 semana", 10: "2 semanas", 21: "1 mes", 63: "3 meses", 126: "6 meses", 252: "1 año" };
  var ins = { symbol: null, token: 0, chart: null, data: null, range: "1y",
              ind: { bb: true, sma: true, vol: true, rsi: false } };
  try {
    Object.assign(ins.ind, JSON.parse(localStorage.getItem("fb.desk.ind") || "{}"));
    ins.range = localStorage.getItem("fb.desk.range") || "1y";
  } catch (e) { /* private mode */ }
  function colors() { return FB.colors(); }
  function alpha(hex, a) { return FB.alpha(hex, a); }
  function para(box, text, cls) { box.appendChild(h("p", cls, text)); }
  function ago(iso) {
    var s = (Date.now() - new Date(iso).getTime()) / 1000;
    if (s < 3600) return "hace " + Math.max(1, Math.round(s / 60)) + " min";
    if (s < 86400) return "hace " + Math.round(s / 3600) + " h";
    var d = Math.round(s / 86400);
    return "hace " + d + (d === 1 ? " día" : " días");
  }

  function openInsight(symbol) {
    if (!symbol) return;
    ins.symbol = symbol; ins.currency = null; ins.data = null;
    try { localStorage.setItem("fb.desk.symbol", symbol); } catch (e) { /* private mode */ }
    var token = ++ins.token, q = encodeURIComponent(symbol);
    $("insight").hidden = false;
    $("in-sym").textContent = symbol; $("in-name").textContent = ""; $("in-sector").hidden = true;
    $("in-px").textContent = "…"; $("in-day").textContent = ""; $("in-1y").textContent = ""; $("in-ohlc").textContent = "";
    disposeChart();
    $("in-chart").textContent = ""; $("in-chart").appendChild(h("div", "empty", "Cargando la gráfica…"));
    $("in-explain").textContent = ""; para($("in-explain"), "Calculando… la primera vez puede tardar unos segundos.", "cc-name");
    $("in-horizons").hidden = true; $("in-metrics").textContent = "";
    $("in-news").textContent = ""; $("in-news-src").textContent = "";
    $("in-news-sum").textContent = ""; $("in-news-sum").appendChild(h("span", "cc-name", "Buscando noticias…"));
    markSelected();
    $("insight").scrollIntoView({ behavior: "smooth", block: "start" });
    loadChart(token);
    api("/api/desk/analysis/" + q).then(function (d) { if (token === ins.token) fillAnalysis(d); }).catch(function (e) {
      if (token !== ins.token) return;
      $("in-explain").textContent = ""; para($("in-explain"), "No se pudo calcular: " + e.message, "neg");
    });
    api("/api/desk/news/" + q).then(function (d) { if (token === ins.token) fillNews(d); }).catch(function (e) {
      if (token !== ins.token) return;
      $("in-news-sum").textContent = ""; $("in-news-sum").appendChild(h("span", "cc-name", "Sin noticias: " + e.message));
    });
  }
  function loadChart(token) {
    var sym = ins.symbol;
    api("/api/market/chart/" + encodeURIComponent(sym) + "?range=" + ins.range).then(function (d) {
      if (token !== ins.token) return;
      ins.data = d; fillHead(d); drawChart();
    }).catch(function (e) {
      if (token !== ins.token) return;
      disposeChart();
      $("in-chart").textContent = ""; $("in-chart").appendChild(h("div", "empty", "Sin gráfica: " + e.message));
    });
  }
  FB.RANGES.forEach(function (r) {
    var b = h("button", null, r.es); b.type = "button"; b.setAttribute("data-range", r.key);
    b.title = { "1d": "La sesión de hoy, velas de 5 minutos", "1w": "Las últimas 5 sesiones, velas de 30 minutos",
                "3y": "Velas semanales (promedios y bandas diarios)", "5y": "Velas semanales (promedios y bandas diarios)" }[r.key]
              || "Velas diarias";
    b.addEventListener("click", function () {
      ins.range = r.key;
      try { localStorage.setItem("fb.desk.range", r.key); } catch (e) { /* private mode */ }
      markRanges();
      if (ins.symbol) loadChart(ins.token);
    });
    $("in-ranges").appendChild(b);
  });
  function markRanges() {
    Array.prototype.forEach.call($("in-ranges").querySelectorAll("button"), function (b) {
      b.classList.toggle("on", b.getAttribute("data-range") === ins.range);
    });
  }
  markRanges();
  $("look-symbol").addEventListener("submit", function (ev) {
    ev.preventDefault();
    var v = $("look-input").value.trim().toUpperCase();
    if (v) { openInsight(v); $("look-input").select(); }
  });
  function closeInsight() {
    ins.symbol = null; ins.token++;
    try { localStorage.removeItem("fb.desk.symbol"); } catch (e) { /* private mode */ }
    disposeChart();
    $("insight").hidden = true;
    markSelected();
  }
  $("in-close").addEventListener("click", closeInsight);
  document.addEventListener("keydown", function (ev) { if (ev.key === "Escape" && ins.symbol) closeInsight(); });
  function markSelected() {
    Array.prototype.forEach.call(document.querySelectorAll("#mk tr[data-symbol]"), function (tr) {
      tr.classList.toggle("sel", tr.getAttribute("data-symbol") === ins.symbol);
    });
  }
  function fillHead(d) {
    var s = d.stats || {};
    $("in-name").textContent = d.name || "";
    if (d.sector) { $("in-sector").textContent = d.sector; $("in-sector").hidden = false; }
    ins.currency = d.currency;
    if ($("in-px").textContent === "…") livePrice(s.last, s.change_1d_pct);
    $("in-1y").textContent = pct(s.return_1y_pct) + " en 1 año"; $("in-1y").className = tone(s.return_1y_pct);
  }
  function livePrice(p, chgPct) {
    $("in-px").textContent = price(p);
    if (ins.currency && ins.currency !== "USD") $("in-px").appendChild(h("small", null, " " + ins.currency));
    $("in-day").textContent = pct(chgPct) + " hoy"; $("in-day").className = tone(chgPct);
  }

  // -- the chart
  Array.prototype.forEach.call(document.querySelectorAll("#in-toggles button"), function (b) {
    var k = b.getAttribute("data-ind");
    b.classList.toggle("on", !!ins.ind[k]);
    b.setAttribute("aria-pressed", String(!!ins.ind[k]));
    b.addEventListener("click", function () {
      ins.ind[k] = !ins.ind[k];
      b.classList.toggle("on", ins.ind[k]); b.setAttribute("aria-pressed", String(ins.ind[k]));
      try { localStorage.setItem("fb.desk.ind", JSON.stringify(ins.ind)); } catch (e) { /* private mode */ }
      if (ins.data) drawChart();
    });
  });
  function disposeChart() {
    if (ins.fit) { ins.fit.disconnect(); ins.fit = null; }
    if (ins.chart) { try { ins.chart.remove(); } catch (e) { /* gone */ } ins.chart = null; }
  }
  function drawChart() {
    var d = ins.data, box = $("in-chart"), legend = $("in-legend"), c = colors();
    disposeChart(); box.textContent = ""; legend.textContent = "";
    if (!LC) { box.appendChild(h("div", "empty", "No se cargó la librería de gráficas.")); return; }
    function key(color, label, dashed) {
      var i = h("i", dashed ? "dash" : ""); i.style.background = color; i.style.color = color;
      var s = h("span"); s.appendChild(i); s.appendChild(document.createTextNode(label)); legend.appendChild(s);
    }
    var chart = LC.createChart(box, FB.baseOptions(c, d.intraday));
    var per = d.intraday ? "barras" : "días";
    ins.chart = chart;
    var candles = chart.addSeries(LC.CandlestickSeries, { upColor: c.up, downColor: c.down, borderVisible: false,
      wickUpColor: c.up, wickDownColor: c.down, priceLineColor: c.muted }, 0);
    candles.setData(d.bars);
    var quiet = { priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false };
    if (ins.ind.bb) {
      var bb = Object.assign({ color: alpha(c.bb, 0.95), lineWidth: 1, lineStyle: LC.LineStyle.Dashed }, quiet);
      chart.addSeries(LC.LineSeries, bb, 0).setData(d.bb_upper);
      chart.addSeries(LC.LineSeries, bb, 0).setData(d.bb_lower);
      chart.addSeries(LC.LineSeries, Object.assign({}, bb, { color: alpha(c.bb, 0.55), lineStyle: LC.LineStyle.SparseDotted }), 0)
        .setData(d.bb_mid);
      key(c.bb, "Bollinger (20 " + per + " ± 2σ)", true);
    }
    if (ins.ind.sma) {
      chart.addSeries(LC.LineSeries, Object.assign({ color: c.sma50, lineWidth: 2 }, quiet), 0).setData(d.sma50);
      chart.addSeries(LC.LineSeries, Object.assign({ color: c.sma200, lineWidth: 2 }, quiet), 0).setData(d.sma200);
      key(c.sma50, "Promedio 50 " + per); key(c.sma200, "Promedio 200 " + per);
    }
    if (ins.ind.vol) {
      var vol = chart.addSeries(LC.HistogramSeries, { priceFormat: { type: "volume" }, priceScaleId: "vol",
                                                      priceLineVisible: false, lastValueVisible: false }, 0);
      vol.priceScale().applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
      vol.setData(d.volume.map(function (v) { return { time: v.time, value: v.value, color: alpha(v.up ? c.up : c.down, 0.35) }; }));
    }
    candles.priceScale().applyOptions({ scaleMargins: { top: 0.06, bottom: ins.ind.vol ? 0.2 : 0.06 } });
    if (ins.ind.rsi) {
      var rsi = chart.addSeries(LC.LineSeries, { color: c.rsi, lineWidth: 2, priceLineVisible: false, lastValueVisible: true,
        autoscaleInfoProvider: function () { return { priceRange: { minValue: 0, maxValue: 100 } }; } }, 1);
      rsi.setData(d.rsi);
      [[70, c.down], [30, c.up]].forEach(function (lv) {
        rsi.createPriceLine({ price: lv[0], color: alpha(lv[1], 0.6), lineWidth: 1, lineStyle: LC.LineStyle.Dashed,
                              axisLabelVisible: false, title: "" });
      });
      var panes = chart.panes();
      if (panes.length > 1) { panes[0].setStretchFactor(2.6); panes[1].setStretchFactor(1); }
      key(c.rsi, "RSI 14 (70 sobrecompra / 30 sobreventa)");
    }
    chart.timeScale().fitContent();
    requestAnimationFrame(function () { try { chart.timeScale().fitContent(); } catch (e) { /* removed */ } });
    ins.fit = FB.keepFit(chart, box);
    var lastBar = d.bars[d.bars.length - 1];
    function readout(bar, t) {
      if (!bar) return;
      $("in-ohlc").textContent = (t || FB.timeText(lastBar.time)) + "   Apertura " + num(bar.open, 2) + "   Máx " + num(bar.high, 2) +
        "   Mín " + num(bar.low, 2) + "   Cierre " + num(bar.close, 2);
    }
    readout(lastBar);
    chart.subscribeCrosshairMove(function (param) {
      var bar = param && param.seriesData ? param.seriesData.get(candles) : null;
      if (bar) readout(bar, FB.timeText(param.time)); else readout(lastBar);
    });
  }

  // -- outlook, risk
  function fillAnalysis(d) {
    var box = $("in-explain"); box.textContent = "";
    (d.explanation || []).forEach(function (t, i, all) { para(box, t, i === all.length - 1 ? "cc-name" : null); });
    var o = d.outlook || {}, tb = $("in-horizons").tBodies[0];
    tb.textContent = "";
    var hz = o.horizons || {};
    Object.keys(hz).sort(function (a, b) { return a - b; }).forEach(function (k) {
      var x = hz[k], tr = h("tr");
      var when = h("td"); when.appendChild(h("strong", null, HZ[x.days] || x.label)); when.appendChild(h("div", "cc-name", x.date));
      tr.appendChild(when);
      cell(tr, num(x.p_up * 100, 0) + "%", "num " + (x.p_up >= 0.55 ? "pos" : x.p_up <= 0.45 ? "neg" : ""));
      cell(tr, price(x.median), "num");
      var span = h("td", "num cc-name"); span.appendChild(document.createTextNode(price(x.min)));
      span.appendChild(h("br")); span.appendChild(document.createTextNode(price(x.max))); tr.appendChild(span);
      var ok = h("td"); ok.appendChild(h("span", "badge " + (x.validated ? "ok" : ""),
        x.validated ? "sí · " + num(x.hit_rate * 100, 0) + "%" : x.testable ? "no pasó" : "sin datos"));
      tr.appendChild(ok); tb.appendChild(tr);
    });
    $("in-horizons").hidden = !Object.keys(hz).length;
    fillMetrics(d);
  }
  function metric(label, value, reading, cls, help, valueCls) {
    var card = h("article", "metric");
    card.appendChild(h("span", "label", label));
    card.appendChild(h("span", "value " + (valueCls || ""), value));
    if (reading) card.appendChild(h("span", "badge " + (cls || ""), reading));
    card.appendChild(h("small", "help", help));
    $("in-metrics").appendChild(card);
  }
  function fillMetrics(d) {
    var r = d.risk || {}, s = d.stats || {}, rf = d.risk_free;
    $("in-metrics").textContent = "";
    if (r.status !== "ok") { $("in-metrics").appendChild(h("div", "empty", "No hay un año de precios para medir el riesgo.")); return; }
    $("in-risk-sub").textContent = "(último año · " + r.days + " días de bolsa" +
      (rf ? " · tasa libre de riesgo " + num(rf.pct, 2) + "%, " + rf.source : " · sin tasa libre de riesgo: Sharpe contra 0%") + ")";
    var b = r.benchmark_return_1y_pct;
    metric("Rendimiento 1 año", pct(r.return_1y_pct), b == null ? null : "S&P 500: " + pct(b),
           b == null ? "" : r.return_1y_pct > b ? "ok" : "warn", "Cambio del precio en el último año.", tone(r.return_1y_pct));
    var v = r.volatility_pct;
    metric("Volatilidad", num(v, 0) + "% al año", v >= 45 ? "alta" : v >= 25 ? "media" : "baja", v >= 45 ? "bad" : v >= 25 ? "warn" : "ok",
           "Cuánto se mueve en un año típico (desviación estándar). El S&P 500 suele andar en 15–20%.");
    var sh = r.sharpe;
    if (sh != null) metric("Ratio de Sharpe", num(sh, 2),
      sh >= 2 ? "muy bueno" : sh >= 1 ? "bueno" : sh >= 0.5 ? "aceptable" : sh >= 0 ? "casi nulo" : "negativo",
      sh >= 1 ? "ok" : sh >= 0.5 ? "gold" : sh >= 0 ? "warn" : "bad",
      "Rendimiento por encima del bono del Tesoro por cada unidad de volatilidad. Arriba de 1 es bueno.");
    if (r.sortino != null) metric("Ratio de Sortino", num(r.sortino, 2), null, null,
      "Como Sharpe, pero solo cuenta la volatilidad de las caídas: no castiga las subidas fuertes.");
    metric("Máxima caída", pct(r.max_drawdown_pct), null, null, "La peor baja de un máximo a un mínimo en el año.", "neg");
    if (r.calmar != null) metric("Ratio de Calmar", num(r.calmar, 2), r.calmar >= 1 ? "ganó más de lo que cayó" : null, "ok",
      "Rendimiento del año dividido entre su peor caída.");
    metric("VaR 95% (1 día)", "−" + num(r.var95_1d_pct, 1) + "%", "≈ " + usd(r.var95_1d_pct * 10) + " por cada $1,000", "",
           "Uno de cada 20 días pierde al menos esto (histórico del año).");
    metric("Pérdida esperada (CVaR)", "−" + num(r.cvar95_1d_pct, 1) + "%", null, null,
           "Lo que pierde en promedio en ese 5% de peores días.");
    if (r.beta != null) metric("Beta vs S&P 500", num(r.beta, 2),
      r.beta > 1.2 ? "más brusca que el mercado" : r.beta < 0.8 ? "más tranquila que el mercado" : "parecida al mercado",
      r.beta > 1.2 ? "warn" : "", "Cuánto se mueve, en promedio, cuando el S&P 500 se mueve 1% (CAPM).");
    if (r.correlation != null) metric("Correlación con S&P 500", num(r.correlation, 2),
      Math.abs(r.correlation) < 0.4 ? "diversifica" : r.correlation > 0.7 ? "va con el mercado" : null, "",
      "1 = se mueve igual que el mercado, 0 = sin relación.");
    if (r.alpha_pct != null) metric("Alfa de Jensen", pct(r.alpha_pct) + " al año", null, null,
      "Lo que ganó por encima (o por debajo) de lo que CAPM esperaba para su beta.", tone(r.alpha_pct));
    if (r.bb_pct_b != null) {
      var pb = r.bb_pct_b;
      metric("Posición en Bollinger (%B)", num(pb, 2),
        pb > 1 ? "arriba de la banda" : pb >= 0.8 ? "cerca de la banda superior" : pb < 0 ? "debajo de la banda" :
        pb <= 0.2 ? "cerca de la banda inferior" : "a media banda", pb > 1 || pb < 0 ? "warn" : "",
        "0 = banda inferior, 1 = banda superior (promedio de 20 días ± 2 desviaciones).");
      var wr = r.bb_width_rank;
      metric("Ancho de las bandas", num(r.bb_width_pct, 1) + "% del precio",
        wr <= 0.15 ? "angostas: posible movimiento fuerte" : wr >= 0.85 ? "muy anchas: mucha volatilidad" : "normales",
        wr <= 0.15 ? "gold" : wr >= 0.85 ? "warn" : "", "Bandas angostas = calma que suele anteceder un movimiento fuerte, sin decir hacia dónde.");
    }
    if (s.rsi14 != null) metric("RSI 14", num(s.rsi14, 0),
      s.rsi14 >= 70 ? "sobrecomprada" : s.rsi14 <= 30 ? "sobrevendida" : "neutral", s.rsi14 >= 70 || s.rsi14 <= 30 ? "warn" : "",
      "Momento de 0 a 100: arriba de 70 subió muy rápido, debajo de 30 bajó muy rápido.");
    if (s.trend) metric("Tendencia (50 vs 200 días)", { up: "alcista", down: "bajista", mixed: "mixta" }[s.trend],
      s.vs_sma200_pct == null ? null : pct(s.vs_sma200_pct) + " vs promedio de 200 días",
      s.trend === "up" ? "ok" : s.trend === "down" ? "bad" : "", "Precio y promedio de 50 días contra el promedio de 200 días.");
  }

  // -- news
  var TONE = { positive: ["pos", "positiva"], negative: ["neg", "negativa"], neutral: ["", "neutral"] };
  function fillNews(d) {
    var sum = $("in-news-sum"), ul = $("in-news");
    sum.textContent = ""; ul.textContent = "";
    $("in-news-src").textContent = "(" + (d.source || "Yahoo Finance") + (d.stale ? " · última lista guardada, Yahoo no respondió" : "") + ")";
    if (!d.count) { sum.appendChild(h("span", "cc-name", "Sin noticias en los últimos " + d.days + " días.")); return; }
    var t = d.tones;
    sum.appendChild(h("strong", null, d.count + (d.count === 1 ? " artículo" : " artículos") + " en " + d.days + " días"));
    if (t) {
      sum.appendChild(document.createTextNode(" · " + t.positive + " positivos, " + t.negative + " negativos, " + t.neutral +
        " neutrales · tono promedio "));
      sum.appendChild(h("span", "badge " + ({ positive: "ok", negative: "bad" }[d.average_tone] || ""), TONE[d.average_tone][1]));
      var bar = h("div", "tone-bar");
      [["positive", "pos"], ["neutral", "neu"], ["negative", "neg"]].forEach(function (p) {
        if (!t[p[0]]) return;
        var seg = h("i", p[1]); seg.style.flex = String(t[p[0]]); seg.title = t[p[0]] + " " + TONE[p[0]][1] + "s"; bar.appendChild(seg);
      });
      sum.appendChild(bar);
    }
    d.items.slice(0, 15).forEach(function (x) {
      var li = h("li");
      if (x.tone) { var dot = h("i", "tone " + (x.tone === "neutral" ? "neu" : TONE[x.tone][0])); dot.title = "tono " + TONE[x.tone][1]; li.appendChild(dot); }
      var body = h("div");
      var title = x.url ? h("a", null, x.title) : h("strong", null, x.title);
      if (x.url) { title.href = x.url; title.target = "_blank"; title.rel = "noopener noreferrer"; }
      body.appendChild(title);
      body.appendChild(h("div", "cc-name", (x.publisher || "") + " · " + ago(x.published)));
      if (x.summary) body.appendChild(h("p", "news-text", x.summary));
      li.appendChild(body); ul.appendChild(li);
    });
  }

  // Rows open the panel; buttons inside a row keep their own action.
  $("mk").tBodies[0].addEventListener("click", function (ev) {
    if (ev.target.closest("button")) return;
    var tr = ev.target.closest("tr[data-symbol]");
    if (tr) openInsight(tr.getAttribute("data-symbol"));
  });
  $("pf").tBodies[0].addEventListener("click", function (ev) {
    var tr = ev.target.closest("tr[data-symbol]");
    if (tr) { show("bolsa"); openInsight(tr.getAttribute("data-symbol")); }
  });
  function lookAt(symbol) { show("bolsa"); openInsight(symbol); }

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
  var savedSymbol = null;
  try { savedSymbol = localStorage.getItem("fb.desk.symbol"); } catch (e) { /* private mode */ }
  if (savedSymbol && tab === "bolsa") openInsight(savedSymbol);
})();
