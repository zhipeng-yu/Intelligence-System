// node tests/workbench_bench/composer.mjs <directory with node_modules/playwright-core>
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import { createInterface } from 'node:readline';

const { chromium } = createRequire(resolve(process.argv[2], 'package.json'))('playwright-core');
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
  for (const width of [1440,390]) {
    const mobile = width === 390;
    const page = await browser.newPage({ viewport:{width,height:mobile?844:900}, isMobile:mobile, hasTouch:mobile });
    const errors = [];
    page.on('pageerror', e=>errors.push(e.message));
    page.setDefaultTimeout(12000);
    await page.goto(url);
    const input = page.locator('#wbInput');
    const send = page.locator('#wbSend');
    const account = async () => {
      if (mobile) await page.locator('#wbDrawerButton').click();
      await page.locator('#wbAccount').click();
    };
    await input.waitFor();
    await account();
    await page.selectOption('#wbTheme','dark');
    await page.keyboard.press('Escape');
    if (mobile) await page.keyboard.press('Escape');
    await page.locator('#wbOptions').click();
    await page.locator('#wbChoices [data-choice^="model-"]').first().click();
    await page.locator('#wbChoices [data-choice^="effort-"]').last().click();
    const choice = await page.locator('#wbOptions').innerText();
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
      assert.ok(route.request().postDataBuffer().includes(file.buffer));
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
