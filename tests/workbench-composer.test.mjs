import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
const source = html.slice(html.indexOf('function workbenchTab('), html.indexOf('const workbench = ('));
function tabs(sessionStorage) {
  const env = { sessionStorage };
  runInNewContext(source, env);
  return env.workbenchTab;
}
function storage() {
  return {
    getItem(key) { return this[key] ?? null; },
    setItem(key, value) { this[key] = value; },
    removeItem(key) { delete this[key]; }
  };
}

test('session drafts survive refresh by teacher, project and chat without storing attachments', () => {
  const store = storage();
  const first = tabs(store)('a'), second = tabs(store)('a:b');
  const a = { text: '保留文字\n和换行', files: [{ name: 'not-stored.txt', data: 'not-stored' }], requestId: 'original' };
  first.write('x','',a);
  first.write('', 'x', { ...a, text:'新项目' });
  second.write('x','', { ...a, text:'另一账号' });
  first.choice = { model:'chosen', effort:'medium' };
  const restored = tabs(store)('a');
  assert.equal(restored.load('x','').requestId, 'original');
  assert.equal(restored.load('x','').text, a.text);
  assert.equal(restored.load('x','').missingFiles, true);
  assert.equal(restored.load('x','').files.length, 0);
  assert.equal(restored.load('','x').text, '新项目');
  assert.equal(restored.load('','').text, '');
  assert.equal(restored.choice.model, 'chosen');
  assert.equal(second.choice, null);
  assert.doesNotMatch(JSON.stringify(store), /not-stored/);
  restored.write('x','',null);
  assert.equal(first.load('x','').text, '');
  assert.equal(first.load('','x').text, '新项目');
  restored.clear();
  assert.equal(first.choice, null);
  assert.equal(first.load('','x').text, '');
  assert.equal(second.load('x','').text, '另一账号');
});

test('the first attachment is queued for commit before leaving the page', async () => {
  const calls = [], open = {}, store = storage();
  const env = {sessionStorage:store, crypto, indexedDB:{open() { calls.push('open'); return open; }}};
  runInNewContext(source,env);
  const tab = env.workbenchTab('a');
  assert.deepEqual(calls,['open']);
  open.result = {transaction() {
    return {
      objectStore() { return { put(files) { calls.push(files[0].name); } }; },
      commit() { calls.push('commit'); this.oncomplete(); }
    };
  }};
  open.onsuccess();
  tab.write('x','',{text:'保留', files:[{name:'draft.txt'}]});
  await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(calls,['open','draft.txt','commit']);
  assert.doesNotMatch(JSON.stringify(store),/draft\.txt/);
});

test('a denied IndexedDB getter leaves sign-in and in-memory attachments available', async () => {
  const env = {sessionStorage:storage(),crypto};
  Object.defineProperty(env,'indexedDB',{get() { throw new Error('storage blocked'); }});
  runInNewContext(source,env);
  const tab = env.workbenchTab('a'), draft = {text:'保留',files:[{name:'draft.txt'}]};
  tab.write('x','',draft);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(draft.unsaved,true);
  assert.equal(draft.files[0].name,'draft.txt');
  assert.equal(tab.load('x','').text,'保留');
});

test('unavailable tab storage does not prevent composing or choosing models', () => {
  const tab = tabs(undefined)('demo');
  tab.write('','',{ text:'demo', files:[] });
  tab.choice = { model:'chosen' };
  assert.equal(tab.choice, null);
  assert.equal(tab.load('','').text, '');
  tab.clear();
});
