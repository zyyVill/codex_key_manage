const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
class Element {
  constructor() { this.value = ''; this.hidden = false; this.children = []; this.events = {}; this.dataset = {}; this.type = 'text'; this.classList = { toggle() {} }; }
  addEventListener(name, fn) { this.events[name] = fn; }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; }
  setAttribute(key, value) { this[key] = value; }
  removeAttribute(key) { delete this[key]; }
  scrollIntoView() {}
  select() {}
  getBoundingClientRect() { return { top: 200, bottom: 241 }; }
  focus() {}
  showModal() { this.open = true; }
  close() { this.open = false; this.events.close?.(); }
}
const elements = new Map(); const el = name => { if (!elements.has(name)) elements.set(name, new Element()); return elements.get(name); };
const html = fs.readFileSync(__dirname + '/index.html', 'utf8');
for (const m of html.matchAll(/id="([^"]+)"/g)) el(m[1]);
const base = { loaded: true, exists: true, has_key: false, base_url: '', managed: false, config_hash: '0', default_base_url: 'https://example.test/v1', effective_base_url: 'https://example.test/v1', default_provider: 'custom', enabled: false, model: 'test-model' };
const state = { first_setup: true, host_initialization: true, setup_hosts: [], projects: [
  { id: 'project-a', name: 'Project A', remote: false, host_name: '本机', path: '/tmp/a', config: structuredClone(base) },
], default: { base_url: 'https://example.test/v1', provider: 'custom' } };
const requests = [];
const webMode = process.argv.includes('--web');
let context;
const preferences = new Map();
const sandbox = {
  localStorage: { getItem: key => preferences.get(key), setItem: (key, value) => preferences.set(key, value) },
  document: { getElementById: name => el(name), querySelector: name => el(name), querySelectorAll: () => [], createElement: () => new Element(), addEventListener() {} },
  window: {}, console, URL, setTimeout, clearTimeout, setInterval() {}, confirm: () => true,
};
context = vm.createContext(sandbox);
function respond(payload) {
  requests.push(payload);
  let result;
  if (payload.action === 'snapshot') {
    result = structuredClone(state);
    delete result.setup_hosts;
  } else if (payload.action === 'setup_hosts') return structuredClone(state.setup_hosts);
  else if (payload.action === 'verify_host') {
    const host = state.setup_hosts.find(h => h.id === payload.host_id);
    host.initialized = true;
    state.empty_hosts = [{ id: host.id, name: host.name }];
    return { ok: true };
  }
  else if (payload.action === 'mark_ssh_notice_seen') {
    state.ssh_notice_seen = true;
    return { seen: true };
  }
  else {
    const p = state.projects.find(p => p.id === payload.id);
    if (payload.action === 'test') return { verified_model: p.config.model };
    if (payload.action === 'models') return { models: ['gpt-6.2-astra', 'gpt-6.3-astra'] };
    if (payload.action === 'initialize') return { ok: true, stages: [
      { id: 'proxy', status: 'passed', label: '代理端口', detail: '127.0.0.1:7897 可连接' },
      { id: 'codex', status: 'passed', label: 'Codex 配置', detail: '配置数据库可读取' },
      { id: 'gateway', status: 'passed', label: '项目网关', detail: '已创建并启动' },
    ] };
    if (payload.action === 'diagnose') return { ok: false, stages: [{ id: 'gateway', status: 'failed', label: '项目网关', detail: '网关未响应' }] };
    if (payload.action === 'repair') return { ok: true, config_hash: '12', steps: [{ status: 'passed', label: '重启网关', detail: '已完成' }], diagnostic: { ok: true, stages: [{ status: 'passed', label: '项目网关', detail: '已恢复' }] } };
    if (payload.action === 'save') {
      p.config = { ...p.config, verified_model: p.config.model, network: payload.network,
        key_paused: payload.key_action === 'pause' || (payload.key_action === 'keep' && p.config.key_paused),
        has_key: ['replace','resume'].includes(payload.key_action) || (payload.key_action === 'keep' && p.config.has_key),
        base_url: payload.base_url, managed: !!payload.key || !!payload.base_url, config_hash: String(Number(p.config.config_hash) + 1), enabled: true };
    }
    if (payload.action === 'reset') p.config = structuredClone(base);
    result = structuredClone(p.config);
  }
  return result;
}
sandbox.window.CPK_TEST_RPC = ({ requestId, payload }) => {
  const result = respond(payload);
  queueMicrotask(() => sandbox.window.receiveNative({ requestId, ok: true, result }));
};
if (webMode) {
  const saved = new Map();
  sandbox.location = { protocol: 'http:', hostname: '127.0.0.1', hash: '#dummy-page-token', pathname: '/' };
  sandbox.history = { replaceState(_state, _title, path) { assert.equal(path, '/'); sandbox.location.hash = ''; } };
  sandbox.sessionStorage = { getItem: key => saved.get(key), setItem: (key, value) => saved.set(key, value) };
  sandbox.AbortSignal = AbortSignal;
  sandbox.fetch = async (url, options) => {
    assert.equal(url, '/api'); assert.equal(options.method, 'POST');
    assert.equal(options.headers.Authorization, 'Bearer dummy-page-token');
    assert.equal(options.credentials, 'omit'); assert.equal(options.cache, 'no-store');
    return { json: async () => ({ ok: true, result: respond(JSON.parse(options.body)) }) };
  };
  sandbox.window.CPK_TEST_RPC = () => { throw new Error('Embedded page must use its authenticated HTTP bridge'); };
}
vm.runInContext(fs.readFileSync(__dirname + '/app.js', 'utf8'), context);
const tick = async () => { for (let i = 0; i < 5; i++) await new Promise(setImmediate); };
(async () => {
  await tick();
  assert.ok(html.indexOf('id="base-url"') < html.indexOf('id="api-key"'));
  assert.ok(html.indexOf('id="api-key"') < html.indexOf('id="model"'));
  assert.equal(el('init-dialog').open, true);
  assert.equal(el('init-title').textContent, '欢迎使用 Project Keys');
  assert.equal(el('init-cancel').textContent, '稍后设置');
  assert.ok(requests.every(r => ['snapshot', 'setup_hosts'].includes(r.action)));
  el('init-cancel').events.click();
  await vm.runInContext('setupOffered = false; refresh()', context);
  assert.equal(el('init-dialog').open, false, 'dismissal persists on next launch');
  state.first_setup = false;
  assert.equal(el('project-name').textContent, 'Project A');
  assert.equal(el('project-count').textContent, '1');
  assert.equal(el('model-picker').hidden, true, 'model picker starts hidden');
  assert.equal(el('repair').hidden, true, 'repair starts hidden');
  assert.equal(el('initialization-result').hidden, true, 'initialization result starts hidden');
  if (webMode) assert.equal(sandbox.location.hash, '', 'page token must leave the address bar after loading');
  await el('initialize').events.click();
  assert.equal(el('init-dialog').open, true);
  assert.ok(html.indexOf('id="initialize"') < html.indexOf('</aside>'));
  assert.ok(html.indexOf('id="initialization-result"') > html.indexOf('<dialog'));
  assert.equal(requests.some(r => r.action === 'initialize'), false, 'opening the dialog is read-only');
  const run = el('init-run').events.click();
  assert.equal(el('init-host').disabled, true);
  await el('init-run').events.click();
  await run;
  assert.equal(requests.filter(r => r.action === 'initialize').length, 1);
  const initRequest = requests.find(request => request.action === 'initialize');
  assert.ok(initRequest, 'initialization request is sent');
  assert.equal(Object.keys(initRequest).length, 1, 'initialization must not receive credentials');
  assert.equal(el('initialization-result').hidden, false, 'initialization stages appear after the check');
  assert.equal(el('init-status').textContent, '初始化完成');
  assert.equal(el('notice').textContent, '');
  el('init-close').events.click();
  assert.equal(el('init-dialog').open, false);
  await el('model-refresh').events.click();
  assert.equal(requests.at(-1).action, 'models');
  assert.ok(!html.includes('id="model-select"'), 'there is no second model field');
  assert.equal(el('model-picker').children.length, 3, 'default and two model choices');
  assert.equal(el('model-toggle').hidden, false);
  assert.equal(el('model')['aria-expanded'], 'true');
  assert.equal(el('model-picker').hidden, false, 'model picker appears after reading models');
  await vm.runInContext('refresh()', context);
  assert.equal(el('model-picker').hidden, false, 'polling preserves model results');
  assert.equal(el('audit').hidden, true);
  state.orphaned_projects = [{ name: '旧项目', path: '/tmp/old', key_paused: true }];
  await vm.runInContext('refresh()', context);
  assert.equal(el('audit').hidden, false);
  assert.match(el('audit-list').children[0].textContent, /旧项目 · 独立 Key 已暂停/);
  const modelField = el('model'), menu = el('model-picker');
  const typeModel = text => { modelField.value = text; modelField.events.input(); };
  const press = (key, isComposing = false) => {
    let prevented = false;
    modelField.events.keydown({ key, isComposing, preventDefault() { prevented = true; } });
    return prevented;
  };
  const beforeSearch = requests.length;
  typeModel('6.3-As');
  assert.deepEqual(Array.from(menu.children, row => row.textContent), ['gpt-6.3-astra']);
  assert.equal(press('Enter', true), false, 'IME confirmation is not a model selection');
  assert.equal(press('Enter'), true);
  assert.equal(modelField.value, 'gpt-6.3-astra');
  assert.equal(el('test-model').textContent, 'gpt-6.3-astra');
  assert.equal(menu.hidden, true);
  assert.equal(modelField['aria-expanded'], 'false');
  el('model-toggle').events.click();
  assert.equal(menu.children.length, 3, 'reopen the whole catalogue without filtering the selection');
  typeModel('astra');
  assert.equal(menu.children.length, 2);
  press('ArrowDown'); press('ArrowUp'); press('Enter');
  assert.equal(modelField.value, 'gpt-6.2-astra');
  typeModel('6.3');
  press('Escape');
  assert.equal(modelField.value, 'gpt-6.2-astra', 'escape restores the previous choice');
  typeModel('gpt-6');
  modelField.events.blur();
  assert.equal(modelField.value, 'gpt-6.2-astra', 'partial search should not become a model');
  typeModel('no-such-model');
  modelField.events.blur();
  assert.equal(modelField.value, 'gpt-6.2-astra', 'unmatched searches require explicit custom selection');
  typeModel('custom-model');
  assert.equal(menu.children.length, 1);
  assert.match(menu.children[0].textContent, /自定义模型/);
  press('Enter');
  assert.equal(modelField.value, 'custom-model');
  typeModel('');
  modelField.events.blur();
  assert.equal(modelField.value, '');
  assert.equal(el('test-model').textContent, 'test-model');
  modelField.events.click();
  menu.children[2].events.click();
  assert.equal(modelField.value, 'gpt-6.3-astra');
  assert.equal(menu.hidden, true);
  assert.equal(requests.length, beforeSearch, 'search, selection and Enter do not call the network or save');
  el('base-url').value = 'https://draft.test/v1'; el('base-url').events.input();
  assert.equal(el('model-picker').hidden, true, 'URL change invalidates catalogue');
  assert.equal(el('model-toggle').hidden, true);
  typeModel('manual-model');
  assert.equal(menu.hidden, true);
  typeModel('gpt-6.3-astra');
  await el('diagnose').events.click();
  assert.equal(requests.at(-1).action, 'diagnose');
  assert.equal(el('repair').hidden, false, 'repair appears after failed diagnosis');
  await el('repair').events.click();
  assert.equal(requests.at(-1).action, 'repair');
  assert.equal(el('repair').hidden, true, 'repair hides after successful repair');
  await vm.runInContext('refresh()', context);
  assert.equal(el('base-url').value, 'https://draft.test/v1', 'refresh must retain unsaved edits');
  await el('form').events.submit({ preventDefault() {} });
  assert.equal(requests.at(-1).key_action, 'default');
  assert.equal(requests.at(-1).model, 'gpt-6.3-astra');
  assert.equal(requests.at(-1).base_url, 'https://draft.test/v1');
  el('api-key').value = 'fake-project'; el('api-key').events.input();
  await el('form').events.submit({ preventDefault() {} });
  assert.equal(el('api-key').value, '', 'saved secrets must not remain in form fields');
  await el('form').events.submit({ preventDefault() {} });
  assert.equal(requests.at(-1).key_action, 'keep', 'untouched saved key must be retained');
  el('api-key').value = 'draft'; el('api-key').events.input();
  el('api-key').value = ''; el('api-key').events.input();
  await el('test').events.click();
  assert.equal(requests.at(-1).action, 'test');
  assert.equal(requests.at(-1).key_action, 'keep', 'erasing a draft must not delete a saved key');
  el('network').value = 'proxy7897'; el('network').events.input();
  el('toggle-key').events.click();
  assert.equal(el('base-url').disabled, true);
  await el('form').events.submit({preventDefault() {}});
  assert.equal(requests.at(-1).key_action, 'pause');
  assert.equal(requests.at(-1).network, 'proxy7897');
  assert.equal(el('toggle-key').textContent, '恢复项目 Key');
  assert.match(el('effective-text').textContent, /example\.test/);
  el('toggle-key').events.click();
  await el('test').events.click();
  assert.equal(requests.at(-1).key_action, 'resume');
  assert.equal(requests.at(-1).key, '');
  assert.match(el('effective-text').textContent, /draft\.test/);
  await el('form').events.submit({preventDefault() {}});
  assert.equal(requests.at(-1).key_action, 'resume');
  el('clear-key').events.click();
  await el('form').events.submit({ preventDefault() {} });
  assert.equal(requests.at(-1).key_action, 'default');
  state.setup_hosts.push({ id: 'host-1', name: 'demo', revision: 'v1', count: 2, initialized: true });
  state.projects.push({ id: 'remote', name: '远程', host: 'host-1', host_name: 'demo', path: '/tmp/b', remote: true, config: structuredClone(base) });
  await vm.runInContext('refresh()', context);
  await el('projects').children[1].events.click();
  assert.equal(el('shared-host').hidden, false);
  assert.equal(state.ssh_notice_seen, true);
  assert.match(el('key-hint').textContent, /服务器默认 Key/);
  const beforeDraft = requests.length;
  el('base-url').value = 'https://new.test/v1'; el('base-url').events.input();
  sandbox.confirm = message => { assert.match(message, /服务器默认 Key/); return false; };
  await el('model-refresh').events.click();
  assert.equal(requests.length, beforeDraft, 'declining default Key use prevents the request');
  el('api-key').value = 'mock-key'; el('api-key').events.input();
  await el('model-refresh').events.click();
  assert.equal(requests.length, beforeDraft + 1);
  assert.equal(requests.at(-1).action, 'models');
  assert.equal(requests.at(-1).base_url, 'https://new.test/v1');
  assert.equal(requests.at(-1).key, 'mock-key');
  assert.equal(requests.at(-1).key_action, 'replace');
  assert.equal(el('api-key').value, 'mock-key');
  assert.equal(el('model-picker').hidden, false);
  el('api-key').value = 'mock-second'; el('api-key').events.input();
  assert.equal(el('model-picker').hidden, true);
  assert.equal(el('model-toggle').hidden, true);
  assert.doesNotMatch(el('model-hint').textContent, /正在读取/);
  assert.equal(state.projects[1].config.has_key, false);
  await el('diagnose').events.click();
  await el('repair').events.click();
  assert.equal(requests.at(-1).expected_hash, '0');
  assert.equal(el('api-key').value, 'mock-second');
  await el('model-refresh').events.click();
  assert.equal(requests.at(-1).expected_hash, '12');
  sandbox.confirm = () => true;
  await el('projects').children[1].events.click();
  assert.equal(el('api-key').value, '');
  await vm.runInContext('refresh(true)', context);
  assert.equal(el('shared-host').hidden, false, 'refresh keeps first notice visible until dismissed');
  const beforeClose = requests.length;
  el('shared-host-close').events.click();
  assert.equal(el('shared-host').hidden, true);
  assert.equal(requests.length, beforeClose, 'dismissal does not trigger any SSH request');
  await vm.runInContext('refresh(true)', context);
  assert.equal(el('shared-host').hidden, true);
  state.projects.push({ ...state.projects[1], id: 'remote-2' });
  await vm.runInContext('refresh()', context);
  await el('projects').children[2].events.click();
  assert.equal(el('shared-host').hidden, true, 'other remote projects do not repeat the notice');
  await el('projects').children[0].events.click();
  await vm.runInContext('sshNoticeShown = false; refresh()', context);
  await el('projects').children[1].events.click();
  assert.equal(el('shared-host').hidden, true, 'a new session reads the saved flag');
  assert.equal(requests.filter(r => r.action === 'mark_ssh_notice_seen').length, 1);
  el('model').value = 'draft-model'; el('model').events.input();
  await el('initialize').events.click();
  assert.equal(el('init-verify').hidden, true);
  assert.equal(el('init-host').children.length, 2, 'one entry for each host');
  assert.equal(el('init-host').value, 'host-1');
  assert.equal(el('initialization-result').hidden, true, 'no results from the Mac appear on a server');
  assert.equal(el('init-tunnel-row').hidden, false);
  el('init-tunnel').checked = true;
  await el('init-run').events.click();
  assert.deepEqual(JSON.parse(JSON.stringify(requests.filter(r => r.action === 'initialize').at(-1))), { action: 'initialize', host_id: 'host-1', host_revision: 'v1', network: 'proxy7897' });
  assert.equal(el('model').value, 'draft-model');
  const picker = el('init-host');
  const beforePoll = requests.length;
  el('init-tunnel').checked = false;
  state.setup_hosts.push({ id: 'host-2', name: '备用', revision: 'v2', count: 0, initialized: false });
  await vm.runInContext('refresh()', context);
  assert.equal(picker.children.length, 3);
  assert.equal(picker.children[1].textContent, '服务器 · demo（2 个项目） · 已加入');
  assert.equal(picker.children[2].textContent, '服务器 · 备用（0 个项目）');
  assert.equal(picker.value, 'host-1');
  assert.equal(el('init-tunnel').checked, false);
  picker.value = 'host-2'; picker.events.change();
  assert.ok(requests.slice(beforePoll).every(r => ['snapshot', 'setup_hosts'].includes(r.action)));
  assert.equal(el('projects').children.length, 3, 'unregistered connection does not appear in sidebar');
  assert.equal(el('init-verify').hidden, false);
  await el('init-verify').events.click();
  assert.deepEqual(JSON.parse(JSON.stringify(requests.find(r => r.action === 'verify_host'))),
    { action: 'verify_host', host_id: 'host-2', host_revision: 'v2' });
  assert.equal(el('init-verify').hidden, true);
  assert.equal(el('projects').children.length, 4);
  assert.equal(el('project-count').textContent, '3', 'zero-project server is not counted as a project');
  assert.equal(el('projects').children[3].children[1].children[1].textContent, '已初始化 · 暂无项目');
  state.empty_hosts = [];
  state.setup_hosts[1].revision = 'v3';
  await vm.runInContext('refresh()', context);
  assert.equal(picker.value, '', 'changed SSH target requires explicit reselection');
  assert.equal(el('init-run').disabled, true);
  picker.value = 'host-2'; picker.events.change();
  assert.equal(el('init-run').disabled, false);
  state.setup_hosts.pop();
  await vm.runInContext('refresh()', context);
  assert.equal(picker.value, '', 'removed server cannot fall back to local');
  const afterRemoval = requests.length;
  await el('init-run').events.click();
  assert.equal(requests.length, afterRemoval);
  assert.equal(el('model').value, 'draft-model');
  el('init-host').value = 'local'; el('init-host').events.change();
  assert.equal(el('init-run').disabled, false);
  assert.equal(el('init-tunnel-row').hidden, true);
  el('init-cancel').events.click();
  assert.equal(el('diagnostic').hidden, true);
  await el('projects').children[0].events.click();
  assert.equal(el('shared-host').hidden, true);
  el('search').value = 'no matching project'; el('search').events.input();
  assert.equal(el('projects').children[0].textContent, '没有匹配的项目');
  state.projects.shift();
  const previous = requests.length;
  await vm.runInContext('refresh()', context);
  await vm.runInContext('refresh()', context);
  assert.equal(requests.slice(previous).some(r => r.action !== 'snapshot'), false, 'remote-only lists wait for a click');
  assert.equal(el('empty').hidden, false);
  console.log('PASS: ' + (webMode ? 'embedded-page bridge' : 'native bridge') + ', project-only editor, blank inheritance, saved key replacement, dirty refresh and search.');
})().catch(e => { console.error(e); process.exitCode = 1; });
