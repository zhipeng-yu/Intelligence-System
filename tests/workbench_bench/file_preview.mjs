// node tests/workbench_bench/file_preview.mjs <temporary directory with playwright-core installed>
// Chrome, in-memory Functions, real attachment bytes, synthetic users and fixed replies. No model.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { once } from 'node:events';
import { readFileSync, readdirSync } from 'node:fs';
import { createServer } from 'node:http';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { fixture } from '../network-fixture.mjs';
import { onRequest } from '../../functions/api/workbench/[[path]].js';

const dir = resolve(process.argv[2]);
const { chromium } = createRequire(join(dir,'package.json'))('playwright-core');
execFileSync('python',['-B','-X','utf8','-c',String.raw`
import datetime, docx, openpyxl, pptx, pymupdf, zipfile
from PIL import Image
from openpyxl.styles import Font, PatternFill
from pptx.util import Inches
Image.new('RGB',(440,160),'#3275a2').save('blue.png')
Image.new('RGB',(640,440),'#349875').save('green.png')
word = docx.Document()
word.add_heading('两班人数汇总',1)
word.add_paragraph().add_run('合计 42 人').bold = True
t = word.add_table(rows=2,cols=2)
for c,s in zip(t._cells,('班级','人数','一班','18')): c.text=s
word.add_picture('blue.png',width=docx.shared.Inches(3))
word.save('report.docx')
book = openpyxl.Workbook()
s = book.active
s.title = '数据'
s.merge_cells('A1:C1')
s['A1'] = '两个班级'
s['A1'].font = Font(color='FFFFFF',bold=True)
s['A1'].fill = PatternFill('solid',fgColor='276747')
s['A2'],s['C2'],s['D2'] = 18,24,'=SUM(A2:C2)'
totals = book.create_sheet('总数')
totals.append([42,0.25,datetime.date(2026,12,24)])
totals['B1'].number_format = '0%'
book.save('table.xlsx')
p = pptx.Presentation()
p.slides.add_slide(p.slide_layouts[0]).shapes.title.text='Total: 42'
slide = p.slides.add_slide(p.slide_layouts[6])
slide.shapes.add_picture('green.png',Inches(1),Inches(2),Inches(3))
slide.shapes.add_textbox(Inches(5),Inches(2),Inches(4),Inches(1)).text='Class A'
p.save('slides.pptx')
pdf = pymupdf.open()
pdf.new_page().insert_text((40,60),'Total: 42')
pdf.new_page().insert_text((40,60),'Class A: 18')
pdf.save('handout.pdf')
with zipfile.ZipFile('pack.zip','w') as z: z.writestr('list.txt','18,24')
`],{cwd:dir,windowsHide:true});

const origin = 'http://127.0.0.1:8940', api = origin+'/api/workbench/';
const {db,env} = await fixture({after(){}},false,false);
const migrations = new URL('../../migrations/',import.meta.url);
for (const file of readdirSync(migrations).sort().filter(f=>f.includes('_workbench'))) {
  db.sql.exec(readFileSync(new URL(file,migrations),'utf8'));
}
const storage = new Map();
env.WORKBENCH_DEMO = '1';
env.WORKBENCH_WORKER_KEY = crypto.randomUUID();
env.BUCKET = {
  async put(key,stream) { storage.set(key,await new Response(stream).arrayBuffer()); },
  async get(key) { return storage.has(key) ? {body:storage.get(key)} : null; },
  async delete(keys) { for (const key of [keys].flat()) storage.delete(key); }
};
const form = fields => {
  const data = new FormData();
  for (const [key,value] of Object.entries(fields)) data.set(key,value);
  return data;
};
const worker = async (path,body) => {
  const headers = {'X-Workbench-Key':env.WORKBENCH_WORKER_KEY};
  if (!(body instanceof FormData)) { headers['Content-Type']='application/json'; body=JSON.stringify(body); }
  const request = new Request(api+'worker/'+path,{method:'POST',headers,body});
  const result = await onRequest({request,env});
  const data = await result.json();
  assert.equal(result.status,200,JSON.stringify(data));
  return data;
};
const heartbeat = () => worker('heartbeat',{ready:true,demo:true});
const html = readFileSync(new URL('../../index.html',import.meta.url));
const server = createServer(async (req,res) => {
  if (req.url === '/') { res.writeHead(200,{'Content-Type':'text/html;charset=utf-8'}); return res.end(html); }
  if (req.url === '/api/auth/me') return res.end(JSON.stringify({authenticated:true,user:{id:'u0'}}));
  if (!req.url.startsWith('/api/workbench/')) { res.writeHead(204); return res.end(); }
  const request = new Request(origin+req.url,{method:req.method,headers:{...req.headers,Cookie:'ledu_session=session-0'},
    ...(req.method === 'POST' && {body:req,duplex:'half'})});
  const result = await onRequest({request,env});
  res.writeHead(result.status,Object.fromEntries(result.headers));
  res.end(Buffer.from(await result.arrayBuffer()));
}).listen(8940,'127.0.0.1');
await once(server,'listening');
const browser = await chromium.launch({channel:'chrome',headless:true});
try {
  for (const [width,height] of [[1440,900],[1230,748],[390,844]]) {
    const mobile = width===390;
    const page = await browser.newPage({viewport:{width,height},hasTouch:mobile,isMobile:mobile,reducedMotion:'reduce'});
    page.setDefaultTimeout(6000);
    const errors = [];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route(/^https?:/,route => {
      if (route.request().url().startsWith(origin+'/')) return route.continue();
      errors.push(route.request().url());
      return route.abort();
    });
    const view = page.locator('#wbViewer'), transcript = page.locator('#wbTranscript');
    const button = (root,name) => root.getByRole('button',{name,exact:true});
    const shot = name => page.screenshot({path:join(dir,width+'-'+name+'.png')});
    const open = async name => {
      await button(transcript,'预览 '+name).last().click();
      await view.locator('header strong').filter({hasText:name}).waitFor();
    };
    const send = async (text,content,files,expected) => {
      await page.locator('#wbInput').fill(text);
      await Promise.all([page.waitForResponse(r=>r.url()===api+'messages' && r.status()===202),page.locator('#wbSend').click()]);
      const {job} = await worker('claim',{});
      if (expected) {
        const input = job.messages.at(-1);
        assert.equal(input.content,text);
        assert.equal(input.files.length,1);
        const request = new Request(api+'worker/files/'+input.files[0].id,{headers:{
          'X-Workbench-Key':env.WORKBENCH_WORKER_KEY,'X-Job-Id':job.id,'X-Job-Lease':job.lease
        }});
        assert.equal(await (await onRequest({env,request})).text(),expected);
      }
      const result = form({id:job.id,lease:job.lease,status:'completed',content});
      for (const [name,data] of files) result.append('files',new Blob([data ?? readFileSync(join(dir,name))]),name);
      await worker('result',result);
      await transcript.locator('.wb-entry:not(.wb-user)').last().filter({hasText:content.split('\n')[0]}).waitFor();
      return job;
    };
    try {
      await heartbeat();
      await page.goto(origin);
      if (width === 1230) await page.addStyleTag({content:
        '.wb-scope,#workbenchView{--wb-ink:#ececec;--wb-surface:#212121;--wb-muted:#b4b4b4;--wb-soft:#303030;--wb-line:#454545;color-scheme:dark}'});
      await send('汇总人数','第一版\n[下载清单](list.txt)',[['list.txt','old-version']]);
      await send('整理表格','班级资料\n[Word](report.docx) [Excel](table.xlsx) [PPT](slides.pptx) [PDF](handout.pdf)',
        [['report.docx'],['table.xlsx'],['slides.pptx'],['handout.pdf']]);
      await send('更新清单并附图','第二版\n\n![蓝色图](blue.png)\n\n[保存蓝色原图](blue.png)',
        [['blue.png'],['green.png'],['list.txt','new-version'],
          ['pack.zip'],['sample.html','<script>window.parent.sampleRan = true</script><img src="https://invalid.test/photo">']]);
      assert.equal(await transcript.locator('.wb-file-chip').count(),5);
      assert.equal(await transcript.locator('.wb-output').count(),2);
      assert.equal(await transcript.locator('a[download="blue.png"]').count(),1);
      assert.equal(await transcript.locator('a[download="green.png"]').count(),1);
      assert.equal(await transcript.locator('.wb-file').count(),3);
      await shot('cards');
      await open('report.docx');
      await view.locator('h2').filter({hasText:'两班人数汇总'}).waitFor();
      assert.equal(await view.locator('td').count(),4);
      await page.waitForFunction(()=>document.querySelector('#wbViewer article img')?.naturalWidth===440);
      await shot('word');
      const box = await view.boundingBox();
      if (mobile) {
        assert.equal(box.width,width);
        assert.equal(box.height,height);
        assert.ok(await view.evaluate(el=>el.matches(':modal')));
        await button(view,'关闭').click();
      } else {
        const input = page.locator('#wbInput');
        const left = await input.boundingBox();
        assert.ok(box.x >= left.x+left.width && box.width > 450);
        await input.fill('保留这段草稿');
        assert.equal(await input.inputValue(),'保留这段草稿');
        await button(view,'全屏查看').click();
        assert.ok(await view.evaluate(el=>el.matches(':modal')));
        await button(view,'并排查看').click();
      }
      await open('table.xlsx');
      const grid = view.locator('table');
      await grid.getByText('=SUM(A2:C2)',{exact:true}).waitFor();
      assert.deepEqual(await grid.locator('tr').last().locator('td').allTextContents(),['18','','24','=SUM(A2:C2)']);
      assert.equal(await grid.locator('td').first().getAttribute('colspan'),'3');
      assert.equal(await grid.locator('td').first().evaluate(el=>el.style.backgroundColor),'rgb(39, 103, 71)');
      await shot('excel');
      await view.getByLabel('工作表').selectOption({label:'总数'});
      await grid.getByText('42',{exact:true}).waitFor();
      await grid.getByText('25%',{exact:true}).waitFor();
      await grid.getByText('2026-12-24',{exact:true}).waitFor();
      await button(view,'关闭').click();
      await open('slides.pptx');
      await view.getByText('Total: 42',{exact:true}).first().waitFor();
      await view.getByLabel('页码').selectOption({index:1});
      await view.getByText('Class A',{exact:true}).first().waitFor();
      await page.waitForFunction(()=>document.querySelector('#wbViewer article img')?.naturalWidth===640);
      await shot('ppt');
      await view.getByTitle('上一页',{exact:true}).click();
      await view.getByText('Total: 42',{exact:true}).first().waitFor();
      await button(view,'关闭').click();
      await open('handout.pdf');
      await view.locator('iframe').waitFor();
      const pdf = await view.locator('iframe').getAttribute('src');
      assert.ok(pdf.endsWith('#navpanes=0&zoom=page-width'));
      assert.equal(await page.evaluate(async url=>(await (await fetch(url)).text()).slice(0,5),pdf),'%PDF-');
      await page.waitForTimeout(700);
      await shot('pdf');
      await button(view,'关闭').click();
      await open('pack.zip');
      await view.getByText('list.txt',{exact:true}).waitFor();
      await button(view,'关闭').click();
      await open('sample.html');
      await view.locator('pre').filter({hasText:'window.parent.sampleRan'}).waitFor();
      assert.equal(await view.locator('iframe,img,script').count(),0);
      assert.equal(await page.evaluate(()=>window.sampleRan),undefined);
      await button(view,'关闭').click();
      await button(transcript,'预览图片 blue.png').click();
      await view.getByTitle('放大',{exact:true}).click();
      await view.getByText('150%',{exact:true}).waitFor();
      await shot('image');
      if (mobile) {
        await view.getByTitle('适应窗口').click();
        const touch = await page.context().newCDPSession(page);
        for (const [type,x] of [['touchStart',300],['touchMove',180],['touchMove',60],['touchEnd',0]]) {
          await touch.send('Input.dispatchTouchEvent',{type,touchPoints:x ? [{x,y:400}] : []});
        }
      } else await page.keyboard.press('ArrowRight');
      await view.locator('img[alt="green.png"]').waitFor();
      await button(view,'上一张').click();
      await view.locator('img[alt="blue.png"]').waitFor();
      await page.keyboard.press('Escape');
      await open('list.txt');
      await view.getByText('new-version').waitFor();
      await view.getByLabel('已加载的同名版本').selectOption({index:0});
      await view.getByText('old-version').waitFor();
      const href = await view.getByLabel('下载原件').getAttribute('href');
      const other = await onRequest({env,request:new Request(origin+href,{headers:{Cookie:'ledu_session=session-1'}})});
      assert.equal(other.status,404);
      const [file] = await Promise.all([page.waitForEvent('download'),view.getByLabel('下载原件').click()]);
      assert.equal(file.suggestedFilename(),'list.txt');
      assert.equal(readFileSync(await file.path(),'utf8'),'old-version');
      await button(view,'加入草稿').click();
      await page.locator('#wbDrafts').getByText('list.txt').waitFor();
      if (!mobile) {
        assert.equal(await page.locator('#wbInput').inputValue(),'保留这段草稿');
        await button(view,'关闭').click();
      }
      await button(page.locator('#wbDrafts'),'预览 list.txt').click();
      await view.getByText('old-version').waitFor();
      await button(view,'关闭').click();
      await page.locator('#wbTitle').click();
      await page.getByText('文件与版本',{exact:true}).click();
      const library = page.locator('#wbLibrary');
      await library.locator('.wb-file').nth(9).waitFor();
      await button(library,'预览 list.txt').first().click();
      await view.getByText('new-version').waitFor();
      await button(view,'关闭').click();
      await library.locator('header button').click();
      await open('list.txt');
      await view.getByText('new-version').waitFor();
      if (!mobile) {
        await send('用之前的附件续改','第三版',[['list.txt','third-version']],'old-version');
        await view.getByText('new-version').waitFor();
        const versions = view.getByLabel('已加载的同名版本');
        await versions.locator('option').nth(3).waitFor({state:'attached'});
        await versions.selectOption({index:3});
        await view.getByText('third-version').waitFor();
        assert.match(await versions.locator('option:checked').innerText(),/^成品 3 /);
        await shot('revision');
        await page.setViewportSize({width:390,height:844});
        await page.waitForFunction(()=>document.querySelector('#wbViewer').matches(':modal'));
        await page.setViewportSize({width,height});
        await page.waitForFunction(()=>!document.querySelector('#wbViewer').matches(':modal'));
      }
      await button(view,'删除文件 list.txt').click();
      await page.locator('#wbConfirm [value="delete"]').click();
      await view.waitFor({state:'hidden'});
      assert.equal(await (await page.request.get(origin+href)).text(),'old-version');
      if (!mobile) {
        await open('report.docx');
        await page.locator('#wbNew').click();
        await view.waitFor({state:'hidden'});
      }
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      assert.deepEqual(errors,[]);
      console.log(width,'cards, Office, PDF, ZIP, inert HTML, gallery, versions, reuse, account isolation passed');
    } catch (error) {
      console.error(errors,await view.textContent(),(await page.locator('#workbenchView').innerText()).slice(-360));
      await shot('error');
      throw error;
    } finally { await page.close(); }
  }
} finally {
  await browser.close();
  server.close();
  db.sql.close();
}
