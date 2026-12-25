import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
const start = html.indexOf('function formattedReply(');
const renderer = html.slice(start, html.indexOf('let reading;', start));

function render(markdown, files) {
  const links = [], images = [];
  function node(localName, text = '') {
    const el = { localName, childNodes: [],
      append(...children) { this.childNodes.push(...children); },
      get textContent() { return text + this.childNodes.map(c => c.textContent ?? c).join(''); }
    };
    if (localName === 'a') links.push(el);
    return el;
  }
  const context = { node, URL,
    fileUrl: id => '/api/workbench/files/' + encodeURIComponent(id),
    outputImage(file) { images.push(file.id); return node('figure'); }
  };
  runInNewContext(renderer, context);
  const body = context.formatContent(markdown, files);
  return { links, images, text: body.textContent };
}

test('private Markdown downloads bind to the current reply, including bold labels, tables and revisions', () => {
  const file = { id: 'first', name: '讲稿 （2）.docx', mime: 'application/octet-stream' };
  const text = '**[下载](讲稿 （2）.docx)**\n\n| 成品 | 状态 |\n| --- | --- |\n| [讲稿](讲稿 （2）.docx) | 完成 |';
  assert.deepEqual(render(text).links, []);
  const first = render(text, [file]);
  assert.deepEqual(first.links.map(a => a.textContent), ['下载', '讲稿']);
  for (const link of first.links) {
    assert.equal(link.href, '/api/workbench/files/first');
    assert.equal(link.download, file.name);
  }
  const revision = { ...file, id: 'second' };
  assert.equal(render(text, [revision]).links[0].href, '/api/workbench/files/second');
  assert.deepEqual(render(text, [file, revision]).links, []);
  const removed = render(text, []);
  assert.deepEqual(removed.links, []);
  assert.match(removed.text, /下载/);
  assert.doesNotMatch(removed.text, /文件不可用/);
});

test('native image receipts use verified previews or inline downloads without contacting other origins', () => {
  const file = { id: 'local', name: '图 1.png', mime: 'image/png' };
  const text = '  ![原图](图 1.png)\n\n见 ![点击保存](图 1.png)。';
  assert.deepEqual(render(text).images, []);
  const final = render(text, [file]);
  assert.deepEqual(final.images, ['local']);
  assert.deepEqual(final.links.map(a => a.download), [file.name]);
  for (const files of [[], [{ ...file, mime: 'text/plain' }], [file, { ...file, id: 'ambiguous' }]]) {
    const result = render(text, files);
    assert.deepEqual(result.images, []);
    assert.deepEqual(result.links, []);
  }
});

test('paths, IDs and code do not become downloads, and public citations keep their origin', () => {
  const file = { id: 'owned', name: 'a.pdf', mime: 'application/pdf' };
  const text = '[甲](../a.pdf) [乙](sandbox:/mnt/data/a.pdf) [丙](/api/workbench/files/owned)\n' +
    '[丁](javascript:alert(1)) [戊](file:///a.pdf) [己](owned) ![图](https://example.org/img.png)\n' +
    '`[下载](a.pdf)`\n```\n[文件](a.pdf)\n```\n[来源](https://example.org/lesson)';
  const { links, images } = render(text, [file]);
  assert.deepEqual(images, []);
  assert.ok(links.every(a => !a.download && a.href.startsWith('https://example.org/') && a.rel.includes('noreferrer')));
  assert.equal(links.at(-1).textContent, '来源');
});
