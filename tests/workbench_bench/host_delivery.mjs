// Run with node tests/workbench_bench/host_delivery.mjs <temporary directory with playwright-core installed>.
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { setTimeout as wait } from 'node:timers/promises';

const dir = resolve(process.argv[2]);
const { chromium } = createRequire(join(dir, 'package.json'))('playwright-core');
async function run(mode, check) {
  const preview = spawn(process.execPath, ['tests/preview-server.mjs', '--workbench-demo',
    '--native-fixture', '--fixture-' + mode, '--exit-on-stdin-close'], {
    cwd: new URL('../../', import.meta.url), windowsHide: true, stdio: ['pipe', 'pipe', 'inherit'],
    env: { ...process.env, LEDU_PREVIEW_PORT: '0' }
  });
  const closed = once(preview, 'close');
  try {
    const lines = createInterface({input: preview.stdout});
    const [ready] = await once(lines, 'line', { signal: AbortSignal.timeout(15000) });
    const origin = /http:\/\/127\.0\.0\.1:\d+$/.exec(ready)?.[0];
    assert.ok(origin);
    const headers = {Origin:origin};
    async function api(path, body) {
      const res = await fetch(origin + '/api/workbench/' + path,
        {headers, body, method:body ? 'POST' : 'GET', signal:AbortSignal.timeout(10000)});
      assert.equal(res.headers.get('X-Ledu-Test-Mode'), 'native-fixture');
      assert.equal(res.status, body ? 202 : 200, path);
      return res.json();
    }
    const until = Date.now() + 45000;
    while (!(await api('status')).online) {
      assert.ok(Date.now() < until && preview.exitCode === null);
      await wait(250);
    }
    headers['X-Workbench-User'] = (await api('status')).user_id;
    await check(origin,api);
  } finally {
    preview.stdin.end();
    if (!await Promise.race([closed,wait(15000,null,{ref:false})])) preview.kill();
    assert.deepEqual(await closed,[0,null]);
  }
}

if (!process.argv.includes('--ui-only')) await run('batch', async (_, api) => {
  const ids = await Promise.all(Array.from({length:8}, async (_, i) => {
    const form = new FormData();
    form.set('request_id',crypto.randomUUID());
    form.set('content','合成并发任务 ' + i);
    return (await api('messages',form)).thread_id;
  }));
  assert.equal(new Set(ids).size,8);
  await Promise.all(ids.map(async id => {
    const until = Date.now()+100000;
    for (;;) {
      const result = await api('threads/'+id);
      if (result.thread.status !== 'processing') {
        assert.equal(result.messages.at(-1).content,'八路执行通过');
        return;
      }
      assert.ok(Date.now()<until);
      await wait(500);
    }
  }));
  const {quota} = await api('status');
  assert.equal(quota.used,8*300);
  assert.equal(quota.reserved,0);
  console.log('8 concurrent App Servers, PS/CMD/Node/Python, 2400 points settled');
});

if (!process.argv.includes('--batch-only')) await run('delivery', async (origin, api) => {
  const audio = spawnSync('python',['-B','-c',
    "import pathlib,sys,scipy.io;sys.stdout.buffer.write((pathlib.Path(scipy.io.__file__).parent/'tests/data/test-44100Hz-le-1ch-4bytes.wav').read_bytes())"
  ], {windowsHide:true});
  assert.equal(audio.status,0);
  const browser = await chromium.launch({channel:'chrome',headless:true});
  try {
    for (const [width,height] of [[1440,900],[390,844]]) {
      const mobile = width === 390;
      const page = await browser.newPage({viewport:{width,height},hasTouch:mobile,isMobile:mobile});
      const errors = [];
      page.on('pageerror',e => errors.push(e.message));
      page.on('console',msg => { if(msg.type()==='error') errors.push(msg.text().slice(0,100)); });
      try {
        await page.goto(origin);
        await page.waitForSelector('#wbFiles[accept*=".txt"]',{state:'attached'});
        await page.locator('#wbInput').fill('合成验收，请根据附件制作两班人数汇总。');
        await page.locator('#wbFiles').setInputFiles([
          {name:'counts.txt',mimeType:'text/plain',buffer:Buffer.from('18,24')},
          {name:'original.wav',mimeType:'audio/wav',buffer:audio.stdout}
        ]);
        await page.locator('#wbDrafts .wb-file-name').nth(1).waitFor();
        await page.locator('#wbSend').click();
        const views = page.locator('.wb-event-group[data-kind=imageView]');
        const checkViews = async () => {
          assert.equal(await views.locator('summary').innerText(),'已查看 5 张图像');
          if (!await views.evaluate(el => el.open)) await views.locator('summary').click();
          await views.scrollIntoViewIfNeeded();
          await page.waitForFunction(()=>[...document.querySelectorAll('.wb-viewed img')].filter(i=>i.naturalWidth).length===5,
            null,{timeout:8000});
          assert.deepEqual(await views.locator('img').evaluateAll(imgs=>imgs.map(i=>i.naturalWidth)),[240,250,260,270,280]);
          assert.doesNotMatch(await page.locator('#wbTranscript').textContent(),/Token|已上报|回报不全/);
        };
        await page.locator('.wb-live .wb-viewed').nth(4).waitFor({state:'attached',timeout:60000});
        await checkViews();
        const report = page.locator('a[download="report.docx"]').last();
        await report.or(page.getByText(/固定回包未取得|未能交付|无法可靠打开/)).first().waitFor({timeout:85000});
        assert.ok(await report.isVisible());
        // File cards can appear before the last characters of the streamed reply.
        await page.getByText('媒体',{exact:true}).first().waitFor();
        const groups = page.locator('.wb-event-group[data-kind=commandExecution]');
        for (const group of await groups.all()) {
          if (!await group.evaluate(el => el.open)) await group.locator(':scope > summary').click();
        }
        const stdout = await groups.locator('.wb-terminal pre:nth-of-type(2)').allTextContents();
        assert.match(stdout.join('\n'), /DOCS-OK/);
        assert.match(stdout.join('\n'), /CHROME-OK/);
        for (const group of await groups.all()) await group.locator(':scope > summary').click();
        await checkViews();
        await views.locator('.wb-viewed').nth(4).click();
        await page.waitForFunction(()=>document.querySelector('#imagePreviewContent').naturalWidth===280);
        await page.keyboard.press('ArrowLeft');
        await page.waitForFunction(()=>document.querySelector('#imagePreviewContent').naturalWidth===270);
        await page.getByRole('button',{name:'下一张',exact:true}).click();
        await page.waitForFunction(()=>document.querySelector('#imagePreviewContent').naturalWidth===280);
        await page.keyboard.press('Escape');
        await page.reload();
        await checkViews();
        await views.screenshot({path:join(dir,width+'-viewed.png')});
        await page.mouse.move(1,1);
        await page.screenshot({path:join(dir,width+'.png')});
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);
        for (const [name,expected] of Object.entries({'report.docx':'42','totals.xlsx':'=SUM(A1:B1)',
          'class.pptx':'Total: 42','handout.pdf':'pdf','chart.mp4':'video','sample.wav':'audio'})) {
          await page.getByRole('button',{name:'预览 '+name,exact:true}).click();
          const panel=page.locator('#wbViewer');
          if (['audio','video'].includes(expected)) {
            await page.waitForFunction(selector => document.querySelector(selector)?.readyState>=1,'#wbViewer '+expected,{timeout:8000});
          } else if (expected==='pdf') {
            await panel.locator('.wb-pdf-sheet canvas').first().waitFor();
            assert.equal(await panel.locator('iframe').count(),0);
          } else {
            const options=panel.getByRole('button',{name:'预览选项'});
            await options.click();
            await panel.getByRole('button',{name:name.endsWith('.xlsx') ? '工作表与公式' : '内容',exact:true}).click();
            await panel.getByText(expected,{exact:true}).first().waitFor({timeout:6000});
            await options.click();
            await panel.getByRole('button',{name:'原版式',exact:true}).click();
            await panel.locator('.wb-original .wb-page img').waitFor({timeout:60000});
          }
          await page.screenshot({path:join(dir,width+'-'+name+'.png')});
          await panel.getByRole('button',{name:'关闭',exact:true}).click();
        }
        await page.getByRole('button',{name:'预览图片 page.png'}).last().click();
        await page.locator('#wbViewer .wb-picture img').waitFor();
        await page.keyboard.press('Escape');
        await page.locator('#wbTitle').click();
        await page.getByText('文件与版本',{exact:true}).click();
        await page.locator('#wbLibrary .wb-file').nth(9).waitFor();
        await page.locator('#wbLibrary header button').click();
        await page.locator('#wbTitle').click();
        await page.getByText('移动到项目',{exact:true}).first().click();
        await page.locator('#wbMoveTo').selectOption('new');
        const project = '合成资料 ' + width;
        await page.locator('#wbEditName').fill(project);
        await page.locator('#wbApplyEdit').click();
        await page.locator('#wbEdit').waitFor({state:'hidden'});
        if (mobile) await page.locator('#wbDrawerButton').click();
        const projectMenu = page.getByRole('button',{ name:'项目选项 · '+project, exact:true });
        await projectMenu.hover();
        await projectMenu.click();
        await page.getByText('项目说明与文件',{exact:true}).click();
        await page.locator('#wbLibrary .wb-file').nth(9).waitFor();
        await page.getByRole('textbox',{name:'项目说明'}).fill('受众为四年级教师');
        await page.getByRole('button',{name:'保存项目说明'}).click();
        await page.getByText('已保存',{exact:true}).waitFor();
        await page.locator('#wbLibrary article').filter({hasText:'report.docx'}).getByText('加入草稿').click();
        await page.locator('#wbDrafts').getByText('report.docx').waitFor();
        await page.getByRole('button',{name:'移除 report.docx'}).click();
        for (const name of ['report.docx','totals.xlsx','class.pptx','handout.pdf','chart.mp4','sample.wav','media.zip','page.png']) {
          const link = page.locator('a[download="'+name+'"]').last();
          const [file] = await Promise.all([page.waitForEvent('download'),link.click()]);
          assert.equal(file.suggestedFilename(),name);
          await file.saveAs(join(dir,width+'-'+name));
        }
        const check = spawnSync('python',['-B','-X','utf8','-c',String.raw`import sys, docx, openpyxl, pptx, pymupdf, zipfile
from PIL import Image
p=sys.argv[1]
assert docx.Document(p+'report.docx').paragraphs[1].text=='42'
assert [c.value for c in openpyxl.load_workbook(p+'totals.xlsx').active[1]]==[18,24,'=SUM(A1:B1)']
assert pptx.Presentation(p+'class.pptx').slides[0].shapes.title.text=='Total: 42'
with pymupdf.open(p+'handout.pdf') as f: assert 'Total: 42' in f[0].get_text()
with zipfile.ZipFile(p+'media.zip') as z:
    assert b'ftyp' in z.read('chart.mp4')[:20] and b'44100 Hz' in z.read('audio.txt')
    assert z.read('chart.mp4') == open(p+'chart.mp4','rb').read()
Image.open(p+'page.png').verify()
`,join(dir,width+'-')], {windowsHide:true, timeout:15000});
        assert.equal(check.status,0,check.stderr?.toString());
        assert.deepEqual(await readFile(join(dir,width+'-sample.wav')),audio.stdout);
        assert.deepEqual(errors,[]);
        console.log(width,height,'2 uploads, 5 image views with preview and reload, 8 downloads, contents, no page errors');
      } catch(e) {
        console.error((await page.locator('#workbenchView').innerText()).slice(-450),errors);
        throw e;
      } finally {await page.close();}
    }
    const {quota} = await api('status');
    assert.equal(quota.used,900);
    assert.equal(quota.reserved,0);
  } finally {await browser.close();}
});

if (process.argv.includes('--live')) await run('live', async (origin,api) => {
  const browser = await chromium.launch({channel:'chrome',headless:true});
  try {
    for (const width of [1440,390]) {
      const page = await browser.newPage({viewport:{width,height:844},isMobile:width===390,hasTouch:width===390});
      const errors = [];
      page.on('pageerror', e => errors.push(e.message));
      page.on('response', res => { if(res.status()>=400) errors.push([res.status(),res.url().split('?')[0]]); });
      const send = async text => {
        await page.locator('#wbInput').fill(text);
        await page.locator('#wbSend').click({timeout:5000});
      };
      try {
        await page.goto(origin);
        await page.waitForSelector('#wbFiles[accept*=".txt"]',{state:'attached'});
        await send('网页浏览器演示');
        const img = page.locator('.wb-execution img:visible');
        await img.waitFor({timeout:24000});
        await page.reload();
        await img.waitFor({timeout:12000});
        await page.waitForFunction(()=>document.querySelector('.wb-live .wb-execution img')?.naturalWidth>0);
        await page.locator('.wb-execution summary').last().click();
        await page.locator('.wb-terminal pre:nth-of-type(2)').filter({hasText:'ACTUAL-CHROME'}).first().waitFor({timeout:8000});
        await page.screenshot({path:join(dir,'frame-'+width+'.png')});
        // Commit the first correction, then lose the response. The next
        // authenticated snapshot must reconcile it without another POST.
        let posts = 0;
        page.on('request', r => { if (r.url().includes('/workbench/signals/')) posts++; });
        if (width === 390) await page.route('**/workbench/signals/*', async route => {
          const saved = await route.fetch();
          assert.equal(saved.status(),200);
          await route.abort('connectionfailed');
        }, {times:1});
        const started = Date.now();
        await send('ADD-18');
        await page.waitForFunction(()=>document.querySelector('#wbInput').value==='',null,{timeout:5000});
        await send('CHANGE-42');
        await page.locator('.wb-signals').getByText('已接收 · CHANGE-42').waitFor({timeout:15000});
        console.log(width,'both corrections received ms',Date.now()-started);
        assert.equal(posts,2);
        await page.screenshot({path:join(dir,'live-'+width+'.png')});
        await page.getByText('两次调整均已送达，改为 42。',{exact:true}).waitFor({timeout:22000});
        assert.equal(await page.locator('.wb-signals p').count(),2);
        await send('STOP-DEMO');
        await page.locator('.wb-live .wb-step').first().waitFor({state:'attached'});
        const queue = page.locator('#wbQueueList');
        const queueText = async text => {
          await page.locator('#wbInput').fill(text);
          assert.ok(await page.getByRole('button',{name:'选择下一轮模型和推理强度'}).isVisible());
          assert.ok(await page.evaluate(()=> {
            const controls = [...document.querySelectorAll('.wb-tools button')].filter(el=>el.offsetWidth);
            const rows = controls.map(el=>el.getBoundingClientRect()).map(r=>r.y+r.height/2);
            return Math.max(...rows)-Math.min(...rows)<3 && document.documentElement.scrollWidth<=innerWidth;
          }));
          await page.locator('#wbNext').click();
          await queue.getByText(text,{exact:false}).waitFor({timeout:5000});
        };
        await page.locator('#wbFiles').setInputFiles({name:'next.txt',mimeType:'text/plain',buffer:Buffer.from('NEXT-BYTES')});
        await page.getByRole('button',{name:'预览 next.txt',exact:true}).click();
        await page.locator('#wbViewer').getByText('NEXT-BYTES').waitFor();
        await page.locator('#wbViewer').getByRole('button',{name:'关闭',exact:true}).click();
        await queueText('QUEUED-FILE');
        await queueText('编辑这条');
        await queue.getByRole('button',{name:'上移'}).click();
        await queue.locator('div').first().filter({hasText:'编辑这条'}).getByText('编辑',{exact:true}).click();
        await queue.locator('textarea').fill('RECOVER-DEMO');
        await queue.getByText('保存').click();
        await queue.getByText('RECOVER-DEMO').waitFor();
        await queueText('移除这条');
        await queue.getByRole('button',{name:'移除排队消息'}).last().click();
        await queue.getByText('移除这条').waitFor({state:'detached'});
        await page.screenshot({path:join(dir,'queue-'+width+'.png')});
        await page.context().setOffline(true);
        await wait(1200);
        await page.context().setOffline(false);
        await page.waitForResponse(r=>r.url().includes('/progress?') && r.status()===200,{timeout:7000});
        await page.goto('about:blank');
        await page.request.post(origin+'/api/auth/logout');
        assert.equal((await (await page.request.get(origin+'/api/auth/me')).json()).authenticated,false);
        await page.request.post(origin+'/api/auth/login');
        await page.goto(origin);
        await page.locator('.wb-live .wb-step').first().waitFor({state:'attached',timeout:8000});
        const stopping = Date.now();
        await page.locator('#wbInterrupt').click();
        await page.getByText(/已按你的要求停止/).waitFor({timeout:12000});
        console.log(width,'interrupt to final receipt ms',Date.now()-stopping);
        assert.equal(posts,3);
        await page.reload();
        await page.getByText(/已按你的要求停止/).waitFor();
        await page.locator('.wb-stop-receipt').filter({hasText:'已接收 · 停止任务'}).waitFor();
        await page.locator('#wbQueue').getByText(/已暂停/).waitFor({timeout:6000});
        assert.equal(await queue.locator('div').count(),2);
        await queue.getByRole('button',{name:'预览待发送附件 next.txt'}).click();
        await page.locator('#wbViewer').getByText('NEXT-BYTES').waitFor();
        await page.locator('#wbViewer').getByRole('button',{name:'关闭',exact:true}).click();
        await queue.getByRole('button',{name:'继续发送排队消息'}).click();
        await page.getByText('停止后工作目录已恢复',{exact:true}).waitFor({timeout:15000});
        await page.getByText('下一轮附件已读取，成品已生成。',{exact:true}).waitFor({timeout:18000});
        if (width===390) await page.getByRole('button',{name:'预览 queued.html',exact:true}).click();
        const download = await page.locator('#wbViewer a[download="queued.html"]').getAttribute('href',{timeout:5000});
        assert.match(await (await page.request.get(origin+download)).text(),/Next result/);
        await page.locator('#wbQueue').waitFor({state:'hidden'});
        console.log(width,'reorder/edit/delete, queued recovery, input bytes and unlinked HTML delivered');
        assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
        assert.deepEqual(errors,[]);
        assert.doesNotMatch(await page.locator('#wbTranscript').textContent(),/\d+ Token|\d+ 点 · 已上报/);
        console.log(width,'steer twice, interrupt, frame, reload, usage', (await api('status')).quota.used);
      } catch (e) {
        console.error((await page.locator('#workbenchView').innerText()).slice(-600),errors);
        throw e;
      } finally { await page.close(); }
    }
  } finally {await browser.close();}
});
