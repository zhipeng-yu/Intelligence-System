import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');

test('workbench citations show the source domain and do not send a referrer', () => {
  const links = [];
  const node = (tag, text) => {
    const el = {localName:tag, text, childNodes:[], append(...items){this.childNodes.push(...items);}};
    if (tag === 'a') links.push(el);
    return el;
  };
  const env = {node, URL};
  const start = html.indexOf('function formattedReply(');
  runInNewContext(html.slice(start,html.indexOf('let reading;',start)),env);
  const result = env.formattedReply('见[参考](https://example.org/ref) 和 https://example.org/source。' +
    '\n[笔记](notes.pdf)' +
    '\n' + String.fromCharCode(96) + 'https://example.com/code' + String.fromCharCode(96));
  assert.deepEqual(links.map(l => l.href), ['https://example.org/ref','https://example.org/source']);
  assert.equal(links[0].text,'参考');
  assert.equal(links[0].title,'example.org');
  assert.ok(links.every(l => l.target === '_blank' && l.rel.includes('noreferrer')));
  assert.equal(result.childNodes[0].localName,'p');
});

test('reply label takes its model and effort from the submitted message', () => {
  const start=html.indexOf('const model = turnModel(message)');
  const code=html.slice(html.indexOf('function workbenchModelLabel('),html.indexOf('function chooseWorkbenchModel('))
    + html.slice(html.indexOf('function turnModel('),html.indexOf('function executionView('))
    + html.slice(start,html.indexOf('bar.append(status, extra)',start));
  const received=[];
  const env={message:{model:'gpt-6.3-astra',effort:'ultra',multiplier:1},
    state:{model:'other',effort:'low',status:{catalog:[{id:'gpt-6.3-astra',name:'GPT-6.3 Astra',multiplier:4}]}},
    bar:{append:el=>received.push(el.text)}, node:(_,text)=>({text}), workbenchEffortLabel:e=>e==='ultra'?'Ultra':'低'};
  runInNewContext(code,env);
  assert.deepEqual(received,['GPT-6.3 Astra 1× · Ultra']);
});
