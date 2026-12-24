// node tests/workbench_bench/branch.mjs <temporary dir with playwright-core>
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { setTimeout as wait } from 'node:timers/promises';
const dir = resolve(process.argv[2]);
const {chromium} = createRequire(join(dir, 'package.json'))('playwright-core');
const server = spawn(process.execPath, ['tests/preview-server.mjs','--workbench-demo','--native-fixture',
  '--fixture-branch','--exit-on-stdin-close'], {
  cwd: new URL('../../', import.meta.url), windowsHide: true, stdio:['pipe','pipe','inherit'],
  env:{ ...process.env, LEDU_PREVIEW_PORT:'0' }
});
const closed = once(server,'close');
let browser;
try {
  const [line] = await once(createInterface({input:server.stdout}), 'line', {signal:AbortSignal.timeout(15000)});
  const origin = /http:\/\/127\.0\.0\.1:\d+$/.exec(line)?.[0];
  assert.ok(origin);
  const api = async path => {
    const res = await fetch(origin + '/api/workbench/' + path, {headers:{'X-Workbench-User':'u0'}});
    assert.equal(res.headers.get('X-Ledu-Test-Mode'), 'native-fixture');
    assert.equal(res.status,200);
    return res;
  };
  const status = async () => (await api('status')).json();
  for (let i=0; !(await status()).branch; i++) { assert.ok(i<120); await wait(250); }
  browser = await chromium.launch({channel:'chrome',headless:true});
  for (const width of [1440,390]) {
    const page = await browser.newPage({viewport:{width,height:width===390?844:900},isMobile:width===390,hasTouch:width===390});
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.setDefaultTimeout(18000);
    const input = page.locator('#wbInput'), edit = page.locator('.wb-edit-question textarea');
    const thread = () => page.evaluate(() => history.state.workbench.thread);
    const detail = async id => (await api('threads/'+id)).json();
    const settle = async (id, n) => {
      await page.waitForFunction(([old, count]) => history.state.workbench.thread !== old &&
        document.querySelectorAll('#wbTranscript .wb-user').length === count && !document.querySelector('.wb-live') &&
        document.querySelector('#wbTranscript article:last-child:not(.wb-user)'), [id,n]);
      const current = await detail(await thread());
      assert.equal(current.thread.status, 'completed', current.messages.at(-1).content);
      return current;
    };
    async function send(text, data, n) {
      await input.fill(text);
      if (data) {
        await page.locator('#wbFiles[accept*=".txt"]').setInputFiles({name:'same.txt',mimeType:'text/plain',buffer:Buffer.from(data)});
        await page.locator('#wbDrafts .wb-file').waitFor();
      }
      await page.locator('#wbSend').click();
      await page.locator('#wbTranscript .wb-user').nth(n-1).waitFor();
      return settle('', n);
    }
    try {
      const start = (await status()).quota.used;
      await page.goto(origin);
      const first = await send('Q-ONE','first-data',1);
      const second = await send('Q-TWO','second-data',2);
      const original = await send('Q-THREE',null,3);
      const originalId = first.thread.id;
      assert.match(second.messages.at(-1).content,/Q-ONE\/Q-TWO gpt-6.2-sol medium/);
      await input.fill('原聊天中的独立草稿');
      await page.locator('#wbOptions').click();
      await page.locator('#wbChoices .wb-current-model').click();
      await page.locator('[data-choice="model-gpt-6.3-astra"]').click();
      const strength = page.getByRole('slider', {name:'推理强度'});
      await strength.press('Home');
      await strength.press('ArrowRight');
      await strength.press('ArrowRight');
      assert.equal(await strength.getAttribute('aria-valuetext'), '高');
      await strength.press('Escape');
      await page.getByRole('button',{name:'编辑消息'}).nth(1).click();
      assert.equal(await edit.inputValue(),'Q-TWO');
      await edit.fill('Q-EDIT');
      await page.screenshot({path:join(dir,'branch-edit-'+width+'.png')});
      await page.locator('.wb-edit-question button[type=submit]').click();
      const changed = await settle(originalId,2);
      assert.deepEqual(changed.messages.map(m=>m.content).slice(0,2),original.messages.slice(0,2).map(m=>m.content));
      assert.equal(changed.messages[2].content,'Q-EDIT');
      assert.match(changed.messages[3].content,/^Q-ONE\/Q-EDIT gpt-6.3-astra high/);
      assert.equal(changed.messages[3].receipt.tokens,300);
      assert.equal(changed.messages[3].receipt.units,120000);
      assert.equal(await (await api('files/'+changed.messages[3].files[0].id)).text(),'first-data,second-data');
      assert.equal(await input.inputValue(),'');
      const follow = await send('Q-FOLLOW',null,3);
      assert.match(follow.messages[5].content,/^Q-ONE\/Q-EDIT\/Q-FOLLOW /);
      await page.goBack();
      await page.getByText('Q-THREE',{exact:true}).waitFor();
      assert.equal(await input.inputValue(),'原聊天中的独立草稿');
      await page.getByRole('button',{name:'重新生成',exact:true}).nth(1).click();
      const regenerated = await settle(originalId,2);
      assert.match(regenerated.messages[3].content,/^Q-ONE\/Q-TWO gpt-6.3-astra high/);
      assert.equal(regenerated.messages[3].receipt.tokens,300);
      assert.equal(regenerated.messages[2].content,'Q-TWO');
      assert.notEqual(regenerated.thread.id,changed.thread.id);
      assert.deepEqual((await detail(originalId)).messages, original.messages);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
      await page.screenshot({path:join(dir,'branch-result-'+width+'.png')});
      assert.deepEqual(errors,[]);
      const quota = (await status()).quota;
      assert.equal(quota.used-start,3600);
      assert.equal(quota.reserved,0);
      console.log(width, 'original 3 turns, edit, follow-up, regeneration, source preserved, 3600 points OK');
    } catch(error) {
      console.error(errors,(await page.locator('#workbenchView').innerText()).slice(-800));
      await page.screenshot({path:join(dir,'branch-error.png')});
      throw error;
    } finally { await page.close(); }
  }
} finally {
  await browser?.close();
  server.stdin.end();
  if (!await Promise.race([closed,wait(12000,null,{ref:false})])) server.kill();
  await closed;
}
