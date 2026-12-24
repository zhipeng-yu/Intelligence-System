import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
const ui = {};
runInNewContext(html.slice(html.indexOf('    function mergeWorkbenchHistory('), html.indexOf('    const workbench = (')), ui);
const ids = rows => Array.from(rows, item => item.id);
const fresh = () => ({ threads: [], recentIds: new Set(), projects: [] });

test('recent groups use local calendar boundaries, sort by update and leave server pagination order intact', () => {
  const now = new Date(2026, 0, 2, 0, 1);
  const rows = [31, 1, 8, 0, 2, 7, 30].map(age => ({
    id: age, updated_at: new Date(2026, 0, 2 - age, age ? 23 : 0).toISOString()
  }));
  const groups = ui.workbenchDates(rows, now);
  assert.deepEqual([...groups].map(([label, items]) => [label, ids(items)]), [
    ['今天', [0]], ['昨天', [1]], ['过去 7 天', [2, 7]], ['过去 30 天', [8, 30]], ['2025 年 12 月', [31]]
  ]);
  assert.deepEqual(ids(rows), [31, 1, 8, 0, 2, 7, 30]);
});

test('in-flight chats survive pagination and leave the active section only on a confirmed result', () => {
  const state = fresh();
  const older = { id: 'old', status: 'processing' };
  const pinned = { id: 'pin', pinned: true, status: 'processing' };
  ui.organizeWorkbenchPage(state, { threads: [pinned], next_cursor: '5', projects: [],
    pinned: [pinned], grouped: [], processing: [pinned, older] }, false);
  ui.organizeWorkbenchPage(state, { threads: [{id:'new'}], next_cursor: '3' }, true);
  assert.deepEqual(ids(ui.workbenchSections(state).processing), ['pin','old']);
  assert.deepEqual(ids(ui.workbenchSections(state).recent), ['new']);
  ui.organizeWorkbenchPage(state, { threads: [{ ...older, status:'completed' }], next_cursor: null }, true);
  assert.deepEqual(ids(ui.workbenchSections(state).processing), ['pin']);
  assert.deepEqual(ids(ui.workbenchSections(state).recent), ['new','old']);
});

test('organized conversations outside the newest page stay accessible and never appear twice in the same section', () => {
  const state = fresh();
  const a = { id: 'a', pinned: true };
  const b = { id: 'b' };
  const c = { id: 'c', pinned: true, project_id: 'p' };
  const d = { id: 'd', project_id: 'p' };
  ui.organizeWorkbenchPage(state, {
    threads: [a, b], next_cursor: '2', pinned: [a, c], grouped: [c, d],
    projects: [{ id: 'p', name: '备课' }, { id: 'empty', name: '新项目' }]
  }, false);
  assert.equal(state.nextHistory, '2');
  const first = ui.workbenchSections(state);
  assert.deepEqual(ids(first.pinned), ['a', 'c']);
  assert.deepEqual(ids(first.projects.get('p')), ['c', 'd']);
  assert.deepEqual(ids(first.projects.get('empty')), []);
  assert.deepEqual(ids(first.recent), ['b']);
  ui.organizeWorkbenchPage(state, { threads: [c, d, { id: 'e' }], next_cursor: null }, true);
  assert.equal(state.nextHistory, null);
  assert.deepEqual(ids(state.threads), ['a', 'b', 'c', 'd', 'e']);
  assert.deepEqual(ids(ui.workbenchSections(state).recent), ['b', 'e']);
});

test('pinning moves the whole folder once and preserves its children and independent chat pins', () => {
  const state = fresh();
  const pinned = { id: 'a', pinned: true, project_id: 'p' };
  const child = { id: 'b', project_id: 'p' };
  for (const value of [false, true, false]) {
    ui.organizeWorkbenchPage(state, {
      threads: [pinned, child], pinned: [pinned], grouped: [pinned, child], next_cursor: null,
      projects: [{ id: 'p', pinned: value }, { id: 'other', pinned: false }]
    }, false);
    const sections = ui.workbenchSections(state);
    assert.deepEqual(ids(sections.pinnedProjects), value ? ['p'] : []);
    assert.deepEqual(ids(sections.otherProjects), value ? ['other'] : ['p','other']);
    assert.deepEqual(ids(sections.projects.get('p')), ['a','b']);
    assert.deepEqual(ids(sections.pinned), ['a']);
    assert.deepEqual(ids(sections.recent), []);
  }
});

test('deleting a project moves the conversation to recent and leaves other pins intact', () => {
  const state = fresh();
  const pinned = { id: 'a', pinned: true };
  const grouped = { id: 'b', project_id: 'p' };
  ui.organizeWorkbenchPage(state, {
    threads: [pinned, grouped], pinned: [pinned], projects: [{ id: 'p', name: '项目' }], grouped: [grouped]
  }, false);
  ui.organizeWorkbenchPage(state, {
    threads: [pinned, { id: 'b', project_id: null }], pinned: [pinned], projects: [], grouped: []
  }, false);
  const result = ui.workbenchSections(state);
  assert.equal(result.projects.size, 0);
  assert.deepEqual(ids(result.pinned), ['a']);
  assert.deepEqual(ids(result.recent), ['b']);
});

test('new chat drafts and their unconfirmed receipt numbers are scoped to the selected project', () => {
  const initial = { text: '普通聊天', requestId: 'first' };
  const inProject = { text: '项目聊天', files: [{ name: '课程.pdf' }], requestId: 'second' };
  const state = { drafts: new Map([['', initial]]), projectDrafts: new Map(), projectId: '' };
  ui.workbenchDraftProject(state, 'p');
  assert.equal(state.drafts.has(''), false);
  state.drafts.set('', inProject);
  ui.workbenchDraftProject(state, '');
  assert.equal(state.drafts.get(''), initial);
  ui.workbenchDraftProject(state, 'p');
  assert.equal(state.drafts.get(''), inProject);
  state.drafts.delete('');
  ui.workbenchDraftProject(state, '');
  assert.equal(state.drafts.get(''), initial);
  ui.workbenchDraftProject(state, 'p');
  assert.equal(state.drafts.has(''), false);
});

test('the account control uses server display data and rejects anything other than four fallback digits', () => {
  assert.equal(ui.workbenchAccountLabel({ display_name: ' 林老师 ', phone_last4: '4321' }), '林老师');
  assert.equal(ui.workbenchAccountLabel({ display_name: ' ', phone_last4: '4321' }), '教师 · 4321');
  assert.equal(ui.workbenchAccountLabel({ phone_last4: '12345678901' }), '教师');
  assert.equal(ui.workbenchAccountLabel(null), '教师');
});
