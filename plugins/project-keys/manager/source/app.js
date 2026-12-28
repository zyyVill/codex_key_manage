'use strict';
const $ = id => document.getElementById(id);
const pending = new Map(); let requestId = 0;
let panelToken = '';
if (typeof location !== 'undefined' && location.protocol === 'http:' && location.hostname === '127.0.0.1') {
  panelToken = location.hash.slice(1) || sessionStorage.getItem('cpk-panel-token') || '';
  if (panelToken) sessionStorage.setItem('cpk-panel-token', panelToken);
  // A reload can reuse this tab's token; keep it out of copied URLs/referrers.
  if (location.hash) history.replaceState(null, '', location.pathname);
}
window.receiveNative = data => {
  const item = pending.get(data.requestId); if (!item) return;
  clearTimeout(item.timer); pending.delete(data.requestId);
  data.ok ? item.resolve(data.result) : item.reject(new Error(data.error || '操作未完成'));
};
function rpc(payload) {
  const timeout = payload.action === 'initialize' ? 75000 : 45000;
  if (panelToken) {
    return fetch('/api', { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + panelToken },
      body: JSON.stringify(payload), signal: AbortSignal.timeout(timeout), credentials: 'omit', cache: 'no-store' })
      .then(response => response.json()).then(data => {
        if (!data.ok) throw new Error(data.error || '页面连接中断，请从 Codex 插件重新打开。');
        return data.result;
      });
  }
  return new Promise((resolve, reject) => {
    const id = ++requestId;
    const timer = setTimeout(() => { pending.delete(id); reject(new Error('操作超时，请确认服务器连接后重试。')); }, timeout);
    pending.set(id, { resolve, reject, timer });
    if (window.webkit?.messageHandlers?.native) window.webkit.messageHandlers.native.postMessage({ requestId: id, payload });
    else if (window.CPK_TEST_RPC) window.CPK_TEST_RPC({ requestId: id, payload });
    else { clearTimeout(timer); pending.delete(id); reject(new Error('请从 Codex 的项目 Key 管理插件重新打开此页面。')); }
  });
}
let data = { projects: [], default: {} }, selected = null, filter = 'all', dirty = false, busy = false;
let loaded = null, keyMode = 'keep', generation = 0, refreshing = false;
const remoteCache = new Map();

function notice(text, kind = '') {
  $('notice').textContent = text; $('notice').className = 'notice ' + kind; $('notice').hidden = !text;
}
function setBusy(value) {
  busy = value;
  $('initialize').disabled = value;
  for (const id of ['save', 'reset', 'test', 'diagnose', 'repair', 'model-refresh', 'model-toggle', 'model', 'api-key', 'network', 'toggle-key', 'clear-key', 'key-visibility'])
    $(id).disabled = value || !loaded?.loaded || !loaded?.exists;
  $('base-url').disabled = $('api-key').disabled || isPaused();
}
function renderList() {
  const q = $('search').value.toLowerCase(); const target = $('projects'); target.replaceChildren();
  const rows = data.projects.filter(p => (filter === 'all' || p.remote === (filter === 'remote')) &&
    (p.name + ' ' + p.path + ' ' + p.host_name).toLowerCase().includes(q));
  $('project-count').textContent = String(data.projects.filter(p => !p.is_default).length);
  for (const p of rows) {
    const config = p.config || remoteCache.get(p.id); const custom = config?.managed;
    const row = document.createElement('button'); row.type = 'button';
    row.className = 'project ' + (selected?.id === p.id ? 'active ' : '') + (custom ? 'custom' : 'default');
    row.setAttribute('aria-pressed', String(selected?.id === p.id)); row.title = p.path;
    const icon = document.createElement('span'); icon.className = 'project-icon'; icon.textContent = p.is_default ? '◈' : p.remote ? '⇄' : '▱';
    const copy = document.createElement('span'); copy.className = 'project-copy';
    const name = document.createElement('strong'); name.textContent = p.name;
    const subtitle = document.createElement('small'); subtitle.textContent = p.host_name + ' · ' + (config?.key_paused ? '临时使用默认 Key' : custom ? '独立配置' : p.remote && !config ? '点击读取' : '默认配置');
    copy.append(name, subtitle); const dot = document.createElement('span'); dot.className = 'project-dot';
    row.append(icon, copy, dot); row.addEventListener('click', () => select(p)); target.append(row);
  }
  // Registered servers with no projects are informational, never dummy projects.
  for (const host of data.empty_hosts || []) {
    if (filter === 'local' || !host.name.toLowerCase().includes(q)) continue;
    const row = document.createElement('div'); row.className = 'project idle-host';
    const icon = document.createElement('span'); icon.className = 'project-icon'; icon.textContent = '⇄';
    const copy = document.createElement('span'); copy.className = 'project-copy';
    const name = document.createElement('strong'); name.textContent = host.name;
    const subtitle = document.createElement('small'); subtitle.textContent = '已初始化 · 暂无项目';
    copy.append(name, subtitle); row.append(icon, copy); target.append(row);
  }
  if (!target.children.length) { const empty = document.createElement('div'); empty.className = 'no-results'; empty.textContent = '没有匹配的项目'; target.append(empty); }
}
function renderAudit() {
  const rows = data.orphaned_projects || [];
  $('audit').hidden = !rows.length;
  $('audit-title').textContent = '待核对的本机配置（' + rows.length + '）';
  const list = $('audit-list');
  list.replaceChildren();
  for (const item of rows) {
    const row = document.createElement('li');
    const status = item.key_paused ? '独立 Key 已暂停' : item.has_key ? '已配置独立 Key' : '沿用默认 Key';
    row.textContent = item.name + ' · ' + status + ' · ' + item.path;
    list.append(row);
  }
}
function renderDefaults() {
  const defaults = selected?.remote ? loaded || {} : { default_base_url: data.default.base_url, default_provider: data.default.provider, default_model: data.default.default_model || data.default.model, default_source: data.default.auth_source };
  $('default-url').textContent = defaults.default_base_url || '—';
  $('default-provider').textContent = defaults.default_provider || '—';
  $('default-model').textContent = defaults.default_model || defaults.model || '—';
  $('default-source').textContent = defaults.default_source || selected?.host_name || '本机';
  $('defaults-caption').textContent = selected?.is_default ? '继承来源' : '当前默认配置';
  $('base-hint').textContent = isPaused() ? '上方保留原项目地址。当前使用主机默认接口。' : '默认接口 ' + (defaults.default_base_url || '未配置');
}
function keyAction() {
  if ($('api-key').value.trim()) return 'replace';
  return keyMode === 'keep' && !loaded?.has_key && !loaded?.key_paused ? 'default' : keyMode;
}
function isPaused() {
  return keyAction() === 'pause' || (keyAction() === 'keep' && loaded?.key_paused);
}
function effective() {
  const action = keyAction(), paused = isPaused();
  const saved = loaded?.has_key || loaded?.key_paused;
  const custom = action === 'replace' || action === 'resume' || (action === 'keep' && loaded?.has_key);
  const target = (!paused && $('base-url').value.trim()) || loaded?.default_base_url || '未设置接口';
  const billing = custom ? '项目 Key' : selected?.remote ? '服务器默认 Key' : '本机默认 Key';
  $('effective-text').textContent = (dirty ? '待验证' : '当前') + ' · ' + billing + ' 计费 · ' + target;
  $('toggle-key').hidden = !saved || action === 'replace' || action === 'default';
  $('toggle-key').textContent = paused ? '恢复项目 Key' : '临时使用默认 Key';
  $('clear-key').hidden = !saved || action === 'default';
  $('base-url').disabled = busy || !loaded?.loaded || paused;
  $('key-hint').textContent = action === 'default' && saved ? '保存后删除原项目 Key。' :
    action === 'replace' ? '验证通过后使用新 Key。' : paused ? '项目 Key 已保留，暂停期间使用主机默认连接。' :
    action === 'resume' ? '验证通过后恢复已保存的项目 Key。' : saved ? '已保存独立 Key，留空保留。' : selected?.remote
      ? '留空使用服务器默认 Key。若服务器未配置，请在此填写。'
      : '留空使用本机默认 Key。';
  $('dirty-label').textContent = dirty ? '有未保存的更改' : '';
  renderDefaults();
}
function hostOption(label, value) {
  const option = document.createElement('option');
  option.textContent = label; option.value = value;
  return option;
}
const modelInput = $('model'), modelMenu = $('model-picker'), modelToggle = $('model-toggle');
// A search fragment is temporary. Only a chosen or manually entered model goes to validation.
let catalogue = [], shownModels = [], activeModel = -1, draftModel = '', catalogueHint = '';
function closeModels() {
  modelMenu.hidden = true;
  modelInput.setAttribute('aria-expanded', 'false');
  modelInput.removeAttribute('aria-activedescendant');
  modelInput.value = draftModel;
  activeModel = -1;
}
function resetModelChoices() {
  closeModels();
  catalogue = []; shownModels = [];
  modelToggle.hidden = true;
  modelInput.placeholder = loaded?.default_model ? '留空，使用 ' + loaded.default_model : '留空，使用默认模型';
  $('model-hint').classList.toggle('model-error', false);
  if (catalogueHint) $('model-hint').textContent = catalogueHint;
  catalogueHint = '';
  modelMenu.replaceChildren();
}
function commitModel(value) {
  const changed = value !== draftModel;
  draftModel = value;
  closeModels();
  if (!changed) return;
  catalogueHint = '';
  $('model-hint').classList.toggle('model-error', false);
  dirty = true;
  $('model-hint').textContent = value ? '保存后本项目使用指定模型。清空后恢复默认模型。' : '将使用主机默认模型。';
  $('test-model').textContent = value || loaded?.default_model || loaded?.model || '未设置';
  notice(''); effective();
}
function highlightModel(index) {
  modelMenu.children[activeModel]?.classList.toggle('active', false);
  activeModel = index;
  const row = modelMenu.children[index];
  if (!row) return modelInput.removeAttribute('aria-activedescendant');
  row.classList.toggle('active', true);
  modelInput.setAttribute('aria-activedescendant', row.id);
  row.scrollIntoView({ block: 'nearest' });
}
function showModels(searching = false) {
  if (!catalogue.length || busy) return;
  const text = searching ? modelInput.value.trim() : '';
  const query = text.toLowerCase();
  shownModels = query ? catalogue.filter(name => name.toLowerCase().includes(query)) : ['', ...catalogue];
  const custom = !shownModels.length;
  if (custom) shownModels.push(text);
  const rows = shownModels.map((name, index) => {
    const row = document.createElement('div');
    row.id = 'model-option-' + index;
    row.setAttribute('role', 'option');
    row.setAttribute('aria-selected', String(name === draftModel));
    row.classList.toggle('inherit', !name);
    row.textContent = !name ? '使用默认模型' + (loaded?.default_model ? ' · ' + loaded.default_model : '')
      : custom ? '使用自定义模型「' + name + '」' : name;
    row.addEventListener('click', () => { commitModel(name); modelInput.focus(); });
    return row;
  });
  modelMenu.replaceChildren(...rows);
  modelMenu.hidden = false;
  modelInput.setAttribute('aria-expanded', 'true');
  const rect = modelInput.getBoundingClientRect();
  const below = window.innerHeight - rect.bottom;
  modelMenu.classList.toggle('above', below < modelMenu.offsetHeight + 12 && rect.top > below);
  modelMenu.scrollTop = 0;
  const target = searching ? query : draftModel.toLowerCase();
  const exact = shownModels.findIndex(name => name.toLowerCase() === target);
  highlightModel(exact >= 0 ? exact : query ? 0 : -1);
}
function openModels() {
  if (!catalogue.length || busy) return;
  modelInput.focus();
  modelInput.select();
  showModels();
}
function finishModelSearch() {
  if (modelMenu.hidden) return;
  const text = modelInput.value.trim();
  const exact = catalogue.find(name => name.toLowerCase() === text.toLowerCase());
  if (!text || exact) commitModel(exact || '');
  else closeModels();
}
modelToggle.addEventListener('mousedown', event => event.preventDefault());
modelMenu.addEventListener('mousedown', event => event.preventDefault());
modelToggle.addEventListener('click', () => modelMenu.hidden ? openModels() : closeModels());
modelInput.addEventListener('click', () => { if (modelMenu.hidden) openModels(); });
modelInput.addEventListener('blur', finishModelSearch);
modelInput.addEventListener('input', () => {
  if (catalogue.length) showModels(true);
  else commitModel(modelInput.value);
});
modelInput.addEventListener('keydown', event => {
  if (event.isComposing || event.keyCode === 229) return;
  if (!catalogue.length) {
    if (event.key === 'Enter') event.preventDefault();
    return;
  }
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault();
    if (modelMenu.hidden) {
      openModels();
      if (activeModel < 0) highlightModel(event.key === 'ArrowDown' ? 0 : shownModels.length - 1);
      return;
    }
    const delta = event.key === 'ArrowDown' ? 1 : -1;
    highlightModel(Math.max(0, Math.min(shownModels.length - 1, activeModel + delta)));
  } else if (event.key === 'Escape' && !modelMenu.hidden) {
    event.preventDefault(); closeModels(); modelInput.select();
  } else if (event.key === 'Enter') {
    event.preventDefault();
    if (!modelMenu.hidden && activeModel >= 0) commitModel(shownModels[activeModel]);
    else closeModels();
  }
});

function populate(config) {
  loaded = config; dirty = false; keyMode = 'keep';
  resetModelChoices();
  $('repair').hidden = true; $('diagnostic').hidden = true;
  $('base-url').value = config.base_url || ''; $('api-key').value = ''; $('api-key').type = 'password';
  draftModel = modelInput.value = config.model_override || '';
  $('model-hint').textContent = config.model_override ? '本项目使用独立模型。清空后恢复默认模型。'
    : '可直接用上方的地址和 Key 读取模型，无需先保存。';
  $('key-visibility').textContent = '显示';
  $('api-key').placeholder = config.has_key || config.key_paused ? '已保存独立 Key'
    : selected?.remote ? '留空，使用服务器默认 Key' : '留空，使用本机默认 Key';
  $('network').value = config.network || 'auto';
  $('test-model').textContent = config.model || '未设置';
  $('mode').textContent = config.key_paused ? '项目 Key 已暂停' : config.managed ? '独立配置' : '默认配置';
  $('mode').className = 'mode ' + (config.managed ? 'custom' : '');
  effective(); setBusy(false);
  if (config.error) notice(config.error, 'error');
  else if (config.exists === false) notice('项目目录暂不可访问。请先挂载磁盘或连接服务器后刷新。', 'warn');
  else if (config.managed && !config.enabled) notice('项目分配服务未启用，可能被 CC Switch 切换了配置。点击保存可重新启用。', 'warn');
}
let sshNoticeShown = false;
function updateSSHNotice(project) {
  const banner = $('shared-host');
  if (project.remote && selected?.id === project.id) return;
  banner.hidden = !project.remote || sshNoticeShown || !!data.ssh_notice_seen;
  if (banner.hidden) return;
  sshNoticeShown = true;
  // Remember the first viewing even when the user leaves without clicking ×.
  rpc({ action: 'mark_ssh_notice_seen' }).catch(() => {
    // Keep the session flag if the Mac's preferences directory is read-only.
  });
}
$('shared-host-close').addEventListener('click', () => { $('shared-host').hidden = true; });

async function select(p, force = false) {
  if (busy) return;
  if (!force && dirty && !confirm('当前项目的修改尚未保存，是否放弃修改并切换项目？')) return;
  updateSSHNotice(p);
  const epoch = ++generation; selected = p; loaded = null; dirty = false; notice(''); resetModelChoices();
  $('diagnostic').hidden = true;
  $('repair').hidden = true;
  $('editor').hidden = false; $('empty').hidden = true; $('project-name').textContent = p.is_default ? p.host_name + '默认配置' : p.name; $('project-path').textContent = p.is_default ? '供该主机所有未单独设置的项目使用' : p.path;
  document.querySelector('.intro').textContent = p.is_default ? (p.remote ? '留空使用服务器的 Codex 默认配置，也可以在这里手动覆盖。' : '默认继承 CC Switch 当前选中的 Codex 配置，无需重复填写。这里填写的选项会手动覆盖默认值。') : '项目可以独立使用 Key 和接口地址。留空的选项沿用该主机的默认配置。';
  $('scope-description').textContent = p.is_default ? '作为当前主机的默认值，项目可以按需单独覆盖。' : '只应用于当前项目，其他项目继续使用自己的配置。';
  $('save').textContent = '验证并保存';
  $('location').textContent = p.remote ? '服务器 · ' + p.host_name : '本机项目';
  $('storage-note').textContent = p.remote ? 'Key 保存在服务器用户私有目录（权限 600）。保存后服务器后台服务负责分配。' : 'Key 保存在 macOS 钥匙串。首次保存会启用本机分配服务，退出窗口后仍可使用。';
  $('remote-loading').hidden = !p.remote; $('form').hidden = true; $('mode').textContent = '读取中';
  $('base-url').value = ''; $('api-key').value = ''; setBusy(false); renderList();
  try {
    const config = p.remote ? await rpc({ action: 'inspect', id: p.id }) : p.config || await rpc({ action: 'inspect', id: p.id });
    if (epoch !== generation) return;
    if (p.remote) remoteCache.set(p.id, config);
    populate(config); $('form').hidden = false; renderList();
  } catch (e) { if (epoch === generation) { loaded = null; $('mode').textContent = '未连接'; notice(e.message, 'error'); setBusy(false); } }
  finally { if (epoch === generation) $('remote-loading').hidden = true; }
}
async function refresh(manual = false) {
  if (refreshing || busy) return; refreshing = true;
  try {
    const fresh = await rpc({ action: 'snapshot' });
    if (busy) return;
    data = fresh; renderList(); renderAudit();
    if (setupDialog.open) await loadSetupHosts();
    else offerSetup();
    $('sync-label').textContent = '已同步 · ' + new Date().toLocaleTimeString('zh-CN', { hour12: false });
    if (!selected && data.projects.length) {
      const local = data.projects.find(p => !p.remote);
      if (local) await select(local);
      else { $('editor').hidden = true; $('empty').hidden = false; }
    }
    else if (!data.projects.length) {
      generation++; selected = null; loaded = null; dirty = false;
      $('api-key').value = ''; resetModelChoices();
      $('editor').hidden = true; $('empty').hidden = false;
    }
    else if (selected) {
      const current = data.projects.find(p => p.id === selected.id);
      if (!current) {
        generation++; selected = null; loaded = null; dirty = false;
        const local = data.projects.find(p => !p.remote);
        if (local) await select(local);
        else { $('editor').hidden = true; $('empty').hidden = false; }
      } else {
        selected = current; renderDefaults();
        if (!dirty && !current.remote && current.config &&
            (manual || JSON.stringify(current.config) !== JSON.stringify(loaded))) populate(current.config);
        if (manual && current.remote && !dirty) await select(current, true);
      }
    }
  } catch (e) { notice(e.message, 'error'); $('sync-label').textContent = '暂未同步 · 可点击刷新'; }
  finally { refreshing = false; }
}
// Model lookup, testing and saving share the same in-memory connection draft.
function connectionRequest(action) {
  const key = $('api-key').value.trim();
  const key_action = keyAction();
  const base_url = $('base-url').value.trim();
  const defaultBase = loaded.default_base_url || '';
  if (action === 'save' && key_action === 'default' && (loaded.has_key || loaded.key_paused)
      && !confirm('确认删除独立 Key 并改用默认 Key 计费？')) return null;
  const target = isPaused() ? defaultBase : base_url || defaultBase;
  const previous = loaded.base_url || defaultBase;
  const useSaved = (key_action === 'keep' && loaded.has_key) || key_action === 'resume';
  let source = '';
  if (key_action === 'default' && target !== defaultBase) {
    source = selected.remote ? '服务器默认 Key' : '本机默认 Key';
  } else if (useSaved && target !== previous) {
    source = '已保存的项目 Key';
  }
  if (source && target && !confirm('将使用' + source + '请求 ' + target + '，确认信任此地址？')) return null;
  return { action, id: selected.id, model: draftModel.trim(), base_url, key, key_action,
    network: $('network').value, expected_hash: loaded.config_hash, expected_model: loaded.model,
    expected_default_model: loaded.default_model ?? loaded.model, expected_default: defaultBase };
}
async function validate(action) {
  if (busy || !selected || !loaded) return;
  const request = connectionRequest(action);
  if (!request) return;
  const { id, model } = request;
  setBusy(true); notice('正在验证 ' + (model || loaded.default_model || loaded.model || '当前模型') + ' 的流式回复…');
  try {
    const config = await rpc(request);
    if (selected?.id !== id) return;
    if (action === 'test') {
      notice(config.verified_model + ' 已完整回复。' + (dirty ? '尚未保存。' : '连接设置未变。'));
      return;
    }
    if (selected.remote) remoteCache.set(id, config); else selected.config = config;
    populate(config); notice(config.verified_model + ' 验证通过，项目设置已保存。'); renderList();
  } catch (e) { notice(e.message, 'error'); }
  finally { setBusy(false); }
}
async function readModels() {
  if (busy || !selected || !loaded) return;
  const request = connectionRequest('models');
  if (!request) return;
  const { id } = request;
  resetModelChoices();
  catalogueHint = $('model-hint').textContent;
  setBusy(true); notice('');
  $('model-hint').textContent = '正在读取模型列表…';
  try {
    const result = await rpc(request);
    if (selected?.id !== id) return;
    const models = Array.isArray(result?.models) ? result.models.filter(item => typeof item === 'string') : [];
    catalogue = [...new Set(models.filter(Boolean))];
    if (!catalogue.length) throw new Error('中转站没有返回可用模型。可以继续手动输入模型。');
    modelToggle.hidden = false;
    modelInput.placeholder = '输入名称搜索 · ' + modelInput.placeholder;
    $('model-hint').textContent = '已读取 ' + catalogue.length + ' 个模型，输入名称即可搜索。';
  } catch (e) {
    if (selected?.id === id) {
      $('model-hint').textContent = e.message;
      $('model-hint').classList.toggle('model-error', true);
    }
  } finally {
    setBusy(false);
    if (selected?.id === id && catalogue.length) openModels();
  }
}

function renderStages(stages, target = 'diagnostic') {
  const box = $(target); box.replaceChildren();
  if (target === 'diagnostic' && stages && stages.length) {
    const heading = document.createElement('div'); heading.className = 'diagnostic-heading';
    heading.textContent = '链路诊断结果';
    box.append(heading);
  }
  for (const item of stages || []) {
    const row = document.createElement('div'); row.className = 'diagnostic-row ' + (item.status || '');
    const mark = document.createElement('span'); mark.textContent = item.status === 'passed' ? '✓' : item.status === 'failed' ? '×' : item.status === 'warning' ? '!' : '·';
    const label = document.createElement('strong'); label.textContent = item.label || '修复步骤';
    const detail = document.createElement('span'); detail.textContent = item.detail || '';
    row.append(mark, label, detail); box.append(row);
  }
  box.hidden = !(stages && stages.length);
}
const setupDialog = $('init-dialog');
const setupResults = new Map();
let initializing = false;
let setupOffered = false, welcomeSetup = false;
function offerSetup() {
  if (setupOffered || !data.first_setup || dirty || busy || setupDialog.open) return;
  setupOffered = true;
  try {
    if (localStorage.getItem('cpk-setup-offered')) return;
    localStorage.setItem('cpk-setup-offered', '1');
  } catch (_) { /* Private web views still get one guide per session. */ }
  openSetup(true);
}
function showSetupState(state) {
  const status = $('init-status');
  status.className = state?.kind || '';
  status.textContent = state?.message || '';
  status.hidden = !state;
  renderStages(state?.stages || [], 'initialization-result');
  const known = setupHosts.get($('init-host').value)?.initialized;
  $('init-run').textContent = initializing ? (state?.verifying ? '验证中…' : '初始化中…')
    : known || state?.kind === 'passed' ? '重新初始化' : '开始初始化';
  $('init-cancel').textContent = state ? '关闭' : welcomeSetup ? '稍后设置' : '取消';
}
function updateSetupTarget() {
  const host = $('init-host').value;
  $('init-run').disabled = !host;
  $('init-verify').hidden = !host || host === 'local' || !!setupHosts.get(host)?.initialized;
  if (!host) {
    $('init-tunnel-row').hidden = true;
    $('init-tunnel').checked = false;
    $('init-scope').textContent = '原连接已移除或 SSH 设置已更改。请确认新目标后再开始初始化。';
    showSetupState(null);
    return;
  }
  const remote = host !== 'local';
  $('init-tunnel-row').hidden = !remote;
  const saved = setupResults.get(host);
  $('init-tunnel').checked = remote && !!saved?.tunnel;
  $('init-scope').textContent = remote
    ? '初始化会通过 SSH 部署或更新网关，可能重启服务。' +
      ($('init-verify').hidden ? '' : '如果已经部署，可只验证已有网关，无需重启。')
    : '检查运行环境、Codex 配置和代理端口，按需启动本机网关。';
  showSetupState(saved);
}
let setupHosts = new Map();
let setupLoad = 0;
async function loadSetupHosts(opening = false) {
  const picker = $('init-host');
  if (!opening && picker.disabled) return;
  const token = ++setupLoad;
  let connections;
  try {
    connections = await rpc({ action: 'setup_hosts' });
    if (!Array.isArray(connections)) throw new Error();
  } catch (_) {
    if (token !== setupLoad || !setupDialog.open || initializing) return;
    picker.replaceChildren(hostOption('读取失败，请关闭后重试', ''));
    picker.value = '';
    picker.disabled = true;
    updateSetupTarget();
    $('init-scope').textContent = '无法读取连接列表，请检查 Codex 状态或重新打开新版管理器。';
    setupHosts.clear();
    return;
  }
  if (token !== setupLoad || !setupDialog.open || initializing) return;
  const hosts = new Map([['local', { name: '本机 Mac', count: data.projects.filter(p => !p.remote && !p.is_default).length }]]);
  for (const host of connections) {
    hosts.set(host.id, { name: '服务器 · ' + host.name, count: host.count, revision: host.revision, initialized: host.initialized });
  }
  picker.disabled = false;
  if (!opening && JSON.stringify([...hosts]) === JSON.stringify([...setupHosts])) return;
  for (const [id, previous] of setupHosts) {
    if (!hosts.has(id) || hosts.get(id).revision !== previous.revision) setupResults.delete(id);
  }
  const current = opening ? (selected?.remote ? selected.host : 'local') : picker.value;
  const valid = hosts.has(current) && (opening || setupHosts.get(current)?.revision === hosts.get(current).revision);
  const changedStatus = hosts.get(current)?.initialized !== setupHosts.get(current)?.initialized;
  setupHosts = hosts;
  picker.replaceChildren();
  if (!valid) {
    const prompt = hostOption('连接已变更，请重新选择主机', '');
    prompt.disabled = true;
    picker.append(prompt);
  }
  for (const [id, host] of hosts) {
    const status = host.initialized ? ' · 已加入' : '';
    picker.append(hostOption(host.name + '（' + host.count + ' 个项目）' + status, id));
  }
  picker.value = valid ? current : '';
  // Refreshing counts must not clear the tunnel checkbox or the last result.
  if (opening || !valid || changedStatus) updateSetupTarget();
}
function openSetup(welcome = false) {
  if (busy || setupDialog.open) return;
  welcomeSetup = welcome;
  $('init-title').textContent = welcome ? '欢迎使用 Project Keys' : '初始化环境';
  $('init-host').replaceChildren(hostOption('正在读取主机…', ''));
  $('init-host').value = '';
  $('init-host').disabled = true;
  updateSetupTarget();
  $('init-scope').textContent = '正在读取 Codex 保存的连接…';
  setupDialog.showModal();
  return loadSetupHosts(true);
}
function closeSetup() {
  if (!initializing) setupDialog.close();
}
async function initializeEnvironment(verify = false) {
  if (busy || !setupDialog.open || initializing) return;
  const host = $('init-host').value;
  if (!host || !setupHosts.has(host)) return;
  const remote = host !== 'local';
  if (verify && (!remote || $('init-verify').hidden)) return;
  const tunnel = !verify && remote && $('init-tunnel').checked;
  const request = { action: verify ? 'verify_host' : 'initialize' };
  if (remote) {
    // A stale panel backend would otherwise interpret a host-only call as local.
    if (!data.host_initialization) {
      showSetupState({ kind: 'failed', message: '请重新启动新版管理器后再初始化服务器。' });
      return;
    }
    request.host_id = host;
    const revision = setupHosts.get(host).revision;
    if (revision) request.host_revision = revision;
    if (tunnel) request.network = 'proxy7897';
  }
  setupLoad++;
  initializing = true;
  setBusy(true);
  const controls = ['init-close', 'init-cancel', 'init-host', 'init-run', 'init-tunnel', 'init-verify'];
  for (const id of controls) $(id).disabled = true;
  showSetupState({ kind: 'running', verifying: verify, message: verify ? '正在通过 SSH 验证已有网关…' : remote ? '正在连接服务器并检查网关…' : '正在检查本机环境并启动网关…' });
  let state;
  try {
    const result = await rpc(request);
    state = { kind: result.ok ? 'passed' : 'failed', tunnel,
      message: result.ok ? (verify ? '已有网关验证成功，已加入管理列表' : '初始化完成') : '初始化未完成，请检查下方提示',
      stages: Array.isArray(result.stages) ? result.stages : [] };
  } catch (e) {
    state = { kind: 'failed', message: e.message, tunnel };
  } finally {
    initializing = false;
    setBusy(false);
    for (const id of controls) $(id).disabled = false;
  }
  setupResults.set(host, state);
  showSetupState(state);
  $('init-cancel').focus();
  if (state.kind === 'passed') {
    if (remote) for (const p of data.projects) if (p.host === host) remoteCache.delete(p.id);
    await refresh();
  }
}
async function diagnose() {
  if (busy || !selected || !loaded) return;
  const id = selected.id;
  setBusy(true); notice('正在检查项目路由、网关、代理和中转站…'); $('diagnostic').hidden = true; $('repair').hidden = true;
  try {
    const result = await rpc({ action: 'diagnose', id, network: loaded.network || 'auto' });
    if (selected?.id !== id) return;
    renderStages(result.stages);
    const repairable = !selected?.is_default && (result.stages || []).some(item =>
      ['gateway', 'gateway_route', 'proxy'].includes(item.id) && item.status === 'failed');
    $('repair').hidden = !!result.ok || !repairable;
    notice(result.ok ? '链路诊断通过。' : '链路诊断发现问题，请按失败步骤处理。', result.ok ? '' : 'warn');
  } catch (e) { $('repair').hidden = !!selected?.is_default; notice(e.message, 'error'); }
  finally { setBusy(false); }
}
async function repair() {
  if (busy || !selected || !loaded) return;
  const id = selected.id;
  setBusy(true); notice('正在修复本地网关、服务器服务和代理链路…');
  try {
    const result = await rpc({ action: 'repair', id, network: loaded.network || 'auto',
      expected_hash: loaded.config_hash });
    if (selected?.id !== id) return;
    if (selected.remote && result.ok && result.config_hash && result.config_hash !== loaded.config_hash) {
      loaded.config_hash = result.config_hash;
      remoteCache.set(id, loaded);
      resetModelChoices();
    }
    const diagnostic = result?.diagnostic || result;
    renderStages(diagnostic?.stages || result?.steps || result?.stages || []);
    $('repair').hidden = !!diagnostic?.ok;
    notice(diagnostic?.ok ? '链路修复并复核通过。' : '自动修复未完全完成，请查看修复步骤。', diagnostic?.ok ? '' : 'warn');
  } catch (e) {
    $('repair').hidden = false;
    notice(e.message, 'error');
  } finally { setBusy(false); }
}
$('form').addEventListener('submit', event => { event.preventDefault(); return validate('save'); });
$('test').addEventListener('click', () => validate('test'));
$('model-refresh').addEventListener('click', readModels);
$('initialize').addEventListener('click', () => openSetup());
$('init-host').addEventListener('change', updateSetupTarget);
$('init-tunnel').addEventListener('change', () => showSetupState(null));
$('init-close').addEventListener('click', closeSetup);
$('init-cancel').addEventListener('click', closeSetup);
$('init-run').addEventListener('click', () => initializeEnvironment());
$('init-verify').addEventListener('click', () => initializeEnvironment(true));
setupDialog.addEventListener('cancel', event => { if (initializing) event.preventDefault(); });
setupDialog.addEventListener('close', () => {
  setupLoad++;
  $('initialize').focus();
});
$('diagnose').addEventListener('click', diagnose);
$('repair').addEventListener('click', repair);
$('toggle-key').addEventListener('click', () => {
  if (busy || !loaded) return;
  resetModelChoices();
  if (keyMode !== 'keep') keyMode = 'keep';
  else keyMode = loaded.key_paused ? 'resume' : 'pause';
  if (isPaused()) $('base-url').value = loaded.base_url || '';
  dirty = true; notice(''); effective();
});
$('reset').addEventListener('click', async () => {
  if (busy || !selected || !loaded) return;
  if (!confirm(selected.is_default ? '清除工具内的默认设置，恢复继承 Codex / CC Switch 原来的默认连接？各项目独立设置保留。' : '恢复此项目的默认配置？独立 Key 会被移除，其他项目不受影响。')) return;
  setBusy(true);
  try {
    const config = await rpc({ action: 'reset', id: selected.id, expected_hash: loaded.config_hash });
    if (selected.remote) remoteCache.set(selected.id, config); else selected.config = config;
    populate(config); renderList(); notice('已恢复原配置，下一次新对话使用默认连接。');
  } catch (e) { notice(e.message, 'error'); }
  finally { setBusy(false); }
});
for (const id of ['base-url', 'api-key', 'network']) $(id).addEventListener('input', () => {
  dirty = true; if (id === 'api-key') keyMode = 'keep';
  resetModelChoices();
  notice(''); effective();
});
$('clear-key').addEventListener('click', () => {
  resetModelChoices(); $('api-key').value = ''; keyMode = 'default'; dirty = true;
  if (loaded.key_paused) $('base-url').value = '';
  $('api-key').placeholder = '使用默认 Key'; notice(''); effective();
});
$('key-visibility').addEventListener('click', () => { const visible = $('api-key').type === 'password'; $('api-key').type = visible ? 'text' : 'password'; $('key-visibility').textContent = visible ? '隐藏' : '显示'; });
$('search').addEventListener('input', renderList);
$('refresh').addEventListener('click', () => refresh(true));
document.querySelectorAll('[data-filter]').forEach(button => button.addEventListener('click', () => {
  filter = button.dataset.filter; document.querySelectorAll('[data-filter]').forEach(b => b.classList.toggle('selected', b === button)); renderList();
}));
document.addEventListener('keydown', event => { if (!setupDialog.open && event.metaKey && event.key.toLowerCase() === 'k') { event.preventDefault(); $('search').focus(); } });
resetModelChoices(); $('initialization-result').hidden = true; refresh(); setInterval(() => refresh(), 3000);
