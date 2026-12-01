/* Shared chart helpers for the full app (app.js) and the Mac desk (mac.js).
 *
 * - colors / alpha / baseOptions: the Lightweight Charts look, from the CSS theme.
 * - RANGES: the chart periods the server understands (?range=).
 * - leftLabels: price-level labels (Fibonacci, your average cost) drawn at the
 *   chart's left edge in translucent yellow, so they never cover the price axis
 *   on the right. The price lines themselves are drawn without axis labels.
 */
(function () {
  "use strict";
  var LC = window.LightweightCharts;

  function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }
  function colors() {
    return {
      panel: css("--panel"), ink: css("--ink"), muted: css("--muted"), line: css("--line"), grid: css("--grid"),
      up: css("--up"), down: css("--down"), sma50: css("--c-sma50"), sma200: css("--c-sma200"),
      bb: css("--c-bb"), fib: css("--c-fib"), rsi: css("--c-rsi"), gold: css("--gold"), label: css("--c-label")
    };
  }
  function alpha(hex, a) {
    var m = /^#?([0-9a-f]{6})$/i.exec(hex || "");
    if (!m) return hex;
    var n = parseInt(m[1], 16);
    return "rgba(" + (n >> 16 & 255) + "," + (n >> 8 & 255) + "," + (n & 255) + "," + a + ")";
  }
  function baseOptions(c, intraday) {
    return {
      autoSize: true,
      layout: {
        background: { type: LC.ColorType.Solid, color: c.panel }, textColor: c.muted, fontSize: 11,
        fontFamily: getComputedStyle(document.body).fontFamily, attributionLogo: true,
        panes: { separatorColor: c.line, separatorHoverColor: c.line, enableResize: false }
      },
      grid: { vertLines: { color: c.grid }, horzLines: { color: c.grid } },
      rightPriceScale: { borderColor: c.line },
      timeScale: { borderColor: c.line, rightOffset: 3, fixLeftEdge: true, fixRightEdge: true,
                   timeVisible: !!intraday, secondsVisible: false },
      crosshair: { mode: LC.CrosshairMode.Normal },
      // Leave the mouse wheel to the page; drag and pinch still pan and zoom.
      handleScroll: { mouseWheel: false, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
      handleScale: { mouseWheel: false, pinch: true, axisPressedMouseMove: true, axisDoubleClickReset: true }
    };
  }

  var RANGES = [
    { key: "1d", en: "1D", es: "1 día", title: "Today's session, 5-minute bars" },
    { key: "1w", en: "1W", es: "1 semana", title: "Last 5 sessions, 30-minute bars" },
    { key: "1m", en: "1M", es: "1 mes", title: "Daily bars" },
    { key: "3m", en: "3M", es: "3 meses", title: "Daily bars" },
    { key: "6m", en: "6M", es: "6 meses", title: "Daily bars" },
    { key: "1y", en: "1Y", es: "1 año", title: "Daily bars" },
    { key: "3y", en: "3Y", es: "3 años", title: "Weekly bars (daily averages and bands)" },
    { key: "5y", en: "5Y", es: "5 años", title: "Weekly bars (daily averages and bands)" }
  ];

  /* A chart time (YYYY-MM-DD, business-day object or seconds) as text.
     Intraday seconds are the exchange's wall-clock time sent as UTC (see market.py). */
  function timeText(t) {
    if (typeof t === "string") return t;
    if (t && typeof t === "object") return t.year + "-" + String(t.month).padStart(2, "0") + "-" + String(t.day).padStart(2, "0");
    if (typeof t === "number") return new Date(t * 1000).toISOString().slice(0, 16).replace("T", " ");
    return "";
  }

  /* Labels for price levels at the chart's left edge, kept in place as the chart pans,
     zooms or resizes. items: [{price, text}]. Returns {set(items), place()}. */
  function leftLabels(chart, series, box) {
    var layer = document.createElement("div");
    layer.className = "lc-left-labels";
    box.appendChild(layer);
    var items = [], queued = false;
    function place() {
      queued = false;
      if (!layer.isConnected) return;
      var panes = chart.panes ? chart.panes() : [];
      var height = panes.length && panes[0].getHeight ? panes[0].getHeight() : box.clientHeight;
      var shown = [];
      items.forEach(function (it) {
        var y = series.priceToCoordinate(it.price);
        if (y == null || y < 4 || y > height - 4) { it.el.style.display = "none"; return; }
        it.el.style.display = "";
        shown.push({ el: it.el, y: y, h: it.el.offsetHeight || 16 });
      });
      // Keep labels from piling up where two levels are close: nudge each below the previous one.
      shown.sort(function (a, b) { return a.y - b.y; });
      var floor = -Infinity;
      shown.forEach(function (s) {
        var top = Math.max(s.y - s.h / 2, floor + 1);
        s.el.style.top = top + "px";
        floor = top + s.h;
      });
    }
    function later() { if (!queued) { queued = true; requestAnimationFrame(place); } }
    chart.timeScale().subscribeVisibleLogicalRangeChange(later);
    ["mousemove", "mouseup", "wheel", "touchend", "dblclick"].forEach(function (ev) {
      box.addEventListener(ev, later, { passive: true });
    });
    if (window.ResizeObserver) {
      var ro = new ResizeObserver(function () { if (layer.isConnected) later(); else ro.disconnect(); });
      ro.observe(box);
    }
    return {
      set: function (list) {
        layer.textContent = "";
        items = list.map(function (it) {
          var el = document.createElement("span");
          el.textContent = it.text;
          if (it.strong) el.className = "strong";
          layer.appendChild(el);
          return { price: it.price, el: el };
        });
        later();
        setTimeout(place, 60);          // after autoSize and fitContent have settled
      },
      place: place
    };
  }

  /* Show the whole period again whenever the chart's box changes width (window resized, panel
     shown): otherwise the chart keeps its old visible range and the latest bars fall off the right.
     Returns the observer, so a caller that reuses the box can disconnect it. */
  function keepFit(chart, box) {
    if (!window.ResizeObserver) return null;
    var width = box.clientWidth;
    var ro = new ResizeObserver(function () {
      if (!box.isConnected) { ro.disconnect(); return; }
      if (Math.abs(box.clientWidth - width) < 2) return;
      width = box.clientWidth;
      requestAnimationFrame(function () { try { chart.timeScale().fitContent(); } catch (e) { ro.disconnect(); } });
    });
    ro.observe(box);
    return ro;
  }

  window.FBChart = { colors: colors, alpha: alpha, baseOptions: baseOptions, RANGES: RANGES,
                     timeText: timeText, leftLabels: leftLabels, keepFit: keepFit };
})();
