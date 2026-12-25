import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import test from 'node:test';
import assert from 'node:assert/strict';

const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
function uiFunction(name, context) {
  const start = html.search(new RegExp(`    (?:async )?function ${name}\\(`));
  assert.notEqual(start, -1);
  const signatureAndBody = html.slice(start).match(/^[\s\S]*?\n    \}(?=\r?\n)/);
  assert.ok(signatureAndBody);
  runInNewContext(signatureAndBody[0], context);
  return context[name];
}

test('the module notice stays out of the application grid before, during and after a click', () => {
  const rule = html.match(/#moduleNotice\s*\{([^}]*)\}/);
  assert.match(rule?.[1] ?? '', /position:\s*fixed\b/);
});

test('login reuses the initial session response and refreshes it after sign-out', async () => {
  const calls = [];
  const showLogin = uiFunction('showLogin', {
    appShell:{}, loginScreen:{}, phoneInput:{focus(){}}, setupLogin:key=>calls.push(key),
    apiFetch:path=>{ calls.push(path); return {json:()=>({turnstile_site_key:'second'})}; }
  });
  await showLogin({authenticated:false,turnstile_site_key:'first'});
  assert.deepEqual(calls,['first']);
  await showLogin();
  assert.deepEqual(calls,['first','/api/auth/me','second']);
});

test('only the owner preloads school data and opens restricted sections, network data waits for its tab', async () => {
  const shell = { hidden: true, classList: { toggle() {} } };
  const buttons = ['school', 'network', 'diagnosis', 'grading', 'workbench'].map(view => ({
    dataset: { view }, classList: { toggle() {} },
    setAttribute(name, value) { this[name] = value; }, removeAttribute(name) { delete this[name]; }
  }));
  const title = {}, mobile = {}, workbenchView = {};
  const loads = [];
  const context = {
    canAccessModules: false, moduleNotice: {}, moduleNoticeTimer: null,
    setTimeout(callback) { context.dismiss = callback; }, clearTimeout() {},
    appShell: shell, loginScreen: {}, schoolView: {}, networkView: {}, diagnosisView: {}, gradingView: {},
    document: {
      getElementById: id => ({ workbenchNav: buttons[4], workbenchView })[id],
      querySelectorAll: () => buttons,
      querySelector: selector => selector === '#pageTitle' ? title : mobile
    },
    workbench: {
      signIn(id) { this.id = id; },
      display(active) { workbenchView.hidden = !active; }
    },
    renderGradingVoice() {}, reveal() {}, refreshNetwork() { loads.push('network'); },
    setupUpload() { loads.push('upload'); }, isAdmin: false,
    currentGradingPage() {}, checkGradingConnection() {}, scheduleGradingDraw() {},
    refreshData() {
      loads.push('school');
      assert.equal(shell.hidden, false);
      assert.equal(workbenchView.hidden, false);
      assert.ok([context.schoolView, context.networkView, context.diagnosisView, context.gradingView].every(v => v.hidden));
      assert.deepEqual(buttons.filter(item => item['aria-current'] === 'page'), [buttons[4]]);
      assert.equal(title.textContent, 'AI 工作台');
      assert.equal(mobile.textContent, 'AI 工作台');
    }
  };
  const activate = uiFunction('activateView', context);
  const enter = uiFunction('enterApp', context);
  await enter('site', { id: 'first', can_access_modules: true });
  assert.deepEqual(loads, ['school', 'upload']);
  for (const button of buttons.slice(0, 4)) assert.equal(activate(button), true);
  loads.length = 0;
  await enter('', { id: 'second', note: 'initial-admin', can_access_modules: false });
  assert.equal(context.workbench.id, 'second');
  assert.deepEqual(loads, []);
  for (const button of buttons.slice(0, 4)) {
    assert.equal(activate(button), false);
    assert.equal(context.moduleNotice.textContent, '正在开发 敬请期待');
    assert.equal(workbenchView.hidden, false);
    assert.deepEqual(buttons.filter(item => item['aria-current'] === 'page'), [buttons[4]]);
    context.dismiss();
    assert.equal(context.moduleNotice.textContent, '');
  }
  await enter('site', { id: 'unknown' });
  assert.equal(activate(buttons[0]), false);
  assert.deepEqual(loads, []);
});

test('case changes restore each in-memory text and image draft and move focus to the case heading', () => {
  const firstImages = [{ url: 'blob:first', file: { name: 'first.png' } }];
  const answer = { value: 'First unsent answer' };
  const heading = { focus() { this.focused = true; } };
  const context = {
    selectedDiagnosisId: 'first', diagnosisBusy: false,
    diagnosisDraftImages: { answerImages: firstImages }, answerDrafts: new Map(),
    DIAGNOSIS_STATUS_LABELS: { active: 'AI 诊断中' }, formatDate: () => 'date',
    document: { querySelector: selector => selector === '#diagnosisAnswer' ? answer : heading },
    node: () => ({ append() {}, setAttribute() {}, addEventListener(type, callback) { this[type] = callback; } }),
    renderDraftImages() {}, showMessage() {}, renderDiagnoses() {}, scrollToElement() {}, diagnosisWorkspace: {}
  };
  const button = uiFunction('diagnosisCaseButton', context);
  button({ id: 'second', name: 'Second', status: 'active' }).click();
  assert.equal(answer.value, '');
  assert.equal(context.answerDrafts.get('first').text, 'First unsent answer');
  assert.equal(context.answerDrafts.get('first').images, firstImages);
  answer.value = 'Second unsent answer';
  button({ id: 'first', name: 'First', status: 'active' }).click();
  assert.equal(answer.value, 'First unsent answer');
  assert.equal(context.diagnosisDraftImages.answerImages, firstImages);
  assert.equal(context.answerDrafts.get('second').text, 'Second unsent answer');
  assert.equal(heading.focused, true);
  context.diagnosisBusy = true;
  button({ id: 'second', name: 'Second', status: 'active' }).click();
  assert.equal(context.selectedDiagnosisId, 'first');
});

test('undoing an erasure restores the mark in order and a new stroke only clears redo on its own page', () => {
  const first = { marks: [], undo: [], redo: [] }, second = { marks: [], undo: [], redo: [] };
  let current = first;
  const context = { currentGradingPage: () => current, gradingCommandState() {}, scheduleGradingDraw() {} };
  const record = uiFunction('recordGradingChange', context);
  const replay = uiFunction('replayGradingChange', context);
  const pen = { tool: 'pen' }, stamp = { tool: 'partial' }, arrow = { tool: 'arrow' };
  record(first, pen, 0, true);
  record(first, stamp, 1, true);
  record(first, pen, 0, false);
  replay(false);
  assert.deepEqual(first.marks, [pen, stamp]);
  current = second;
  record(second, arrow, 0, true);
  replay(false);
  assert.deepEqual(second.marks, []);
  current = first;
  replay(true);
  assert.deepEqual(first.marks, [stamp]);
  replay(false);
  record(first, arrow, 2, true);
  replay(true);
  assert.deepEqual(first.marks, [pen, stamp, arrow]);
  current = second;
  replay(true);
  assert.deepEqual(second.marks, [arrow]);
});

test('binding terminal states revoke the displayed image and key; halted queues stop polling', async () => {
  for (const [status, halted] of [['ready', false], ['expired', false], ['blocked', false], ['waiting', true], ['queued', true], ['ready', true], ['expired', true]]) {
    const image = { hidden: false, removeAttribute() { this.removed = true; } };
    const label = { textContent: '' };
    const revoked = [];
    const context = {
      bindingRequest: 'synthetic', bindingKey: {}, bindingImage: 'blob:synthetic',
      bindingImageRequest: 'synthetic', bindingExpiry: 1, bindingTimer: 2,
      apiFetch: async () => ({ json: async () => ({ halted, binding: { status, request_id: 'synthetic' } }) }),
      document: { querySelector: selector => selector === '#bindingQr' ? image : label },
      URL: { revokeObjectURL: value => revoked.push(value) },
      clearTimeout() {}, setTimeout() { assert.fail('Terminal state must stop polling'); }
    };
    uiFunction('clearBindingImage', context);
    await uiFunction('refreshBinding', context)();
    assert.equal(image.hidden, true);
    assert.equal(image.removed, true);
    assert.equal(context.bindingKey, null);
    assert.deepEqual(revoked, ['blob:synthetic']);
    if (halted || status === 'blocked') assert.match(label.textContent, /勿反复扫码/);
  }
});

test('AI submission locks navigation and inputs, then restores their prior disabled states', () => {
  const controls = [{ disabled: false }, { disabled: true }, { disabled: false }];
  const attrs = new Map();
  const form = { setAttribute: (key, value) => attrs.set(key, value), removeAttribute: key => attrs.delete(key) };
  const context = { diagnosisBusy: false, diagnosisAnswerForm: form,
    document: { querySelector: () => form, querySelectorAll: () => controls } };
  const unlock = uiFunction('lockDiagnosis', context)();
  assert.equal(context.diagnosisBusy, true);
  assert.equal(attrs.get('aria-busy'), 'true');
  assert.ok(controls.every(control => control.disabled));
  unlock();
  unlock();
  assert.equal(context.diagnosisBusy, false);
  assert.equal(attrs.has('aria-busy'), false);
  assert.deepEqual(controls.map(control => control.disabled), [false, true, false]);
});

test('reduced motion skips JS entry animation and smooth scrolling', () => {
  const element = { animations: 0, animate() { this.animations++; }, scrollIntoView(options) { this.scroll = options; } };
  const context = { reducedMotion: { matches: true } };
  uiFunction('reveal', context)(element);
  uiFunction('scrollToElement', context)(element);
  assert.equal(element.animations, 0);
  assert.equal(element.scroll.behavior, 'instant');
  assert.match(html, /@media \(prefers-reduced-motion: reduce\)[\s\S]*animation: none !important; transition: none !important/);
});
