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

test('fenced text stays verbatim in the draft and final answer, including quiz answers', () => {
  const draft = {body:node('div'),text:'',fixed:0,offset:0};
  const paint = value => env.workbenchPartial(draft,value,env.formattedReply);
  const content = '哪一个？\nA. <script>\nB. 后者\n答案：B　因为……';
  const quiz = code('quiz',content);
  paint(quiz.slice(0,-4));
  assert.equal(draft.body.textContent,content);
  paint(quiz + '\n\n');
  const pre = draft.body.lastChild;
  assert.equal(pre.localName,'pre');
  assert.equal(pre.lastChild.textContent,content);
  paint(quiz + '\n\n下一段');
  assert.equal(draft.body.childNodes[0],pre);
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

test('language identifiers never turn code into custom cards', () => {
  for (const kind of ['compare','map','timeline','bars','html','__proto__','constructor','quiz']) {
    const item = env.formattedReply(code(kind,'甲 | 2\n乙 | 8')).lastChild;
    assert.equal(item.localName,'pre');
    assert.equal(item.lastChild.textContent,'甲 | 2\n乙 | 8');
  }
});

test('six heading levels, task lists, empty captions and inline images', () => {
  const headings = Array.from({length:6},(_,i)=>'#'.repeat(i+1)+' 标题').join('\n');
  assert.deepEqual(env.formattedReply(headings).childNodes.map(h=>h.localName),['h1','h2','h3','h4','h5','h6']);
  const list = env.formattedReply('- [x] 甲\n- [ ] 乙').lastChild;
  assert.deepEqual(list.childNodes.map(li=>li.childNodes[0].checked),[true,false]);
  const files = [{name:'图.png', id:'owned', mime:'image/png'}];
  assert.equal(env.formatContent('![](图.png)\n\n图 ![例](图.png) 后',files).textContent,'owned图 owned 后');
});
