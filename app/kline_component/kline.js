(function () {
  "use strict";

  var LWC = window.LightweightCharts;
  var MIN_HEIGHT = 400;
  var MAX_HEIGHT = 960;
  var DEFAULT_BARS = { D: 120, W: 104, M: 120, Y: 40 };
  var RANGES = [["半年", 6], ["1 年", 12], ["3 年", 36], ["全部", 0]];
  var RIGHT_PAD = 3;
  var LEVEL_LABEL = 52, PRICE_AXIS = 70;
  var HIDDEN_KEY = "tape-kline-hidden";
  var CLEAR = "rgba(0,0,0,0)";
  var KINDS = {
    run: { name: "回测买卖点", glyph: "▲", size: 10 },
    signal: { name: "信号", glyph: "◆", size: 11 },
    own: { name: "你的买卖", glyph: "■", size: 17 }
  };
  var ORDER = ["run", "signal", "own"];
  var MARK_GAP = 5;

  function el(id) { return document.getElementById(id); }
  var box = { root: el("kline"), ohlc: el("ohlc"), ranges: el("ranges"), legend: el("legend"),
              stage: el("stage"), chart: el("chart"), tip: el("tip"), latest: el("latest"), note: el("note") };

  var chart = null, candles = null, volume = null;
  var lineSeries = [], levelSeries = [], markLayer = null, heldLayer = null;
  var data = null, drawn = "", look = null, heading = "", reserve = 0, flip = [];
  var hovered = null, sentHeight = 0, touched = false;
  var hidden = readHidden();

  function readHidden() {
    try { return new Set(JSON.parse(window.sessionStorage.getItem(HIDDEN_KEY) || "[]")); }
    catch (e) { return new Set(); }
  }
  function toggle(name) {
    if (hidden.has(name)) { hidden.delete(name); } else { hidden.add(name); }
    try { window.sessionStorage.setItem(HIDDEN_KEY, JSON.stringify(Array.from(hidden))); } catch (e) { /* 存不了就只管这一次 */ }
    applyHidden();
    drawLegend();
  }

  function price(x) { return x == null ? "—" : x.toFixed(2); }
  function percent(x) { return x == null ? "—" : (x > 0 ? "+" : "") + (x * 100).toFixed(2) + "%"; }
  function hands(shares) {
    if (shares == null) { return "—"; }
    var n = shares / 100;
    return n >= 1e4 ? (n / 1e4).toFixed(2) + " 万手" : Math.round(n) + " 手";
  }
  function axisHands(shares) {
    var n = shares / 100;
    return n >= 1e4 ? Number((n / 1e4).toFixed(1)) + " 万手" : Math.round(n) + " 手";
  }
  function money(x) {
    if (x == null) { return "—"; }
    return x >= 1e8 ? (x / 1e8).toFixed(2) + " 亿" : (x / 1e4).toFixed(0) + " 万";
  }
  function tone(x) { return x > 0 ? "up" : x < 0 ? "down" : ""; }
  function add(parent, tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) { node.className = cls; }
    if (text != null) { node.textContent = text; }
    parent.appendChild(node);
    return node;
  }
  function fade(hex, alpha) {
    var n = parseInt(hex.slice(1), 16);
    return "rgba(" + (n >> 16) + "," + ((n >> 8) & 255) + "," + (n & 255) + "," + alpha + ")";
  }

  // 库里没有菱形、三角和方块带字的标记，所以自己画。
  function Marks() {
    var self = this;
    this.items = [];
    this.views = [{
      zOrder: function () { return "top"; },
      renderer: function () {
        return { draw: function (target) {
          target.useMediaCoordinateSpace(function (scope) { self.draw(scope.context, scope.mediaSize.width); });
        } };
      }
    }];
  }
  Marks.prototype.attached = function (p) { this.scale = p.chart.timeScale(); this.series = p.series; this.redraw = p.requestUpdate; };
  Marks.prototype.paneViews = function () { return this.views; };
  Marks.prototype.set = function (marks) {
    var stacks = {};
    this.items = marks.filter(function (m) { return !hidden.has(KINDS[m.kind].name); })
      .sort(function (a, b) { return ORDER.indexOf(a.kind) - ORDER.indexOf(b.kind); })
      .map(function (m) {
        var slot = m.i + m.side, size = KINDS[m.kind].size;
        var center = (stacks[slot] || 0) + MARK_GAP + size / 2;
        stacks[slot] = center + size / 2;
        return { i: m.i, buy: m.side === "buy", kind: m.kind, center: center, reach: stacks[slot] + 3 };
      });
    if (this.redraw) { this.redraw(); }
  };
  Marks.prototype.autoscaleInfo = function (from, to) {
    var low = Infinity, high = -Infinity, below = 0, above = 0;
    this.items.forEach(function (m) {
      if (m.i < from || m.i > to) { return; }
      var y = m.buy ? data.l[m.i] : data.h[m.i];
      low = Math.min(low, y);
      high = Math.max(high, y);
      if (m.buy) { below = Math.max(below, m.reach); } else { above = Math.max(above, m.reach); }
    });
    return low === Infinity ? null
      : { priceRange: { minValue: low, maxValue: high }, margins: { above: above, below: below } };
  };
  Marks.prototype.draw = function (ctx, width) {
    var self = this;
    this.items.forEach(function (m) {
      var x = self.scale.logicalToCoordinate(m.i);
      var y = self.series.priceToCoordinate(m.buy ? data.l[m.i] : data.h[m.i]);
      if (x === null || y === null || x < -20 || x > width + 20) { return; }
      y += m.buy ? m.center : -m.center;
      var r = KINDS[m.kind].size / 2;
      ctx.fillStyle = m.buy ? look.up : look.down;
      ctx.strokeStyle = look.bg;
      ctx.lineWidth = 1;
      ctx.beginPath();
      if (m.kind === "own") {
        ctx.rect(x - r, y - r, 2 * r, 2 * r);
      } else if (m.kind === "signal") {
        ctx.moveTo(x, y - r); ctx.lineTo(x + r, y); ctx.lineTo(x, y + r); ctx.lineTo(x - r, y); ctx.closePath();
      } else {
        var tip = m.buy ? -r : r;
        ctx.moveTo(x, y + tip); ctx.lineTo(x + r, y - tip); ctx.lineTo(x - r, y - tip); ctx.closePath();
      }
      ctx.fill();
      ctx.stroke();
      if (m.kind === "own") {
        ctx.fillStyle = look.bg;
        ctx.font = '600 11px "PingFang SC", sans-serif';
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(m.buy ? "买" : "卖", x, y + 0.5);
      }
    });
  };

  function Held() {
    var self = this;
    this.spans = [];
    this.views = [{
      zOrder: function () { return "bottom"; },
      renderer: function () {
        return { draw: function (target) {
          target.useMediaCoordinateSpace(function (scope) { self.draw(scope.context, scope.mediaSize); });
        } };
      }
    }];
  }
  Held.prototype.attached = function (p) { this.scale = p.chart.timeScale(); this.redraw = p.requestUpdate; };
  Held.prototype.paneViews = function () { return this.views; };
  Held.prototype.set = function (spans) {
    this.spans = spans;
    if (this.redraw) { this.redraw(); }
  };
  Held.prototype.draw = function (ctx, size) {
    var half = this.scale.options().barSpacing / 2, scale = this.scale;
    ctx.fillStyle = fade(look.accent, 0.1);
    this.spans.forEach(function (span) {
      var left = scale.logicalToCoordinate(span[0]) - half, right = scale.logicalToCoordinate(span[1]) + half;
      if (right < 0 || left > size.width) { return; }
      left = Math.max(0, left);
      ctx.fillRect(left, 0, Math.min(size.width, right) - left, size.height);
    });
  };

  function dress(theme) {
    look = theme;
    var vars = { text: look.text, muted: look.muted, line: look.line, up: look.up, down: look.down,
                 accent: look.accent, surface: look.surface, mono: look.font };
    Object.keys(vars).forEach(function (k) { document.documentElement.style.setProperty("--" + k, vars[k]); });
  }

  function build() {
    var cross = { color: look.muted, width: 1, style: LWC.LineStyle.Dashed, labelBackgroundColor: look.line };
    chart = LWC.createChart(box.chart, {
      autoSize: true,
      layout: { background: { type: "solid", color: look.bg }, textColor: look.muted, fontSize: 11,
                fontFamily: look.font, attributionLogo: true,
                panes: { separatorColor: look.line, separatorHoverColor: look.line } },
      grid: { vertLines: { color: look.grid }, horzLines: { color: look.grid } },
      crosshair: { mode: LWC.CrosshairMode.Normal, vertLine: cross, horzLine: cross },
      rightPriceScale: { borderColor: look.line, scaleMargins: { top: 0.05, bottom: 0.05 }, entireTextOnly: true },
      timeScale: { borderColor: look.line, minBarSpacing: 0.05, maxBarSpacing: 40 },
      localization: { locale: "zh-CN", dateFormat: "yyyy-MM-dd" },
      handleScroll: { vertTouchDrag: false },
      // 价格轴不让手动缩放：一拖就不再自动贴合，之后换哪只票 K 线都是一条线。
      handleScale: { axisPressedMouseMove: { time: true, price: false } }
    });
    candles = chart.addSeries(LWC.CandlestickSeries, {
      upColor: look.up, downColor: look.down, wickUpColor: look.up, wickDownColor: look.down,
      borderVisible: false, priceLineVisible: false
    });
    volume = chart.addSeries(LWC.HistogramSeries, {
      priceLineVisible: false, lastValueVisible: false,
      priceFormat: { type: "custom", minMove: 1, formatter: axisHands }
    }, 1);
    volume.priceScale().applyOptions({ scaleMargins: { top: 0.12, bottom: 0 }, entireTextOnly: true });
    chart.panes()[0].setStretchFactor(4);
    chart.panes()[1].setStretchFactor(1);
    markLayer = new Marks();
    heldLayer = new Held();
    candles.attachPrimitive(heldLayer);
    candles.attachPrimitive(markLayer);
    chart.subscribeCrosshairMove(onMove);
    chart.subscribeDblClick(function () { touched = false; frame(DEFAULT_BARS[data.freq]); });
    chart.timeScale().subscribeVisibleLogicalRangeChange(onRange);
    box.latest.addEventListener("click", function () { data.around = null; frame(shownBars()); });
    ["wheel", "pointerdown"].forEach(function (type) {
      box.chart.addEventListener(type, function () { touched = true; }, { capture: true, passive: true });
    });
    // 点过图之后键盘焦点会留在图里，页面上「← →」这些快捷键就收不到了。
    window.addEventListener("pointerup", function () { window.setTimeout(function () { window.parent.focus(); }, 0); });
  }

  function setBars() {
    candles.setData(data.t.map(function (t, i) {
      return { time: t, open: data.o[i], high: data.h[i], low: data.l[i], close: data.c[i] };
    }));
    var up = fade(look.up, 0.55), down = fade(look.down, 0.55);
    volume.setData(data.t.map(function (t, i) {
      return { time: t, value: data.v[i] || 0, color: data.c[i] >= data.o[i] ? up : down };
    }));
  }

  function setLines() {
    while (lineSeries.length > data.lines.length) { chart.removeSeries(lineSeries.pop()); }
    data.lines.forEach(function (line, k) {
      if (!lineSeries[k]) {
        lineSeries[k] = chart.addSeries(LWC.LineSeries, {
          priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false
        });
      }
      lineSeries[k].applyOptions({
        color: line.color, lineWidth: line.width, visible: !hidden.has(line.name),
        lineType: line.step ? LWC.LineType.WithSteps : LWC.LineType.Simple
      });
      // 线断开的地方，库会直接连过去：一段的最后一个点设成透明，后面那段连线就看不见了。
      // 台阶线的竖线跟着新点的颜色走，所以下一段开头之前还要垫一个同样高的透明点。
      var points = [];
      line.v.forEach(function (v, i) {
        var next = i + 1 < line.v.length ? line.v[i + 1] : undefined;
        if (v !== null) {
          points.push(next === null ? { time: data.t[i], value: v, color: CLEAR } : { time: data.t[i], value: v });
        } else if (line.step && points.length && next != null) {
          points.push({ time: data.t[i], value: next, color: CLEAR });
        }
      });
      lineSeries[k].setData(points);
    });
  }

  function setLevels() {
    levelSeries.forEach(function (series) { chart.removeSeries(series); });
    levelSeries = data.levels.map(function (level) {
      var series = chart.addSeries(LWC.LineSeries, {
        color: level.color, title: level.name, lineWidth: 1, lineStyle: LWC.LineStyle.LargeDashed,
        priceLineVisible: false, lastValueVisible: true, crosshairMarkerVisible: false,
        // 价位离得远时不许撑开价格轴，K 线会被压成一条线。
        autoscaleInfoProvider: function () { return null; }
      });
      series.setData(data.t.slice(level.from).map(function (t) { return { time: t, value: level.price }; }));
      return series;
    });
  }

  function applyHidden() {
    data.lines.forEach(function (line, k) { lineSeries[k].applyOptions({ visible: !hidden.has(line.name) }); });
    markLayer.set(data.marks);
    heldLayer.set(hidden.has("held") ? [] : data.held);
  }

  // 「成本」「止损」的标签画在最右边，要给它们留出地方，不然正好盖住最近几根 K 线。
  function labelShare() {
    return data.levels.length ? Math.min(0.3, LEVEL_LABEL / Math.max(1, box.chart.clientWidth - PRICE_AXIS)) : 0;
  }
  function shownBars() {
    var r = chart.timeScale().getVisibleLogicalRange();
    if (!r) { return DEFAULT_BARS[data.freq]; }
    var total = r.to - r.from;
    return Math.max(10, total - Math.max(RIGHT_PAD, total * labelShare()));
  }
  function frame(bars) {
    var n = data.t.length;
    bars = Math.min(bars, n);
    var total = Math.max(bars + RIGHT_PAD, bars / (1 - labelShare())), end = n - 1 + total - bars;
    var to = data.around === null ? end : Math.min(end, Math.max(total, data.around + total / 2));
    chart.timeScale().setVisibleLogicalRange({ from: to - total, to: to });
  }

  function barsBack(months) {
    var n = data.t.length;
    if (!months) { return n; }
    var d = new Date(data.t[n - 1] + "T00:00:00Z");
    d.setUTCMonth(d.getUTCMonth() - months);
    var cut = d.toISOString().slice(0, 10), i = n;
    while (i > 0 && data.t[i - 1] >= cut) { i -= 1; }
    return n - i;
  }

  function drawRanges() {
    box.ranges.textContent = "";
    RANGES.forEach(function (range) {
      var bars = barsBack(range[1]);
      if (range[1] && (bars < 20 || bars >= data.t.length)) { return; }
      var button = add(box.ranges, "button", "", range[0]);
      button.type = "button";
      button.dataset.bars = bars;
      button.addEventListener("click", function () { touched = true; data.around = null; frame(bars); });
    });
    onRange();
  }

  function onRange() {
    if (!data) { return; }
    var r = chart.timeScale().getVisibleLogicalRange(), n = data.t.length;
    if (!r) { return; }
    var atEnd = r.to >= n - 1;
    box.latest.hidden = atEnd;
    Array.from(box.ranges.children).forEach(function (button) {
      var bars = Number(button.dataset.bars);
      button.className = atEnd && Math.abs(Math.min(shownBars(), n) - bars) < 1.5 ? "on" : "";
    });
  }

  function drawOhlc() {
    var i = hovered === null ? data.t.length - 1 : hovered;
    box.ohlc.textContent = "";
    if (heading) { add(box.ohlc, "span", "", heading); }
    add(box.ohlc, "span", "", data.t[i]);
    // extra 的几项和图例里的数，图窄的时候不写（见 index.html），不然字会把图挤没。
    [["开", price(data.o[i]), "", "extra"], ["高", price(data.h[i]), "", "extra"], ["低", price(data.l[i]), "", "extra"],
     ["收", price(data.c[i])], ["涨跌", percent(data.p[i]), tone(data.p[i])],
     ["量", hands(data.v[i])], ["额", money(data.a[i]), "", "extra"]
    ].forEach(function (part) {
      var span = add(box.ohlc, "span", part[3]);
      add(span, "i", "", part[0]);
      add(span, "b", part[2] || "", part[1]).style.fontWeight = 400;
    });
  }

  function chip(key, title, swatch, value) {
    var button = add(box.legend, "button", hidden.has(key) ? "off" : "");
    button.type = "button";
    button.title = hidden.has(key) ? "点一下显示" : "点一下隐藏";
    button.appendChild(swatch);
    add(button, "span", "", title);
    if (value != null) { add(button, "b", "", value); }
    button.addEventListener("click", function () { toggle(key); });
  }
  function drawLegend() {
    var i = hovered === null ? data.t.length - 1 : hovered, swatch;
    box.legend.textContent = "";
    data.lines.forEach(function (line) {
      swatch = document.createElement("i");
      swatch.className = "swatch";
      swatch.style.borderColor = line.color;
      swatch.style.borderTopWidth = line.width + 1 + "px";
      chip(line.name, line.name, swatch, price(line.v[i]));
    });
    if (data.state) {
      swatch = document.createElement("i");
      swatch.className = "swatch block";
      swatch.style.background = fade(look.accent, 0.35);
      chip("held", data.state, swatch);
    }
    ORDER.forEach(function (kind) {
      if (!data.marks.some(function (m) { return m.kind === kind; })) { return; }
      swatch = document.createElement("i");
      swatch.className = "glyph up";
      swatch.style.fontStyle = "normal";
      swatch.textContent = KINDS[kind].glyph;
      chip(KINDS[kind].name, KINDS[kind].name, swatch);
    });
  }

  function onMove(param) {
    var i = param.point && param.logical != null ? Math.round(param.logical) : null;
    hovered = i !== null && i >= 0 && i < data.t.length ? i : null;
    drawOhlc();
    drawLegend();
    drawTip(param.point);
  }
  function drawTip(point) {
    var here = hovered === null ? [] : data.marks.filter(function (m) {
      return m.i === hovered && !hidden.has(KINDS[m.kind].name);
    });
    box.tip.hidden = !here.length || !point;
    if (box.tip.hidden) { return; }
    box.tip.textContent = "";
    here.forEach(function (m) {
      var title = { run: "回测", signal: "信号", own: "你" }[m.kind] + (m.side === "buy" ? "买入" : "卖出");
      m.text.forEach(function (text) {
        var row = add(box.tip, "div");
        add(row, "i", m.side === "buy" ? "up" : "down", title).style.color = m.side === "buy" ? look.up : look.down;
        row.appendChild(document.createTextNode(text));
      });
    });
    var w = box.tip.offsetWidth, stage = box.stage.clientWidth;
    var left = point.x + 16 + w > stage - 70 ? point.x - 16 - w : point.x + 16;
    box.tip.style.left = Math.max(4, left) + "px";
    box.tip.style.top = Math.max(4, Math.min(point.y - 10, box.stage.clientHeight - box.tip.offsetHeight - 8)) + "px";
  }

  function send(type, more) {
    window.parent.postMessage(Object.assign({ isStreamlitMessage: true, type: type }, more || {}), "*");
  }
  function available() {
    try {
      var iframe = window.frameElement;
      if (!iframe) { return window.innerHeight - 16; }
      var main = iframe.closest('[data-testid="stMain"]');
      var top = iframe.getBoundingClientRect().top + (main ? main.scrollTop : window.parent.pageYOffset);
      return window.parent.innerHeight - top - reserve;
    } catch (e) {
      return 560;
    }
  }
  function fit() {
    if (box.root.hidden) { return; }
    var height = Math.max(MIN_HEIGHT, Math.min(MAX_HEIGHT, Math.floor(available())));
    if (height === sentHeight) { return; }
    sentHeight = height;
    box.root.style.height = height + "px";
    send("streamlit:setFrameHeight", { height: height });
  }
  function fail(message) {
    box.root.hidden = true;
    box.note.textContent = message;
    sentHeight = 0;
    send("streamlit:setFrameHeight", { height: 60 });
  }

  // 用鼠标切过策略、周期之后，焦点还停在那排按钮上，← → 会被它拿去，翻不了页。
  function freeArrowKeys() {
    try {
      var active = window.parent.document.activeElement;
      if (active.closest('[data-testid="stButtonGroup"]') && !active.matches(":focus-visible")) { active.blur(); }
    } catch (e) { /* 拿不到外层页面就算了 */ }
  }

  // 点过清单之后焦点在表格里，← → 会被它拿去挪格子，要在它之前接过来，交给翻页的按钮。
  function flipFromTable(event) {
    var at = { ArrowLeft: 0, ArrowRight: 1 }[event.key];
    if (at === undefined || !flip[at] || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) { return; }
    if (event.target.tagName === "INPUT" || !event.target.closest('[data-testid="stDataFrame"]')) { return; }
    var button = window.parent.document.querySelector(".st-key-" + flip[at] + " button");
    if (!button) { return; }
    event.preventDefault();
    event.stopPropagation();
    button.click();
  }

  function render(args) {
    dress(args.theme);
    flip = args.flip || [];
    if (!LWC) { fail("画图的脚本没有载入，刷新一下页面。"); return; }
    if (!args.spec || !args.spec.t.length) { fail("没有可以画的行情。"); return; }
    reserve = args.reserve || 0;
    var text = JSON.stringify(args.spec);
    if (text !== drawn) {
      box.root.hidden = false;
      box.note.textContent = "";
      fit();
      if (!chart) { build(); }
      var before = data, range = chart.timeScale().getVisibleLogicalRange();
      var bars = before && touched ? shownBars() : null;
      drawn = text;
      data = args.spec;
      hovered = null;
      box.tip.hidden = true;
      setBars();
      setLines();
      setLevels();
      applyHidden();
      if (before && before.id === data.id && range) {
        chart.timeScale().setVisibleLogicalRange(range);
      } else {
        // 换一只票时沿用刚才放大到的根数，换周期就回到默认。
        if (!before || before.freq !== data.freq) { touched = false; bars = null; }
        frame(bars || DEFAULT_BARS[data.freq]);
      }
      drawRanges();
      drawOhlc();
      drawLegend();
    }
    fit();
  }

  // 存成单独一个网页打开时，没有外层页面。
  if (window.KLINE_ARGS) {
    heading = document.title = window.KLINE_ARGS.title;
    document.body.style.background = window.KLINE_ARGS.theme.bg;
    document.body.style.padding = "8px";
    window.addEventListener("resize", fit);
    render(window.KLINE_ARGS);
    return;
  }
  window.addEventListener("message", function (event) {
    var message = event.data || {};
    if (message.type === "streamlit:render") { render(message.args || {}); freeArrowKeys(); }
  });
  try {
    window.parent.addEventListener("resize", fit);
    window.parent.document.addEventListener("keydown", flipFromTable, true);
    window.addEventListener("pagehide", function () {
      window.parent.removeEventListener("resize", fit);
      window.parent.document.removeEventListener("keydown", flipFromTable, true);
    });
    var block = window.frameElement.closest('[data-testid="stMainBlockContainer"]');
    if (block) { new window.parent.ResizeObserver(fit).observe(block); }
  } catch (e) { /* 拿不到外层页面时，用固定高度 */ }
  if (document.fonts) {
    document.fonts.load('11px "IBM Plex Mono"').then(function (faces) {
      if (faces.length && chart) { chart.applyOptions({ layout: { fontFamily: look.font } }); }
    }).catch(function () { /* 没有字体文件就用系统等宽字 */ });
  }
  send("streamlit:componentReady", { apiVersion: 1 });
})();
