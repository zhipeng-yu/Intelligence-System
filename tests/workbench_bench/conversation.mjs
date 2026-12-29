// node tests/workbench_bench/conversation.mjs <temp directory containing playwright-core>
// Fixed public packets and synthetic file previews. No teacher data or model calls.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { readFileSync } from 'node:fs';

const dir = resolve(process.argv[2]);
const { chromium } = createRequire(join(dir, 'package.json'))('playwright-core');
const preview = spawn(process.execPath, ['tests/preview-server.mjs', '--exit-on-stdin-close'], {
  cwd:new URL('../../', import.meta.url), windowsHide:true, stdio:['pipe', 'pipe', 'inherit'],
  env:{...process.env, LEDU_PREVIEW_PORT:'0'}
});
const closed = once(preview, 'close');
const id = crypto.randomUUID(), request_id = crypto.randomUUID(), nonce = crypto.randomUUID();
const pictures = ['sheet-390.png','ux-ba51179/390-show.pptx.png','pdf-390.png']
  .map(path => readFileSync(new URL('../../artifacts/workbench-host/' + path, import.meta.url)));
const files = pictures.map(pic => ({name:'image.png',mime:'image/png',size:pic.length,id:crypto.randomUUID()}));
const title = '制作三年级冬季课程海报';
const text = '请参考这三张图，做一张三年级冬季班宣传海报。上方放课程标题和老师介绍，中间按顺序排七讲课程大纲，底部预留上课时间和报名二维码。先给我看竖版，注意标题在手机上也要清楚。';
const command = '"C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -Command \'Get-ChildItem in\'';
const signals = [{kind:'steer',outcome:'accepted',nonce,message:'上课时间改成周二下午 16:00–17:50，二维码的位置先留空。'}];
const at = new Date(2026,11,24,16,35).getTime();
const row = (kind, title, attrs={}) => ({agent:0,kind,title,state:'completed',...attrs});
const receipt = {tokens:86285,units:34514000,incomplete:0};
const steps = [
  row('commentary','我先核对参考图的尺寸和版式。',{state:'update'}),
  row('signal','',{nonce,state:'update'}),
  row('commentary','我会把上课时间放在海报底部，右侧留出报名二维码的位置。',{state:'update'}),
  row('commandExecution','执行命令',{command,output:'000001.png\n000002.png\n000003.png\n',exitCode:0,durationMs:185}),
  row('webSearch','网络搜索',{detail:'冬季课程海报设计参考\nhttps://example.org/posters'}),
  row('webSearch','网络搜索',{detail:'https://example.org/very-long-page?ref='+'abc'.repeat(60)}),
  row('commandExecution','执行命令',{command:'python inspect.py --format png',output:'<b>没有找到字体</b>',exitCode:1,state:'failed'}),
  row('imageView','查看图片',{fileId:files[0].id}), row('imageView','查看图片',{fileId:files[1].id}),
  row('answer','先空着，稍后我再补充。',{quote:'参考图里没有单独的老师照片，照片位置要先留空吗？'}),
].map((s,i) => ({...s,at:at+i*14000}));
let browser;
try {
  const [ready] = await once(createInterface({input:preview.stdout}), 'line', {signal:AbortSignal.timeout(15000)});
  const origin = /http:\/\/127\.0\.0\.1:\d+$/.exec(ready)[0];
  browser = await chromium.launch({channel:'chrome',headless:true});
  for (const [width,height] of [[1440,1180],[390,844],[844,390],[320,720]]) {
    const mobile = width < 1000;
    const page = await browser.newPage({viewport:{width,height},hasTouch:mobile,isMobile:mobile,reducedMotion:'reduce'});
    page.setDefaultTimeout(9500);
    const errors = [];
    page.on('pageerror', e=>errors.push(e.message));
    await page.addInitScript(key=>{
      sessionStorage.setItem('wb-active-u0',key);
      Object.defineProperty(navigator,'clipboard',{value:{writeText:async t=>{window.copied=t;}}});
    },id);
    let revision = 1;
    await page.route('**/*',async route=>{
      const url = new URL(route.request().url());
      if (url.origin !== origin) return route.abort();
      const path = url.pathname.replace('/api/workbench/','');
      const status = revision === 5 ? 'completed' : 'processing';
      const activity = {agents:[],plan:[],steps:structuredClone(steps),thinking:revision===2};
      if (revision === 1) {
        activity.steps = activity.steps.slice(0,5);
        Object.assign(activity.steps[3],{state:'inProgress',output:'000001.png\n',durationMs:null,exitCode:null});
        activity.steps.at(-1).state = 'inProgress';
        activity.steps[2].title = '我会把上课时间放在海报底部';
      }
      if (path === 'threads/'+id) {
        const messages = [{role:'user',id:'q',request_id,created_at:new Date(at).toISOString(),content:text,files}];
        if (revision === 5) messages.push({role:'assistant',id:'a',request_id,content:'好了。',activity,signals,receipt,files:[]});
        return route.fulfill({json:{thread:{id,request_id,title,status},messages}});
      }
      if (path === 'threads/'+id+'/progress') return route.fulfill({json:{request_id,status,revision,activity,signals,...receipt,
        queued:false,stage:revision>=3?'正在回答':'正在处理',text:revision===3?'好':revision===4?'好了。':''}});
      if (path === 'requests/'+request_id) return route.fulfill({json:{request_id,status,thread_id:id}});
      if (path === 'status') {
        const response = await route.fetch();
        return route.fulfill({response,json:{...await response.json(),online:true}});
      }
      if (path.startsWith('files/')) {
        const image = pictures[files.findIndex(f=>'files/'+f.id===path)];
        assert.ok(image);
        return route.fulfill({contentType:'image/png',body:image});
      }
      return route.continue();
    });
    try {
      await page.goto(origin+'/?view=workbench');
      const log = page.locator('.wb-execution');
      const search = log.locator('[data-kind=webSearch]');
      const searchTitle = search.locator('summary');
      await searchTitle.getByText('正在搜索网页',{exact:true}).waitFor();
      assert.equal(await search.evaluate(el=>el.open),false);
      assert.equal(await searchTitle.locator('svg').evaluate(el=>getComputedStyle(el).animationName),'none');
      await page.emulateMedia({reducedMotion:'no-preference'});
      assert.equal(await searchTitle.locator('svg').evaluate(el=>getComputedStyle(el).animationName),'wb-search');
      await page.emulateMedia({reducedMotion:'reduce'});
      assert.equal(await page.locator('.wb-wait:visible').count(),0);
      assert.doesNotMatch(await log.textContent(),/Token|已上报/);
      await searchTitle.screenshot({path:join(dir,'search-running-'+width+'.png')});
      await searchTitle.click();
      await search.getByText(/example.org\/posters/).waitFor();
      assert.equal(await search.locator('a').first().getAttribute('href'),'https://example.org/posters');
      const first = log.locator('.wb-command').first();
      await first.locator('summary').click();
      assert.equal(await first.locator('summary code').textContent(),'Get-ChildItem in');
      await first.getByRole('button',{name:'复制命令'}).click();
      assert.equal(await page.evaluate(()=>window.copied),command);
      await first.getByRole('button',{name:'复制输出'}).click();
      assert.equal(await page.evaluate(()=>window.copied),'000001.png\n');
      await log.locator('.wb-commentary').last().evaluate(el=>{
        window.note=el;
        const t=el.querySelector('p').firstChild;
        getSelection().setBaseAndExtent(t,3,t,7);
      });
      revision=2;
      await page.getByText('正在思考',{exact:true}).waitFor();
      assert.equal(await search.evaluate(el=>el.open),true);
      assert.equal(await searchTitle.innerText(),'已搜索网页 2 次');
      await page.emulateMedia({reducedMotion:'no-preference'});
      assert.equal(await searchTitle.locator('svg').evaluate(el=>getComputedStyle(el).animationName),'none');
      await page.emulateMedia({reducedMotion:'reduce'});
      assert.ok(await search.evaluate(el=>el.scrollWidth<=el.clientWidth));
      assert.equal(await page.evaluate(()=>window.note.isConnected && getSelection().toString()),'上课时间');
      await page.evaluate(()=>getSelection().removeAllRanges());
      await searchTitle.click();
      assert.ok(await first.evaluate(el=>el.open));
      assert.match(await first.locator('pre').last().textContent(),/000003.png/);
      assert.equal(await log.locator('.wb-terminal b').count(),0);
      await first.locator('summary').click();
      const viewed = log.locator('[data-kind=imageView]');
      await viewed.locator('summary').click();
      await viewed.scrollIntoViewIfNeeded();
      await page.waitForFunction(()=>[...document.querySelectorAll('.wb-viewed img')].filter(im=>im.naturalWidth).length===2);
      assert.deepEqual(await log.evaluate(el=>[...el.children].map(x=>x.dataset.kind||x.className)),
        ['wb-prose wb-commentary','wb-signals','wb-prose wb-commentary','commandExecution','webSearch','commandExecution','imageView','wb-signals']);
      assert.equal(await log.locator('.wb-quoted').textContent(),steps.at(-1).quote);
      const scroll=page.locator('#wbStream');
      await scroll.evaluate(el=>{el.scrollTop=0;});
      await page.waitForFunction(()=>[...document.querySelectorAll('.wb-image-strip img')].filter(im=>im.naturalWidth).length===3);
      const rects = await page.locator('.wb-image-strip img').evaluateAll(images=>images.map(el=>el.getBoundingClientRect()));
      assert.equal(new Set(rects.map(r=>r.top)).size,1);
      assert.ok(rects.every(r=>r.height>=65 && Math.abs(r.width-r.height)<1));
      assert.ok(await scroll.evaluate(el=>el.scrollWidth<=el.clientWidth && document.documentElement.scrollWidth<=innerWidth));
      await page.mouse.move(0,0);
      await page.screenshot({path:join(dir,'conversation-'+width+'.png')});
      await scroll.evaluate(el=>{el.scrollTop=el.scrollHeight;});
      await page.emulateMedia({colorScheme:'dark'});
      await page.waitForSelector('body[data-wb-dark]');
      await page.screenshot({path:join(dir,'conversation-dark-'+width+'.png')});
      revision=3;
      const body = page.locator('.wb-live > .wb-prose');
      await body.getByText('好',{exact:true}).waitFor();
      revision=4;
      await body.getByText('好了。',{exact:true}).waitFor();
      revision=5;
      await page.locator('.wb-reply-actions').waitFor();
      assert.doesNotMatch(await page.locator('#wbTranscript').textContent(),/Token|已上报|345,140/);
      assert.equal(await log.locator('.wb-signals').count(),2);
      assert.ok(await viewed.evaluate(el=>el.open));
      assert.deepEqual(errors,[]);
      console.log(width,'image strip, interleaved correction, quote, command, streaming and final receipt OK');
    } catch (error) {
      console.error(errors);
      await page.screenshot({path:join(dir,'conversation-error.png')});
      throw error;
    } finally { await page.close(); }
  }
} finally {
  await browser?.close();
  if (preview.exitCode === null) preview.kill();
  await closed;
}
