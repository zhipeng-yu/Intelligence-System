// node tests/workbench_bench/followup.mjs <playwright dir> [prior checkout]
// Authenticated Chrome -> local Functions -> SQLite. No model or remote requests.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { fixture, migrateWorkbench } from '../network-fixture.mjs';

const {chromium} = createRequire(join(resolve(process.argv[2]),'package.json'))('playwright-core');
const browser = await chromium.launch({channel:'chrome',headless:true});
const origin = 'http://127.0.0.1:8972', api = origin+'/api/workbench/';
const id = () => crypto.randomUUID();
async function run(root,current) {
  const {onRequest} = await import(new URL('functions/api/workbench/[[path]].js',root));
  const html = readFileSync(new URL('index.html',root));
  const {db,env} = await fixture({after(){}},false,false);
  migrateWorkbench(db.sql);
  Object.assign(env,{WORKBENCH_DEMO:'1',WORKBENCH_WORKER_KEY:id(),BUCKET:{}});
  const worker = async (path,data) => {
    const headers = {'X-Workbench-Key':env.WORKBENCH_WORKER_KEY};
    if (!(data instanceof FormData)) { headers['Content-Type']='application/json'; data=JSON.stringify(data); }
    const request = new Request(api+'worker/'+path,{method:'POST',headers,body:data});
    const res = await onRequest({request,env});
    assert.equal(res.status,200);
    return res.json();
  };
  await worker('heartbeat',{ready:true,demo:true});
  const thread = id(), now = Date.now();
  const answer = '|项目|内容|\n|---|---|\n'+Array.from({length:400},(_,i)=>'|'+i+'|**表格内容** 第 '+i+' 项|').join('\n');
  db.sql.prepare('INSERT INTO workbench_threads(id,user_id,title) VALUES(?,?,?)').run(thread,'u0','连续修改');
  for(let i=0;i<30;i++) {
    db.sql.prepare(`INSERT INTO workbench_jobs
      (id,thread_id,user_id,request_id,created_ms,updated_ms,content,reply,status,point_rate)
      VALUES(?,?,?,?,?,?,?,?,?,100)`).run(id(),thread,'u0',id(),now+i,now+i,'问题'+i,i===29 ? answer : '字'.repeat(12000),'completed');
  }
  const page = await browser.newPage();
  const errors = [], sizes = [], times = [];
  page.on('pageerror',error=>errors.push(error.message));
  page.setDefaultTimeout(7000);
  try {
    await worker('heartbeat',{ready:true,demo:true});
    await page.route('**/*', async route=>{
      const req = route.request(), url = new URL(req.url());
      assert.equal(url.origin,origin);
      if (url.pathname==='/') return route.fulfill({contentType:'text/html',body:html});
      if (url.pathname==='/api/auth/me') return route.fulfill({json:{authenticated:true,user:{id:'u0'}}});
      if (!req.url().startsWith(api)) return route.fulfill({status:204});
      const request = new Request(url,{method:req.method(),headers:{...req.headers(),cookie:'ledu_session=session-0'},
        body:req.postDataBuffer()});
      const res = await onRequest({env,request});
      const body = Buffer.from(await res.arrayBuffer());
      if (url.pathname.endsWith('/threads/'+thread)) sizes.push(body.length);
      await route.fulfill({status:res.status,headers:Object.fromEntries(res.headers),body});
    });
    await page.goto(origin);
    await page.locator('#wbRecentToggle').click();
    await page.locator('#wbHistory .wb-thread[data-id="'+thread+'"]').first().click();
    await page.locator('#wbTranscript table').last().waitFor();
    sizes.length = 0;
    for(let i=0;i<6;i++) {
      await page.locator('#wbInput').fill('请修改 '+i);
      const ms = await page.evaluate(()=>new Promise((resolve,reject)=>{
        const timer = setTimeout(()=>reject(new Error('missing live article')),7000);
        const log = document.querySelector('#wbTranscript');
        window.priorTable = [...log.querySelectorAll('table')].at(-1);
        const observer = new MutationObserver(()=>{
          if (!log.querySelector('.wb-live')) return;
          clearTimeout(timer);
          observer.disconnect();
          resolve(performance.now()-start);
        });
        observer.observe(log,{childList:true,subtree:true});
        const start = performance.now();
        document.querySelector('#wbSend').click();
      }));
      if (current) assert.ok(await page.evaluate(()=>window.priorTable.isConnected),'turn '+(i+1)+' bytes '+sizes);
      times.push(ms);
      const {job} = await worker('claim',{native:true,manifest:current,parallel:8});
      assert.equal(job.messages.at(-1).content,'请修改 '+i);
      const data = new FormData();
      for(const [key,value] of Object.entries({id:job.id,lease:job.lease,status:'completed',content:answer})) data.set(key,value);
      await worker('result',data);
      await page.locator('.wb-live').waitFor({state:'detached'});
      if (current) assert.equal(await page.locator('#wbTranscript table').count(),i+2);
    }
    assert.deepEqual(errors,[]);
    const median = list => {const sorted = [...list].sort((a,b)=>a-b); return (sorted[Math.floor((list.length-1)/2)]+sorted[Math.floor(list.length/2)])/2;};
    console.log(JSON.stringify({current,times,medianMs:median(times),detailBytes:median(sizes)}));
  } finally {
    await page.close();
    db.sql.close();
  }
}
try {
  if (process.argv[3]) await run(pathToFileURL(resolve(process.argv[3])+'/'),false);
  await run(new URL('../../',import.meta.url),true);
} finally { await browser.close(); }
