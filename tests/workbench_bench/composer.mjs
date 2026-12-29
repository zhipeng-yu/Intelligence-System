// node tests/workbench_bench/composer.mjs <directory with node_modules/playwright-core>
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import { createInterface } from 'node:readline';

const { chromium } = createRequire(resolve(process.argv[2], 'package.json'))('playwright-core');

async function checkPicker(page, width, mobile) {
  const options = page.locator('#wbOptions'), panel = page.locator('#wbChoices');
  const slider = panel.getByRole('slider', { name: '推理强度' });
  const choose = locator => mobile ? locator.tap() : locator.click();
  const settled = () => panel.evaluate(el => Promise.all(el.getAnimations({subtree:true}).map(a=>a.finished.catch(()=>{}))));
  const snap = async name => {
    await page.mouse.move(0, 0);
    await settled();
    const box = await panel.boundingBox(), anchor = await options.boundingBox();
    const {width:w,height:h} = page.viewportSize();
    assert.ok(box.x >= 0 && box.y >= 0 && box.x + box.width <= w && box.y + box.height <= h, JSON.stringify(box));
    if (!mobile) {
      assert.ok(Math.abs(box.x + box.width - anchor.x - anchor.width) <= 1);
      assert.ok(Math.abs(anchor.y - box.y - box.height - 8) <= 1);
      assert.equal(box.width, 280);
      assert.ok(Math.abs(box.height - (name === 'models' ? 322 : 107)) <= 2, JSON.stringify(box));
    }
    const form = await page.locator('#wbForm').boundingBox();
    if (mobile && name === 'picker' && form.y > box.height + 18)
      assert.ok(box.y + box.height <= form.y);
    const x = Math.max(0,form.x-24), y = Math.max(0,Math.min(box.y,form.y)-18);
    await page.screenshot({path:resolve(process.argv[2], name+'-'+width+'.png'),
      clip:{x,y,width:Math.min(w-x,form.width+48),height:Math.min(h-y,Math.max(form.y+form.height,box.y+box.height)-y+20)}});
  };
  await choose(options);
  assert.equal(await slider.getAttribute('max'), '4');
  assert.equal(await slider.getAttribute('aria-valuetext'), '中');
  assert.equal(await panel.locator('[data-choice]').count(), 0);
  if (!mobile) {
    await settled();
    const sample = await panel.evaluate(el => {
      const start = el.getBoundingClientRect();
      el.querySelector('.wb-current-model').click();
      const resize = el.getAnimations().find(a => a.effect.getKeyframes().some(frame => frame.height));
      resize.pause();
      resize.currentTime = 50;
      const middle = el.getBoundingClientRect();
      const inert = el.querySelector('.wb-choice-page[inert]')?.inert;
      document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key:'End', bubbles:true}));
      const last = document.activeElement.dataset.choice;
      resize.finish();
      const end = el.getBoundingClientRect();
      return {start:start.toJSON(), middle:middle.toJSON(), end:end.toJSON(), inert, last};
    });
    assert.ok(sample.inert && sample.start.height < sample.middle.height && sample.middle.height < sample.end.height);
    assert.ok(Math.abs(sample.start.bottom - sample.middle.bottom) < 1);
    assert.equal(sample.last, 'model-gpt-5.6-luna');
    await page.keyboard.press('Escape');
  }
  await choose(panel.locator('.wb-current-model'));
  assert.equal(await panel.locator('[data-choice^="model-"]').count(), 9);
  assert.equal(await panel.locator('[aria-pressed=true]').getAttribute('data-choice'), 'model-gpt-6.2-sol');
  await choose(panel.locator('[data-choice="model-gpt-6.3-astra"]'));
  await settled();
  const bar = await slider.boundingBox(), mid = bar.y + bar.height/2;
  const at = fraction => bar.x + 15 + (bar.width - 30)*fraction;
  if (mobile) {
    const touch = await page.context().newCDPSession(page);
    const drag = (type, fraction) => touch.send('Input.dispatchTouchEvent', {
      type, touchPoints: fraction == null ? [] : [{x:at(fraction),y:mid}]
    });
    await drag('touchStart',.25);
    await drag('touchMove',.42);
    await drag('touchMove',.56);
    await drag('touchEnd');
    await touch.detach();
    assert.equal(await slider.inputValue(),'2');
    assert.equal(await panel.locator('.wb-strength-stops').evaluate(el=>el.style.getPropertyValue('--at')), '50%');
    await page.touchscreen.tap(at(.75), mid);
  } else {
    await page.mouse.move(at(.25),mid);
    await page.mouse.down();
    await page.mouse.move(at(.62),mid,{steps:12});
    const stops = panel.locator('.wb-strength-stops');
    const drag = await stops.evaluate(el => parseFloat(el.style.getPropertyValue('--at')));
    assert.ok(Math.abs(drag-62) < 1, 'thumb should follow pointer between stops: '+drag);
    await page.mouse.move(at(.75),mid,{steps:14});
    await page.mouse.up();
    assert.equal(await stops.evaluate(el => el.hasAttribute('data-drag')),false);
  }
  assert.equal(await slider.getAttribute('aria-valuetext'), '极高');
  assert.equal(await page.locator('#wbModelLabel').textContent(), 'GPT-6.3 Astra');
  assert.equal(await page.locator('#wbEffortLabel').textContent(), '极高');
  assert.match(await options.getAttribute('title'), /4×/);
  assert.equal(await panel.locator('.wb-strength-stops i').count(),5);
  await snap('picker');
  await choose(panel.locator('.wb-current-model'));
  assert.equal(await panel.locator('[aria-pressed=true]').getAttribute('data-choice'), 'model-gpt-6.3-astra');
  await snap('models');
  await page.keyboard.press('End');
  assert.equal(await page.locator(':focus').getAttribute('data-choice'), 'model-gpt-5.6-luna');
  await page.keyboard.press('Escape');
  assert.equal(await slider.inputValue(), '3');
  await slider.press('End');
  assert.equal(await slider.getAttribute('aria-valuetext'), 'Max');
  await slider.press('ArrowLeft');
  assert.equal(await slider.getAttribute('aria-valuetext'), '极高');
  await page.keyboard.press('Escape');
  assert.ok(await panel.evaluate(el=>el.hidden && el.inert && getComputedStyle(el).pointerEvents === 'none'));
  await panel.waitFor({state:'hidden'});
  assert.equal(await page.locator(':focus').getAttribute('id'), 'wbOptions');
  if (!mobile) {
    await options.evaluate(button => {
      const panel = document.querySelector('#wbChoices');
      button.click();
      panel.querySelector('.wb-current-model').click();
      button.click();
      button.click();
      panel.querySelector('.wb-strength-label').click();
      panel.querySelector('[data-choice="effort-high"]').click();
    });
    await settled();
    assert.equal(await panel.locator('.wb-choice-page').count(),1);
    assert.equal(await slider.getAttribute('aria-valuetext'),'高');
    await slider.press('Escape');
    await panel.waitFor({state:'hidden'});
    await page.emulateMedia({reducedMotion:'reduce'});
    await options.click();
    await panel.locator('.wb-current-model').click();
    assert.equal(await panel.evaluate(el=>el.getAnimations({subtree:true}).length),0);
    await page.keyboard.press('Escape');
    await slider.press('End');
    assert.equal(await panel.evaluate(el=>el.getAnimations({subtree:true}).length),0);
    await slider.press('Escape');
    assert.ok(await panel.isHidden());
    await page.emulateMedia({reducedMotion:'no-preference'});
  }
  console.log(width, 'model list, anchor, slider, keyboard, escape OK');
}

const preview = spawn(process.execPath, ['tests/preview-server.mjs', '--workbench-demo', '--exit-on-stdin-close'], {
  cwd: new URL('../../', import.meta.url), windowsHide:true, stdio:['pipe','pipe','inherit'],
  env: { ...process.env, LEDU_PREVIEW_PORT: process.env.LEDU_PREVIEW_PORT || '0' }
});
const closed = once(preview, 'close');
let browser;
try {
  const [line] = await once(createInterface({input:preview.stdout}), 'line', {signal:AbortSignal.timeout(15000)});
  const url = /http:\/\/127\.0\.0\.1:\d+$/.exec(line)?.[0];
  assert.ok(url);
  browser = await chromium.launch({channel:'chrome', headless:true});
  for (const [width,height] of [[1440,900],[320,720],[844,390],[390,844]]) {
    const mobile = width < 1000;
    const page = await browser.newPage({ viewport:{width,height}, isMobile:mobile, hasTouch:mobile });
    const errors = [];
    page.on('pageerror', e=>errors.push(e.message));
    page.setDefaultTimeout(12000);
    // Supply a silent stream without accessing a physical microphone.
    await page.addInitScript(() => {
      navigator.mediaDevices.getUserMedia = async () => {
        const context = new AudioContext();
        const stream = context.createMediaStreamDestination();
        const source = context.createConstantSource();
        source.offset.value = 0;
        source.connect(stream);
        source.start();
        window.testAudio = { context, stream:stream.stream };
        return stream.stream;
      };
    });
    await page.goto(url);
    const input = page.locator('#wbInput');
    const send = page.locator('#wbSend');
    const account = async () => {
      if (mobile) await page.locator('#wbDrawerButton').click();
      await page.locator('#wbAccount').click();
    };
    await input.waitFor();
    await page.locator('#wbModelLabel').filter({hasText:'GPT-6.2 Sol'}).waitFor();
    if (width === 1440 || width === 390) {
      const record = page.locator('#wbRecord');
      await record.click();
      await page.locator('#wbRecordTime').filter({hasText:'录音中'}).waitFor();
      await page.keyboard.press('Escape');
      assert.equal(await page.evaluate(() => window.testAudio.stream.active),false);
      await page.evaluate(() => window.testAudio.context.close());
      assert.equal(await page.locator('#wbDrafts .wb-file').count(),0);
      await record.click();
      await page.locator('#wbRecordTime').filter({hasText:'0:01'}).waitFor();
      assert.ok(await send.isHidden());
      await page.locator('#wbSaveRecording').click();
      await page.locator('#wbDrafts .wb-file-name').filter({hasText:/录音-.*\.webm/}).waitFor();
      assert.equal(await page.evaluate(() => window.testAudio.stream.active),false);
      await page.evaluate(() => window.testAudio.context.close());
      await page.locator('#wbDrafts .wb-file-info').click();
      await page.locator('#wbViewer audio').waitFor();
      await page.locator('#wbViewer').getByRole('button',{name:'关闭',exact:true}).click();
      await page.locator('#wbDrafts .wb-remove').click();
      assert.ok(await send.isDisabled());
    }
    const large = '全文'.repeat(10001)+'🙂';
    await input.fill(large);
    assert.equal(await input.inputValue(),large);
    assert.ok(await send.isDisabled());
    await page.locator('#wbOverflow button').click();
    assert.equal(await input.inputValue(),'');
    await page.getByRole('button',{name:'移除 消息全文.txt'}).click();
    await input.evaluate(el=>{
      const transfer = new DataTransfer();
      transfer.setData('text/plain','保留整个标题');
      transfer.items.add(new File(['synthetic'],'test.png',{type:'image/png'}));
      el.dispatchEvent(new ClipboardEvent('paste',{bubbles:true,cancelable:true,clipboardData:transfer}));
    });
    assert.equal(await input.inputValue(),'保留整个标题');
    await page.getByRole('button',{name:'移除 test.png'}).click();
    await input.fill('请根据课程安排整理一份家长通知。');
    await checkPicker(page, width, mobile);
    if (width === 320 || width === 844) {
      assert.deepEqual(errors,[]);
      await page.close();
      continue;
    }
    await account();
    await page.selectOption('#wbTheme','dark');
    await page.keyboard.press('Escape');
    if (mobile) await page.keyboard.press('Escape');
    await page.locator('#wbOptions').click();
    await page.locator('#wbChoices .wb-strength-label svg').click();
    assert.equal(await page.locator('#wbChoices [data-choice^="effort-"]').count(),7);
    await page.locator('#wbChoices [data-choice="effort-persistent"]').click();
    assert.equal(await page.locator('#wbChoices input').inputValue(),'6');
    if (mobile) await page.locator('#wbOptions').tap();
    else await input.click();
    await page.locator('#wbChoices').waitFor({state:'hidden'});
    const choice = await page.locator('#wbOptions').innerText();
    assert.match(choice, /Persistent/);
    const text = '试发草稿 ' + width;
    await input.fill(text);
    await input.dispatchEvent('keydown',{key:'Enter',isComposing:true,bubbles:true});
    await page.keyboard.press('Shift+Enter');
    await page.keyboard.insertText('下一行');
    assert.equal(await input.inputValue(), text+'\n下一行');
    const file = {name:'draft.txt',mimeType:'text/plain',buffer:Buffer.from('same-tab-contents')};
    const count = () => page.evaluate(async () => {
      const request = indexedDB.open('ledu-workbench-drafts');
      return new Promise(resolve => {
        request.onsuccess = () => {
          const result = request.result.transaction('files').objectStore('files').count();
          result.onsuccess = () => resolve(result.result);
        };
      });
    });
    await page.locator('#wbFiles').setInputFiles(file);
    await page.locator('#wbDrafts .wb-file').waitFor();
    await page.reload();
    await page.locator('#wbDrafts .wb-file').waitFor();
    assert.equal(await input.inputValue(),text+'\n下一行');
    assert.equal(await page.locator('#wbDrafts .wb-file').count(),1);
    assert.equal(await count(),1);
    assert.equal(await page.locator('#wbDraftNote').isVisible(),false);
    await page.getByRole('button',{name:'移除 draft.txt'}).click();
    assert.equal(await count(),0);
    await page.locator('#wbFiles').setInputFiles(file);
    await page.reload();
    await page.locator('#wbDrafts .wb-file').waitFor();
    assert.equal(await page.locator('body[data-wb-dark]').count(),1);
    await page.waitForFunction(()=> !document.querySelector('#wbSend').disabled);
    assert.equal(await page.locator('#wbOptions').innerText(),choice);
    let posts=0, release;
    const hold = new Promise(done=>{release=done;});
    await page.route('**/api/workbench/messages', async route=>{
      posts++;
      const body = route.request().postDataBuffer();
      assert.ok(body.includes(file.buffer));
      assert.ok(body.includes('gpt-6.3-astra') && body.includes('persistent'));
      if (posts===1) {
        await hold;
        await route.fulfill({status:400,json:{error:'合成重试'}});
      } else await route.continue();
    });
    await send.click();
    await page.locator('#wbOutgoing').waitFor();
    assert.equal(await send.isDisabled(),true);
    assert.ok((await page.locator('#wbOutgoing').innerText()).includes(text));
    release();
    await page.locator('#wbOutgoing').waitFor({state:'hidden'});
    assert.equal(await input.inputValue(),text+'\n下一行');
    await send.click();
    await page.locator('#wbTranscript .wb-user').last().waitFor();
    assert.equal(await page.locator('#wbOutgoing').isVisible(),false);
    assert.equal(await input.inputValue(),'');
    assert.equal(posts,2);
    assert.equal(await count(),0);
    await input.fill('本轮未发送的内容');
    await page.locator('#wbFiles').setInputFiles(file);
    await page.reload();
    await page.waitForFunction(()=>document.querySelector('#wbInput').value === '本轮未发送的内容');
    await page.locator('#wbDrafts .wb-file').waitFor();
    assert.equal(await count(),1);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
    await account();
    await page.locator('#wbLogout').click();
    await page.locator('#wbInput').waitFor({state:'hidden'});
    assert.equal(await page.evaluate(()=>Object.keys(sessionStorage).some(k=>k.startsWith('wb-tab:'))),false);
    assert.equal(await count(),0);
    assert.deepEqual(errors,[]);
    console.log(width, 'theme, model, IME, restored file bytes, removal, send/retry, reload, logout cleanup OK');
    if (!mobile) await page.request.post(url+'/api/auth/login');
    await page.close();
  }
} finally {
  await browser?.close();
  preview.stdin.end();
  if (!await Promise.race([closed, new Promise(r=>setTimeout(r,12000).unref())])) preview.kill();
  await closed;
}
