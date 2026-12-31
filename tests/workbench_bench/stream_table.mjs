// node tests/workbench_bench/stream_table.mjs <playwright dir> [prior index.html]
// Measure the actual Markdown parser and DOM patch separately from the model,
// transport, style and layout. Check each transition against a fresh parse.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';

const {chromium} = createRequire(join(resolve(process.argv[2]), 'package.json'))('playwright-core');
const browser = await chromium.launch({channel:'chrome',headless:true});
async function run(file) {
  const html = readFileSync(file,'utf8');
  const page = await browser.newPage();
  await page.addScriptTag({content:
    'function node(tag,text="",cls=""){const el=document.createElement(tag); if (text) el.textContent=text; if(cls) el.className=cls; return el;}\n' +
    html.slice(html.indexOf('function workbenchPartial('),html.indexOf('function watchWorkbenchProgress(')) +
    html.slice(html.indexOf('function formattedReply('),html.indexOf('let reading;'))
  });
  const times = await page.evaluate(() => {
    const make = () => ({body:document.createElement('div'),text:'',offset:0,fixed:0});
    const paint = (draft,text) => workbenchPartial(draft,text,formattedReply);
    const table = n => '明细\n\n| 序号 | 小组 | 参数 | 备注 |\n|---:|:---:|---|---|\n' +
      Array.from({length:n},(_,i)=>'| '+i+' | **甲** | `x|y` | 内容 |').join('\n');
    const draft = make();
    let text = table(8);
    for (const addition of ['', '\n', '|', '9 |', ' **乙', '** |', ' 1 |', ' 说明 |\n|10|', '\n\n', '下一段', '\n\n'+table(2)]) {
      text += addition;
      paint(draft,text);
      if (draft.body.innerHTML!==formattedReply(text).innerHTML) throw Error('append '+addition);
    }
    for (const snapshot of [table(3),table(3)+'\n|4|', '更正\n\n'+table(6), '']) {
      paint(draft,snapshot);
      if (draft.body.innerHTML!==formattedReply(snapshot).innerHTML) throw Error('correction');
    }
    return [40,300,1200].map(rows=>{
      const reply = make(), times = [];
      let source = table(rows);
      paint(reply,source);
      const first = reply.body.querySelector('td');
      for(let batch=0;batch<8;batch++) {
        const start = performance.now();
        for (const part of ['\n|','2 |',' 小组 |',' 变量 |',' 新内容 |']) {
          source += part;
          paint(reply,source);
        }
        times.push((performance.now()-start)/5);
      }
      if (reply.body.innerHTML!==formattedReply(source).innerHTML || first!==reply.body.querySelector('td')) throw Error('unstable table');
      times.sort((a,b)=>a-b);
      return {rows, meanMs:times.reduce((a,b)=>a+b)/times.length,medianMs:(times[3]+times[4])/2};
    });
  });
  await page.close();
  return times;
}
try {
  const before = process.argv[3] && await run(process.argv[3]);
  const current = await run(new URL('../../index.html',import.meta.url));
  if (before) assert.deepEqual(current.map(t=>t.rows),before.map(t=>t.rows));
  console.log(JSON.stringify({before,current}));
} finally { await browser.close(); }
