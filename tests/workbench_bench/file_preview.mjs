// node tests/workbench_bench/file_preview.mjs <temporary directory with playwright-core installed>
// Chrome, in-memory Functions, real attachment bytes, synthetic users and fixed replies. No model.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { once } from 'node:events';
import { readFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { fixture, migrateWorkbench } from '../network-fixture.mjs';
import { onRequest } from '../../functions/api/workbench/[[path]].js';

const dir = resolve(process.argv[2]);
const { chromium } = createRequire(join(dir,'package.json'))('playwright-core');
execFileSync('python',['-B','-X','utf8','-c',String.raw`
import datetime, docx, openpyxl, pptx, pymupdf, zipfile
from PIL import Image
from openpyxl.styles import Font, PatternFill
from openpyxl.chart import BarChart, Reference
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
chart = BarChart()
chart.add_data(Reference(s,min_row=2,max_row=2,min_col=1,max_col=3))
s.add_chart(chart,'A4')
book.save('table.xlsx')
# Fixed preview-service response with a chart. Office conversion is exercised by the host suite.
render = pymupdf.open()
frame = render.new_page(width=720,height=350)
frame.insert_text((54,55),'Class totals',fontsize=26)
for y,label,n in [(96,'A',18),(204,'B',24)]:
    frame.insert_text((56,y+38),label,fontsize=21)
    frame.draw_rect((90,y,90+20*n,y+64),fill=(.12,.48,.34),color=None)
    frame.insert_text((110+20*n,y+38),str(n),fontsize=21)
frame.get_pixmap().save('chart.png')
p = pptx.Presentation()
p.slides.add_slide(p.slide_layouts[0]).shapes.title.text='Total: 42'
slide = p.slides.add_slide(p.slide_layouts[6])
slide.shapes.add_picture('green.png',Inches(1),Inches(2),Inches(3))
slide.shapes.add_textbox(Inches(5),Inches(2),Inches(4),Inches(1)).text='Class A'
p.save('slides.pptx')
pdf = pymupdf.open()
pdf.new_page().insert_text((40,60),'Total: 42')
pdf.new_page().insert_text((40,60),'Class A: 18')
for n in range(3,33):
    pdf.new_page().insert_text((40,60),'Appendix '+str(n))
pdf.save('handout.pdf')
sample = pymupdf.open()
sheet = sample.new_page(width=612,height=792)
sheet.insert_font(fontname='Sample',fontbuffer=pymupdf.Font('cjk').buffer)
green = (.07,.36,.32)
def line(y,text,size=12,color=(.08,.18,.21),x=72):
    sheet.insert_text((x,y),text,fontsize=size,fontname='Sample',color=color)
sheet.insert_text((72,68),'CLASS REPORT     /     01',fontname='hebo',color=green,fontsize=10)
line(68,'班级数据样例',10,green,480)
line(105,'两班人数汇总',22)
line(137,'两个班共 42 人。二班比一班多 6 人。')
sheet.draw_rect((72,160,540,355),fill=(.94,.97,.96),color=None)
sheet.show_pdf_page(pymupdf.Rect(86,175,526,338),render,0)
line(392,'人数明细',16)
for i,row in enumerate([['班级','人数','占比'],['一班','18 人','42.9%'],['二班','24 人','57.1%'],['合计','42 人','100%']]):
    y = 408+i*32
    sheet.draw_rect((72,y,540,y+32),color=None,fill=green if not i else (.94,.97,.96) if i%2==0 else (1,1,1))
    for x,val in zip((84,250,420),row): line(y+21,val,11,(1,1,1) if not i else green,x)
    sheet.draw_line((72,y+32),(540,y+32),color=(.86,.9,.9),width=.5)
sample.subset_fonts()
sheet.get_pixmap().save('summary.png')
sample.save('summary.pdf')
with zipfile.ZipFile('pack.zip','w') as z: z.writestr('list.txt','18,24')
with open('site.html','w') as f:
    f.write('<link rel="stylesheet" href="styles/a.css"><button>Test</button><img src="img/blue.png"><script src="./js/app.js?v=1"></script>')
with zipfile.ZipFile('site.html.zip','w') as z:
    z.write('site.html')
    z.write('blue.png','img/blue.png')
    z.writestr('styles/a.css','button{color:rgb(20, 110, 44)}')
    z.writestr('js/app.js','document.querySelector("button").onclick = e => e.target.textContent = 42')
`],{cwd:dir,windowsHide:true});

let origin, api;
const {db,env} = await fixture({after(){}},false,false);
migrateWorkbench(db.sql);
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
const probes = [], pending = new Map();
let testUnavailable = false;
const server = createServer(async (req,res) => {
  if (req.url === '/') { res.writeHead(200,{'Content-Type':'text/html;charset=utf-8','Set-Cookie':'test_session=synthetic; Path=/; SameSite=Strict; HttpOnly'}); return res.end(html); }
  if (/^\/workbench-pdfjs-6\.5\.438(?:\.worker)?\.min\.js$/.test(req.url)) {
    res.writeHead(200,{'Content-Type':'application/javascript'});
    return res.end(readFileSync(new URL('../..'+req.url,import.meta.url)));
  }
  if (req.url === '/probe') { probes.push(req.headers.cookie); return res.end(); }
  if (req.url === '/api/auth/me') return res.end(JSON.stringify({authenticated:true,user:{id:'u0'}}));
  if (!req.url.startsWith('/api/workbench/')) { res.writeHead(204); return res.end(); }
  const page = req.url.match(/^\/api\/workbench\/files\/([\w-]+)\/preview(?:\/(\d+))?$/);
  if (page) {
    const id = page[1], file = db.sql.prepare('SELECT name FROM workbench_files WHERE id=?').get(id);
    assert.ok(file);
    assert.equal(req.headers['x-workbench-user'],'u0');
    if (req.method === 'POST') {
      const n = pending.get(id) || 0;
      pending.set(id,n+1);
      if (testUnavailable && file.name === 'table.xlsx' && !n) {
        res.writeHead(503,{'Content-Type':'application/json'});
        return res.end(JSON.stringify({error:'预览服务未就绪'}));
      }
      const status = file.name==='report.docx' ? ['queued','running'][n] || 'completed' :
        file.name==='table.xlsx' && !n ? 'failed' : 'completed';
      return res.end(JSON.stringify({status,pages:2}));
    }
    assert.ok(['1','2'].includes(page[2]));
    res.writeHead(200,{'Content-Type':'image/png'});
    return res.end(readFileSync(join(dir,file.name==='table.xlsx'?'chart.png':page[2]==='1'?'blue.png':'green.png')));
  }
  const request = new Request(origin+req.url,{method:req.method,headers:{...req.headers,Cookie:'ledu_session=session-0'},
    ...(req.method === 'POST' && {body:req,duplex:'half'})});
  const result = await onRequest({request,env});
  res.writeHead(result.status,Object.fromEntries(result.headers));
  res.end(Buffer.from(await result.arrayBuffer()));
}).listen(0,'127.0.0.1');
await once(server,'listening');
origin = 'http://127.0.0.1:'+server.address().port;
api = origin+'/api/workbench/';
const browser = await chromium.launch({channel:'chrome',headless:true});
try {
  for (const [width,height] of [[1920,1032],[1440,900],[1230,748],[390,844]]) {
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
    const options = async () => {
      const toggle = button(view,'预览选项');
      if (await toggle.getAttribute('aria-expanded') !== 'true') await toggle.click();
    };
    const mode = async name => { await options(); await button(view,name).click(); };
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
      testUnavailable = width === 1230;
      if (width === 1230) await page.emulateMedia({colorScheme:'dark'});
      await page.goto(origin);
      if (width === 1230) await page.locator('body[data-wb-dark]').waitFor();
      if (width === 1920) {
        const name = '两班人数汇总';
        const reply = ['整理好了，三份文件可以对照查看。',...['PDF 文档','Word 文档','PNG 图片'].map((label,i)=>{
          const filename = name+'.'+['pdf','docx','png'][i];
          return '**'+label+'**\n['+filename+']('+filename+')';
        })].join('\n\n');
        await send('整理两班人数，生成 PDF、Word 和 PNG 方便对照',reply,[
          [name+'.pdf',readFileSync(join(dir,'summary.pdf'))],
          [name+'.docx',readFileSync(join(dir,'report.docx'))],
          [name+'.png',readFileSync(join(dir,'summary.png'))]
        ]);
        await view.locator('canvas').waitFor();
        await transcript.locator('.wb-thumb img').waitFor();
        assert.equal(await transcript.locator('.wb-file-mention').count(),0);
        const group = transcript.locator('.wb-deliveries');
        assert.equal(await group.locator('.wb-delivery').count(),2);
        const row = group.locator('.wb-delivery').last();
        const size = await row.boundingBox();
        assert.ok(Math.abs(size.height-63)<2 && size.width>450);
        await row.click({position:{x:size.width-103,y:31}});
        await view.locator('.wb-original img').waitFor();
        const tabs = view.getByRole('tab');
        assert.equal(await tabs.count(),2);
        await tabs.first().click();
        const sheet = view.locator('.wb-pdf-sheet');
        await sheet.locator('canvas').waitFor();
        assert.equal(await tabs.count(),2);
        assert.equal((await view.boundingBox()).x,779);
        const box = await sheet.boundingBox();
        assert.equal(box.width,896);
        assert.equal(box.y,143);
        await page.mouse.move(610,578);
        await shot('comparison');
        const handle = view.getByRole('separator');
        await handle.hover();
        await page.mouse.down();
        await page.mouse.move(895,480);
        await page.mouse.up();
        assert.equal((await view.boundingBox()).x,895);
        await handle.dblclick();
        assert.equal((await view.boundingBox()).x,779);
        await group.locator('.wb-file-name').first().click();
        assert.equal(await tabs.count(),2);
        await button(view,'关闭标签页 '+name+'.pdf').click();
        await view.locator('.wb-original img').waitFor();
        assert.equal(await tabs.count(),1);
        assert.equal(await tabs.first().locator('strong').textContent(),name+'.docx');
        await button(view,'文件与版本').click();
        await page.locator('#wbLibrary .wb-file').nth(2).waitFor();
        assert.deepEqual(errors,[]);
        console.log(width,'two document rows, image thumbnail, split position, tabs, paper size, divider and library passed');
        continue;
      }
      await send('汇总人数','第一版\n[下载清单](list.txt)',[['list.txt','old-version']]);
      if (!mobile) {
        await view.locator('header strong').filter({hasText:'list.txt'}).waitFor();
        await button(view,'关闭').click();
      }
      await page.locator('#wbTitle').click();
      await page.getByText(mobile?'开启成品自动预览':'关闭成品自动预览',{exact:true}).click();
      await send('整理表格','班级资料\n[Word](report.docx) [Excel](table.xlsx) [PPT](slides.pptx) [PDF 第二页](handout.pdf#page=2)',
        [['report.docx'],['table.xlsx'],['slides.pptx'],['handout.pdf']]);
      if (mobile) {
        await view.locator('header strong').filter({hasText:'report.docx'}).waitFor();
        await button(view,'关闭').click();
        await page.locator('#wbTitle').click();
        await page.getByText('关闭成品自动预览',{exact:true}).click();
      } else assert.equal(await view.isVisible(),false);
      await send('更新清单并附图','第二版\n\n![蓝色图](blue.png)\n\n[保存蓝色原图](blue.png)',
        [['blue.png'],['green.png'],['list.txt','new-version'],
          ['pack.zip'],['sample.html','<button onclick="this.textContent=6*7">互动</button><script>try {parent.sampleRan=true} catch {} fetch("/probe",{credentials:"include",mode:"no-cors"})</script>']]);
      assert.equal(await transcript.locator('.wb-file-mention').count(),6);
      assert.equal(await transcript.locator('.wb-deliveries').count(),3);
      const row = transcript.locator('.wb-delivery').filter({hasText:'report.docx'});
      const save = row.getByRole('link',{name:'下载 report.docx'});
      assert.equal(await save.textContent(),'下载');
      assert.equal(await save.locator('svg').count(),1);
      const [download] = await Promise.all([page.waitForEvent('download'),save.click()]);
      assert.equal(await download.suggestedFilename(),'report.docx');
      assert.deepEqual(readFileSync(await download.path()),readFileSync(join(dir,'report.docx')));
      assert.ok(!await view.isVisible());
      assert.equal(await transcript.locator('.wb-output').count(),2);
      assert.equal(await transcript.locator('a[download="blue.png"]').count(),1);
      assert.equal(await transcript.locator('a[download="green.png"]').count(),1);
      assert.equal(await transcript.locator('.wb-file').count(),8);
      await shot('cards');
      await row.click({position:{x:8,y:8}});
      await view.getByRole('tab',{name:'report.docx'}).waitFor();
      await mode('内容');
      await view.locator('h2').filter({hasText:'两班人数汇总'}).waitFor();
      assert.equal(await view.locator('td').count(),4);
      await page.waitForFunction(()=>document.querySelector('#wbViewer article img')?.naturalWidth===440);
      await shot('word');
      await mode('原版式');
      await view.locator('.wb-page img').waitFor();
      assert.equal(await view.locator('.wb-page img').evaluate(el=>el.naturalWidth),440);
      await button(view,'下一页').click();
      await view.locator('.wb-page img[alt*="第 2 页"]').waitFor();
      await mode('内容');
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
      await view.getByText(/点原版式重试/).waitFor();
      await view.locator('table').waitFor();
      await mode('原版式');
      await view.locator('.wb-page img').waitFor();
      assert.equal(await view.locator('.wb-page img').evaluate(el=>el.naturalWidth),720);
      await shot('excel-native');
      await button(view,'框选引用').click();
      const rect = await view.locator('.wb-page img').boundingBox();
      const pos = n => ({x:rect.x+rect.width*n,y:rect.y+rect.height*n});
      if (mobile) {
        const touch = await page.context().newCDPSession(page);
        for (const [type,fraction] of [['touchStart',.2],['touchMove',.6],['touchEnd',0]]) {
          await touch.send('Input.dispatchTouchEvent',{type,touchPoints:fraction?[pos(fraction)]:[]});
        }
      } else {
        await page.mouse.move(pos(.2).x,pos(.2).y);
        await page.mouse.down();
        await page.mouse.move(pos(.6).x,pos(.6).y);
        await page.mouse.up();
      }
      await button(page.locator('#wbDrafts'),'预览图片 选区.png').waitFor();
      assert.match(await page.locator('#wbInput').inputValue(),/table.xlsx · 第 1 页 · 选区/);
      const thumb = page.locator('#wbDrafts img');
      await page.waitForFunction(()=>document.querySelector('#wbDrafts img')?.naturalWidth>0);
      assert.ok(Math.abs((await thumb.evaluate(el=>el.naturalWidth))-288)<3);
      await button(page.locator('#wbDrafts'),'移除 选区.png').click();
      await page.locator('#wbInput').fill(mobile?'':'保留这段草稿');
      if (mobile) await open('table.xlsx');
      await mode('工作表与公式');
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
      await view.locator('.wb-page img').waitFor();
      await button(view,'放映').click();
      if (mobile) await view.locator('.wb-page').tap({position:{x:275,y:300}});
      else await page.keyboard.press('ArrowRight');
      await view.locator('.wb-page img[alt*="第 2 页"]').waitFor();
      await shot('show');
      if (mobile) {
        const touch = await page.context().newCDPSession(page);
        for (const [type,x] of [['touchStart',80],['touchMove',160],['touchMove',310],['touchEnd',0]]) {
          await touch.send('Input.dispatchTouchEvent',{type,touchPoints:x ? [{x,y:400}] : []});
        }
        await view.locator('.wb-page img[alt*="第 1 页"]').waitFor();
        await button(view,'退出放映').click();
      }
      else await page.keyboard.press('Escape');
      await mode('内容');
      await view.getByText('Total: 42',{exact:true}).first().waitFor();
      await view.getByLabel('页码',{exact:true}).selectOption({index:1});
      await view.getByText('Class A',{exact:true}).first().waitFor();
      await page.waitForFunction(()=>document.querySelector('#wbViewer article img')?.naturalWidth===640);
      await shot('ppt');
      await view.getByTitle('上一页',{exact:true}).click();
      await view.getByText('Total: 42',{exact:true}).first().waitFor();
      await button(view,'关闭').click();
      await transcript.getByRole('button',{name:'PDF 第二页',exact:true}).click();
      await view.locator('.wb-pdf-sheet[data-page="2"] canvas').waitFor();
      assert.equal(await view.getByLabel('PDF 页码').inputValue(),'2');
      await button(view,'关闭').click();
      await open('handout.pdf');
      const firstPage = view.locator('.wb-pdf-sheet').first();
      await firstPage.locator('canvas').waitFor();
      const line = firstPage.getByText('Total: 42',{exact:true});
      await line.waitFor();
      const textBounds = await line.boundingBox(), firstBounds = await firstPage.boundingBox();
      assert.ok(Math.abs(textBounds.x-firstBounds.x-firstBounds.width*40/595)<2);
      assert.ok(Math.abs(textBounds.height-firstBounds.width*11/595)<2);
      assert.equal(await view.locator('iframe').count(),0);
      await shot('pdf');
      const scale = view.getByLabel('预览缩放');
      const normal = (await firstPage.boundingBox()).width;
      await scale.selectOption('125');
      assert.ok(Math.abs((await firstPage.boundingBox()).width-normal*1.25)<1);
      await scale.selectOption('100');
      await options();
      const pdf = await view.getByRole('link',{name:'单独打开 PDF'}).getAttribute('href');
      assert.equal(await page.evaluate(async url=>(await (await fetch(url)).text()).slice(0,5),pdf),'%PDF-');
      await view.getByLabel('在 PDF 中查找').fill('Appendix 31');
      await button(view,'查找下一页').click();
      await view.getByText('找到匹配 · 第 31 页').waitFor();
      const appendix = view.locator('.wb-pdf-sheet[data-page="31"]');
      await appendix.getByText('Appendix 31').waitFor();
      assert.ok(await view.locator('.wb-pdf-sheet canvas').count()<10);
      await firstPage.locator('canvas').waitFor({state:'detached'});
      await button(view,'预览选项').click();
      await appendix.getByText('Appendix 31').evaluate(el=>{
        const range = document.createRange();
        range.selectNodeContents(el);
        getSelection().removeAllRanges();
        getSelection().addRange(range);
      });
      await button(view,'引用所选').click();
      assert.match(await page.locator('#wbInput').inputValue(),/handout.pdf · 第 31 页\n> Appendix 31/);
      await page.locator('#wbInput').fill('');
      if (mobile) await open('handout.pdf');
      await options();
      await view.getByLabel('在 PDF 中查找').fill('Class A');
      await button(view,'查找下一页').click();
      await view.getByText('找到匹配 · 第 2 页').waitFor();
      await view.getByLabel('PDF 页码').selectOption('1');
      await options();
      await view.getByLabel('PDF 页码').selectOption('2');
      const second = view.locator('canvas[aria-label="PDF 第 2 页"]');
      await second.waitFor();
      await button(view,'打开文件').click();
      await button(view,'report.docx').click();
      assert.equal(await view.getByRole('tab').count(),2);
      await view.getByRole('tab',{name:'handout.pdf'}).click();
      await second.waitFor();
      assert.ok(await view.locator('.wb-pdf').evaluate(el=>el.scrollTop>0));
      await button(view,'关闭标签页 report.docx').click();
      assert.equal(await view.getByRole('tab').count(),1);
      await shot('pdf-region');
      await button(view,'框选引用').click();
      const bounds = await second.boundingBox();
      await page.mouse.move(bounds.x+22,bounds.y+24);
      await page.mouse.down();
      await page.mouse.move(bounds.x+175,bounds.y+110);
      const selection = await view.locator('.wb-crop').boundingBox();
      assert.ok(Math.abs(selection.x-(bounds.x+22))<2 && Math.abs(selection.y-(bounds.y+24))<2);
      assert.ok(Math.abs(selection.width-153)<2 && Math.abs(selection.height-86)<2);
      await page.mouse.up();
      await button(page.locator('#wbDrafts'),'预览图片 选区.png').waitFor();
      assert.match(await page.locator('#wbInput').inputValue(),/handout.pdf · 第 2 页 · 选区/);
      await button(page.locator('#wbDrafts'),'移除 选区.png').click();
      await page.locator('#wbInput').fill('');
      if (!mobile) await button(view,'关闭').click();
      await open('pack.zip');
      await view.getByText('list.txt',{exact:true}).waitFor();
      await button(view,'关闭').click();
      await open('sample.html');
      const htmlFrame = view.frameLocator('.wb-html');
      await htmlFrame.getByText('互动').click();
      await htmlFrame.getByText('42').waitFor();
      assert.equal(probes.length,1);
      assert.equal(probes.pop(),undefined);
      assert.equal(await view.locator('.wb-html').evaluate(el=>el.contentDocument),null);
      assert.equal(await page.evaluate(()=>window.sampleRan),undefined);
      await button(view,'源码').click();
      await view.locator('pre').filter({hasText:'parent.sampleRan'}).waitFor();
      assert.equal(await view.locator('iframe,img,script').count(),0);
      assert.equal(await page.evaluate(()=>window.sampleRan),undefined);
      await button(view,'关闭').click();
      await button(transcript,'预览图片 blue.png').click();
      await scale.selectOption('150');
      await view.locator('.wb-zoom span').getByText('150%',{exact:true}).waitFor();
      await shot('image');
      if (mobile) {
        await scale.selectOption('100');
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
      await options();
      await view.getByLabel('已加载的同名版本').selectOption({index:0});
      await view.getByText('old-version').waitFor();
      await options();
      await button(view,'恢复此版本').click();
      await button(view,'当前版本').waitFor();
      await view.locator('pre').evaluate(el=>{
        const range = document.createRange();
        range.setStart(el.firstChild,0);
        range.setEnd(el.firstChild,3);
        getSelection().removeAllRanges();
        getSelection().addRange(range);
      });
      await button(view,'引用所选').click();
      assert.match(await page.locator('#wbInput').inputValue(),/> list.txt.*\n> old\n/);
      await page.locator('#wbInput').fill(mobile?'':'保留这段草稿');
      if (mobile) {
        await open('list.txt');
        await options();
        await view.getByLabel('已加载的同名版本').selectOption({index:0});
      }
      await view.getByText('old-version').waitFor();
      const href = await view.getByLabel('下载原件').getAttribute('href');
      const other = await onRequest({env,request:new Request(origin+href,{headers:{Cookie:'ledu_session=session-1'}})});
      assert.equal(other.status,404);
      const [file] = await Promise.all([page.waitForEvent('download'),view.getByLabel('下载原件').click()]);
      assert.equal(file.suggestedFilename(),'list.txt');
      assert.equal(readFileSync(await file.path(),'utf8'),'old-version');
      await mode('用此版继续');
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
      await button(library,'当前版本').click();
      await library.locator('.wb-file').nth(8).waitFor();
      assert.equal(await button(library,'预览 list.txt').count(),1);
      await button(library,'预览 list.txt').click();
      await view.getByText('old-version').waitFor();
      await button(view,'关闭').click();
      await button(library,'当前版本').click();
      await library.locator('.wb-file').nth(9).waitFor();
      const boxes = library.getByRole('checkbox',{name:'选择 list.txt'});
      await boxes.first().check();
      await boxes.last().check();
      await shot('batch');
      const [archive] = await Promise.all([page.waitForEvent('download'),button(library,'下载 ZIP').click()]);
      execFileSync('python',['-B','-c','import sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); assert z.read("list.txt")==b"new-version" and z.read("list (2).txt")==b"old-version"',await archive.path()],{windowsHide:true});
      await button(library,'预览 list.txt').first().click();
      await view.getByText('new-version').waitFor();
      await button(view,'关闭').click();
      await button(library,'批量加入草稿').click();
      // The old version is already in the draft. Add only the other selected version.
      await page.locator('#wbDrafts .wb-file').nth(1).waitFor();
      assert.equal(await page.locator('#wbDrafts .wb-file').count(),2);
      await button(page.locator('#wbDrafts'),'预览 list.txt').last().click();
      await view.getByText('new-version').waitFor();
      await button(view,'关闭').click();
      await page.locator('#wbDrafts .wb-remove').last().click();
      await open('list.txt');
      await view.getByText('new-version').waitFor();
      if (!mobile) {
        await send('用之前的附件续改','第三版',[['list.txt','third-version']],'old-version');
        await view.getByText('new-version').waitFor();
        const versions = view.getByLabel('已加载的同名版本');
        await versions.locator('option').nth(3).waitFor({state:'attached'});
        await options();
        await versions.selectOption({index:3});
        await view.getByText('third-version').waitFor();
        assert.match(await versions.locator('option:checked').innerText(),/^成品 3 /);
        await shot('revision');
        await page.setViewportSize({width:390,height:844});
        await page.waitForFunction(()=>document.querySelector('#wbViewer').matches(':modal'));
        await page.setViewportSize({width,height});
        await page.waitForFunction(()=>!document.querySelector('#wbViewer').matches(':modal'));
      }
      await mode('删除文件 list.txt');
      await page.locator('#wbConfirm [value="delete"]').click();
      await view.waitFor({state:'hidden'});
      assert.equal(await (await page.request.get(origin+href)).text(),'old-version');
      if (mobile) await page.locator('#wbDrafts .wb-remove').click();
      await send('网页','独立网页',[['site.html'],['site.html.zip']]);
      await open('site.html');
      const site = view.frameLocator('.wb-html');
      await site.getByText('Test',{exact:true}).click();
      const done = site.getByText('42',{exact:true});
      await done.waitFor({timeout:5000});
      assert.equal(await done.evaluate(el=>getComputedStyle(el).color),'rgb(20, 110, 44)');
      assert.equal(await site.locator('img').evaluate(el=>el.naturalWidth),440);
      assert.equal(await view.locator('.wb-html').evaluate(el=>el.contentDocument),null);
      await button(view,'源码').click();
      assert.equal(await view.locator('pre').textContent(),readFileSync(join(dir,'site.html'),'utf8'));
      await button(view,'关闭').click();
      if (!mobile) {
        await open('report.docx');
        await page.locator('#wbNew').click();
        await view.waitFor({state:'hidden'});
      } else {
        const calls = [...pending.values()].reduce((a,b)=>a+b,0);
        await page.locator('#wbFiles').setInputFiles(join(dir,'slides.pptx'));
        await button(page.locator('#wbDrafts'),'预览 slides.pptx').click();
        await view.getByText('Total: 42',{exact:true}).first().waitFor();
        assert.equal(await button(view,'原版式').count(),0);
        await button(view,'放映').click();
        await button(view,'下一页').click();
        await view.getByText('Class A',{exact:true}).first().waitFor();
        await button(view,'退出放映').click();
        assert.equal([...pending.values()].reduce((a,b)=>a+b,0),calls);
        await button(view,'关闭').click();
      }
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      assert.deepEqual(errors,[]);
      console.log(width,'Office content + fixed pages, slideshow, PDF, ZIP, isolated HTML, gallery, restore, quote, batch, reuse, account isolation passed');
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
