/* Мини-библиотека SVG-графиков без внешних зависимостей (работает офлайн). */
(function () {
  const NS = "http://www.w3.org/2000/svg";
  const W = 640;

  function el(tag, attrs, parent) {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  function niceMax(v) {
    if (v <= 0) return 1;
    const p = Math.pow(10, Math.floor(Math.log10(v)));
    const m = v / p;
    return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 5 ? 5 : 10) * p;
  }
  function short(v) {
    const a = Math.abs(v);
    if (a >= 1e9) return (v / 1e9).toLocaleString("ru-RU", { maximumFractionDigits: 1 }) + " млрд";
    if (a >= 1e6) return (v / 1e6).toLocaleString("ru-RU", { maximumFractionDigits: 1 }) + " млн";
    if (a >= 1e4) return (v / 1e3).toLocaleString("ru-RU", { maximumFractionDigits: 0 }) + " тыс";
    return v.toLocaleString("ru-RU", { maximumFractionDigits: 1 });
  }
  function legend(container, series) {
    const lg = document.createElement("div");
    lg.className = "legend";
    lg.innerHTML = series.map(s => `<span><i style="background:${s.color}"></i>${s.name}</span>`).join("");
    container.appendChild(lg);
  }

  /* opts: {labels, series:[{name,color,values,dash}], thresholds:[{value,color,label}], height, yMin, points:[{x,y,label,color}]} */
  function lineChart(container, opts) {
    container.innerHTML = "";
    const H = opts.height || 220, L = 58, R = 12, T = 12, B = 26;
    const all = opts.series.flatMap(s => s.values).concat((opts.thresholds || []).map(t => t.value)).filter(v => v != null && isFinite(v));
    let yMin = opts.yMin != null ? opts.yMin : Math.min(0, ...all);
    let yMax = niceMax(Math.max(...all, 1) * 1.05);
    if (opts.yMax != null) yMax = opts.yMax;
    const n = Math.max(2, ...opts.series.map(s => s.values.length));
    const x = i => L + (W - L - R) * (i / (n - 1));
    const y = v => T + (H - T - B) * (1 - (v - yMin) / (yMax - yMin || 1));
    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img" });
    for (let g = 0; g <= 4; g++) {
      const v = yMin + (yMax - yMin) * g / 4;
      el("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), stroke: "#e6ebef" }, svg);
      el("text", { x: L - 6, y: y(v) + 4, "text-anchor": "end" }, svg).textContent = short(v);
    }
    const labels = opts.labels || [];
    const step = Math.ceil(labels.length / 8) || 1;
    labels.forEach((lb, i) => {
      if (i % step === 0 || i === labels.length - 1)
        el("text", { x: x(i), y: H - 8, "text-anchor": "middle" }, svg).textContent = lb;
    });
    (opts.thresholds || []).forEach(t => {
      el("line", { x1: L, x2: W - R, y1: y(t.value), y2: y(t.value), stroke: t.color || "#c0392b", "stroke-dasharray": "5 4", "stroke-width": 1.5 }, svg);
      el("text", { x: W - R - 4, y: y(t.value) - 4, "text-anchor": "end", fill: t.color || "#c0392b" }, svg).textContent = t.label || "";
    });
    opts.series.forEach(s => {
      const pts = s.values.map((v, i) => v == null ? null : `${x(i)},${y(v)}`).filter(Boolean);
      if (!pts.length) return;
      el("polyline", { points: pts.join(" "), fill: "none", stroke: s.color, "stroke-width": 2.2, "stroke-dasharray": s.dash || "", "stroke-linejoin": "round" }, svg);
      if (s.values.length <= 40) s.values.forEach((v, i) => { if (v != null) el("circle", { cx: x(i), cy: y(v), r: 2.6, fill: s.color }, svg); });
    });
    (opts.points || []).forEach(p => {
      const px = L + (W - L - R) * p.xFrac;
      el("line", { x1: px, x2: px, y1: T, y2: H - B, stroke: p.color || "#14202b", "stroke-dasharray": "3 3" }, svg);
      el("circle", { cx: px, cy: y(p.y), r: 5, fill: p.color || "#14202b" }, svg);
      el("text", { x: Math.min(px + 6, W - 120), y: T + 12, fill: p.color || "#14202b" }, svg).textContent = p.label;
    });
    container.appendChild(svg);
    legend(container, opts.series.concat((opts.thresholds || []).filter(t => t.legend).map(t => ({ name: t.legend, color: t.color }))));
  }

  /* opts: {groups:[...], series:[{name,color,values}], stacked, height, format} */
  function barChart(container, opts) {
    container.innerHTML = "";
    const H = opts.height || 220, L = 58, R = 12, T = 12, B = 26;
    const G = opts.groups.length;
    const totals = opts.groups.map((_, gi) => opts.stacked
      ? opts.series.reduce((a, s) => a + Math.max(0, s.values[gi] || 0), 0)
      : Math.max(...opts.series.map(s => s.values[gi] || 0)));
    const minV = opts.stacked ? 0 : Math.min(0, ...opts.series.flatMap(s => s.values));
    const yMax = niceMax(Math.max(...totals, 1) * 1.08);
    const yMin = minV < 0 ? -niceMax(-minV * 1.08) : 0;
    const y = v => T + (H - T - B) * (1 - (v - yMin) / (yMax - yMin));
    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img" });
    for (let g = 0; g <= 4; g++) {
      const v = yMin + (yMax - yMin) * g / 4;
      el("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), stroke: v === 0 ? "#9aa7b3" : "#e6ebef" }, svg);
      el("text", { x: L - 6, y: y(v) + 4, "text-anchor": "end" }, svg).textContent = short(v);
    }
    const gw = (W - L - R) / G;
    opts.groups.forEach((gname, gi) => {
      const gx = L + gi * gw;
      el("text", { x: gx + gw / 2, y: H - 8, "text-anchor": "middle" }, svg).textContent = gname;
      if (opts.stacked) {
        let acc = 0;
        const bw = Math.min(90, gw * 0.55);
        opts.series.forEach(s => {
          const v = Math.max(0, s.values[gi] || 0);
          const r = el("rect", { x: gx + (gw - bw) / 2, y: y(acc + v), width: bw, height: Math.max(0, y(acc) - y(acc + v)), fill: s.color }, svg);
          el("title", {}, r).textContent = `${s.name}: ${short(v)}`;
          acc += v;
        });
        el("text", { x: gx + gw / 2, y: y(acc) - 4, "text-anchor": "middle", fill: "#14202b", "font-weight": 700 }, svg).textContent = short(acc);
      } else {
        const k = opts.series.length;
        const bw = Math.min(56, (gw * 0.7) / k);
        opts.series.forEach((s, si) => {
          const v = s.values[gi] || 0;
          const bx = gx + (gw - bw * k) / 2 + si * bw;
          const top = y(Math.max(0, v)), bot = y(Math.min(0, v));
          el("rect", { x: bx + 2, y: top, width: bw - 4, height: Math.max(1, bot - top), fill: s.color, rx: 2 }, svg);
          el("text", { x: bx + bw / 2, y: v >= 0 ? top - 4 : bot + 12, "text-anchor": "middle", fill: "#14202b" }, svg).textContent = short(v);
        });
      }
    });
    container.appendChild(svg);
    legend(container, opts.series);
  }

  window.Charts = { lineChart, barChart, short };
})();
