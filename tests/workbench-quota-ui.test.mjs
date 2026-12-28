import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
function snippet(from, to) {
  const start = html.indexOf(from);
  const end = html.indexOf(to, start);
  assert.ok(start >= 0 && end > start);
  return html.slice(start, end);
}
const helpers = snippet('    function workbenchModelChoice(', '    async function uploadWorkbenchFiles(');
const presets = { plus: 10000, pro: 99999, max: 499995 };
const quota = {
  limit: presets.plus, remaining: 7500, used: 2500, reserved: 0, presets,
  resets_at: '2026-12-27T16:00:00.000Z', incomplete: false
};

test('the weekly meter uses available points, keeps small balances visible and formats Monday in Beijing', () => {
  const ui = {};
  runInNewContext(helpers, ui);
  const view = ui.workbenchQuotaView(quota);
  assert.equal(view.level, 'Plus');
  assert.equal(view.label, '75%');
  assert.match(view.reset, /12\D+28\D* 00:00/);
  assert.equal(view.notice, '');
  assert.equal(ui.workbenchQuotaView({ ...quota, remaining: 1 }).label, '<1%');
  assert.equal(ui.workbenchQuotaView({ ...quota, limit: 18000 }).level, '自定义');
  assert.match(ui.workbenchQuotaView({ ...quota, remaining: 0, used: 10000 }).notice, /用完/);
  assert.match(ui.workbenchQuotaView({ ...quota, remaining: 0, used: 10001 }).notice, /用完/);
  const paused = ui.workbenchQuotaView({ ...quota, limit: 0, remaining: 0 });
  assert.equal(paused.percent, 0);
  assert.match(paused.notice, /暂停/);
});

test('zero balance blocks new chats, file sends, follow-ups and regeneration without changing the draft', async () => {
  const state = { id: '', status: { branch:true, online: true, quota: { ...quota, remaining: 0 } } };
  const ui = { state, input: { value: '' }, draft: () => ({ text: '', files: [] }) };
  runInNewContext(helpers + snippet('      async function branchMessage(', '      function confirmDeletion('), ui);
  await ui.branchMessage({request_id:'previous'});
  assert.equal(ui.input.value, '');
  const draft = { text: '帮我做海报', files: [] };
  assert.equal(ui.workbenchCanSend(state, draft), false);
  assert.equal(ui.workbenchCanSend(state, { text: '', files: [{}] }), false);
  state.id = 'old';
  state.detail = { thread: { status: 'completed' } };
  assert.equal(ui.workbenchCanSend(state, draft), false);
  state.status.quota = quota;
  assert.equal(ui.workbenchCanSend(state, draft), true);
  assert.equal(draft.text, '帮我做海报');
});

test('partial receipts stay out of the teacher popover, but exhausted and paused notices still work', () => {
  const elements = {};
  const el = id => elements[id] ??= { style: {}, toggleAttribute() {},
    setAttribute(k, v) { this[k] = v; }, removeAttribute(k) { delete this[k]; } };
  const ui = { el };
  runInNewContext(helpers + snippet('      function renderQuota(', '      function renderAccount('), ui);
  el('Quota').open = true;
  ui.renderQuota({ ...quota, incomplete: true });
  assert.equal(el('QuotaNotice').hidden, true);
  assert.equal(el('QuotaRemaining').textContent, '7,500');
  assert.doesNotMatch(snippet('<details id="wbQuota"', '<div class="side-note">'), /未完整上报|wbQuotaMissing|预留|wbQuotaReserved/);
  assert.equal(elements.QuotaMissing, undefined);
  ui.renderQuota({ ...quota, incomplete: true, remaining: 0, used: 10000 });
  assert.equal(el('Quota').open, true);
  assert.equal(el('QuotaNotice').hidden, false);
  ui.renderQuota(quota);
  assert.equal(el('QuotaNotice').hidden, true);
  assert.equal(el('QuotaBar').style.strokeDashoffset, '25');
  assert.equal(el('QuotaPercent').textContent, '剩余 75%');
  assert.equal(el('QuotaButton')['aria-label'], '本周额度，剩余 75%');
  assert.equal(el('QuotaTitle').textContent, '额度来源：学校分配 · Plus');
  assert.equal(el('QuotaRemaining').textContent, '7,500');
  assert.equal(el('QuotaUsed').textContent, '2,500');
  const button = el('QuotaUpgrade'), hint = el('QuotaHint');
  const upgrade = { next: 'Pro', eligible: false, pending: false };
  ui.renderQuota({ ...quota, remaining: 2000, used: 8000, upgrade });
  assert.equal(button.disabled, true);
  assert.match(hint.textContent, /超过 80%/);
  upgrade.eligible = true;
  ui.renderQuota({ ...quota, remaining: 1999.99, used: 8000.01, upgrade });
  assert.equal(button.disabled, false);
  assert.match(hint.textContent, /永久升至 Pro/);
  ui.renderQuota({ ...quota, upgrade }, true);
  assert.equal(button.disabled, true);
  ui.renderQuota({ ...quota, upgrade: { pending: true, next: 'Ultra', eligible: false } });
  assert.equal(button.disabled, true);
  assert.equal(button.textContent, '已申请升级至 Ultra');
  assert.equal(hint.textContent, '申请满 12 小时后生效，手动改档将取消申请');
  ui.renderQuota({ ...quota, temporary: true, limit: 2000000000 });
  assert.match(el('QuotaTitle').textContent, /Ultra/);
  assert.match(hint.textContent, /下周一恢复 Max/);
  assert.equal(button.disabled, true);
  ui.renderQuota({ ...quota, limit: presets.max, remaining: presets.max - quota.used });
  assert.equal(el('QuotaTitle').textContent, '额度来源：学校分配 · Max');
  assert.equal(el('QuotaLimit').textContent, '499,995');
  el('QuotaDetails').open = true;
  ui.renderQuota({ ...quota, limit: 0, remaining: 0 });
  assert.equal(el('QuotaPercent').textContent, '已暂停');
  assert.equal(el('QuotaBar').style.strokeDashoffset, '100');
  ui.renderQuota(null);
  assert.equal(el('Quota').hidden, true);
  assert.equal(el('Quota').open, false);
  assert.equal(el('QuotaRemaining').textContent, '');
  assert.equal(el('QuotaDetails').open, false);
  assert.equal(el('QuotaBar').style.strokeDashoffset, '');
  assert.equal(el('QuotaButton')['aria-label'], '查看本周额度');
  assert.equal(el('QuotaButton').title, undefined);
});

test('teacher allocation uses the server presets, accepts custom zero and saves a single weekly limit', () => {
  const node = (tag, text) => ({
    tag, text, children: [], events: {},
    append(...children) { this.children.push(...children); },
    replaceChildren(...children) { this.children = children; },
    setAttribute(key, value) { this[key] = value; },
    addEventListener(key, fn) { this.events[key] = fn; },
    get valueAsNumber() { return Number(this.value); }
  });
  let saved;
  const ui = { node, updateUser: (teacher, patch) => { saved = { teacher, patch }; } };
  runInNewContext(helpers + snippet('    function quotaPicker(', '    function renderAdminUsers('), ui);
  assert.equal(ui.quotaOptionPoints(40000000), '4,000 万点');
  assert.equal(ui.quotaOptionPoints(800000000), '8 亿点');
  const first = node('div');
  const read = ui.quotaPicker(first, presets);
  assert.equal(read(), presets.plus);
  const select = first.children[0].children[0];
  const input = first.children[1].children[0];
  assert.deepEqual(select.children.map(option => option.value), ['plus', 'pro', 'max', 'custom']);
  assert.equal(input.disabled, true);
  select.value = 'pro';
  select.events.change();
  assert.equal(read(), presets.pro);
  assert.equal(select.children.find(option => option.value === 'max').text, 'Max · 499,995 点');
  select.value = 'max';
  select.events.change();
  assert.equal(read(), presets.max);
  select.value = 'custom';
  select.events.change();
  assert.equal(input.disabled, false);
  assert.equal(input.required, true);
  assert.equal(input.max, '1000000000');
  input.value = '0';
  assert.equal(read(), 0);
  const teacher = { phone_last4: '1234', quota: { ...quota, limit: 54001 } };
  const [, panel] = ui.adminQuotaEditor(teacher);
  const [, form] = panel.children;
  const custom = form.children[1].children[0];
  assert.equal(custom.value, '54001');
  custom.value = '23456';
  form.events.submit({ preventDefault() {} });
  assert.equal(saved.teacher, teacher);
  assert.deepEqual({ ...saved.patch }, { weekly_tokens: 23456 });
  const picker = form.children[0].children[0];
  picker.value = 'max';
  picker.events.change();
  form.events.submit({ preventDefault() {} });
  assert.deepEqual({ ...saved.patch }, { weekly_tokens: presets.max });
});

const syntheticPhone = i => '139' + String(i).padStart(8, '0');
const roster = ['PRO', 'Plus', 'plus', 'mAx'].map((level, i) => '合成老师\t' + syntheticPhone(i) + '  ' + level).join('\n\n');
function batchUi(overrides = {}) {
  const elements = {};
  const field = key => elements[key] ??= {
    addEventListener(type, fn) { this[type] = fn; },
    replaceChildren(...children) { this.children = children; }, focus() {}
  };
  const ui = {
    isAdmin: true, canAccessModules: true, presets, window: field('window'),
    document: { getElementById: id => field(id.slice('adminBatch'.length)) },
    node: (_, textContent) => ({ textContent }),
    showMessage(el, text = '') { el.textContent = text; },
    jsonRequest: (method, body) => ({ method, body }), ...overrides
  };
  runInNewContext(helpers + snippet('    function parseAdminBatch(', '    function clearBindingImage(')
    + 'this.configure = configureAdminBatch; configure(presets);', ui);
  return { ui, ...elements };
}

test('batch checking rejects invalid or repeated phones, invalid names and levels and over 50 entries', () => {
  const { ui, Input, Check, Message } = batchUi();
  const phone = syntheticPhone(0);
  for (const value of ['', phone + ' ' + phone + ' Plus', '合成老师 1234 Plus', '合成老师 ' + phone + ' 无',
    '合成老师 ' + phone + ' 低', '合成老师 ' + phone + ' P', '合成老师 ' + phone + ' Plus Pro',
    roster + '\n合成老师 ' + phone + ' Pro']) {
    Input.value = value;
    Check.click();
    assert.match(Message.textContent, /请|重复/);
    assert.ok(!Message.textContent.includes(phone));
  }
  const many = Array.from({ length: 51 }, (_, i) => '甲老师 ' + syntheticPhone(i) + ' Plus');
  assert.throws(() => ui.parseAdminBatch(many.join('\n'), presets), /50/);
  assert.equal(ui.parseAdminBatch(many.slice(1).join('\r\n'), presets).length, 50);
  assert.equal(ui.parseAdminBatch('甲老师 ' + phone + ' Max', presets)[0].limit, presets.max);
  assert.throws(() => ui.parseAdminBatch('甲老师 ' + phone + ' Ultra', presets), /请检查/);
});

test('batch posts only on confirmation, masks numbers, skips conflicts and verifies saved limits by ID', async () => {
  const posts = [], users = [];
  const { Input, Check, Message, Confirm, Preview, Clear } = batchUi({
    async apiFetch(url, { method, body }) {
      const i = posts.push({ url, method, ...body }) - 1;
      if (i === 1) throw { status: 409 };
      const user = { id: 'fake-' + i, enabled: 1, note: body.note, phone_last4: body.phone.slice(-4) };
      users.unshift({ ...user, quota: { ...quota, limit: i === 2 ? presets.pro : body.weekly_tokens } });
      return { status: 201, json: async () => ({ user }) };
    },
    async refreshAdminUsers() { return users; }
  });
  Input.value = roster;
  Check.click();
  assert.equal(posts.length, 0);
  assert.equal(Input.value, '');
  assert.match(Message.textContent, /共 4 人/);
  assert.match(Preview.children[0].textContent, /合成老师.*尾号 0000.*Pro 99,999 点/);
  assert.match(Preview.children[3].textContent, /合成老师.*尾号 0003.*Max 499,995 点/);
  assert.doesNotMatch(JSON.stringify(Preview.children), /\d{11}/);
  const submit = Confirm.click();
  await Confirm.click();
  await submit;
  assert.deepEqual(posts, [presets.pro, presets.plus, presets.plus, presets.max].map((limit, i) => ({
    url: '/api/admin/users', method: 'POST', phone: syntheticPhone(i), note: '合成老师', weekly_tokens: limit
  })));
  assert.match(Message.textContent, /开通 2 人，已有账号 1 人，待处理 1 人/);
  assert.match(Preview.children[1].textContent, /未更改/);
  assert.match(Preview.children[2].textContent, /待核实/);
  assert.match(Preview.children[3].textContent, /已开通/);
  Clear.click();
  assert.equal(Preview.children.length, 0);
  assert.equal(Message.textContent, '');
});

test('batch stops on lost access, never echoes server errors or continues after logout', async () => {
  let count = 0;
  const { ui, Input, Check, Message, Confirm, Preview, Clear } = batchUi({
    async apiFetch() { count++; throw { status: 403, message: syntheticPhone(0) }; },
    async refreshAdminUsers() { throw new Error(); }
  });
  Input.value = roster;
  Check.click();
  await Confirm.click();
  assert.equal(count, 1);
  assert.match(Message.textContent, /开通 0 人.*刷新失败/);
  assert.match(Preview.children[2].textContent, /未提交/);
  assert.doesNotMatch(JSON.stringify(Preview.children), /\d{11}/);
  Clear.click();
  Input.value = roster;
  Check.click();
  ui.apiFetch = async () => { count++; throw new Error(); };
  const request = Confirm.click();
  ui.configure(null);
  await request;
  assert.equal(count, 2);
  assert.equal(Preview.children.length, 0);
  assert.equal(Message.textContent, '');
});
