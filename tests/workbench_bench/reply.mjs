// node tests/workbench_bench/reply.mjs <temp directory containing playwright-core>
// Local synthetic session and fixed public snapshots. No worker or model.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';

const dir = resolve(process.argv[2]);
const { chromium } = createRequire(join(dir, 'package.json'))('playwright-core');
const preview = spawn(process.execPath, ['tests/preview-server.mjs'], {
  cwd: new URL('../../', import.meta.url), windowsHide: true, stdio: ['ignore', 'pipe', 'inherit'],
  env: { ...process.env, LEDU_PREVIEW_PORT: process.env.LEDU_PREVIEW_PORT || '8930' }
});
const closed = once(preview, 'close');
const id = crypto.randomUUID(), request_id = crypto.randomUUID();
const activity = { plan: [], agents: [], steps: [
  ['commandExecution', '执行命令'], ['imageView', '查看图片'], ['fileChange', '更改文件 · 1 项 · example.js'],
  ['mcpToolCall', '浏览器 · click'], ['dynamicToolCall', '工具 · convert']
].map(([kind, title], at) => ({ kind, title, at, agent: 0, state: 'completed' })) };
const code = '  const text = "<b>原样复制 & 保留缩进</b>";\n\n  console.log(text); // ' + '长代码'.repeat(25);
const sample = [
  '## 怎样比较两个分数？', '', '先看**分母**，再看 *分子*。~~直接相加~~，例如 $\\frac{1}{2}$ 与 \\(\\frac{3}{4}\\)。',
  '', '3. 找到公分母', '   - 通分', '   - 比较大小', '4. 写出结论', '',
  '| 项目 | 记法 | 示例 | 第一步 | 第二步 | 结果 |', '|:---|:---:|---:|---|---|---:|',
  '| **绝对值** | a\\|b | $|x|$ | `a|b` | 负数 | 2 |', '| [开方](https://example.org/root) | 正数 | $\\sqrt{9}$ | 代入 | 计算 | 3 |',
  '', '来源：[分数资料](https://example.org/fractions) 和 https://example.org/math。',
  '', '\\[', '\\frac{1}{2}=\\frac{2}{4}<\\frac{3}{4}\\quad\\Rightarrow\\quad x^2+\\sqrt{9}=7', '\\]',
  '', '```js', code, '```', '', '> 可选中本段，继续提问。', '', '选中**这段内容'
].join('\n');
const finished = sample + '**后继续阅读。';
const answer = finished + '\n\n最终回复，价格 $5 和 $10。$\\unknownCommand{x}$\n\n$$' + 'x+'.repeat(45) + 'y$$' +
  '\n\n$\\includegraphics{example.png}$';
let browser;
try {
  const [ready] = await once(createInterface({ input: preview.stdout }), 'line', { signal: AbortSignal.timeout(15000) });
  const origin = /http:\/\/127\.0\.0\.1:\d+$/.exec(ready)?.[0];
  assert.ok(origin);
  browser = await chromium.launch({ channel: 'chrome', headless: true });
  for (const [width, height] of [[1440, 900], [390, 844]]) {
    const mobile = width === 390;
    const page = await browser.newPage({ viewport: { width, height }, hasTouch: mobile, isMobile: mobile });
    const errors = [];
    page.setDefaultTimeout(8000);
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
    await page.addInitScript(key => {
      sessionStorage.setItem('wb-active-u0', key);
      // Capture real ClipboardItem payloads without replacing the user's clipboard.
      Object.defineProperty(navigator, 'clipboard', { value: {
        async writeText(text) { window.copied = { text }; },
        async write([item]) {
          window.copied = { text: await (await item.getType('text/plain')).text(),
            html: await (await item.getType('text/html')).text() };
        }
      } });
    }, id);
    let revision = 1;
    const bundle = Promise.withResolvers();
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin) { errors.push(url.origin); return route.abort(); }
      if (mobile && url.pathname.startsWith('/workbench-katex-')) await bundle.promise;
      const status = revision === 3 ? 'completed' : 'processing';
      if (url.pathname === '/api/workbench/threads/' + id) {
        const thread = { id, request_id, title: '比较分数', status };
        const messages = [{ role: 'user', id: 'q', request_id, content: '请举例说明。', files: [] }];
        if (revision === 3) messages.push({ role: 'assistant', id: 'a', request_id, content: answer, activity, files: [] });
        return route.fulfill({ json: { thread, messages } });
      }
      if (url.pathname === '/api/workbench/threads/' + id + '/progress') {
        return route.fulfill({ json: { request_id, status, revision, stage: '正在回答',
          activity, text: revision === 1 ? sample : finished } });
      }
      if (url.pathname === '/api/workbench/requests/' + request_id) {
        return route.fulfill({ json: { request_id, status, thread_id: id } });
      }
      if (url.pathname === '/api/workbench/status') {
        const response = await route.fetch();
        return route.fulfill({ response, json: { ...await response.json(), online: true } });
      }
      return route.continue();
    });
    try {
      await page.goto(origin + '/?view=workbench');
      const body = page.locator('.wb-prose');
      await body.getByText('这段内容', { exact: false }).first().waitFor();
      if (mobile) assert.match(await body.textContent(), /\$\\frac\{1\}\{2\}\$/);
      bundle.resolve();
      await body.locator('mfrac').first().waitFor({ state: 'attached' });
      assert.equal(await body.locator('mfrac').count(), 5);
      assert.equal(await body.locator('msqrt').count(), 2);
      assert.equal(await body.locator('msup').count(), 1);
      assert.equal(await body.locator('ol[start="3"] > li > ul li').count(), 2);
      assert.equal(await body.locator('td').count(), 12);
      const links = body.locator('a[href]');
      const checkLinks = async color => {
        assert.deepEqual(await links.evaluateAll(nodes => nodes.map(a => [a.textContent, a.pathname, a.target,
          getComputedStyle(a).color, getComputedStyle(a).textDecorationColor])), [
          ['开方', '/root'], ['分数资料', '/fractions'], ['https://example.org/math', '/math']
        ].map(([text, path]) => [text, path, '_blank', color, 'rgba(0, 0, 0, 0)']));
      };
      await checkLinks('rgb(1, 105, 204)');
      assert.deepEqual(await body.locator('tbody tr').first().locator('td').evaluateAll(cells =>
        [cells[1].textContent, cells[3].textContent, getComputedStyle(cells[2]).textAlign]), ['a|b', 'a|b', 'right']);
      const draft = page.locator('#wbInput');
      await draft.fill('已有草稿');
      await body.locator('p').last().evaluate(el => {
        window.sameTable = document.querySelector('.wb-table');
        el.scrollIntoView({ block: 'center' });
        const end = el.lastChild;
        window.getSelection().setBaseAndExtent(end, end.length, end, end.length - 4);
      });
      revision = 2;
      await body.getByText('后继续阅读。', { exact: false }).first().waitFor();
      assert.equal(await page.evaluate(() => window.sameTable === document.querySelector('.wb-table')), true);
      assert.equal(await page.evaluate(() => getSelection().toString()), '这段内容');
      revision = 3;
      await page.locator('.wb-reply-actions').waitFor();
      assert.equal(await page.evaluate(() => getSelection().toString()), '这段内容');
      const quote = page.getByRole('button', { name: '引用所选' });
      if (mobile) await quote.tap(); else await quote.click();
      assert.equal(await draft.inputValue(), '已有草稿\n> 这段内容\n\n');
      assert.match(await body.textContent(), /价格 \$5 和 \$10。\$\\unknownCommand\{x\}\$/);
      assert.match(await body.textContent(), /\$\\includegraphics\{example\.png\}\$/);
      await page.getByRole('button', { name: '复制代码' }).click();
      assert.equal(await page.evaluate(() => copied.text), code);
      await page.getByRole('button', { name: '复制回复', exact: true }).click();
      await page.waitForFunction(() => window.copied?.html);
      const copied = await page.evaluate(() => window.copied);
      assert.equal(copied.text, answer);
      assert.match(copied.html, /<table/);
      assert.match(copied.html, /<em>分子<\/em>/);
      assert.match(copied.html, /<mfrac>/);
      assert.doesNotMatch(copied.html, /<button|复制代码|<b>原样/);
      await page.getByRole('button', { name: '更多回复操作' }).click();
      await page.getByRole('button', { name: '复制 Markdown' }).click();
      assert.deepEqual(await page.evaluate(() => window.copied), { text: answer });
      for (const selector of ['pre code', '.wb-equation']) {
        assert.equal(await body.locator(selector).last().evaluate(el => el.scrollWidth > el.clientWidth), true, selector);
      }
      await body.locator('p').first().evaluate(el => {
        el.scrollIntoView({ block: 'center' });
        const range = new Range();
        range.selectNodeContents(el);
        window.getSelection().removeAllRanges();
        window.getSelection().addRange(range);
      });
      await quote.click();
      assert.match(await draft.inputValue(), /> 先看分母，再看 分子。直接相加，例如 \$\\frac\{1\}\{2\}\$ 与 \\\(\\frac\{3\}\{4\}\\\)。\n\n$/);
      await draft.fill('');
      const widths = await page.evaluate(() => {
        const stream = document.querySelector('#wbStream'), table = document.querySelector('.wb-table');
        stream.scrollTop = 0;
        return [document.documentElement.scrollWidth - innerWidth, stream.scrollWidth - stream.clientWidth,
          table.scrollWidth > table.clientWidth];
      });
      assert.deepEqual(widths, [0, 0, mobile]);
      const icons = page.locator('.wb-event-group > summary > svg.wb-event-icon[aria-hidden=true]');
      const paths = await icons.evaluateAll(nodes => nodes.map(svg => svg.querySelector('path').getAttribute('d')));
      assert.equal(new Set(paths).size, activity.steps.length);
      const summary = page.locator('[data-kind=commandExecution] > summary');
      const arrow = visible => page.waitForFunction(expected => getComputedStyle(
        document.querySelector('[data-kind=commandExecution] > summary'), '::after').opacity === expected, visible ? '1' : '0');
      await page.mouse.move(0, 0);
      await arrow(false);
      assert.deepEqual(await summary.evaluate(el => [el.firstElementChild.clientWidth,
        el.lastElementChild.getBoundingClientRect().left - el.firstElementChild.getBoundingClientRect().left,
        getComputedStyle(el).color]), [18, 26, 'rgb(140, 143, 145)']);
      if (!mobile) {
        await summary.hover();
        await arrow(true);
        await summary.press('Enter');
        await page.mouse.move(0, 0);
        assert.ok(await summary.evaluate(el => el.parentElement.open));
        await summary.press('Enter');
        await summary.evaluate(el => el.blur());
        await arrow(false);
      }
      await page.screenshot({ path: join(dir, 'reply-' + width + '.png') });
      const tableLink = body.locator('td a');
      await tableLink.evaluate(el => el.scrollIntoView({ block: 'center' }));
      await checkLinks('rgb(1, 105, 204)');
      await page.screenshot({ path: join(dir, 'links-' + width + '.png') });
      if (!mobile) {
        const underline = link => page.waitForFunction(text => {
          const style = getComputedStyle([...document.querySelectorAll('.wb-prose a')].find(a => a.textContent === text));
          return style.textDecorationLine === 'underline' && style.textDecorationColor === style.color;
        }, link);
        await tableLink.hover();
        await underline('开方');
        await tableLink.focus();
        await page.mouse.move(0, 0);
        await page.keyboard.press('Tab');
        await underline('分数资料');
        await page.keyboard.press('Tab');
        await page.keyboard.press('Tab');
        await page.waitForFunction(() => [...document.querySelectorAll('.wb-prose a')].every(
          a => getComputedStyle(a).textDecorationColor === 'rgba(0, 0, 0, 0)'));
      }
      await page.emulateMedia({ colorScheme:'dark' });
      await page.waitForSelector('body[data-wb-dark]');
      await checkLinks('rgb(102, 181, 255)');
      await body.locator('pre').evaluate(el => el.scrollIntoView({ block: 'center' }));
      await page.screenshot({ path: join(dir, 'reply-dark-' + width + '.png') });
      assert.deepEqual(errors, []);
      console.log(width + 'px: event icons, links, Markdown, MathML, selection, clipboard payloads and overflow OK');
    } catch (error) {
      console.error(errors, (await page.locator('#wbTranscript').innerText()).slice(-500));
      await page.screenshot({ path: join(dir, 'reply-error.png') });
      throw error;
    } finally { bundle.resolve(); await page.close(); }
  }
} finally {
  await browser?.close();
  if (preview.exitCode === null) preview.kill();
  await closed;
}
