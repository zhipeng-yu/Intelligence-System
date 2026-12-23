import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

const page = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
const source = page.slice(page.indexOf('function formattedReply('), page.indexOf('let reading;')) +
  page.slice(page.indexOf('function workbenchPartial('),page.indexOf('function watchWorkbenchProgress('));

function node(localName, text = '', className) {
  return { localName, text, className, childNodes: [],
    append(...children) { for (const entry of children) {
      this.childNodes.push(entry);
      if (typeof entry === 'object') entry.remove = () => this.childNodes.splice(this.childNodes.indexOf(entry),1);
    } },
    setAttribute(name,value) { this[name] = value; },
    style: { setProperty(name, value) { this[name] = value; } },
    get lastChild() { return this.childNodes.at(-1); },
    get textContent() { return this.text + this.childNodes.map(c => c.textContent ?? c).join(''); }
  };
}
const env = { node, URL, outputImage: f => node('figure',f.id) };
runInNewContext(source,env);
const code = (type, value) => '```' + type + '\n' + value + '\n```';

test('lesson disclosure is native, incomplete answers stay hidden, and stable blocks survive updates', () => {
  const draft = {body:node('div'),text:'',fixed:0,offset:0};
  const paint = value => env.workbenchPartial(draft,value,env.formattedReply);
  const quiz = code('quiz','哪一个？\nA. <script>\nB. 后者\n答案：B　因为……');
  paint(quiz.slice(0,-4));
  assert.ok(!draft.body.textContent.includes('因为'));
  paint(quiz + '\n\n');
  const disclosure = draft.body.lastChild.lastChild;
  assert.equal(disclosure.localName,'details');
  assert.equal(disclosure.childNodes[0].localName,'summary');
  assert.equal(disclosure.lastChild.textContent,'B　因为……');
  assert.equal(disclosure.open,undefined);
  disclosure.open = true;
  paint(quiz + '\n\n下一段');
  assert.equal(draft.body.childNodes[0].lastChild,disclosure);
  assert.doesNotMatch(draft.body.textContent,/```/);
});

test('only matching images on this answer load, never form a URL from a caption or another attachment', () => {
  const files = [{name:'特写.png', id:'owned', mime:'image/png'},{name:'文本.png',id:'other',mime:'text/plain'}];
  const text = '![插图](特写.png)\n\n![标注](文本.png)\n\n![第三方](https://invalid.test/a.png)\n\n![旧版](../old.jpg)';
  assert.doesNotMatch(env.formattedReply(text).textContent,/owned/);
  const used = new Set();
  const body = env.formatContent(text,files,used);
  assert.deepEqual([...used],['owned']);
  assert.match(body.textContent,/owned插图/);
  assert.doesNotMatch(body.textContent,/other/);
  assert.match(env.formatContent('![说明](特写.png)',[]).textContent,/图片不可用/);
});

test('bounded diagrams and numeric scales use fixed DOM nodes, fall back to text on an invalid schema', () => {
  for (const kind of ['compare','map','timeline','bars']) {
    const item = env.formattedReply(code(kind,'甲 | 2\n乙 | 8')).lastChild;
    assert.equal(item.className,'wb-lesson wb-' + kind);
    if (kind === 'bars') assert.equal(item.childNodes[0].lastChild.style['--amount'],'25%');
    assert.equal(env.formattedReply(code(kind,'甲 | 2\n'.repeat(25))).lastChild.localName,'pre');
  }
  for (const kind of ['bars','html','__proto__','constructor','quiz']) {
    assert.equal(env.formattedReply(code(kind,'甲 | url(https://bad)\n乙 | 8')).lastChild.localName,'pre');
  }
});
