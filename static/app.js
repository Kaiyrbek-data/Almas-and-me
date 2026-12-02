/* QazTwin Lite — клиент. Все расчёты делает сервер (детерминированный движок), здесь только отображение. */
const S = { user: null, enterprises: [], eid: null, ent: null, analysis: null, tab: "dashboard",
            sim: null, simParams: {}, liveTimer: null, ai: null, liveNode: "node_2_vibropress", authMode: "login" };

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (n, d = 0) => n == null || !isFinite(n) ? "—" : Number(n).toLocaleString("ru-RU", { minimumFractionDigits: 0, maximumFractionDigits: d });
const money = (n, d = 0) => n == null ? "—" : `${fmt(n, d)} ₸`;
const pct = (f, d = 1) => f == null ? "—" : `${fmt(f * 100, d)}%`;
const plural = (n, one, few, many) => {
  const a = Math.abs(n) % 100, b = a % 10;
  return a > 10 && a < 20 ? many : b === 1 ? one : b >= 2 && b <= 4 ? few : many;
};
const localTime = ts => { const d = new Date(ts); return isNaN(d) ? String(ts || "").slice(11, 19) : d.toLocaleTimeString("ru-RU"); };
const SEV = { critical: "Критично", high: "Высокий", medium: "Средний", info: "Инфо", warning: "Внимание", ok: "Норма" };
const KIND_RU = { mixer: "Смешивание", press: "Формовка", steam_chamber: "Тепловая обработка", packaging: "Упаковка", generic: "Участок" };

function toast(msg, kind = "") {
  const d = document.createElement("div");
  d.className = kind; d.textContent = msg;
  $("#toast").appendChild(d);
  setTimeout(() => d.remove(), kind === "err" ? 7000 : 3500);
}

async function api(path, opts = {}) {
  const o = { credentials: "same-origin", ...opts };
  if (o.json !== undefined) {
    o.body = JSON.stringify(o.json);
    o.headers = { "Content-Type": "application/json" };
    delete o.json;
  }
  const sep = path.includes("?") ? "&" : "?";
  const url = S.eid && path.startsWith("/api/") && !path.startsWith("/api/enterprises") ? `${path}${sep}eid=${S.eid}` : path;
  const r = await fetch(url, o);
  let data = null;
  try { data = await r.json(); } catch { /* пусто */ }
  if (!r.ok) {
    const msg = (data && (data.error || (Array.isArray(data.detail) ? data.detail.map(x => x.msg).join("; ") : data.detail))) || `Ошибка ${r.status}`;
    if (r.status === 401) showLogin();
    throw new Error(msg);
  }
  return data;
}

/* ============================== вход ============================== */
function showLogin() {
  stopLive();
  $("#app").classList.add("hidden");
  $("#login-screen").classList.remove("hidden");
}

function setAuthMode(mode) {
  S.authMode = mode;
  $("#tab-login").classList.toggle("primary", mode === "login");
  $("#tab-register").classList.toggle("primary", mode === "register");
  $("#reg-name").classList.toggle("hidden", mode !== "register");
  $("#reg-industry").classList.toggle("hidden", mode !== "register");
  $("#auth-submit").textContent = mode === "login" ? "Войти" : "Создать кабинет";
  const pw = $("#auth-form [name=password]");
  if (pw) pw.autocomplete = mode === "login" ? "current-password" : "new-password";
}

async function onAuth(e) {
  e.preventDefault();
  const f = new FormData(e.target);
  try {
    if (S.authMode === "login") {
      await api("/api/login", { method: "POST", json: { email: f.get("email"), password: f.get("password") } });
    } else {
      const r = await api("/api/register", { method: "POST", json: { email: f.get("email"), password: f.get("password") } });
      const c = await api("/api/enterprises", { method: "POST", json: { name: f.get("ent_name") || "Моё предприятие", industry: f.get("industry") } });
      S.eid = c.id;
      S.tab = "chain";
      toast("Кабинет создан. Заполните профиль и цепочку — или загрузите журнал во вкладке «Данные».", "ok");
    }
    await boot();
  } catch (err) { toast(err.message, "err"); }
}

async function demoLogin() {
  const b = $("#btn-demo");
  b.disabled = true; b.innerHTML = '<span class="spinner"></span> Загружаем дата-пак…';
  try { await api("/api/demo-login", { method: "POST" }); S.eid = null; S.tab = "dashboard"; await boot(); }
  catch (err) { toast(err.message, "err"); }
  finally { b.disabled = false; b.textContent = "Войти в демо: ТОО «АстанаБетонПром» (эталонный кейс)"; }
}

async function boot() {
  const me = await api("/api/me");
  S.ai = me.ai;
  if (!me.user) return showLogin();
  S.user = me.user;
  S.enterprises = me.enterprises || [];
  $("#login-screen").classList.add("hidden");
  $("#app").classList.remove("hidden");
  $("#user-email").textContent = me.user.email;
  const ai = $("#ai-badge");
  ai.className = "badge " + (me.ai.enabled ? "ai-on" : "ai-off");
  ai.textContent = me.ai.enabled ? `ИИ: Claude (${me.ai.model})` : "ИИ: офлайн-режим";
  ai.title = me.ai.mode;
  if (!S.enterprises.length) { renderNewEnterprise(); return; }
  if (!S.eid || !S.enterprises.some(e => e.id === S.eid)) S.eid = S.enterprises[0].id;
  fillEntSelect();
  await loadEnterprise();
}

function fillEntSelect() {
  $("#ent-select").innerHTML = S.enterprises.map(e => `<option value="${e.id}" ${e.id === S.eid ? "selected" : ""}>${esc(e.name)}</option>`).join("");
}

async function loadEnterprise() {
  const r = await api("/api/enterprise");
  S.ent = r.enterprise;
  S.templates = r.templates;
  S.industries = r.industries;
  S.sim = null; S.simParams = {}; S.dirty = false;
  try {
    await refreshAnalysis();
    setTab(S.tab);
  } catch (err) {
    S.analysis = null;
    setTab("chain");
    toast(err.message, "err");
  }
}

async function refreshAnalysis() {
  S.analysis = await api("/api/analysis");
}

function setTab(tab) {
  if (tab === "new") { stopLive(); return renderNewEnterprise(); }
  if (!S.analysis && !["data", "chain"].includes(tab)) tab = "chain";
  if (S.tab === "chain" && tab !== "chain" && S.dirty && !confirm("В профиле есть несохранённые изменения. Уйти без сохранения?")) {
    $$("#tabs button").forEach(b => b.classList.toggle("active", b.dataset.tab === "chain"));
    return;
  }
  S.dirty = false;
  S.tab = tab;
  try { history.replaceState(null, "", "#" + tab); } catch { /* file:// */ }
  $$("#tabs button").forEach(b => b.classList.toggle("active", b.dataset.tab === tab));
  $$(".view").forEach(v => v.classList.add("hidden"));
  const v = $(`#view-${tab}`);
  v.classList.remove("hidden");
  stopLive();
  ({ dashboard: renderDashboard, chain: renderChain, data: renderData, whatif: renderWhatIf, live: renderLive, new: renderNewEnterprise }[tab] || renderDashboard)();
}

function renderNewEnterprise() {
  $("#login-screen").classList.add("hidden");
  $("#app").classList.remove("hidden");
  $$(".view").forEach(v => v.classList.add("hidden"));
  const v = $("#view-chain");
  v.classList.remove("hidden");
  v.innerHTML = `
    <div class="panel" style="max-width:720px">
      <h2>Новое предприятие</h2>
      <p class="muted">Создайте двойник с нуля по шаблону отрасли или загрузите эталонный кейс организаторов.</p>
      <div class="form-grid">
        <label class="field">Название<input id="ne-name" value="Моё предприятие"></label>
        <label class="field">Отрасль<select id="ne-ind">
          <option value="concrete_jbi">Производство ЖБИ и тротуарной плитки</option>
          <option value="metal_fabrication">Цех металлоконструкций</option>
          <option value="flour_mill">Мельничный комплекс</option></select></label>
      </div>
      <div class="row" style="margin-top:12px">
        <button class="btn primary" id="ne-create">Создать по шаблону</button>
        <button class="btn" id="ne-pack">Загрузить эталон «АстанаБетонПром»</button>
        ${S.enterprises.length ? '<button class="btn ghost" id="ne-cancel">Отмена</button>' : ""}
      </div>
    </div>`;
  $("#ne-create").onclick = async () => {
    try {
      const r = await api("/api/enterprises", { method: "POST", json: { name: $("#ne-name").value, industry: $("#ne-ind").value } });
      S.enterprises = r.enterprises; S.eid = r.id; fillEntSelect(); S.tab = "chain"; await loadEnterprise();
    } catch (e) { toast(e.message, "err"); }
  };
  $("#ne-pack").onclick = async () => {
    try {
      const r = await api("/api/enterprises", { method: "POST", json: { from_datapack: true } });
      S.enterprises = r.enterprises; S.eid = r.id; fillEntSelect(); S.tab = "dashboard"; await loadEnterprise();
    } catch (e) { toast(e.message, "err"); }
  };
  const c = $("#ne-cancel");
  if (c) c.onclick = () => setTab("dashboard");
}

/* ============================== цепочка (визуальная схема) ============================== */
function chainHTML(nodes, opts = {}) {
  const live = opts.live || {};
  const parts = [`<div class="cnode endpoint"><div class="c-name">Сырьё</div><div class="c-meta">${S.ent.industry === "flour_mill" ? "зерно" : S.ent.industry === "metal_fabrication" ? "металлопрокат" : "цемент, песок, отсев"}</div></div>`];
  nodes.forEach(n => {
    const lv = live[n.id];
    const status = lv ? lv.status : n.status;
    const load = n.load_pct;
    const isAvail = (n.load_basis || "").startsWith("доступность");
    const barCls = load == null ? "" : isAvail ? (load < 80 ? "hot" : load < 90 ? "warm" : "") : load >= 90 ? "hot" : load >= 75 ? "warm" : "";
    const isBn = S.analysis && S.analysis.bottleneck === n.id;
    parts.push(`<div class="arrow">→</div>
      <div class="cnode ${status} ${lv && lv.status === "critical" ? "pulse" : ""}" data-node="${esc(n.id)}">
        <div class="c-name">${esc(n.name)}</div>
        <div class="c-meta">${esc(KIND_RU[n.kind] || "")}${n.power_kw ? ` · ${fmt(n.power_kw)} кВт` : ""}</div>
        ${load != null ? `<div class="bar ${barCls}"><i style="width:${Math.min(100, load)}%"></i></div>
          <div class="c-meta" title="${esc(n.load_basis || "")}">${isAvail ? "Доступность" : "Загрузка"} ${fmt(load, 0)}%</div>` : `<div class="c-meta" style="margin-top:6px">загрузка: нет данных</div>`}
        <div class="c-tags">
          <span class="badge ${n.mode === "live" || (opts.modes && opts.modes[n.id] === "live") ? "live" : "manual"}">${n.mode === "live" || (opts.modes && opts.modes[n.id] === "live") ? "Live Stream" : "Manual"}</span>
          ${status !== "ok" ? `<span class="badge ${status}">${SEV[status]}</span>` : ""}
          ${isBn ? '<span class="badge info">узкое место</span>' : ""}
        </div>
        ${lv && lv.metrics ? `<div class="c-meta" style="margin-top:4px">${[
            lv.metrics.temperature_c != null ? `${fmt(lv.metrics.temperature_c, 1)} °C` : "",
            lv.metrics.vibration_mm_s != null ? `${fmt(lv.metrics.vibration_mm_s, 2)} мм/с` : "",
            lv.metrics.throughput_per_hour != null ? `${fmt(lv.metrics.throughput_per_hour, 1)}/ч` : "",
            lv.metrics.ppe_violations ? `СИЗ: ${fmt(lv.metrics.ppe_violations)}` : ""].filter(Boolean).join(" · ")}</div>` : ""}
      </div>`);
  });
  parts.push(`<div class="arrow">→</div><div class="cnode endpoint"><div class="c-name">Склад / отгрузка</div><div class="c-meta">готовая продукция</div></div>`);
  return `<div class="chain">${parts.join("")}</div>`;
}

/* ============================== подсказка «Проверка за 5 минут» ============================== */
const GUIDE_KEY = "qt_guide_hidden";
const guideHidden = () => { try { return localStorage.getItem(GUIDE_KEY) === "1"; } catch { return false; } };
const setGuideHidden = v => { try { v ? localStorage.setItem(GUIDE_KEY, "1") : localStorage.removeItem(GUIDE_KEY); } catch { /* приватный режим */ } };
const emulatorCmd = () => `python tools/iot_emulator.py --url ${location.origin.replace("//localhost", "//127.0.0.1")}/webhook --interval 2`;

function guideHTML(a) {
  if (guideHidden() || a.aux_mode) return "";
  return `<div class="panel guide no-print">
    <div class="guide-row"><b>Проверка за 5 минут:</b>
      <span class="step"><i>1</i><button class="btn small" data-go="findings">Потери в ₸</button></span>
      <span class="step"><i>2</i><button class="btn small" data-go="doc:passport_press">Паспорт станка</button><button class="btn small" data-go="doc:bill">Счёт за свет</button></span>
      <span class="step"><i>3</i><button class="btn small" data-go="sim">«Что если?»</button></span>
      <span class="step"><i>4</i><button class="btn small" data-go="live:sensor">Датчик</button><button class="btn small" data-go="live:camera">Камера</button></span>
      <span class="step"><i>5</i><button class="btn small" data-go="copy" title="${esc(emulatorCmd())}">Команда эмулятора</button></span>
      <button class="btn ghost small" id="guide-hide" title="Скрыть подсказку">✕</button>
    </div></div>`;
}

function wireGuide() {
  const hide = $("#guide-hide");
  if (hide) hide.onclick = () => { setGuideHidden(true); $(".guide")?.remove(); toast("Подсказку можно вернуть кнопкой «Как проверить?» вверху.", "ok"); };
  $$("[data-go]").forEach(b => b.onclick = async () => {
    const [what, arg] = b.dataset.go.split(":");
    if (what === "findings") return $("#findings-panel")?.scrollIntoView({ behavior: "smooth", block: "start" });
    if (what === "doc") { setTab("data"); return parseSample(arg); }
    if (what === "docs") return setTab("data");
    if (what === "sim") { S.simParams = { night_cycles: 1, idle_hours: 0, defect_pct: 2 }; return setTab("whatif"); }
    if (what === "live") { setTab("live"); return $(arg === "camera" ? "#live-cam" : "#live-start")?.click(); }
    if (what === "expert") { const d = $("#expert"); if (d) { d.open = true; d.scrollIntoView({ behavior: "smooth", block: "start" }); } return; }
    if (what === "copy") {
      try { await navigator.clipboard.writeText(emulatorCmd()); toast("Команда эмулятора скопирована — вставьте во второй терминал.", "ok"); }
      catch { toast(emulatorCmd()); }
    }
  });
}

/* ============================== дашборд ============================== */
const KPI_HINTS = [
  ["Потери", "Сумма проблем в ₸ за месяц по строгим формулам (как лист 5 дата-пака). Риск аварии — отдельно, в итог не входит."],
  ["Эффективность", "OEE = доступность × темп × качество. Темп — факт к паспортной мощности пресса, качество — доля годной продукции."],
  ["Брак", "Брак ÷ фактический выпуск по сменному журналу. Норма — из профиля или benchmarks_kz.json."],
  ["Энергия", "Все кВт·ч за месяц (журнал + паспорта × график) ÷ выпуск. Ориентир — benchmarks_kz.json."],
  ["Себестоимость", "(Сырьё + электроэнергия по тарифным зонам + ФОТ + косвенные) ÷ выпуск."],
  ["До ТО", "Накопленные моточасы из журнала и интервал ТО из паспорта. Дата ТО — по графику смен после конца журнала."],
  ["Прибыль", "Выручка от годной продукции минус все затраты за месяц."],
  ["Маржа", "Прибыль ÷ выручка."],
  ["Точка безубыточности", "Постоянные затраты ÷ (цена × (1 − брак) − переменные затраты на единицу)."],
  ["Выпуск в месяц", "Меньшее из объёма заказа и мощности линии с учётом смен, простоев и камеры пропаривания."],
  ["Электроэнергия", "Стоимость ЭЭ по дневной и ночной зонам с учётом расписания циклов пропарки."],
];

function kpi(label, value, sub = "", cls = "") {
  const hint = (KPI_HINTS.find(([prefix]) => label.startsWith(prefix)) || [])[1];
  return `<div class="kpi ${cls}"${hint ? ` title="${esc(hint)}"` : ""}><div class="k-label">${label}${hint ? ' <span class="hint" aria-hidden="true">ⓘ</span>' : ""}</div>
    <div class="k-value">${value}</div><div class="k-sub">${sub}</div></div>`;
}

/* крупные суммы — коротко: 12,2 млн ₸, 284 тыс ₸ */
const moneyShort = n => n == null || !isFinite(n) ? "—"
  : Math.abs(n) >= 1e6 ? `${fmt(n / 1e6, Math.abs(n) >= 1e7 ? 1 : 2)} млн ₸`
  : Math.abs(n) >= 1e4 ? `${fmt(n / 1e3, 0)} тыс ₸` : money(n);
const ddmm = iso => iso ? iso.slice(8, 10) + "." + iso.slice(5, 7) : "";

function heroHTML(a) {
  const k = a.kpis, inTotal = a.findings.filter(f => f.in_total);
  const urgent = a.findings.find(f => f.id === "wear") || a.findings.find(f => f.severity === "critical") || a.findings[0];
  const ref = (a.reference_check || []).find(r => r.id === "total");
  const lossSub = a.total_loss
    ? `${inTotal.length} ${plural(inTotal.length, "проблема", "проблемы", "проблем")} — все исправимы`
    : (k.needs_prices ? "введите тариф и цены в профиле — посчитаем в ₸" : "существенных потерь нет");
  let urgentHTML = "";
  if (a.wear && urgent && urgent.id === "wear") {
    urgentHTML = `<div class="h-label">Срочно</div><div class="h-value">ТО вибропресса</div>
      <div class="h-sub">осталось ${fmt(a.wear.remaining_hours)} моточасов${a.wear.free_days && a.wear.free_days.length ? ` · сделать в выходные ${ddmm(a.wear.free_days[0])}–${ddmm(a.wear.free_days[a.wear.free_days.length - 1])}` : ""}</div>`;
  } else if (urgent) {
    urgentHTML = `<div class="h-label">Главная проблема</div><div class="h-value h-small">${esc(urgent.title)}</div>`;
  }
  return `<div class="hero-panel">
    <div class="hero-cell accent"><div class="h-label">Теряете каждый месяц</div>
      <div class="h-value">${a.total_loss ? money(a.total_loss) : "—"}</div><div class="h-sub">${lossSub}</div></div>
    ${urgentHTML ? `<div class="hero-cell warn">${urgentHTML}</div>` : ""}
    ${a.plan_effect ? `<div class="hero-cell good"><div class="h-label">Если выполнить план</div>
      <div class="h-value">+${moneyShort(a.plan_effect.annual_kzt)} в год</div>
      <div class="h-sub">и без риска аварии на ${moneyShort(a.plan_effect.one_off_kzt)}</div></div>` : ""}
    <div class="hero-actions no-print">
      ${ref ? `<span class="badge ${ref.ok ? "ok" : "critical"}" title="Сверка с листом 5 дата-пака, допуск ±5%">${ref.ok ? "✓ совпадает с эталоном жюри" : "✗ расхождение с эталоном"}</span>` : ""}
      <button class="btn small" data-go="docs">Загрузить свои документы</button>
      ${!a.aux_mode ? '<button class="btn small" data-go="sim">Проверить план в «Что если?»</button>' : ""}
      <button class="btn small" id="btn-print">Отчёт PDF</button>
      <button class="btn ghost small" data-go="expert">Подробная аналитика ↓</button>
    </div></div>`;
}

function renderDashboard() {
  const a = S.analysis, v = $("#view-dashboard");
  if (!a) { v.innerHTML = '<div class="panel">Нет данных.</div>'; return; }
  const k = a.kpis, u = esc(a.enterprise.unit || "ед.");
  const totalIn = a.findings.filter(f => f.in_total);
  let kpis = "";
  if (!a.aux_mode) {
    const oeeCls = k.oee != null && k.oee_target != null ? (k.oee >= k.oee_target ? "delta-good" : "delta-bad") : "";
    kpis = [
      kpi("Эффективность линии (OEE)", pct(k.oee), `<span class="${oeeCls}">цель ${pct(k.oee_target, 0)}</span> · неделя ${pct(k.oee_last_week)}`),
      kpi("Брак", pct(k.defect_rate_last5 ?? k.defect_rate, 0), `<span class="${k.defect_rate_last5 > k.defect_norm * 1.5 ? "delta-bad" : ""}">последние дни</span> · норма ${pct(k.defect_norm, 0)}`),
      kpi(`Энергия на 1 ${u}`, `${fmt(k.kwh_per_unit, 2)} кВт·ч`, `ориентир ${fmt(k.kwh_per_unit_benchmark, 2)}`),
      kpi(`Себестоимость 1 ${u}`, money(k.cost_per_unit), `план ${money(k.planned_cost_per_unit)}`),
      a.wear ? kpi("До ТО вибропресса", `${fmt(a.wear.remaining_hours)} мч`, `<span class="delta-bad">${fmt(a.wear.motohours)} из ${fmt(a.wear.interval)}</span>`) : "",
    ].join("");
  } else {
    kpis = [
      kpi(`Энергия на 1 т`, `${fmt(k.kwh_per_unit, 1)} кВт·ч`, `ориентир ${fmt(k.kwh_per_unit_benchmark)}`),
      k.yield_pct != null ? kpi("Выход муки", `${fmt(k.yield_pct, 1)}%`, `норма ${fmt(k.yield_norm_pct)}%`) : kpi("Выпуск", `${fmt(k.output_t, 1)} т`, "по последнему участку"),
      kpi("Дней в журнале", fmt(a.period.days), a.enterprise.industry_name || ""),
    ].join("");
  }
  const refRows = (a.reference_check || []).map(r => `<tr><td>${esc(r.label)}</td><td class="r num">${money(r.reference, 1)}</td>
      <td class="r num">${money(r.ours, 1)}</td><td class="r num ${r.ok ? "delta-good" : "delta-bad"}">${r.deviation_pct == null ? "—" : fmt(Math.abs(r.deviation_pct) < 0.005 ? 0 : r.deviation_pct, 2) + "%"} ${r.ok ? "✓" : "✗"}</td></tr>`).join("");
  const ue = a.unit_economics;
  const benchVal = (x, unit) => x == null ? "—" : unit === "%" ? `${fmt(x, 1)}%` : unit === "₸" ? money(x) : unit === "мч" ? `${fmt(x)} мч` : fmt(x, 2);
  const benchRows = (a.benchmark_table || []).map(b => `<tr><td>${esc(b.label)}</td><td class="r num">${benchVal(b.ours, b.unit)}</td>
      <td class="r num">${benchVal(b.benchmark, b.unit)}</td><td><span class="badge ${esc(b.status)}">${SEV[b.status] || esc(b.status)}</span></td>
      <td class="small muted">${esc(b.comment)}</td></tr>`).join("");
  const anomalies = a.anomalies || [];
  const effect = a.plan_effect;
  v.innerHTML = `${guideHTML(a)}
    <div class="print-only small muted">Отчёт цифрового двойника QazTwin Lite · ${new Date().toLocaleDateString("ru-RU")}</div>
    <div class="panel">
      <div class="panel-head"><h2>${esc(a.enterprise.name)}</h2>
        <span class="muted small">${a.period.from ? `журнал ${ddmm(a.period.from)}–${ddmm(a.period.to)}, ${a.period.shifts} смен` : esc(a.enterprise.industry_name || "")}</span></div>
      ${heroHTML(a)}
    </div>
    <div class="panel"><div class="panel-head"><h2>Производство</h2><span class="small muted">красный узел — проблема, «узкое место» ограничивает выпуск</span></div>
      ${chainHTML(a.nodes)}</div>
    <div class="kpis">${kpis}</div>
    <div class="grid g2">
      <div class="panel" id="findings-panel">
        <div class="panel-head"><h2>Что сделать</h2><span class="small muted">по порядку важности · расчёт без ИИ</span></div>
        ${a.findings.length ? a.findings.map((f, i) => findingHTML(f, i, a.plan[i])).join("") : '<p class="muted">Существенных проблем не найдено.</p>'}
        ${totalIn.length ? `<div class="total-line"><span>Итого можно вернуть в месяц</span><span class="v num">${money(a.total_loss)}</span></div>` : ""}
      </div>
      <div>
        <div class="panel" id="advice-panel">
          <div class="panel-head"><h2>Совет ИИ</h2><span id="advice-src" class="badge ai-off">…</span></div>
          <div id="advice-body"><span class="spinner"></span> Готовим рекомендации…</div>
        </div>
        ${effect ? `<div class="panel effect"><div class="panel-head"><h2>Было → станет после плана</h2></div>
          <table class="small">${effect.rows.map(r => {
            const f = x => r.unit === "₸" ? moneyShort(x) : r.unit === "%" ? `${fmt(x, 1)}%` : fmt(x, 2);
            const good = r.lower_is_better ? r.after < r.before : r.after > r.before;
            return `<tr><td>${esc(r.label)}</td><td class="r num">${f(r.before)}</td><td class="r">→</td><td class="r num ${good ? "delta-good" : ""}"><b>${f(r.after)}</b></td></tr>`;
          }).join("")}</table></div>` : ""}
      </div>
    </div>
    <details class="panel expert" id="expert">
      <summary><b>Подробная аналитика для специалиста</b> <span class="small muted">сверка с эталоном, ориентиры РК, аномалии, юнит-экономика, энергия по узлам</span></summary>
      ${refRows ? `<h3>Сверка с эталоном (лист 5 дата-пака, допуск ±5%)</h3>
        <table><tr><th>Статья</th><th class="r">Эталон</th><th class="r">Двойник</th><th class="r">Отклонение</th></tr>${refRows}</table>` : ""}
      ${!a.aux_mode ? `<div class="grid g2" style="margin-top:12px">
        <div><h3>Сравнение с отраслевыми ориентирами</h3>
          ${benchRows ? `<table><tr><th>Показатель</th><th class="r">Двойник</th><th class="r">Ориентир</th><th>Статус</th><th>Комментарий</th></tr>${benchRows}</table>`
                      : '<p class="muted">Для этой отрасли ориентиры не заданы.</p>'}</div>
        <div><h3>Детектор аномалий журнала</h3>
          ${anomalies.length ? anomalies.map(x => `<div class="finding ${x.severity === "warning" ? "high" : esc(x.severity)}">
              <div class="f-head"><div><span class="badge ${esc(x.severity)}">${SEV[x.severity] || esc(x.severity)}</span> <span class="f-title">${esc(x.title)}</span></div></div>
              <div>${esc(x.text)}</div><div class="small muted" style="margin-top:4px">Метод: ${esc(x.method)}</div></div>`).join("")
            : '<p class="muted">Аномалий в журнале не найдено: показатели смен стабильны.</p>'}</div>
      </div>` : ""}
      ${ue ? `<div class="grid g2" style="margin-top:12px">
        <div><h3>Юнит-экономика за месяц</h3>
          <table>
            <tr><td>Выпуск (факт) / годная продукция</td><td class="r num">${fmt(ue.fact)} / ${fmt(ue.good)} ${u}</td></tr>
            <tr><td>Выручка (годная × ${money(ue.price)})</td><td class="r num">${money(ue.revenue)}</td></tr>
            <tr><td>Сырьё и материалы</td><td class="r num">${money(ue.raw)}</td></tr>
            <tr><td>Электроэнергия (по тарифным зонам)</td><td class="r num">${money(ue.energy)}</td></tr>
            <tr><td>ФОТ</td><td class="r num">${money(ue.payroll)}</td></tr>
            <tr><td>Косвенные (из плановой себестоимости ${money(ue.planned_cost_per_unit)}/${u})</td><td class="r num">${money(ue.indirect)}</td></tr>
            <tr><th>Себестоимость 1 ${u} / 1 ${u} годной</th><th class="r num">${money(ue.cost_per_unit)} / ${money(ue.cost_per_good_unit)}</th></tr>
            <tr><th>Прибыль / маржа</th><th class="r num">${money(ue.profit)} / ${fmt(ue.margin_pct, 1)}%</th></tr>
            <tr><td>Точка безубыточности</td><td class="r num">${fmt(ue.break_even_units)} ${u}/мес</td></tr>
          </table></div>
        <div><h3>Энергия по узлам, ₸ в месяц</h3><div id="energy-chart" class="chart"></div>
          <table class="small">${ue.energy_by_node.map(e => `<tr><td>${esc(e.node)}</td><td class="r num">${fmt(e.kwh)} кВт·ч</td><td class="r num">${money(e.cost)}</td><td class="muted">${esc(e.source)}</td></tr>`).join("")}</table>
        </div>
      </div>` : ""}
    </details>`;
  const drawEnergy = () => {
    if (!ue || $("#energy-chart").childElementCount) return;
    Charts.barChart($("#energy-chart"), { groups: ue.energy_by_node.map(e => e.node.length > 26 ? e.node.slice(0, 24) + "…" : e.node), height: 200,
      series: [{ name: "₸ в месяц", color: "#0f6e8c", values: ue.energy_by_node.map(e => e.cost) }] });
  };
  const ex = $("#expert");
  if (ex) ex.addEventListener("toggle", () => { if (ex.open) drawEnergy(); });
  window.onbeforeprint = () => { if (ex) { ex.open = true; drawEnergy(); } };
  const pb = $("#btn-print"); if (pb) pb.onclick = () => { if (ex) { ex.open = true; drawEnergy(); } window.print(); };
  wireGuide();
  loadAdvice();
}

const WHEN_CLS = { "сегодня": "critical", "на этой неделе": "high" };

function findingHTML(f, i, p) {
  const when = p && p.when;
  const money_ = f.loss_kzt == null ? "" : `<div class="f-loss num">${money(f.loss_kzt)}
    <div class="small muted">${f.in_total === false ? "разовый риск" : "в месяц"}</div></div>`;
  const how = [f.formula ? `<div class="f-formula">${esc(f.formula)}</div>` : "",
               f.period ? `<div class="small muted">Период: ${esc(f.period)}</div>` : "",
               f.details ? `<div class="small">${esc(f.details)}</div>` : ""].join("");
  return `<div class="finding ${f.severity}">
    <div class="f-head"><div class="f-main"><span class="f-num">${i + 1}</span>
      <div><div class="f-title">${esc(f.title)}</div>
        <div class="f-action">→ ${esc(f.action)}</div>
        ${when ? `<span class="badge ${WHEN_CLS[when] || "medium"}">${esc(when)}</span>` : ""}</div></div>
      ${money_}</div>
    ${how ? `<details class="f-how"><summary>Как посчитано</summary>${how}</details>` : ""}</div>`;
}

async function loadAdvice() {
  try {
    const adv = await api("/api/advice");
    const src = $("#advice-src");
    if (!src) return;
    src.className = "badge " + (adv.source === "claude" ? "ai-on" : "ai-off");
    src.textContent = adv.source === "claude" ? `Claude · ${adv.model}` : "шаблоны (без ключа API)";
    const recs = adv.recommendations || [];
    const item = r => `<div class="advice-item"><div class="row" style="justify-content:space-between"><b>${esc(r.title)}</b>
        <span class="num">${r.effect_kzt == null ? "" : moneyShort(r.effect_kzt)}</span></div><div class="small">${esc(r.text)}</div></div>`;
    $("#advice-body").innerHTML = `<div class="advice-summary">${esc(adv.summary)}</div>
      ${recs.length ? `<details class="advice-more"><summary>Все рекомендации (${recs.length})</summary>${recs.map(item).join("")}
        <div class="small muted" style="margin-top:6px">${esc(adv.checked || adv.note || "")}</div></details>` : ""}`;
  } catch (e) { const b = $("#advice-body"); if (b) b.textContent = e.message; }
}

/* ============================== профиль и цепочка ============================== */
const NODE_FIELDS = [
  ["power_kw", "Мощность, кВт"], ["capacity_per_hour", "Производительность, ед./ч"], ["motohours", "Моточасы (накоп.)"],
  ["maintenance_interval", "Интервал ТО, мч"], ["cycles_per_day", "Циклов в сутки"], ["cycle_hours", "Длительность цикла, ч"],
  ["cycle_kwh", "кВт·ч за цикл"], ["idle_hours_per_day", "Холостой ход, ч/сут"],
];
const TH_FIELDS = [["max_temp_c", "Порог t°, °C"], ["max_vib_mm_s", "Порог вибрации, мм/с"], ["min_throughput", "Мин. темп, ед./ч"]];

function renderChain() {
  const e = S.ent, v = $("#view-chain");
  const num = (sec, key, label, step = "any") => `<label class="field">${label}<input data-sec="${sec}" data-key="${key}" type="number" step="${step}" value="${e[sec]?.[key] ?? ""}"></label>`;
  v.innerHTML = `
    <div class="panel">
      <div class="panel-head"><h2>Профиль предприятия</h2><span class="small muted">ручной ввод без оборудования — 15 минут</span></div>
      <fieldset><legend>Общее</legend><div class="form-grid">
        <label class="field">Название<input id="p-name" value="${esc(e.name)}"></label>
        <label class="field">Отрасль<select id="p-industry">${Object.entries(S.industries).map(([k, n]) => `<option value="${k}" ${k === e.industry ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></label>
        <label class="field">Единица продукции<input id="p-unit" value="${esc(e.product_unit || "")}"></label>
      </div></fieldset>
      <fieldset><legend>Режим работы и тарифы</legend><div class="form-grid">
        ${num("schedule", "shifts", "Смен в сутки (1–3)", 1)}${num("schedule", "shift_hours", "Длительность смены, ч")}
        ${num("schedule", "first_shift_start", "Начало 1-й смены, ч")}${num("schedule", "days_per_month", "Рабочих дней в месяце", 1)}
        ${num("tariffs", "day", "Дневной тариф, ₸/кВт·ч")}${num("tariffs", "night", "Ночной тариф, ₸/кВт·ч")}
        ${num("tariffs", "day_start", "Дневная зона с, ч", 1)}${num("tariffs", "day_end", "Дневная зона до, ч", 1)}
      </div></fieldset>
      <fieldset><legend>Экономика</legend><div class="form-grid">
        ${num("economics", "nominal_output_per_day", "Номинальный выпуск, ед./сут")}${num("economics", "price_per_unit", "Отпускная цена, ₸/ед.")}
        ${num("economics", "raw_cost_per_unit", "Сырьё на 1 ед., ₸")}${num("economics", "payroll_month", "ФОТ с налогами, ₸/мес")}
        ${num("economics", "headcount", "Персонал, чел.", 1)}${num("economics", "planned_cost_per_unit", "Плановая себестоимость, ₸/ед.")}
        ${num("economics", "defect_norm", "Норма брака (доля, 0,02 = 2%)")}${num("economics", "unplanned_repair_cost", "Внеплановый ремонт, ₸")}
      </div></fieldset>
    </div>
    <div class="panel">
      <div class="panel-head"><h2>Конструктор производственной цепочки</h2>
        <div class="row"><button class="btn" id="add-node">+ Добавить этап</button></div></div>
      <p class="small muted">Сырьё → этапы → склад. Порядок этапов = порядок на схеме. Пороги аварии используются в Pro-режиме.</p>
      <div id="nodes-edit"></div>
    </div>
    <div class="row" style="position:sticky;bottom:10px"><button class="btn primary big" id="save-ent">Сохранить и пересчитать двойник</button>
      <span class="small muted">Ошибки ввода подсвечиваются сообщением — данные не сохранятся, пока их не исправить.</span></div>`;
  S.editNodes = JSON.parse(JSON.stringify(e.nodes));
  S.dirty = false;
  v.oninput = () => { S.dirty = true; };
  drawNodeEditor();
  $("#add-node").onclick = () => {
    S.dirty = true;
    S.editNodes.push({ id: "", name: `Этап ${S.editNodes.length + 1}`, kind: "generic", power_kw: 0, mode: "manual", thresholds: {} });
    drawNodeEditor();
  };
  $("#save-ent").onclick = saveEnterprise;
}

function drawNodeEditor() {
  const box = $("#nodes-edit");
  box.innerHTML = S.editNodes.map((n, i) => `
    <fieldset data-i="${i}"><legend>${i + 1}. ${esc(n.name)} <span class="small muted">${esc(n.id || "новый")}</span></legend>
      <div class="form-grid">
        <label class="field">Название<input data-f="name" value="${esc(n.name)}"></label>
        <label class="field">Тип<select data-f="kind">${Object.entries(KIND_RU).map(([k, l]) => `<option value="${k}" ${k === n.kind ? "selected" : ""}>${l}</option>`).join("")}</select></label>
        ${NODE_FIELDS.map(([k, l]) => `<label class="field">${l}<input type="number" step="any" data-f="${k}" value="${n[k] ?? ""}"></label>`).join("")}
        ${TH_FIELDS.map(([k, l]) => `<label class="field">${l}<input type="number" step="any" data-th="${k}" value="${n.thresholds?.[k] ?? ""}"></label>`).join("")}
      </div>
      <div class="row" style="margin-top:8px">
        <button class="btn" data-act="up" ${i === 0 ? "disabled" : ""}>↑</button>
        <button class="btn" data-act="down" ${i === S.editNodes.length - 1 ? "disabled" : ""}>↓</button>
        <button class="btn danger" data-act="del">Удалить этап</button>
        ${n.id ? `<button class="btn" data-act="mode" title="Pro-режим: узел получает данные с датчика через POST /webhook">${n.mode === "live" ? "Перевести в Manual" : "Перевести в Live Stream"}</button>
          <span class="badge ${n.mode === "live" ? "live" : "manual"}">${n.mode === "live" ? "Live Stream" : "Manual Input"}</span>` : '<span class="small muted">Live Stream — после сохранения</span>'}
        ${n.passport?.model ? `<span class="badge info">паспорт: ${esc(n.passport.model)}</span>` : ""}
      </div>
    </fieldset>`).join("");
  $$("fieldset[data-i]", box).forEach(fs => {
    const i = +fs.dataset.i;
    $$("[data-f]", fs).forEach(inp => inp.onchange = () => {
      const k = inp.dataset.f;
      S.editNodes[i][k] = inp.type === "number" ? (inp.value === "" ? null : inp.value) : inp.value;
    });
    $$("[data-th]", fs).forEach(inp => inp.onchange = () => {
      S.editNodes[i].thresholds = S.editNodes[i].thresholds || {};
      S.editNodes[i].thresholds[inp.dataset.th] = inp.value === "" ? null : inp.value;
    });
    $$("[data-act]", fs).forEach(b => b.onclick = async () => {
      const act = b.dataset.act, arr = S.editNodes;
      if (act === "mode") {
        const n = arr[i], mode = n.mode === "live" ? "manual" : "live";
        try {
          await api("/api/node-mode", { method: "POST", json: { node_id: n.id, mode } });
          n.mode = mode;
          const saved = S.ent.nodes.find(x => x.id === n.id); if (saved) saved.mode = mode;
          toast(mode === "live" ? `«${n.name}» в режиме Live Stream: ждёт телеметрию на POST /webhook, node_id = ${n.id}.`
                                : `«${n.name}» снова в режиме Manual Input.`, "ok");
          drawNodeEditor();
        } catch (e) { toast(e.message, "err"); }
        return;
      }
      if (act === "del") {
        if (arr.length <= 1) return toast("В цепочке должен остаться хотя бы один этап.", "err");
        if (!confirm(`Удалить этап «${arr[i].name}»? Изменение вступит в силу после «Сохранить».`)) return;
        arr.splice(i, 1);
      }
      S.dirty = true;
      if (act === "up") [arr[i - 1], arr[i]] = [arr[i], arr[i - 1]];
      if (act === "down") [arr[i + 1], arr[i]] = [arr[i], arr[i + 1]];
      drawNodeEditor();
    });
  });
}

async function saveEnterprise() {
  const e = S.ent;
  const auxOnly = ["metal_fabrication", "flour_mill"].includes($("#p-industry").value)
    && Object.keys(e.aux || {}).length && !e.journal?.length;
  for (const input of $$('[data-sec="schedule"], [data-sec="tariffs"]')) {
    input.required = !(auxOnly && ["day", "night"].includes(input.dataset.key));
    if (!input.reportValidity()) return;
  }
  const body = { name: $("#p-name").value, industry: $("#p-industry").value, product_unit: $("#p-unit").value,
                 schedule: { ...e.schedule }, tariffs: { ...e.tariffs }, economics: { ...e.economics }, nodes: S.editNodes };
  $$("[data-sec]").forEach(inp => { body[inp.dataset.sec][inp.dataset.key] = inp.value === "" ? null : inp.value; });
  try {
    const r = await api("/api/enterprise", { method: "PUT", json: body });
    S.ent = r.enterprise; S.dirty = false;
    const me = await api("/api/me"); S.enterprises = me.enterprises; fillEntSelect();
    await refreshAnalysis();
    toast("Сохранено. Двойник пересчитан.", "ok");
    setTab("dashboard");
  } catch (err) { toast(err.message, "err"); }
}

/* ============================== данные и документы ============================== */
function renderData() {
  const e = S.ent, v = $("#view-data");
  const j = e.journal || [];
  const aux = e.aux || {};
  v.innerHTML = `
    <div class="panel docs-intro">
      <h2>Какие документы принимает двойник</h2>
      <div class="doc-types">
        <div class="doc-type"><span class="doc-ico">📊</span><div><b>Сменный журнал</b><div class="small muted">Excel или CSV: выпуск, брак, энергия, моточасы</div></div></div>
        <div class="doc-type"><span class="doc-ico">📄</span><div><b>Техпаспорт станка</b><div class="small muted">PDF или скан: мощность, ТО, пороги аварии</div></div></div>
        <div class="doc-type"><span class="doc-ico">🧾</span><div><b>Счёт за электроэнергию</b><div class="small muted">PDF или скан: тарифы день/ночь, кВт·ч, сумма</div></div></div>
      </div>
      <p class="small muted">Ничего настраивать не нужно — что внутри файла, двойник поймёт сам. Нет файлов под рукой — нажмите кнопку-пример.</p>
    </div>
    <div class="grid g2">
      <div class="panel">
        <h2>1. Сменный журнал (Excel / CSV)</h2>
        <p class="small muted">Весь дата-пак или любой отдельный лист.</p>
        <div class="drop" id="drop-xlsx"><b>Перетащите файл сюда</b> или <button type="button" class="btn" data-pick="file-xlsx">Выбрать .xlsx / .csv</button><input type="file" accept=".xlsx,.csv" id="file-xlsx" hidden></div>
        <div class="samples"><span class="small muted">Нет файла под рукой?</span>
          <button type="button" class="btn small" data-sample-import="datapack">Загрузить дата-пак организаторов</button>
          <a class="small" href="/samples/datapack" download>скачать .xlsx</a></div>
        <div id="import-result" style="margin-top:10px"></div>
        <h3 style="margin-top:14px">Уже загружено</h3>
        ${(e.sources || []).length ? `<table class="small">${e.sources.slice(-6).reverse().map(s => `<tr><td>${esc(s.file)}</td><td>${s.sheets.map(x => esc(x.title)).join(", ")}</td></tr>`).join("")}</table>` : '<p class="muted small">Пока ничего — заполните профиль вручную или загрузите файл.</p>'}
        ${(aux.metal || aux.mill) && e.industry === "concrete_jbi" ? `<div style="margin-top:12px" class="panel">
          <b>В файле найдены шаблоны других отраслей</b>
          <p class="small muted">Откройте их как отдельные предприятия — проверка универсальности импорта.</p>
          <div class="row">${aux.metal ? `<button class="btn" data-aux="metal_fabrication">Открыть: ${esc(aux.metal.name || "металлоцех")}</button>` : ""}
          ${aux.mill ? `<button class="btn" data-aux="flour_mill">Открыть: ${esc(aux.mill.name || "мельница")}</button>` : ""}</div></div>` : ""}
      </div>
      <div class="panel">
        <h2>2. Паспорт станка или счёт за свет (PDF)</h2>
        <p class="small muted">Паспорт → параметры станка. Счёт → тарифы и сверка с двойником.
          ${S.ai.enabled ? "PDF и сканы читает Claude." : "Сканы без текста читает Claude — нужен ANTHROPIC_API_KEY."}</p>
        <div class="drop" id="drop-pdf"><b>Перетащите PDF</b> или <button type="button" class="btn" data-pick="file-pdf">Выбрать PDF</button><input type="file" accept=".pdf" id="file-pdf" hidden></div>
        <div class="samples"><span class="small muted">Попробуйте на примере:</span>
          <button type="button" class="btn small" data-sample-doc="passport_press">Паспорт вибропресса</button>
          <button type="button" class="btn small" data-sample-doc="passport_steam">Паспорт камеры</button>
          <button type="button" class="btn small" data-sample-doc="bill">Счёт за ЭЭ</button>
          <span class="small muted">скачать: <a href="/samples/passport_press" download>VP-120</a> · <a href="/samples/passport_steam" download>КП-60</a> · <a href="/samples/bill" download>счёт</a></span></div>
        <div id="passport-result" style="margin-top:10px"></div>
      </div>
    </div>
    ${j.length ? `<div class="panel">
      <div class="panel-head"><h2>Сменный журнал</h2><span class="small muted">${j.length} смен · ${j[0].date} — ${j[j.length - 1].date}</span></div>
      <div class="grid g2"><div><h3>Доля брака по сменам, %</h3><div id="defect-chart" class="chart"></div></div>
      <div><h3>Моточасы вибропресса</h3><div id="moto-chart" class="chart"></div></div></div>
      <div style="max-height:320px;overflow:auto;margin-top:10px"><table class="small">
        <tr><th>Дата</th><th>Смена</th><th class="r">План</th><th class="r">Факт</th><th class="r">Брак</th><th class="r">Доля</th><th class="r">ЭЭ осн.</th><th class="r">ЭЭ пропарка</th><th class="r">Прогрев, ч</th><th class="r">Моточасы</th><th>Замечания</th></tr>
        ${j.map(r => `<tr><td>${r.date}</td><td>${esc(r.shift)}</td><td class="r">${fmt(r.plan)}</td><td class="r">${fmt(r.fact)}</td><td class="r">${fmt(r.defect, 1)}</td>
          <td class="r ${r.defect / r.fact > 0.03 ? "delta-bad" : ""}">${pct(r.fact ? r.defect / r.fact : null)}</td><td class="r">${fmt(r.kwh_main)}</td><td class="r">${fmt(r.kwh_steam)}</td>
          <td class="r">${fmt(r.idle_hours, 2)}</td><td class="r">${fmt(r.motohours)}</td><td>${esc(r.note || "")}</td></tr>`).join("")}
      </table></div></div>` : ""}
    ${aux.metal && e.industry === "metal_fabrication" ? auxTable(aux.metal.rows, ["date", "area", "equipment", "power_kw", "work_hours", "idle_hours", "output_t", "waste_kg", "reason"]) : ""}
    ${aux.mill && e.industry === "flour_mill" ? auxTable(aux.mill.rows, ["date", "line", "grain_t", "flour_top_t", "flour_first_t", "bran_t", "kwh"]) : ""}`;
  wireDrop("drop-xlsx", "file-xlsx", uploadData);
  wireDrop("drop-pdf", "file-pdf", uploadPassport);
  $$("[data-sample-doc]").forEach(b => b.onclick = () => parseSample(b.dataset.sampleDoc));
  $$("[data-sample-import]").forEach(b => b.onclick = () => importSample(b.dataset.sampleImport));
  $$("[data-aux]").forEach(b => b.onclick = async () => {
    try {
      const r = await api("/api/enterprises", { method: "POST", json: { industry: b.dataset.aux, copy_aux_from: S.eid } });
      S.enterprises = r.enterprises; S.eid = r.id; fillEntSelect(); S.tab = "dashboard"; await loadEnterprise();
      toast("Создано отдельное предприятие из шаблона. Введите тариф и цены в профиле, чтобы считать потери в ₸.", "ok");
    } catch (err) { toast(err.message, "err"); }
  });
  if (j.length) {
    Charts.lineChart($("#defect-chart"), { labels: j.map(r => r.date.slice(5)), height: 200, yMin: 0,
      series: [{ name: "брак, %", color: "#c0392b", values: j.map(r => r.fact ? r.defect / r.fact * 100 : null) }],
      thresholds: [{ value: (e.economics.defect_norm || 0.02) * 100, color: "#2e8b57", label: "норма", legend: "норма РК" }] });
    const press = e.nodes.find(n => n.kind === "press");
    Charts.lineChart($("#moto-chart"), { labels: j.map(r => r.date.slice(5)), height: 200, yMin: 0,
      series: [{ name: "моточасы", color: "#0f6e8c", values: j.map(r => r.motohours) }],
      thresholds: press?.maintenance_interval ? [{ value: press.maintenance_interval, color: "#c0392b", label: `ТО ${press.maintenance_interval} мч`, legend: "интервал ТО" },
        { value: press.maintenance_interval - 100, color: "#b7791f", label: "зона износа", legend: "последние 100 мч" }] : [] });
  }
}

function auxTable(rows, cols) {
  return `<div class="panel"><h2>Журнал</h2><table class="small"><tr>${cols.map(c => `<th>${c}</th>`).join("")}</tr>
    ${rows.map(r => `<tr>${cols.map(c => `<td>${esc(typeof r[c] === "number" ? fmt(r[c], 2) : r[c] ?? "")}</td>`).join("")}</tr>`).join("")}</table></div>`;
}

function wireDrop(dropId, inputId, handler) {
  const d = $("#" + dropId), inp = $("#" + inputId);
  inp.onchange = () => { if (inp.files[0]) handler(inp.files[0]); inp.value = ""; };
  $$(`[data-pick="${inputId}"]`).forEach(b => b.onclick = () => inp.click());
  d.ondragover = ev => { ev.preventDefault(); d.classList.add("over"); };
  d.ondragleave = () => d.classList.remove("over");
  d.ondrop = ev => { ev.preventDefault(); d.classList.remove("over"); ev.dataTransfer.files[0] && handler(ev.dataTransfer.files[0]); };
}

async function uploadData(file) {
  const fd = new FormData(); fd.append("file", file);
  $("#import-result").innerHTML = '<span class="spinner"></span> Разбираем файл…';
  try { showImport(await api("/api/import", { method: "POST", body: fd }), file.name); }
  catch (err) { $("#import-result").innerHTML = ""; toast(err.message, "err"); }
}

async function importSample(name) {
  $("#import-result").innerHTML = '<span class="spinner"></span> Загружаем пример…';
  try { showImport(await api("/api/import/sample", { method: "POST", json: { name } }), "дата-пак организаторов"); }
  catch (err) { $("#import-result").innerHTML = ""; toast(err.message, "err"); }
}

async function showImport(r, label) {
  S.ent = r.enterprise;
  await refreshAnalysis().catch(e => toast(e.message, "err"));
  renderData();
  $("#import-result").innerHTML = `<table class="small"><tr><th>Лист</th><th>Распознан как</th><th>Что взято</th></tr>
    ${r.sheets.map(s => `<tr><td>${esc(s.sheet)}</td><td>${s.kind ? `<span class="badge ok">${esc(s.title)}</span>` : '<span class="badge manual">пропущен</span>'}</td><td>${esc(s.summary || "")}</td></tr>`).join("")}</table>
    <div class="row" style="margin-top:6px"><button class="btn primary small" id="go-dash">Открыть дашборд</button></div>`;
  $("#go-dash").onclick = () => setTab("dashboard");
  toast(`«${label}» загружен, двойник пересчитан.`, "ok");
}

const PF_LABELS = { model: "Модель", equipment_name: "Оборудование", manufacturer: "Производитель", node_hint: "Узел в паспорте",
  power_kw: "Мощность, кВт", capacity_per_hour: "Производительность", capacity_unit: "Ед. производительности",
  maintenance_interval_motohours: "Интервал ТО, мч", diagnostics_at_motohours: "Диагностика с, мч", max_temp_c: "Порог t°, °C",
  max_vib_mm_s: "Порог вибрации, мм/с", cycle_hours: "Цикл, ч", cycle_kwh: "кВт·ч за цикл", energy_kwh_per_unit: "кВт·ч на ед.",
  recommended_mode: "Рекомендуемый режим" };

async function uploadPassport(file) {
  const fd = new FormData(); fd.append("file", file);
  await readDocument(() => api("/api/passport", { method: "POST", body: fd }), file);
}

async function parseSample(name) {
  await readDocument(() => api("/api/passport/sample", { method: "POST", json: { name } }), null);
}

async function readDocument(request, file) {
  const box = $("#passport-result");
  if (!box) return;
  box.scrollIntoView({ behavior: "smooth", block: "center" });
  box.innerHTML = `<span class="spinner"></span> ${S.ai.enabled ? "Claude читает документ…" : "Извлекаем параметры…"}`;
  try {
    const r = await request();
    file = file || { name: r.filename || "документ.pdf" };
    if (r.doc_type === "utility_bill") return showBill(file, r, box);
    if (r.doc_type === "other") { box.innerHTML = '<p class="small">Документ не похож на техпаспорт или счёт за электроэнергию.</p>'; return; }
    const f = r.fields;
    const guess = S.ent.nodes.find(n => n.id === f.node_hint) || S.ent.nodes.find(n => f.equipment_name && n.name && f.equipment_name.toLowerCase().includes(n.name.split(" ")[0].toLowerCase()));
    box.innerHTML = `<div class="row" style="justify-content:space-between"><b>${esc(file.name)}</b>
        <span class="badge ${r.source === "claude" ? "ai-on" : "ai-off"}">${r.source === "claude" ? "извлечено Claude" : "офлайн-разбор"} · ${r.found} полей</span></div>
      ${r.warning ? `<p class="small delta-bad">${esc(r.warning)}</p>` : ""}
      <table class="small">${Object.entries(PF_LABELS).filter(([k]) => f[k] != null && f[k] !== "").map(([k, l]) => `<tr><td>${l}</td><td><b>${esc(f[k])}</b></td></tr>`).join("")}
      ${(f.notes || []).length ? `<tr><td>Регламент</td><td>${f.notes.map(esc).join("<br>")}</td></tr>` : ""}</table>
      <div class="row" style="margin-top:8px"><select id="pp-node">${S.ent.nodes.map(n => `<option value="${esc(n.id)}" ${guess && guess.id === n.id ? "selected" : ""}>${esc(n.name)}</option>`).join("")}</select>
      <button class="btn primary" id="pp-apply">Применить к узлу</button></div>`;
    $("#pp-apply").onclick = async () => {
      try {
        const res = await api("/api/passport/apply", { method: "POST", json: { node_id: $("#pp-node").value, patch: r.node_patch } });
        S.ent = res.enterprise; await refreshAnalysis();
        toast("Параметры паспорта применены к узлу, двойник пересчитан.", "ok");
      } catch (err) { toast(err.message, "err"); }
    };
  } catch (err) { box.innerHTML = ""; toast(err.message, "err"); }
}

const BILL_LABELS = { supplier: "Поставщик", account: "Лицевой счёт", period: "Период", tariff_day: "Дневной тариф, ₸/кВт·ч",
  tariff_night: "Ночной тариф, ₸/кВт·ч", day_zone_start: "Дневная зона с, ч", day_zone_end: "Дневная зона до, ч",
  kwh_day: "Дневная зона, кВт·ч", kwh_night: "Ночная зона, кВт·ч", kwh_total: "Всего, кВт·ч", amount_kzt: "К оплате, ₸" };

function showBill(file, r, box) {
  const b = r.bill || {}, rec = r.reconciliation || [], patch = r.tariff_patch || {};
  box.innerHTML = `<div class="row" style="justify-content:space-between"><b>${esc(file.name)}</b>
      <span class="badge ${r.source === "claude" ? "ai-on" : "ai-off"}">счёт за ЭЭ · ${r.source === "claude" ? "извлечено Claude" : "офлайн-разбор"} · ${r.found} полей</span></div>
    ${r.warning ? `<p class="small delta-bad">${esc(r.warning)}</p>` : ""}
    <table class="small">${Object.entries(BILL_LABELS).filter(([k]) => b[k] != null && b[k] !== "").map(([k, l]) =>
      `<tr><td>${l}</td><td class="num"><b>${typeof b[k] === "number" ? fmt(b[k], 2) : esc(b[k])}</b></td></tr>`).join("")}</table>
    ${rec.length ? `<h3 style="margin-top:10px">Сверка счёта с двойником</h3><table class="small"><tr><th>Показатель</th><th class="r">Счёт</th><th class="r">Двойник</th><th class="r">Расхождение</th></tr>
      ${rec.map(x => `<tr><td>${esc(x.label)}</td><td class="r num">${fmt(x.bill, 2)}</td><td class="r num">${fmt(x.twin, 2)}</td>
        <td class="r num ${x.ok ? "delta-good" : "delta-bad"}">${x.deviation_pct == null ? "—" : fmt(x.deviation_pct, 1) + "%"} ${x.ok ? "✓" : "✗"}</td></tr>`).join("")}</table>
      <p class="small muted">Двойник считает энергию по журналу смен и паспортам; расхождение больше 5% — повод проверить счётчик или журнал.</p>` : ""}
    ${Object.keys(patch).length ? '<div class="row" style="margin-top:8px"><button class="btn primary" id="bill-apply">Применить тарифы к профилю</button></div>' : ""}`;
  const btn = $("#bill-apply");
  if (btn) btn.onclick = async () => {
    try {
      const res = await api("/api/enterprise", { method: "PUT", json: { tariffs: patch } });
      S.ent = res.enterprise; await refreshAnalysis();
      toast("Тарифы из счёта применены, двойник пересчитан.", "ok");
    } catch (err) { toast(err.message, "err"); }
  };
}

/* ============================== симулятор «Что если?» ============================== */
const PRESETS = [
  ["План двойника: ночной цикл, без прогрева, ТО пресса", p => ({ night_cycles: 1, idle_hours: 0, defect_pct: 2 })],
  ["Сырьё дорожает на 20%", (p, b) => ({ raw_cost: Math.round(b.raw_cost * 1.2) })],
  ["Большой заказ + 3-я смена", (p, b) => ({ shifts: 3, order_volume: Math.round(b.order_volume * 1.4) })],
  ["Простои 2 ч/сут", () => ({ downtime_hours: 2 })],
];

async function renderWhatIf() {
  const v = $("#view-whatif");
  if (S.analysis?.aux_mode) { v.innerHTML = '<div class="panel">Симулятор работает для производственной линии с журналом выпуска (кейс ЖБИ). Для этой отрасли доступны дашборд и импорт.</div>'; return; }
  v.innerHTML = '<div class="panel"><span class="spinner"></span> Загружаем модель…</div>';
  try { S.sim = await api("/api/simulate", { method: "POST", json: { params: S.simParams } }); }
  catch (e) { v.innerHTML = `<div class="panel">${esc(e.message)}</div>`; return; }
  const sim = S.sim, u = esc(sim.unit);
  const order = ["raw_cost", "order_volume", "shifts", "downtime_hours", "defect_pct", "night_cycles", "idle_hours", "price"]
    .filter(k => k !== "night_cycles" && k !== "idle_hours" || sim.has_steam);
  v.innerHTML = `
    <div class="grid sim-grid">
      <div class="panel">
        <div class="panel-head"><h2>Параметры</h2><button class="btn ghost" id="sim-reset">Сбросить</button></div>
        <div class="row" style="margin-bottom:6px">${PRESETS.map((p, i) => `<button class="btn small" data-preset="${i}" style="font-size:12px">${p[0]}</button>`).join("")}</div>
        ${order.map(k => {
          const l = sim.labels[k], lim = sim.limits[k];
          return `<div class="slider" data-k="${k}"><label for="s-${k}">${l.label}</label><span class="val" id="sv-${k}"></span>
            <input type="range" min="${lim[0]}" max="${lim[1]}" step="${l.step}" value="${sim.params[k]}" id="s-${k}">
            <span class="base">база: ${fmt(sim.baseline_params[k], 2)} ${l.unit.replace("ед.", u)}</span></div>`;
        }).join("")}
      </div>
      <div>
        <div class="kpis" id="sim-kpis"></div>
        <div class="grid g2">
          <div class="panel"><h3>Структура затрат на 1 ${u}: база и сценарий</h3><div id="sim-cost" class="chart"></div></div>
          <div class="panel"><h3>Прибыль в месяц, ₸</h3><div id="sim-profit" class="chart"></div></div>
        </div>
        <div class="panel"><h3>Точка безубыточности: выручка и затраты от объёма</h3><div id="sim-be" class="chart"></div>
          <p class="small muted">Формулы те же, что в расчёте потерь: энергия по тарифным зонам, сырьё 100% теряется в браке, ФОТ пропорционален числу смен.</p></div>
      </div>
    </div>`;
  let timer = null;
  order.forEach(k => {
    const inp = $(`#s-${k}`);
    inp.oninput = () => {
      S.simParams[k] = +inp.value;
      updateSliderLabels();
      clearTimeout(timer);
      timer = setTimeout(runSim, 120);
    };
  });
  $("#sim-reset").onclick = () => { S.simParams = {}; renderWhatIf(); };
  $$("[data-preset]").forEach(b => b.onclick = () => {
    const p = PRESETS[+b.dataset.preset][1](S.sim.params, S.sim.baseline_params);
    S.simParams = { ...p };
    renderWhatIf();
  });
  updateSliderLabels();
  drawSim();
}

function updateSliderLabels() {
  const sim = S.sim;
  Object.keys(sim.labels).forEach(k => {
    const inp = $(`#s-${k}`); if (!inp) return;
    const l = sim.labels[k];
    const val = S.simParams[k] ?? sim.params[k];
    const unit = k === "shifts" ? plural(Math.round(val), "смена", "смены", "смен") : l.unit.replace("ед.", sim.unit);
    $(`#sv-${k}`).textContent = `${fmt(val, 2)} ${unit}`;
    inp.closest(".slider").classList.toggle("changed", (S.simParams[k] ?? sim.params[k]) !== sim.baseline_params[k]);
  });
}

let simSeq = 0;
async function runSim() {
  const seq = ++simSeq;
  try {
    const r = await api("/api/simulate", { method: "POST", json: { params: S.simParams } });
    if (seq !== simSeq || S.tab !== "whatif") return;  // пришёл устаревший ответ
    S.sim = r; drawSim();
  } catch (e) { toast(e.message, "err"); }
}

function drawSim() {
  const s = S.sim, b = s.baseline, c = s.scenario, u = esc(s.unit);
  const d = (x, y, inv = false, f = money) => {
    const diff = y - x; if (Math.abs(diff) < 0.5) return '<span class="muted">без изменений</span>';
    const good = inv ? diff < 0 : diff > 0;
    return `<span class="${good ? "delta-good" : "delta-bad"}">${diff > 0 ? "+" : ""}${f(diff)}</span>`;
  };
  $("#sim-kpis").innerHTML = [
    kpi("Прибыль в месяц", money(c.profit), `${d(b.profit, c.profit)} к базе`, "accent"),
    kpi(`Себестоимость 1 ${u}`, money(c.cost_per_unit), `${d(b.cost_per_unit, c.cost_per_unit, true)} · база ${money(b.cost_per_unit)}`),
    kpi("Маржа", `${fmt(c.margin_pct, 1)}%`, `база ${fmt(b.margin_pct, 1)}%`),
    kpi("Точка безубыточности", c.break_even_units == null ? "не достигается" : `${fmt(c.break_even_units)} ${u}`, `база ${fmt(b.break_even_units)} ${u}`),
    kpi("Выпуск в месяц", `${fmt(c.output)} ${u}`, c.unmet_order > 0 ? `<span class="delta-bad">не хватает мощности: ${fmt(c.unmet_order)} ${u}</span>` : `мощность ${fmt(c.capacity)} ${u}`),
    kpi("Электроэнергия", money(c.energy), `${d(b.energy, c.energy, true)} · циклов пропарки ${c.steam_cycles_per_day}/сут`),
  ].join("");
  const per = (r, x) => r.output ? x / r.output : 0;
  Charts.barChart($("#sim-cost"), { groups: ["База", "Сценарий"], stacked: true, height: 230, series: [
    { name: "Сырьё", color: "#0f6e8c", values: [per(b, b.raw), per(c, c.raw)] },
    { name: "Энергия", color: "#e07a1f", values: [per(b, b.energy), per(c, c.energy)] },
    { name: "ФОТ", color: "#6b4fbb", values: [per(b, b.payroll), per(c, c.payroll)] },
    { name: "Косвенные", color: "#9aa7b3", values: [per(b, b.indirect), per(c, c.indirect)] },
  ] });
  Charts.barChart($("#sim-profit"), { groups: ["Выручка", "Затраты", "Прибыль"], height: 230, series: [
    { name: "База", color: "#9aa7b3", values: [b.revenue, b.total_cost, b.profit] },
    { name: "Сценарий", color: "#0f6e8c", values: [c.revenue, c.total_cost, c.profit] },
  ] });
  const top = s.curve[s.curve.length - 1].volume || 1;
  Charts.lineChart($("#sim-be"), { labels: s.curve.map(p => fmt(p.volume)), height: 240, yMin: 0, series: [
    { name: "Выручка (годная продукция)", color: "#2e8b57", values: s.curve.map(p => p.revenue) },
    { name: "Затраты", color: "#c0392b", values: s.curve.map(p => p.cost) },
  ], points: c.break_even_units ? [{ xFrac: Math.min(1, c.break_even_units / top), y: c.fixed + c.break_even_units * c.variable_per_unit, label: `безубыточность ${fmt(c.break_even_units)} ${u}`, color: "#14202b" },
    { xFrac: Math.min(1, c.output / top), y: c.revenue, label: "", color: "#0f6e8c" }] : [] });
}

/* ============================== Pro: Live-двойник ============================== */
function stopLive() { if (S.liveTimer) { clearInterval(S.liveTimer); S.liveTimer = null; } }

function renderLive() {
  stopLive();
  if (!S.ent.nodes.some(n => n.id === S.liveNode)) S.liveNode = (S.ent.nodes.find(n => n.kind === "press") || S.ent.nodes[0] || {}).id;
  const v = $("#view-live");
  const origin = location.origin.replace("//localhost", "//127.0.0.1");
  v.innerHTML = `
    <div id="live-banner" class="alarm-banner idle">Ожидание телеметрии — подключите датчик или запустите симуляцию.</div>
    <div class="panel">
      <div class="panel-head"><h2>Цепочка в реальном времени</h2><span class="small muted">первый пакет с датчика переводит узел из Manual Input в Live Stream</span></div>
      <div id="live-chain"></div>
      <div class="row" style="margin-top:8px">
        <label class="field" style="flex-direction:row;align-items:center;gap:8px">Узел для датчика
          <select id="live-node">${S.ent.nodes.map(n => `<option value="${esc(n.id)}" ${n.id === S.liveNode ? "selected" : ""}>${esc(n.name)}</option>`).join("")}</select></label>
        <button class="btn primary big" id="live-start">▶ Симулировать подключение датчика (Pro-режим)</button>
        <button class="btn big" id="live-cam">▶ Симулировать камеру CV</button>
        <button class="btn" id="live-stop">■ Стоп</button>
        <button class="btn danger" id="live-reset">Сбросить в Manual</button>
      </div>
    </div>
    <div class="grid g2">
      <div class="panel"><h2>Показатели датчика</h2><div id="live-tiles" class="metric-tiles"><p class="muted">Нет данных.</p></div>
        <div class="grid g3" style="margin-top:12px">
          <div><h3>Температура, °C</h3><div id="lc-temp" class="chart"></div></div>
          <div><h3>Вибрация, мм/с</h3><div id="lc-vib" class="chart"></div></div>
          <div><h3>Темп, ед./ч</h3><div id="lc-thr" class="chart"></div></div>
        </div></div>
      <div class="panel"><h2>Журнал событий</h2><div id="live-events" class="events"><p class="muted">Событий пока нет.</p></div></div>
    </div>
    <div class="grid g2">
      <div class="panel"><h2>Подключить реальный поток</h2>
        <p class="small">Webhook двойника (REST, JSON):</p><div class="code">POST ${origin}/webhook</div>
        <p class="small">Эмулятор организаторов (во втором терминале, из корня репозитория):</p>
        <div class="code">python tools/iot_emulator.py --url ${origin}/webhook --interval 2</div>
        <p class="small muted">enterprise_id в пакете: <b id="live-slug"></b>. Неизвестный или неоднозначный адрес отклоняется.</p></div>
      <div class="panel"><h2>Коннекторы Pro (архитектурный задел)</h2>
        <div class="grid g3">
          <div class="connector"><b>IoT-датчики</b><div class="small">REST webhook — <span class="badge ok">работает</span><br>MQTT / АСКУЭ — через шлюз в webhook</div></div>
          <div class="connector"><b>Камеры RTSP</b><div class="small">CV: подсчёт продукции, СИЗ, простои — <span class="badge ok">симуляция работает</span><br>события CV приходят в тот же webhook (source_type: camera)</div></div>
          <div class="connector"><b>1С / ERP</b><div class="small">выгрузка выпуска и затрат — <span class="badge manual">в плане</span><br>сейчас: импорт Excel/CSV</div></div>
        </div></div>
    </div>`;
  $("#live-node").onchange = e => { S.liveNode = e.target.value; pollLive(); };
  $("#live-start").onclick = async () => {
    S.liveNode = $("#live-node").value;
    try { await api("/api/live/simulate", { method: "POST", json: { action: "start", node_id: $("#live-node").value, interval: 2, anomaly_after: 3 } }); toast("Датчик подключён: 2 штатных пакета, затем авария.", "ok"); pollLive(); }
    catch (e) { toast(e.message, "err"); }
  };
  $("#live-cam").onclick = async () => {
    S.liveNode = $("#live-node").value;
    try { await api("/api/live/simulate", { method: "POST", json: { action: "start", source: "camera", node_id: $("#live-node").value, interval: 2, anomaly_after: 3 } }); toast("Камера подключена: подсчёт продукции, СИЗ и простои. С 3-го пакета — падение темпа и нарушение СИЗ.", "ok"); pollLive(); }
    catch (e) { toast(e.message, "err"); }
  };
  $("#live-stop").onclick = async () => {
    try { await api("/api/live/simulate", { method: "POST", json: { action: "stop" } }); pollLive(); }
    catch (e) { toast(e.message, "err"); }
  };
  $("#live-reset").onclick = async () => {
    if (!confirm("Перевести все узлы в Manual и очистить телеметрию и журнал событий?")) return;
    try {
      await api("/api/live/simulate", { method: "POST", json: { action: "reset" } });
      const r = await api("/api/enterprise"); S.ent = r.enterprise; renderLive();
    } catch (e) { toast(e.message, "err"); }
  };
  pollLive();
  S.liveTimer = setInterval(pollLive, 1500);
}

async function pollLive() {
  if (S.tab !== "live") return stopLive();
  let st;
  try { st = await api("/api/live"); } catch { return; }
  $("#live-slug").textContent = st.slug;
  const nodes = (S.analysis?.nodes || S.ent.nodes).map(n => ({ ...n, mode: st.modes[n.id] || n.mode }));
  $("#live-chain").innerHTML = chainHTML(nodes, { live: st.nodes, modes: st.modes });
  const nodeId = S.liveNode;
  const ns = st.nodes[nodeId];
  const crit = Object.entries(st.nodes).filter(([, x]) => x.status === "critical");
  const banner = $("#live-banner");
  if (crit.length) {
    banner.className = "alarm-banner";
    banner.innerHTML = `⚠ АВАРИЯ: ${crit.map(([id, x]) => x.alarms.filter(a => a.severity === "critical").map(a => esc(a.message)).join(" · ")).join(" | ")}`;
  } else if (Object.values(st.nodes).some(x => x.status === "warning")) {
    banner.className = "alarm-banner idle";
    banner.textContent = `Внимание: ${Object.values(st.nodes).filter(x => x.status === "warning").flatMap(x => x.alarms.map(a => a.message)).join(" · ")}`;
  } else if (Object.keys(st.nodes).length) {
    banner.className = "alarm-banner ok";
    banner.textContent = `Live Stream: все подключённые узлы в норме${st.emulator_running ? " · идёт симуляция потока" : ""}.`;
  } else {
    banner.className = "alarm-banner idle";
    banner.textContent = st.emulator_running ? "Подключаем датчик…" : "Ожидание телеметрии — подключите датчик или запустите симуляцию.";
  }
  if (ns) {
    const bad = new Set(ns.alarms.map(a => a.metric));
    $("#live-tiles").innerHTML = Object.entries(ns.metrics).map(([k, val]) => {
      const l = st.labels[k] || { label: k, unit: "" };
      const unit = l.unit.replace("ед.", S.ent.product_unit || "ед.");
      return `<div class="mtile ${bad.has(k) ? "bad" : ""}"><div class="small muted">${esc(l.label)}</div><div class="mv">${fmt(val, 2)} <span class="small">${esc(unit)}</span></div></div>`;
    }).join("");
  }
  const tel = st.telemetry.filter(t => t.node_id === nodeId);
  const node = S.ent.nodes.find(n => n.id === nodeId) || {};
  const th = node.thresholds || {};
  const labels = tel.map(t => localTime(t.ts));
  const series = (key, color) => [{ name: key, color, values: tel.map(t => t.metrics[key]) }];
  if (tel.length) {
    Charts.lineChart($("#lc-temp"), { labels, height: 170, yMin: 0, series: series("temperature_c", "#e07a1f"), thresholds: th.max_temp_c ? [{ value: +th.max_temp_c, label: `> ${th.max_temp_c}` }] : [] });
    Charts.lineChart($("#lc-vib"), { labels, height: 170, yMin: 0, series: series("vibration_mm_s", "#6b4fbb"), thresholds: th.max_vib_mm_s ? [{ value: +th.max_vib_mm_s, label: `> ${th.max_vib_mm_s}` }] : [] });
    Charts.lineChart($("#lc-thr"), { labels, height: 170, yMin: 0, series: series("throughput_per_hour", "#0f6e8c"), thresholds: th.min_throughput ? [{ value: +th.min_throughput, label: `< ${th.min_throughput}` }] : [] });
  }
  $("#live-events").innerHTML = st.events.length ? st.events.map(e => `<div><span class="badge ${e.level === "critical" ? "critical" : e.level === "warning" ? "warning" : e.level === "ok" ? "ok" : "info"}">${new Date(e.t * 1000).toLocaleTimeString("ru-RU")}</span> ${esc(e.text)}</div>`).join("") : '<p class="muted">Событий пока нет.</p>';
}

/* ============================== старт ============================== */
document.addEventListener("DOMContentLoaded", () => {
  $("#btn-demo").onclick = demoLogin;
  $("#tab-login").onclick = () => setAuthMode("login");
  $("#tab-register").onclick = () => setAuthMode("register");
  $("#auth-form").onsubmit = onAuth;
  $("#btn-logout").onclick = async () => { await api("/api/logout", { method: "POST" }); S.eid = null; showLogin(); };
  $("#btn-new-ent").onclick = () => { if (leaveDirty()) { S.dirty = false; setTab("new"); } };
  $("#btn-guide").onclick = () => { setGuideHidden(false); setTab("dashboard"); window.scrollTo({ top: 0, behavior: "smooth" }); };
  const TABS = ["dashboard", "chain", "data", "whatif", "live"];
  const fromUrl = location.hash.slice(1);
  if (TABS.includes(fromUrl)) S.tab = fromUrl;
  window.addEventListener("hashchange", async () => {
    const h = location.hash.slice(1);
    if (!S.user || !TABS.includes(h) || h === S.tab) return;
    if (h === "dashboard" || h === "live") await refreshAnalysis().catch(() => {});
    setTab(h);
  });
  const leaveDirty = () => !(S.tab === "chain" && S.dirty) || confirm("В профиле есть несохранённые изменения. Продолжить без сохранения?");
  window.addEventListener("beforeunload", e => { if (S.tab === "chain" && S.dirty) { e.preventDefault(); e.returnValue = ""; } });
  $("#ent-select").onchange = async e => {
    if (!leaveDirty()) { e.target.value = S.eid; return; }
    S.dirty = false;
    S.eid = +e.target.value; S.tab = "dashboard";
    try { await loadEnterprise(); } catch (err) { toast(err.message, "err"); }
  };
  $$("#tabs button").forEach(b => b.onclick = async () => {
    if (b.dataset.tab === "dashboard" || b.dataset.tab === "live") await refreshAnalysis().catch(() => {});
    setTab(b.dataset.tab);
  });
  setAuthMode("login");
  boot().catch(e => { toast(e.message, "err"); showLogin(); });
});
