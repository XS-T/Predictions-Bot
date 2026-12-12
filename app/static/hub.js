// Hub: one dashboard for the Predictions Bot, CPTB and PCBP. Loaded after app.js (shares its helpers).
let VIEW = 'overview', ME = null, lastAlertId = null;
const BOTS = {hub: 'Predictions Bot', cptb: 'CPTB', pcbp: 'PCBP', all: 'All bots'};
const isAdmin = () => ME && ME.role === 'admin';
const lvlPill = (l) => `<span class="pill lvl-${esc(l)}">${esc(l)}</span>`;

// ---------- views ----------
function showView(v) {
  const bot = v === 'hub' || v === 'cptb';
  if (bot && v !== WS) { WS = v; resetWorkspace(); }
  VIEW = bot ? 'bot' : v;
  document.querySelectorAll('#gnav button').forEach(b => b.classList.toggle('active', b.dataset.view === v));
  document.querySelectorAll('.view').forEach(s => s.classList.toggle('active', s.id === 'view-' + (bot ? 'bot' : v)));
  if (bot) {
    $('wsName').textContent = BOTS[v];
    $('advTabBtn').hidden = v !== 'hub';
    if (v !== 'hub' && currentTab === 'advisors') document.querySelector('#nav [data-tab=overview]').click();
    $('killTitle').textContent = `Kill switch: ${BOTS[v]}`;
  }
  try { localStorage.setItem('hub.view', v); } catch (e) {}
  if (location.hash !== '#' + v) history.replaceState(null, '', '#' + v);
  tick();
}
$('gnav').onclick = (e) => { const b = e.target.closest('button'); if (b) showView(b.dataset.view); };
document.addEventListener('click', (e) => { const g = e.target.closest('[data-goto]'); if (g) showView(g.dataset.goto); });

function wsUp(up, msg) {
  $('wsDown').hidden = up;
  if (!up) $('wsDown').textContent = `${BOTS[WS]} isn't answering: ${msg}`;
}

// ---------- me, roles, 2FA ----------
async function loadMe() {
  ME = await api('/api/me', undefined, {raw: true});
  $('userName').textContent = ME.username; $('userRole').textContent = ME.role;
  document.body.classList.toggle('role-viewer', ME.role !== 'admin');
  document.body.classList.toggle('role-admin', ME.role === 'admin');
  if (ME.require_2fa && !ME.totp_enabled) show2faGate();
}
function twofaSetupHtml(prefix) {
  return `<div class="field"><label for="${prefix}Pw">Your password</label><input id="${prefix}Pw" type="password" autocomplete="current-password"></div>
    <div class="row" style="margin-top:10px"><button class="btn primary" id="${prefix}Start">Show QR code</button></div>
    <div id="${prefix}Qr" hidden>
      <p class="small">1. Scan this with your authenticator app (or enter the key by hand).</p>
      <div class="qr" id="${prefix}QrImg"></div><p class="mono small center" id="${prefix}Key"></p>
      <p class="small">2. Enter the 6-digit code it shows.</p>
      <div class="field"><input id="${prefix}Code" inputmode="numeric" maxlength="7" autocomplete="one-time-code" placeholder="123456"></div>
      <div class="row" style="margin-top:10px"><button class="btn primary" id="${prefix}Enable">Turn on 2FA</button></div></div>
    <p class="neg small" id="${prefix}Err"></p>`;
}
function wire2fa(prefix, done) {
  $(prefix + 'Start').onclick = async () => {
    $(prefix + 'Err').textContent = '';
    try {
      const r = await api('/api/me/2fa/setup', {password: $(prefix + 'Pw').value}, {raw: true});
      $(prefix + 'QrImg').innerHTML = r.qr_svg;  // server-generated SVG (no scripts; CSP blocks inline script anyway)
      $(prefix + 'Key').textContent = r.secret.replace(/(.{4})/g, '$1 ').trim();
      $(prefix + 'Qr').hidden = false; $(prefix + 'Code').focus();
    } catch (e) { $(prefix + 'Err').textContent = e.message; }
  };
  $(prefix + 'Enable').onclick = async () => {
    try { await api('/api/me/2fa/enable', {code: $(prefix + 'Code').value.replace(/\s/g, '')}, {raw: true}); toast('2FA is on'); await loadMe(); done(); }
    catch (e) { $(prefix + 'Err').textContent = e.message; }
  };
}
let gateShown = false, gateDone = null;
function show2faGate() {
  if (gateShown) return; gateShown = true;
  $('gateBox').innerHTML = twofaSetupHtml('g');
  wire2fa('g', () => { $('gateModal').classList.remove('open'); gateShown = false; if (gateDone) gateDone(); tick(); });
  $('gateModal').classList.add('open');
}
$('gateLogout').onclick = async () => { await api('/api/logout', {}, {raw: true}).catch(() => {}); location.href = BASE + '/login'; };

// user menu + account
$('userBtn').onclick = (e) => { e.stopPropagation(); $('userMenu').hidden = !$('userMenu').hidden; };
document.addEventListener('click', () => { $('userMenu').hidden = true; });
$('logoutBtn').onclick = async () => { await api('/api/logout', {}, {raw: true}).catch(() => {}); location.href = BASE + '/login'; };
$('acctBtn').onclick = () => {
  const on = ME.totp_enabled;
  $('twofaBox').innerHTML = `<h3>Two-factor sign-in</h3>` + (on
    ? `<p class="small"><span class="pill win">on</span> Signing in needs your authenticator code. ${ME.require_2fa ? 'Required on this dashboard: to move it to a new phone, ask an admin to reset it, then set it up again.' : ''}</p>`
    : twofaSetupHtml('a'));
  if (!on) wire2fa('a', () => $('acctBtn').click());
  $('acctModal').classList.add('open');
};
$('acctClose').onclick = () => $('acctModal').classList.remove('open');
$('pwBtn').onclick = () => act(async () => {
  await api('/api/password', {current: $('pwCur').value, new: $('pwNew').value}, {raw: true}); $('pwCur').value = $('pwNew').value = '';
}, 'Password updated — other sessions are signed out');

// ---------- global controls ----------
$('pauseAllBtn').onclick = () => {
  const pause = $('pauseAllBtn').dataset.state !== 'paused';
  if (!confirm(pause ? 'Pause new trades on all three bots? Open positions keep their stops.' : 'Resume trading on all three bots?')) return;
  act(async () => {
    const r = await api('/api/hub/pause_all', {pause}, {raw: true});
    const bad = Object.entries(r.results).filter(([, v]) => v !== 'ok');
    if (bad.length) toast('Not reached: ' + bad.map(([k, v]) => `${BOTS[k]} (${v})`).join('; '), true);
  }, pause ? 'All bots paused' : 'All bots resumed');
};
$('killAllBtn').onclick = () => { $('kaOut').innerHTML = ''; $('killAllModal').classList.add('open'); };
$('kaCancel').onclick = () => $('killAllModal').classList.remove('open');
async function killAll(close) {
  try {
    const r = await api('/api/hub/kill_all', {close}, {raw: true});
    $('kaOut').innerHTML = Object.entries(r.results).map(([k, v]) => `<div class="${v === 'ok' ? 'trade' : 'error'}">${esc(BOTS[k] || k)}: ${esc(v)}</div>`).join('');
    toast('Kill switch ON for all bots'); tick();
  } catch (e) { $('kaOut').innerHTML = `<div class="error">${esc(e.message)}</div>`; }
}
$('kaOnly').onclick = () => killAll(false);
$('kaClose').onclick = () => confirm('Sell every bot position on all three accounts now?') && killAll(true);

// ---------- overview ----------
function botCard(b) {
  const up = b.up, st = !up ? 'down' : b.kill_switch ? 'kill' : !b.trading_enabled ? 'paused' : b.locked ? 'locked' : b.trading ? 'on' : 'paused';
  const label = {down: 'not answering', kill: 'KILL SWITCH', on: 'trading', paused: 'paused', locked: 'proving predictions'}[st];
  const m = b.model || {};
  const model = b.name === 'pcbp'
    ? (m.count ? `${m.count} models · ${(m.updates || 0).toLocaleString()} updates${m.rolling_accuracy != null ? ` · ${pct(m.rolling_accuracy)} recent direction` : ''}` : '—')
    : (m.version ? `v${m.version}${m.auc != null ? ` · AUC ${m.auc.toFixed(3)}` : ''}${m.training ? ' · training…' : ''}` : (m.training ? 'training first model…' : 'no model yet'));
  const tf = b.name === 'pcbp' ? `${b.timeframe || ''} · ${b.horizon_bars ?? ''} bars ahead` : `${b.timeframe || ''} · ${b.horizon_hours ?? ''}h ahead`;
  return `<div class="card botcard st-${st}">
    <div class="row between"><div class="bname"><span class="bd ${up ? 'up' : ''}"></span>${esc(b.label)}</div>
      <span class="row">${up ? `<span class="badge ${b.mode === 'live' ? 'live' : 'paper'}">${esc(String(b.mode || '').toUpperCase())}</span>` : ''}<span class="state">${label}</span></span></div>
    ${up ? `<div class="bmain"><div><div class="muted small">Equity</div><div class="v mono">${usd(b.equity)}</div>
        <div class="small ${cls(b.day_pnl)}">${b.day_pnl != null ? usd(b.day_pnl) + ' today' : '&nbsp;'}</div></div>
      <div><div class="muted small">Positions</div><div class="v mono">${b.positions ?? 0}</div></div></div>
      <div class="kv small"><span>Model</span><b>${esc(model)}</b><span>Coins</span><b>${esc((b.symbols || []).join(', '))}</b>
        <span>Candles</span><b>${esc(tf)}</b><span>Last loop</span><b>${ago(b.last_tick)}</b></div>
      ${b.account_error ? `<p class="neg small">Alpaca: ${esc(b.account_error)}</p>` : ''}${b.offline ? '<p class="warn small">Offline simulator: not real prices</p>' : ''}`
    : `<p class="neg small">${esc(b.error || 'not answering')}</p>`}
    <div class="row" style="margin-top:10px"><button class="btn ro" data-goto="${b.name}">Open</button>
      ${up ? `<button class="btn ctl" data-bottoggle="${b.name}" data-on="${b.trading_enabled ? 1 : 0}">${b.trading_enabled ? 'Pause' : 'Resume'}</button>` : ''}</div></div>`;
}
let ovCache = null;
async function refreshOverview() {
  const ov = await api('/api/hub/overview', undefined, {raw: true}); ovCache = ov;
  $('ovTotal').textContent = usd(ov.total_equity);
  $('ovUpdated').textContent = 'updated ' + new Date().toLocaleTimeString();
  $('botCards').innerHTML = ['hub', 'cptb', 'pcbp'].map(k => botCard(ov.bots[k])).join('');
  dots(ov);
  const al = await api('/api/alerts?limit=6', undefined, {raw: true});
  $('ovAlerts').innerHTML = alertRows(al.alerts, al.last_seen, true) || '<p class="muted">No alerts yet</p>';
  if (!valLoaded || Date.now() - valLoaded > 300000) refreshValidation();
}
function dots(ov) {
  for (const k of ['hub', 'cptb', 'pcbp']) {
    const b = ov.bots[k], d = $('gdot-' + k);
    d.className = 'bd ' + (!b.up ? 'down' : b.kill_switch ? 'kill' : 'up');
    d.title = b.up ? (b.kill_switch ? 'kill switch on' : b.trading ? 'trading' : 'paused') : 'not answering';
  }
  const anyOn = Object.values(ov.bots).some(b => b.up && b.trading_enabled);
  $('pauseAllBtn').dataset.state = anyOn ? '' : 'paused';
  $('pauseAllBtn').textContent = anyOn ? 'Pause all' : 'Resume all';
}
document.addEventListener('click', (e) => {
  const t = e.target.closest('[data-bottoggle]'); if (!t) return;
  const bot = t.dataset.bottoggle, on = t.dataset.on === '1';
  const call = bot === 'hub' ? ['/api/trading', {enabled: !on}] : bot === 'cptb' ? ['/api/bot/cptb/trading', {enabled: !on}] : ['/api/bot/pcbp/control/pause', {paused: on}];
  act(() => api(call[0], call[1], {raw: true}), `${BOTS[bot]} ${on ? 'paused' : 'resumed'}`);
});
let valLoaded = 0;
async function refreshValidation() {
  valLoaded = Date.now();
  try {
    const v = await api('/api/hub/validate', undefined, {raw: true});
    $('valGrid').innerHTML = ['hub', 'cptb', 'pcbp'].map(k => {
      const r = v.bots[k];
      const bad = r.checks.filter(c => c.level !== 'ok');
      return `<details class="val st-${r.status}"><summary><span class="light ${r.status}"></span><b>${esc(r.label)}</b>
          <span class="muted small">${r.status === 'ok' ? 'all checks pass' : `${bad.length} of ${r.checks.length} need attention`}</span></summary>
        <table>${r.checks.map(c => `<tr><td><span class="light ${c.level}"></span>${esc(c.name)}</td><td class="muted small wrap">${esc(c.detail)}</td></tr>`).join('')}</table></details>`;
    }).join('');
  } catch (e) { $('valGrid').innerHTML = `<p class="neg">${esc(e.message)}</p>`; }
}
$('valRefresh').onclick = () => refreshValidation();

// ---------- alerts ----------
function alertRows(rows, seen, compact) {
  return rows.map(a => `<div class="alert lvl-${esc(a.level)} ${a.id > seen ? 'unseen' : ''}">
    <div class="row between"><b>${esc(a.title)}</b><span class="muted small">${dt(a.ts)}</span></div>
    <div class="small">${lvlPill(a.level)} <span class="pill">${esc(BOTS[a.bot] || a.bot)}</span> <span class="muted">${esc(a.kind)}</span>
      ${a.message ? `<span class="wrap"> · ${esc(a.message)}</span>` : ''}</div>
    ${a.delivery && isAdmin() && !compact ? `<div class="muted tiny">${Object.entries(a.delivery).map(([k, v]) => `${esc(k)}: ${esc(v)}`).join(' · ')}</div>` : ''}</div>`).join('');
}
let alertsAll = [];
async function refreshAlerts() {
  const r = await api('/api/alerts?limit=300', undefined, {raw: true});
  alertsAll = r.alerts;
  const bot = $('alBot').value, lvl = $('alLevel').value;
  const rows = r.alerts.filter(a => (!bot || a.bot === bot) && (!lvl || a.level === lvl));
  $('alList').innerHTML = alertRows(rows, r.last_seen) || '<p class="muted">No alerts</p>';
  notifyState();
  if (isAdmin() && !alertsFormLoaded) loadAlertSettings();
}
$('alBot').onchange = $('alLevel').onchange = () => refreshAlerts();
$('alSeen').onclick = () => alertsAll.length && act(() => api('/api/alerts/seen', {id: alertsAll[0].id}, {raw: true}), 'Marked as read');
let alertsFormLoaded = false;
async function loadAlertSettings() {
  const c = await api('/api/alerts/settings', undefined, {raw: true}); alertsFormLoaded = true;
  $('alHook').value = ''; $('alHookNow').textContent = c.discord_set ? `Set (${c.discord_hint}). Leave blank to keep it.` : 'Not set';
  $('alTo').value = c.email_to || ''; $('alHost').value = c.smtp.host || ''; $('alPort').value = c.smtp.port || 587;
  $('alSec').value = c.smtp.security || 'starttls'; $('alUser').value = c.smtp.user || ''; $('alFrom').value = c.smtp.from || '';
  $('alPass').value = ''; $('alPassNow').textContent = c.smtp.password_set ? 'Set. Leave blank to keep it.' : 'Not set';
  $('alMin').value = c.min_level;
  $('alEvents').innerHTML = Object.entries(c.kinds).map(([k, d]) =>
    `<label class="check"><input type="checkbox" value="${esc(k)}" ${c.events.includes(k) ? 'checked' : ''}> ${esc(d)}</label>`).join('');
}
$('alSave').onclick = () => act(async () => {
  const body = {email_to: $('alTo').value.trim(), min_level: $('alMin').value,
    events: [...document.querySelectorAll('#alEvents input:checked')].map(x => x.value),
    smtp: {host: $('alHost').value, port: Number($('alPort').value || 587), security: $('alSec').value, user: $('alUser').value,
           from: $('alFrom').value, password: $('alPass').value}};
  if ($('alHook').value.trim()) body.discord_webhook = $('alHook').value.trim();
  await api('/api/alerts/settings', body, {raw: true}); alertsFormLoaded = false;
}, 'Alert settings saved');
$('alClearHook').onclick = () => confirm('Remove the Discord webhook?') && act(async () => { await api('/api/alerts/settings', {clear_discord: true}, {raw: true}); alertsFormLoaded = false; }, 'Webhook removed');
$('alTest').onclick = async () => {
  $('alTestOut').innerHTML = '<div>Sending…</div>';
  try {
    const r = await api('/api/alerts/test', {}, {raw: true});
    $('alTestOut').innerHTML = Object.entries(r.result).map(([k, v]) => `<div class="${String(v).startsWith('failed') ? 'error' : String(v) === 'sent' ? 'trade' : ''}">${esc(k)}: ${esc(v)}</div>`).join('');
  } catch (e) { $('alTestOut').innerHTML = `<div class="error">${esc(e.message)}</div>`; }
};
function notifyState() {
  let st = 'not supported';
  try { st = window.Notification ? Notification.permission : 'not supported'; } catch (e) {}
  $('notifyState').textContent = {granted: 'On in this browser', denied: 'Blocked in this browser\'s site settings', default: 'Off'}[st] || st;
  $('notifyBtn').hidden = $('notifyBtn2').hidden = st === 'granted';
}
async function enableNotify() {
  if (!window.Notification) return toast('This browser does not support desktop notifications', true);
  const p = await Notification.requestPermission();
  toast(p === 'granted' ? 'Desktop alerts on' : 'Desktop alerts blocked by the browser', p !== 'granted'); notifyState();
}
$('notifyBtn').onclick = enableNotify; $('notifyBtn2').onclick = enableNotify;

// poll for new alerts: bell count + desktop pop-ups (every bot, whatever page is open)
async function pollAlerts() {
  if (gateShown) return;
  try {
    const r = await api('/api/alerts?limit=20' + (lastAlertId ? '&since=' + lastAlertId : ''), undefined, {raw: true});
    const fresh = r.alerts.slice().reverse();
    if (lastAlertId !== null) for (const a of fresh) {
      if (a.level !== 'info' || a.kind === 'trade' || a.kind === 'backup') { const who = BOTS[a.bot] || a.bot; toast(String(a.title).startsWith(who) ? a.title : `${who}: ${a.title}`, a.level === 'error'); }
      try { if (window.Notification && Notification.permission === 'granted') new Notification(a.title, {body: `${BOTS[a.bot] || a.bot} · ${a.message || a.kind}`, tag: 'hub-' + a.id}); } catch (e) {}
    }
    if (r.alerts.length) lastAlertId = Math.max(lastAlertId || 0, r.alerts[0].id); else if (lastAlertId === null) lastAlertId = 0;
    $('bellCount').hidden = !r.unseen; $('bellCount').textContent = r.unseen > 99 ? '99+' : r.unseen;
  } catch (e) { /* not fatal */ }
}
$('bellBtn').onclick = () => showView('alerts');

// ---------- PCBP (its own tabs: Overview, Trades, Predictions, Learning, Settings, Checks, Logs) ----------
const PCOL = ['#338ced', '#e76624', '#00a888', '#9887ef', '#d28e05', '#e24d8b'];
const pApi = (path, body) => api('/api/bot/pcbp/' + path, body, {raw: true});
const accOpts = () => ({maintainAspectRatio: false, animation: false, parsing: false, interaction: {mode: 'index', intersect: false},
  plugins: {legend: {display: true, position: 'top', align: 'end', labels: {boxWidth: 12, boxHeight: 2}},
    tooltip: {callbacks: {label: c => `${c.dataset.label}: ${pct(c.parsed.y)}`}}},
  scales: {x: {type: 'linear', title: {display: true, text: 'accuracy checkpoints (oldest → newest)'}, ticks: {precision: 0}},
           y: {suggestedMin: 0.4, suggestedMax: 0.65, ticks: {callback: v => pct(v, 0)}}}});
const pAccChart = new Chart($('pAccChart'), {type: 'line', data: {datasets: []}, options: accOpts()});
const pAccChart2 = new Chart($('pAccChart2'), {type: 'line', data: {datasets: []}, options: accOpts()});
const pEqChart = new Chart($('pEqChart'), {type: 'line', data: {labels: [], datasets: [{data: [], borderColor: '#4cc2ff', backgroundColor: 'rgba(76,194,255,.08)', fill: true, pointRadius: 0, tension: .25, borderWidth: 2}]},
  options: {maintainAspectRatio: false, animation: false, plugins: {legend: {display: false}, tooltip: {callbacks: {label: c => usd(c.parsed.y)}}},
    scales: {x: {ticks: {maxTicksLimit: 6}}, y: {ticks: {callback: v => usd(v, 0)}}}}});
const pPnlChart = new Chart($('pPnlChart'), {type: 'line', data: {labels: [], datasets: [{data: [], borderColor: '#00a888', backgroundColor: 'rgba(0,168,136,.08)', fill: true, pointRadius: 0, stepped: true, borderWidth: 2}]},
  options: {maintainAspectRatio: false, animation: false, plugins: {legend: {display: false}, tooltip: {callbacks: {label: c => usd(c.parsed.y)}}},
    scales: {x: {ticks: {maxTicksLimit: 6}}, y: {ticks: {callback: v => usd(v, 0)}}}}});
const pHourChart = new Chart($('pHourChart'), {type: 'line', data: {labels: [], datasets: []},
  options: {maintainAspectRatio: false, animation: false, interaction: {mode: 'index', intersect: false},
    plugins: {legend: {position: 'bottom'}, tooltip: {callbacks: {label: c => `${c.dataset.label}: ${pct(c.parsed.y)}`}}},
    scales: {x: {ticks: {maxTicksLimit: 8}}, y: {suggestedMin: 0.3, suggestedMax: 0.7, ticks: {callback: v => pct(v, 0)}}}}});
const pSizeChart = new Chart($('pSizeChart'), {type: 'bar', data: {labels: [], datasets: []},
  options: {maintainAspectRatio: false, animation: false, plugins: {legend: {position: 'bottom'}, tooltip: {callbacks: {label: c => `${c.dataset.label}: ${pct(c.parsed.y)}`}}},
    scales: {y: {suggestedMin: 0.3, suggestedMax: 0.7, ticks: {callback: v => pct(v, 0)}}}}});
let P = null, pTab = 'overview', pSetTouched = false, pSetRows = [];
const ret = (v, d = 3) => v == null ? '—' : `<span class="${cls(v)}">${(v * 100).toFixed(d)}%</span>`;
const kpiHtml = (rows) => rows.map(([t, v, d]) => `<div class="card kpi"><h3>${t}</h3><div class="v">${v}</div><div class="s">${d || ''}</div></div>`).join('');
const checkList = (v) => '<table>' + v.checks.map(c => `<tr><td><span class="light ${c.level === 'warn' ? 'warn' : c.ok ? 'ok' : 'fail'}"></span>${esc(c.name)}</td><td class="muted small wrap">${esc(c.detail)}</td></tr>`).join('') + '</table>';
const accDatasets = (models) => Object.entries(models).map(([k, m], i) => ({label: k, data: (m.accuracy_history || []).map((y, x) => ({x, y})),
  borderColor: PCOL[i % PCOL.length], backgroundColor: PCOL[i % PCOL.length], borderWidth: 2, pointRadius: (m.accuracy_history || []).length < 3 ? 4 : 0, tension: .2}));

document.querySelectorAll('#pnav button').forEach(b => b.onclick = () => {
  pTab = b.dataset.ptab;
  document.querySelectorAll('#pnav button').forEach(x => x.classList.toggle('active', x === b));
  document.querySelectorAll('#view-pcbp .ptab').forEach(x => x.classList.toggle('active', x.id === 'ptab-' + pTab));
  refreshPcbp();
});

async function refreshPcbp() {
  let s;
  try { s = await pApi('status'); $('pDown').hidden = true; }
  catch (e) {
    $('pDown').hidden = false; $('pDown').textContent = `PCBP isn't answering: ${e.message}`;
    $('pStrip').className = 'status-strip warn'; $('pStripText').textContent = `Not connected: ${e.message}`;
    return;
  }
  P = s;
  const kill = s.kill_switch || {}, ctl = s.control || {};
  $('pMode').textContent = String(s.mode).toUpperCase(); $('pMode').className = 'badge ' + (s.mode === 'live' ? 'live' : 'paper');
  $('pKillBadge').hidden = !kill.on; $('pPausedBadge').hidden = !ctl.paused;
  const alive = !!s.loop?.last_iteration_at && Date.now() / 1000 - s.loop.last_iteration_at < 3 * s.poll_seconds + 30;
  $('pDot').classList.toggle('on', alive);
  $('pOffline').hidden = !s.offline;
  $('pPauseBtn').textContent = ctl.paused ? 'Resume trading' : 'Pause trading'; $('pPauseBtn').className = 'btn ' + (ctl.paused ? 'go' : '');
  $('pKillBtn').textContent = kill.on ? 'Reset kill switch' : 'Kill switch';
  const models = Object.values(s.models || {}), unlocked = models.filter(m => m.trading_unlocked).length;
  const kinds = [...new Set(models.map(m => m.kind === 'neural' ? `neural network ${(m.hidden || []).join('-')}` : 'linear'))].join(', ');
  const trading = kill.on ? 'kill switch ON' : ctl.paused ? 'trading paused (still learning)' : !models.length ? 'no models yet'
    : unlocked === models.length ? 'trading on every coin' : unlocked ? `trading ${unlocked} of ${models.length} coins (the rest are proving predictions)` : 'trading locked until predictions prove accurate';
  $('pStrip').className = 'status-strip ' + (!alive ? 'warn' : kill.on ? 'warn' : 'ready');
  $('pStripText').textContent = alive ? `Running — ${kinds || 'models loading'} · ${trading} · ${s.bar_interval} bars, predicts ${s.horizon_bars} bars ahead · loop ${ago(s.loop.last_iteration_at)}`
    : `PCBP's loop hasn't run for a while (last ${ago(s.loop?.last_iteration_at)}). Check its container log.`;
  try {
    if (pTab === 'overview') await pOverview(s);
    else if (pTab === 'trades') await pTrades();
    else if (pTab === 'predictions') await pPredictions();
    else if (pTab === 'learning') await pLearning();
    else if (pTab === 'settings') await pSettings();
    else if (pTab === 'checks') await pChecks();
    else if (pTab === 'logs') await pJournal();
  } catch (e) { toast(`PCBP ${pTab}: ${e.message}`); }
}

async function pOverview(s) {
  const a = s.account || {}, models = s.models || {}, ms = Object.values(models);
  $('pInfo').textContent = `v${s.version} · coins ${(s.symbols || []).join(', ')} · data in ${s.data_dir || ''}`;
  const [eq, tr, v] = await Promise.all([pApi('equity').catch(() => []), pApi('trades').catch(() => null), pApi('validate').catch(() => null)]);
  const sm = tr?.summary || {};
  const ra = ms.filter(m => m.outcomes >= 50).map(m => m.rolling_accuracy);
  $('pKpis').innerHTML = kpiHtml([
    ['Equity', a.error ? '—' : usd(a.equity), a.error ? esc(a.error) : `cash ${usd(a.cash)} · ${esc(a.mode || '')}`],
    ['Closed-trade P&L', sm.trips ? `<span class="${cls(sm.pnl)}">${usd(sm.pnl)}</span>` : '—', sm.trips ? `${sm.trips} round trips · after ${tr.fee_bps} bps fees per side` : 'no closed trades yet'],
    ['Trade win rate', sm.trips ? pct(sm.win_rate) : '—', sm.trips ? `avg ${pct(sm.avg_net_return, 2)} net per trade` : ''],
    ['Recent direction accuracy', ra.length ? pct(ra.reduce((x, y) => x + y, 0) / ra.length) : '—', '50% = coin flip · ' + ms.map(m => (m.outcomes || 0).toLocaleString()).join(' / ') + ' graded'],
    ['Models', ms.length ? (ms.every(m => m.kind === 'neural') ? 'neural network' : ms.map(m => m.kind).join(', ')) : '—',
      ms.some(m => m.migrated_from) ? `migrated from ${[...new Set(ms.map(m => m.migrated_from).filter(Boolean))].join(', ')}` : `${ms.reduce((n, m) => n + (m.n_updates || 0), 0).toLocaleString()} learning updates`],
    ['Kill switch', pKillTxt(s), s.kill_switch?.reason || ''],
  ]);
  pEqChart.data.labels = eq.map(r => dt(r.ts)); pEqChart.data.datasets[0].data = eq.map(r => r.equity); pEqChart.update();
  $('pEqNote').textContent = eq.length ? `${eq.length} samples, one every 5 minutes while PCBP trades.` : 'PCBP starts recording equity every 5 minutes with this version.';
  pAccChart.data.datasets = accDatasets(models); pAccChart.update();
  $('pAccNote').textContent = '50% = coin flip. Each point is the share of recent predictions whose direction was right.';
  const D = s.decisions || {}, G = s.gates || {};
  $('pDecTbl').innerHTML = '<tr><th>Coin</th><th>Price</th><th>Predicted move</th><th>Needs</th><th>Decision</th><th>When</th></tr>' + (s.symbols || []).map(k => {
    const d = D[k], g = G[k] || {};
    if (!d) return `<tr><td>${esc(k)}</td><td colspan="5" class="muted">warming up (needs 30 bars)</td></tr>`;
    const act = d.action === 'locked' ? `<span class="pill" title="${esc((d.reasons || []).join('; '))}">locked</span>` : d.action === 'vetoed' ? `<span class="pill loss" title="${esc((d.reasons || []).join('; '))}">vetoed</span>`
      : d.action === 'buy' || d.action === 'sell' ? `<span class="pill buy">${d.action.toUpperCase()}</span>` : `<span class="pill">${esc(d.action)}</span>`;
    return `<tr><td>${esc(k)}</td><td class="num">${px(d.price)}</td><td class="num">${ret(d.predicted_return)}</td>
      <td class="num">${g.threshold == null ? '<span class="muted small" title="recent accuracy at or below 50%: no edge to trade on">no edge yet</span>' : '±' + (g.threshold * 100).toFixed(3) + '%'}</td><td>${act}</td><td>${ago(d.ts)}</td></tr>`;
  }).join('');
  $('pChecks').innerHTML = v ? checkList(v) : '<p class="muted">—</p>';
  $('pPos2').innerHTML = '<tr><th>Coin</th><th>Qty</th><th></th></tr>' + (Object.entries(a.positions || {}).map(([k, q]) =>
    `<tr><td>${esc(k)}</td><td class="num">${(+q).toPrecision(6)}</td><td><button class="btn" data-pclose="${esc(k)}">Close</button></td></tr>`).join('')
    || '<tr><td colspan="3" class="muted">No open positions</td></tr>');
}
const pKillTxt = (s) => s.kill_switch?.on ? '<span class="neg">ON</span>' : 'clear';

async function pTrades() {
  const t = await pApi('trades'), sm = t.summary || {}, trips = t.trips || [];
  $('pTradeKpis').innerHTML = kpiHtml([
    ['Round trips', (sm.trips || 0).toLocaleString(), t.journal_since ? `journal since ${dt(t.journal_since)}` : ''],
    ['Net P&L', sm.trips ? `<span class="${cls(sm.pnl)}">${usd(sm.pnl)}</span>` : '—', `after ${t.fee_bps} bps fees per side`],
    ['Win rate', sm.trips ? pct(sm.win_rate) : '—', sm.trips ? `${sm.wins} won` : ''],
    ['Avg net per trade', sm.trips ? pct(sm.avg_net_return, 2) : '—', ''],
    ['Avg hold', sm.avg_hold_seconds != null ? dur(sm.avg_hold_seconds) : '—', ''],
    ['Learned from', (sm.learned || 0).toLocaleString(), 'closed trades used as lessons'],
  ]);
  const asc = trips.slice().reverse(); let c = 0;
  pPnlChart.data.labels = asc.map(x => dt(x.exit_ts)); pPnlChart.data.datasets[0].data = asc.map(x => (c += x.pnl)); pPnlChart.update();
  $('pSymTbl').innerHTML = '<tr><th>Coin</th><th>Trips</th><th>Win rate</th><th>P&amp;L</th></tr>' + (Object.entries(sm.by_symbol || {}).map(([k, b]) =>
    `<tr><td>${esc(k)}</td><td class="num">${b.trips}</td><td class="num">${pct(b.wins / b.trips)}</td><td class="num ${cls(b.pnl)}">${usd(b.pnl)}</td></tr>`).join('') || '<tr><td colspan="4" class="muted">None yet</td></tr>');
  $('pOpenTbl').innerHTML = '<tr><th>Coin</th><th>Qty</th><th>Entry</th><th>Since</th></tr>' + ((t.open || []).map(o =>
    `<tr><td>${esc(o.symbol)}</td><td class="num">${(+o.qty).toPrecision(5)}</td><td class="num">${px(o.entry_price)}</td><td>${ago(o.entry_ts)}</td></tr>`).join('') || '<tr><td colspan="4" class="muted">Nothing open</td></tr>');
  $('pTripTbl').innerHTML = '<tr><th>Closed</th><th>Coin</th><th>Qty</th><th>Entry</th><th>Exit</th><th>Net</th><th>P&amp;L</th><th>Held</th><th>Why it closed</th><th>Lesson</th></tr>' + (trips.slice(0, 300).map(x =>
    `<tr><td>${dt(x.exit_ts)}</td><td>${esc(x.symbol)}</td><td class="num">${(+x.qty).toPrecision(5)}</td><td class="num">${px(x.entry_price)}</td><td class="num">${px(x.exit_price)}</td>
     <td class="num">${ret(x.net_return, 2)}</td><td class="num ${cls(x.pnl)}">${usd(x.pnl)}</td><td>${dur(x.held_seconds)}</td><td class="small">${esc(x.exit_reason)}</td>
     <td>${x.learned ? '<span class="pill win">learned</span>' : x.learned === false ? '<span class="pill">not used</span>' : '<span class="muted small">before trade learning</span>'}</td></tr>`).join('')
    || '<tr><td colspan="10" class="muted">No closed trades yet. PCBP buys only once a coin\'s predictions have proven accurate.</td></tr>');
  $('pTripNote').textContent = `Rebuilt from PCBP's whole journal, including trades from before it learned from them. P&L is at the bar price with ${t.fee_bps} bps fees per side (PCBP's fee setting), not Alpaca's fills.`;
}

async function pPredictions() {
  const sym = $('pPredSym').value, r = await pApi('predictions?limit=3000' + (sym ? '&symbol=' + encodeURIComponent(sym) : ''));
  const opts = (P?.symbols || []);
  if ($('pPredSym').options.length !== opts.length + 1) $('pPredSym').innerHTML = '<option value="">All coins</option>' + opts.map(o => `<option>${esc(o)}</option>`).join('');
  $('pPredSym').value = sym;
  const o = r.overall || {}, rows = r.rows || [];
  $('pPredKpis').innerHTML = kpiHtml([
    ['Graded (shown)', (o.n || 0).toLocaleString(), `each checked ${r.horizon_bars} × ${r.bar_interval} after it was made`],
    ['Direction right', o.n ? pct(o.hit_rate) : '—', '50% = coin flip'],
    ['On trade signals', o.signal_hit_rate != null ? pct(o.signal_hit_rate) : '—', o.n ? `${o.signals} predictions cleared the trade gate` : ''],
    ['Average miss', o.n ? (o.mae * 100).toFixed(3) + '%' : '—', 'predicted vs actual move'],
    ['Waiting', (r.pending || []).length, 'not graded yet'],
  ]);
  const per = r.summary || {}, keys = Object.keys(per).filter(k => per[k].n);
  const hours = [...new Set(keys.flatMap(k => per[k].hourly.map(h => h.ts)))].sort((a, b) => a - b).slice(-72);
  pHourChart.data.labels = hours.map(h => dt(h));
  pHourChart.data.datasets = keys.map((k, i) => { const m = Object.fromEntries(per[k].hourly.map(h => [h.ts, h.hit_rate]));
    return {label: k, data: hours.map(h => m[h] ?? null), borderColor: PCOL[i % PCOL.length], backgroundColor: PCOL[i % PCOL.length], borderWidth: 2, pointRadius: 0, spanGaps: true, tension: .2}; });
  pHourChart.update();
  pSizeChart.data.labels = ['smallest', '2', '3', '4', 'largest'];
  pSizeChart.data.datasets = keys.map((k, i) => ({label: k, data: per[k].by_size.map(b => b.hit_rate), backgroundColor: PCOL[i % PCOL.length], borderRadius: 3}));
  pSizeChart.update();
  $('pPredTbl').innerHTML = '<tr><th>Graded</th><th>Coin</th><th>Predicted</th><th>Actual</th><th>Right?</th><th>Bot did</th></tr>' + (rows.slice(0, 300).map(x =>
    `<tr><td>${dt(x.at)}</td><td>${esc(x.symbol)}</td><td class="num">${ret(x.pred)}</td><td class="num">${ret(x.actual)}</td>
     <td>${x.hit ? '<span class="pill win">right</span>' : '<span class="pill loss">wrong</span>'}</td><td class="small">${esc(x.action || '')}</td></tr>`).join('')
    || '<tr><td colspan="6" class="muted">PCBP records graded predictions from this version on. The first ones appear a few minutes after it restarts.</td></tr>');
  $('pPendTbl').innerHTML = '<tr><th>Made</th><th>Coin</th><th>Predicted</th><th>Graded</th><th>Bot did</th></tr>' + ((r.pending || []).slice(0, 200).map(x =>
    `<tr><td>${dt(x.ts)}</td><td>${esc(x.symbol)}</td><td class="num">${ret(x.pred)}</td><td>${ago(x.matures_at)}</td><td class="small">${esc(x.action || '')}</td></tr>`).join('') || '<tr><td colspan="5" class="muted">None</td></tr>');
}

async function pLearning() {
  const L = await pApi('learning'), M = L.models || {};
  const f = (v, d = 4) => v == null ? '—' : (+v).toPrecision(d);
  $('pModelCards').innerHTML = Object.values(M).map(m => {
    const u = m.unlock || {}, w1 = u.needed ? Math.min(100, 100 * u.outcomes / u.needed) : 100, w2 = Math.max(0, Math.min(100, 100 * (m.rolling_accuracy - 0.5) / Math.max(1e-9, u.accuracy_needed - 0.5)));
    return `<div class="card mcard"><div class="row between"><h3>${esc(m.symbol)}</h3>
      <span>${m.kind === 'neural' ? '<span class="pill buy">neural network</span>' : '<span class="pill">linear</span>'} ${m.migrated_from ? `<span class="pill">migrated from ${esc(m.migrated_from)}</span>` : ''}
      ${m.trading_unlocked ? '<span class="pill win">trading unlocked</span>' : '<span class="pill">proving predictions</span>'}</span></div>
      <p class="small" style="margin:0 0 10px">${esc(m.architecture)}${m.network_share != null ? ` · ${pct(m.network_share, 0)} of each prediction comes from the network` : ''}</p>
      ${u.on ? `<div class="gate-row"><span>Graded predictions</span><span class="muted small">${(u.outcomes || 0).toLocaleString()} of ${(u.needed || 0).toLocaleString()}</span><span class="progress"><i style="width:${w1.toFixed(0)}%;${w1 >= 100 ? 'background:var(--green)' : ''}"></i></span></div>
      <div class="gate-row"><span>Recent direction accuracy</span><span class="muted small">${pct(m.rolling_accuracy)} of ${pct(u.accuracy_needed, 0)} needed</span><span class="progress"><i style="width:${w2.toFixed(0)}%;${m.rolling_accuracy >= u.accuracy_needed ? 'background:var(--green)' : ''}"></i></span></div>` : '<p class="muted small">Trading lockout is off.</p>'}
      <div class="kvs" style="margin-top:10px">
        <span>Direction right (all time)</span><span>${pct(m.directional_accuracy)} of ${(m.outcomes || 0).toLocaleString()}</span>
        <span>Learning updates</span><span>${(m.n_updates || 0).toLocaleString()}</span>
        <span>Trade lessons</span><span>${m.trade_lessons} (${m.trade_wins} won)</span>
        <span>Trade gate</span><span>${m.threshold == null ? 'no edge yet: accuracy at or below 50%' : `±${(m.threshold * 100).toFixed(3)}% (${esc(m.gate)})`}</span>
        <span>Learning rate</span><span>${f(m.learning_rate, 3)} (decay ${f(m.lr_decay, 5)})</span>
        <span>Regularisation</span><span>L2 ${f(m.l2_reg, 2)}${m.nn_l2 != null ? ` · network ${f(m.nn_l2, 2)}` : ''}</span>
        <span>Average miss</span><span>${m.mae != null ? (m.mae * 100).toFixed(3) + '%' : '—'}</span>
        <span>Checkpoint</span><span>${esc(m.checkpoint?.file)} · saved ${ago(m.checkpoint?.saved_at)}</span>
      </div></div>`;
  }).join('') || '<div class="card muted">No models yet</div>';
  pAccChart2.data.datasets = accDatasets(M); pAccChart2.update();
  $('pMigTbl').innerHTML = '<tr><th>When</th><th>Coin</th><th>What</th></tr>' + ((L.migrations || []).map(e => {
    const {ts, type, symbol, ...rest} = e;
    return `<tr><td>${dt(ts)}</td><td>${esc(symbol || '')}</td><td class="small wrap">${esc(Object.entries(rest).map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : v}`).join(' · '))}</td></tr>`;
  }).join('') || `<tr><td colspan="3" class="muted">No migrations in the journal${L.journal_since ? ` (since ${dt(L.journal_since)})` : ''}. ${Object.values(M).every(m => m.kind === 'neural') ? 'Every model is a neural network.' : ''}</td></tr>`);
  $('pBakTbl').innerHTML = '<tr><th>File</th><th>Saved</th><th>Size</th></tr>' + ((L.backups || []).map(b =>
    `<tr><td class="mono small">${esc(b.file)}</td><td>${dt(b.at)}</td><td class="num">${(b.bytes / 1024).toFixed(1)} KB</td></tr>`).join('') || '<tr><td colspan="3" class="muted">No backups: nothing has been migrated yet</td></tr>');
}

async function pSettings() {
  const r = await pApi('settings');
  pSetRows = r.settings || [];
  if (!pSetTouched) {
    const groups = [...new Set(pSetRows.map(x => x.group))];
    $('pSetForm').innerHTML = groups.map(g => `<h3 style="margin:14px 0 8px">${esc(g)}</h3><div class="form">` + pSetRows.filter(x => x.group === g).map(x => {
      const id = 'ps_' + x.key, ov = x.override;
      const input = x.type === 'bool'
        ? `<select id="${id}" class="btn"><option value="">config.yaml (${x.config ? 'on' : 'off'})</option><option value="true" ${ov === true ? 'selected' : ''}>on</option><option value="false" ${ov === false ? 'selected' : ''}>off</option></select>`
        : `<input id="${id}" type="number" step="any" min="${x.min}" max="${x.max}" value="${ov ?? ''}" placeholder="${x.config}">`;
      return `<div class="field"><label for="${id}">${esc(x.label)}</label>${input}<small>now ${x.type === 'bool' ? (x.value ? 'on' : 'off') : x.value} · config.yaml ${x.type === 'bool' ? (x.config ? 'on' : 'off') : x.config}${x.type !== 'bool' ? ` · allowed ${x.min}–${x.max}` : ''}${x.help ? ' · ' + esc(x.help) : ''}</small></div>`;
    }).join('') + '</div>').join('');
    $('pSetForm').querySelectorAll('input,select').forEach(el => { el.disabled = !isAdmin(); el.addEventListener('input', () => pSetTouched = true); el.addEventListener('change', () => pSetTouched = true); });
  }
  $('pSetMsg').textContent = r.updated_by ? `Last changed by ${r.updated_by} ${ago(r.updated_at)}.` : '';
  $('pFixedTbl').innerHTML = (r.fixed || []).map(x => `<tr><td>${esc(x.label)}</td><td class="mono small">${esc(Array.isArray(x.value) ? x.value.join(', ') : String(x.value))}</td></tr>`).join('');
}
$('pSetSave').onclick = () => act(async () => {
  const body = {};
  for (const x of pSetRows) {
    const el = $('ps_' + x.key); if (!el) continue;
    const v = el.value, cur = x.override;
    const next = v === '' ? null : x.type === 'bool' ? v === 'true' : Number(v);
    if (next !== cur) body[x.key] = next;
  }
  if (!Object.keys(body).length) return toast('Nothing changed');
  await pApi('settings', body); pSetTouched = false; await pSettings();
}, 'PCBP settings saved — applied on its next bar');

async function pChecks() {
  const c = await pApi('checks');
  $('pChecks2').innerHTML = checkList(c.validate);
  $('pVetoSum').innerHTML = `<p class="small" style="margin:0 0 8px">${c.vetoes_24h.toLocaleString()} trades the risk gate refused in the last 24 hours, by reason:</p>`;
  $('pVetoTbl').innerHTML = (c.veto_reasons_24h || []).map(([r, n]) => `<tr><td class="small wrap">${esc(r)}</td><td class="num">${n.toLocaleString()}</td></tr>`).join('') || '<tr><td class="muted">None</td></tr>';
  $('pVetoRecent').innerHTML = '<tr><th>When</th><th>Coin</th><th>Why</th></tr>' + ((c.recent_vetoes || []).map(v => `<tr><td>${dt(v.ts)}</td><td>${esc(v.symbol)}</td><td class="small wrap">${esc((v.reasons || []).join('; '))}</td></tr>`).join('') || '<tr><td colspan="3" class="muted">None</td></tr>');
  $('pLockTbl').innerHTML = '<tr><th>When</th><th>Coin</th><th>Change</th><th>Why</th></tr>' + ((c.locks || []).map(e => `<tr><td>${dt(e.ts)}</td><td>${esc(e.symbol)}</td>
    <td>${e.type === 'trading_unlocked' ? '<span class="pill win">unlocked</span>' : '<span class="pill">locked</span>'}</td><td class="small wrap">${esc((e.reasons || []).join('; ') || `accuracy ${pct(e.rolling_accuracy)} over ${e.outcomes}`)}</td></tr>`).join('') || '<tr><td colspan="4" class="muted">None yet</td></tr>');
  const ctl = [...(c.controls || []), ...(c.settings_changes || [])].sort((x, y) => y.ts - x.ts).slice(0, 80);
  $('pCtlTbl').innerHTML = '<tr><th>When</th><th>Who</th><th>What</th></tr>' + (ctl.map(e => `<tr><td>${dt(e.ts)}</td><td>${esc(e.by || '')}</td><td class="small wrap">${esc(e.type === 'settings'
    ? 'settings: ' + Object.entries(e.changes || {}).map(([k, v]) => `${k} ${v[0]} → ${v[1]}`).join(', ') : e.action + (e.reason ? ' · ' + e.reason : ''))}</td></tr>`).join('') || '<tr><td colspan="3" class="muted">None</td></tr>');
  const bad = [...(c.bad_bars || []).map(b => ({ts: b.ts, what: `bad bar for ${b.symbol}: close ${b.close}`})), ...(c.loop_errors || []).map(e => ({ts: e.ts, what: e.message}))].sort((x, y) => y.ts - x.ts);
  $('pBadTbl').innerHTML = '<tr><th>When</th><th>What</th></tr>' + (bad.map(b => `<tr><td>${dt(b.ts)}</td><td class="small wrap">${esc(b.what)}</td></tr>`).join('') || '<tr><td colspan="2" class="muted">None</td></tr>');
}

async function pJournal() {
  const t = $('pJType').value, q = $('pJq').value.trim();
  const rows = await pApi(`journal?limit=400${t ? '&type=' + encodeURIComponent(t) : ''}${q ? '&q=' + encodeURIComponent(q) : ''}`);
  $('pJournal').innerHTML = '<tr><th>When</th><th>Type</th><th>Coin</th><th>Details</th></tr>' + (rows.slice().reverse().map(r => {
    const {ts, type, symbol, ...rest} = r;
    const d = type === 'trade' ? `${rest.side} ${rest.qty} @ ${px(+rest.price)} · predicted ${(+rest.predicted_return * 100).toFixed(3)}% · ${rest.mode || ''}`
      : type === 'trade_lesson' ? `closed ${px(+rest.entry_price)} → ${px(+rest.exit_price)} · ${(+rest.realized_return * 100).toFixed(3)}% after fees · ${rest.reason} · ${rest.learned ? 'learned' : 'not learned'}`
      : type === 'veto' ? `predicted ${(+rest.predicted_return * 100).toFixed(3)}% · ${(rest.reasons || []).join('; ')}`
      : type === 'control' ? `${rest.action} by ${rest.by}${rest.reason ? ' · ' + rest.reason : ''}`
      : type === 'settings' ? `by ${rest.by}: ` + Object.entries(rest.changes || {}).map(([k, v]) => `${k} ${v[0]} → ${v[1]}`).join(', ')
      : JSON.stringify(rest);
    return `<tr><td>${dt(ts)}</td><td><span class="pill ${type === 'trade' ? 'buy' : type === 'veto' ? 'loss' : ''}">${esc(type)}</span></td><td>${esc(symbol || '')}</td><td class="wrap small">${esc(d)}</td></tr>`;
  }).join('') || '<tr><td colspan="4" class="muted">Nothing matches</td></tr>');
}
$('pJType').onchange = pJournal; $('pJGo').onclick = pJournal; $('pJq').addEventListener('keydown', e => { if (e.key === 'Enter') pJournal(); });
$('pPredSym').onchange = pPredictions;
$('pPauseBtn').onclick = () => act(() => pApi('control/pause', {paused: !P.control.paused}), P?.control?.paused ? 'PCBP resumed' : 'PCBP paused');
$('pKillBtn').onclick = () => {
  if (P.kill_switch.on) return confirm('Reset PCBP\'s kill switch? It can trade again on its next bar.') && act(() => pApi('control/kill', {on: false}), 'PCBP kill switch reset');
  const reason = prompt('Kill switch for PCBP. Reason (optional):', '');
  if (reason !== null) act(() => pApi('control/kill', {on: true, reason}), 'PCBP kill switch ON');
};
$('pCloseAll').onclick = () => confirm('Close every PCBP position now?') && act(() => pApi('control/close', {}), 'PCBP positions closed');
$('pPos2').onclick = (e) => { const s = e.target.dataset.pclose; if (s && confirm(`Close PCBP's ${s} position?`)) act(() => pApi('control/close', {symbol: s}), `${s} closed`); };

// ---------- system ----------
const mb = (b) => b == null ? '—' : b > 1e9 ? (b / 1e9).toFixed(1) + ' GB' : (b / 1e6).toFixed(1) + ' MB';
let bkTouched = false;
async function refreshSystem() {
  const [s, b] = await Promise.all([api('/api/hub/system', undefined, {raw: true}), api('/api/backups', undefined, {raw: true})]);
  const h = s.health, lat = b.status.latest;
  $('sysKpis').innerHTML = [
    ['CPTB', h.cptb.connected ? (h.cptb.up ? 'up' : 'DOWN') : 'not connected', h.cptb.ms != null ? `${h.cptb.ms} ms` : (h.cptb.error || '')],
    ['PCBP', h.pcbp.connected ? (h.pcbp.up ? 'up' : 'DOWN') : 'not connected', h.pcbp.ms != null ? `${h.pcbp.ms} ms` : (h.pcbp.error || '')],
    ['Last backup', lat ? ago(lat.started_at) : 'never', lat ? (lat.ok ? `ok · ${mb(Object.values(lat.bots).reduce((n, x) => n + (x.bytes || 0), 0))}` : 'FAILED') : 'runs daily'],
    ['Backup disk free', b.status.disk ? mb(b.status.disk.free) : '—', b.status.disk ? `of ${mb(b.status.disk.total)}` : 'backups folder not mounted'],
    ['Alerts out', [s.alerts.discord && 'Discord', s.alerts.email && 'email'].filter(Boolean).join(' + ') || 'dashboard only', 'set on the Alerts page'],
    ['Version', s.version, s.timezone],
  ].map(([t, v, d]) => `<div class="card kpi"><h3>${t}</h3><div class="v">${esc(v)}</div><div class="s">${esc(d)}</div></div>`).join('');
  $('bkNote').textContent = b.status.running ? 'A backup is running…' : `${b.backups.length} backups kept in ${b.status.dir}. Each holds all three bots' data, copied safely while they run.`;
  $('bkRun').disabled = b.status.running;
  $('bkTbl').innerHTML = '<tr><th>When</th><th>Result</th><th>Why</th><th>Files</th><th>Download</th></tr>' + (b.backups.map(x =>
    `<tr><td>${dt(x.started_at)}</td><td>${x.ok ? '<span class="pill win">ok</span>' : `<span class="pill loss" title="${esc(x.error || '')}">failed</span>`}</td><td class="muted small">${esc(x.reason)}</td>
     <td class="small">${Object.entries(x.bots).map(([k, v]) => `${esc(BOTS[k] || k)} ${mb(v.bytes)}${(v.skipped || []).length ? ` <span class="muted" title="${esc(v.skipped.join('\n'))}">(${v.skipped.length} skipped)</span>` : ''}`).join(' · ')}</td>
     <td class="small">${Object.entries(x.bots).filter(([, v]) => v.archive).map(([k]) => `<a href="${BASE}/api/backups/${esc(x.name)}/${k}.tar.gz">${k}</a>`).join(' · ')}</td></tr>`).join('')
    || '<tr><td colspan="5" class="muted">No backups yet</td></tr>');
  if (!bkTouched) { $('bkHour').value = b.settings.hour; $('bkKeep').value = b.settings.keep_days; }
  const sec = s.security;
  const yes = (ok, t, f) => ok ? `<span class="light ok"></span>${t}` : `<span class="light warn"></span>${f}`;
  $('sysSec').innerHTML = `<table>
    <tr><td>${yes(sec.require_2fa, '2FA required for every account', '2FA optional (REQUIRE_2FA=false)')}</td></tr>
    <tr><td>${yes(sec.cookie_secure, 'Secure (HTTPS-only) cookies', 'Cookies not HTTPS-only (set COOKIE_SECURE=true behind Traefik)')}</td></tr>
    <tr><td>${yes(sec.cptb_token_set, 'CPTB internal key set', 'CPTB_TOKEN missing or under 16 characters')}</td></tr>
    <tr><td>${yes(sec.pcbp_token_set, 'PCBP internal key set', 'PCBP_TOKEN missing or under 16 characters')}</td></tr>
    <tr><td class="muted small">Forwarded IPs trusted from: ${esc(sec.forwarded_allow_ips)}</td></tr></table>`;
  const m = s.monitor;
  $('sysMon').innerHTML = `<p class="small">${m.running ? '<span class="light ok"></span>running' : '<span class="light fail"></span>stopped'} · last pass ${ago(m.last_run)}</p>` +
    (m.errors.length ? `<div class="log small">${m.errors.map(e => `<div class="error">${esc(e)}</div>`).join('')}</div>` : '');
  $('sysDisk').innerHTML = '<tr><th>Folder</th><th>Used</th><th>Free on disk</th></tr>' + Object.entries(s.disks).map(([k, d]) =>
    `<tr><td>${esc(k)} <span class="muted small">${esc(d.path)}</span></td><td class="num">${d.missing ? 'not mounted' : mb(d.used_by_folder)}</td><td class="num">${d.missing ? '' : mb(d.free)}</td></tr>`).join('');
  const mig = Object.entries(s.migrations);
  $('sysMig').innerHTML = mig.length ? '<tr><th>Bot</th><th>Result</th><th>When</th></tr>' + mig.map(([k, r]) =>
    `<tr><td>${esc(BOTS[k] || k)}</td><td class="wrap small">${esc(r.result || '')}${r.databases ? ' · ' + esc(JSON.stringify(r.databases)) : ''}</td><td>${dt(r.at || r.finished_at)}</td></tr>`).join('')
    : '<tr><td class="muted">No migration records (the stack was set up fresh, or the migrate step hasn\'t run)</td></tr>';
}
['bkHour', 'bkKeep'].forEach(id => $(id).addEventListener('input', () => bkTouched = true));
$('bkSave').onclick = () => act(async () => { await api('/api/backups/settings', {hour: Number($('bkHour').value), keep_days: Number($('bkKeep').value)}, {raw: true}); bkTouched = false; }, 'Backup schedule saved');
$('bkRun').onclick = () => act(() => api('/api/backups/run', {}, {raw: true}), 'Backup started');

// ---------- users ----------
async function refreshUsers() {
  const rows = await api('/api/users', undefined, {raw: true});
  $('usrTbl').innerHTML = '<tr><th>User</th><th>Role</th><th>2FA</th><th>Status</th><th>Last sign-in</th><th></th></tr>' + rows.map(u => {
    const me = u.username === ME.username;
    return `<tr><td>${esc(u.username)}${me ? ' <span class="pill">you</span>' : ''}</td>
      <td>${me ? esc(u.role) : `<select class="btn" data-urole="${u.id}"><option ${u.role === 'admin' ? 'selected' : ''}>admin</option><option ${u.role === 'viewer' ? 'selected' : ''}>viewer</option></select>`}</td>
      <td>${u.totp_enabled ? '<span class="pill win">on</span>' : '<span class="pill">not set up</span>'}</td>
      <td>${u.disabled ? '<span class="pill loss">disabled</span>' : 'active'}</td><td>${u.last_login ? dt(u.last_login) : 'never'}</td>
      <td class="row">${me ? '' : `<button class="btn" data-ureset="${u.id}" data-name="${esc(u.username)}">Reset password</button>
        ${u.totp_enabled ? `<button class="btn" data-u2fa="${u.id}" data-name="${esc(u.username)}">Reset 2FA</button>` : ''}
        <button class="btn" data-udis="${u.id}" data-v="${u.disabled ? 0 : 1}">${u.disabled ? 'Enable' : 'Disable'}</button>
        <button class="btn danger" data-udel="${u.id}" data-name="${esc(u.username)}">Delete</button>`}</td></tr>`;
  }).join('');
}
$('usrTbl').onchange = (e) => { const id = e.target.dataset.urole; if (id) act(() => api(`/api/users/${id}`, {role: e.target.value}, {raw: true}), 'Role changed'); };
$('usrTbl').onclick = (e) => {
  const t = e.target, d = t.dataset;
  if (d.ureset) { const pw = prompt(`New temporary password for ${d.name} (10+ characters):`); if (pw) act(() => api(`/api/users/${d.ureset}`, {password: pw}, {raw: true}), 'Password reset — they are signed out'); }
  if (d.u2fa && confirm(`Reset 2FA for ${d.name}? They set it up again at their next sign-in.`)) act(() => api(`/api/users/${d.u2fa}`, {reset_2fa: true}, {raw: true}), '2FA reset');
  if (d.udis) act(() => api(`/api/users/${d.udis}`, {disabled: d.v === '1'}, {raw: true}), d.v === '1' ? 'User disabled' : 'User enabled');
  if (d.udel && confirm(`Delete ${d.name}? This can't be undone (their audit history is kept).`)) act(() => api(`/api/users/${d.udel}/delete`, {}, {raw: true}), 'User deleted');
};
$('nuAdd').onclick = () => act(async () => {
  await api('/api/users', {username: $('nuName').value.trim(), password: $('nuPw').value, role: $('nuRole').value}, {raw: true});
  $('nuName').value = $('nuPw').value = '';
}, 'User added — they set up 2FA at first sign-in');

// ---------- audit ----------
let auRows = [];
async function refreshAudit(more) {
  const q = new URLSearchParams({limit: 200});
  if ($('auBot').value) q.set('bot', $('auBot').value);
  if ($('auUser').value.trim()) q.set('user_name', $('auUser').value.trim());
  if (more && auRows.length) q.set('before', auRows[auRows.length - 1].id);
  const rows = await api('/api/audit?' + q, undefined, {raw: true});
  auRows = more ? auRows.concat(rows) : rows;
  $('auMore').hidden = rows.length < 200;
  $('auTbl').innerHTML = '<tr><th>When</th><th>User</th><th>From</th><th>Bot</th><th>Action</th><th>Result</th><th>Details</th></tr>' + (auRows.map(a =>
    `<tr><td>${dt(a.ts)}</td><td>${esc(a.user)} <span class="muted small">${esc(a.role || '')}</span></td><td class="mono small">${esc(a.ip)}</td><td>${esc(BOTS[a.bot] || a.bot)}</td>
     <td class="mono small">${esc(a.action)}</td><td>${a.status === 'ok' ? '<span class="pill win">ok</span>' : `<span class="pill loss">${esc(a.status)}</span>`}</td>
     <td class="mono tiny wrap">${a.details ? esc(JSON.stringify(a.details)).slice(0, 300) : ''}</td></tr>`).join('') || '<tr><td colspan="7" class="muted">Nothing yet</td></tr>');
}
$('auGo').onclick = () => refreshAudit(false); $('auMore').onclick = () => refreshAudit(true);

// ---------- loop ----------
let viewBusy = false;
async function refreshView() {
  if (viewBusy) return; viewBusy = true;
  try {
    if (VIEW === 'overview') await refreshOverview();
    else if (VIEW === 'pcbp') await refreshPcbp();
    else if (VIEW === 'alerts') await refreshAlerts();
    else if (VIEW === 'system') await refreshSystem();
    else if (VIEW === 'users') await refreshUsers();
    else if (VIEW === 'audit' && !auRows.length) await refreshAudit(false);
  } catch (e) { if (e.message !== 'logged out') toast(e.message, true); }
  viewBusy = false;
}
async function tick() {
  if (VIEW === 'bot') await refresh(); else await refreshView();
}
async function dotsLoop() {  // keep the nav's status dots fresh whatever page is open
  if (VIEW !== 'overview') try { dots(await api('/api/hub/overview', undefined, {raw: true})); } catch (e) {}
  setTimeout(dotsLoop, 60000);
}
(async function start() {
  try { await loadMe(); } catch (e) { return; }
  if (gateShown) await new Promise(res => { gateDone = res; });  // nothing loads until 2FA is set up
  notifyState();
  let v = location.hash.slice(1);
  if (!v) try { v = localStorage.getItem('hub.view') || ''; } catch (e) {}
  const ok = ['overview', 'hub', 'cptb', 'pcbp', 'alerts'].concat(isAdmin() ? ['system', 'users', 'audit'] : []);
  showView(ok.includes(v) ? v : 'overview');
  pollAlerts(); setInterval(pollAlerts, 15000);
  setTimeout(dotsLoop, 60000);
  (async function loop() {
    await tick();
    const fast = VIEW === 'bot' && $('botStatus').classList.contains('busy');
    setTimeout(loop, fast ? 3000 : VIEW === 'audit' || VIEW === 'users' ? 30000 : 10000);
  })();
})();
