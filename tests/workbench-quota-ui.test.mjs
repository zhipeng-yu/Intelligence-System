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
const presets = { low: 1234, medium: 10000, high: 99999 };
const quota = {
  limit: presets.medium, remaining: 7500, used: 2500, reserved: 0, presets,
  resets_at: '2026-12-27T16:00:00.000Z', incomplete: false
};

test('the weekly meter uses available tokens, keeps small balances visible and formats Monday in Beijing', () => {
  const ui = {};
  runInNewContext(helpers, ui);
  const view = ui.workbenchQuotaView(quota);
  assert.equal(view.level, '中档');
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

test('zero balance blocks new chats, file sends, follow-ups and regeneration without changing the draft', () => {
  const state = { id: '', status: { online: true, quota: { ...quota, remaining: 0 } } };
  const ui = { state, input: { value: '' }, draft: () => ({ text: '', files: [] }) };
  runInNewContext(helpers + snippet('      function retryMessage()', '      function confirmDeletion('), ui);
  ui.retryMessage();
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
  assert.equal(el('QuotaTitle').textContent, '额度来源：学校分配 · 中档');
  assert.equal(el('QuotaRemaining').textContent, '7,500');
  assert.equal(el('QuotaUsed').textContent, '2,500');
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
  const first = node('div');
  const read = ui.quotaPicker(first, presets);
  assert.equal(read(), presets.low);
  const select = first.children[0].children[0];
  const input = first.children[1].children[0];
  assert.equal(input.disabled, true);
  select.value = 'high';
  select.events.change();
  assert.equal(read(), presets.high);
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
});
