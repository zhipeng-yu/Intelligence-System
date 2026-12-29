// node tests/workbench_bench/navigation.mjs <temp directory with playwright-core>
// The page runs in an isolated Chrome profile. All requests stay in this process.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import test from 'node:test';
import { fixture, migrateWorkbench } from '../network-fixture.mjs';
import { onRequest } from '../../functions/api/workbench/[[path]].js';

const dir = resolve(process.argv[2]);
const { chromium } = createRequire(join(dir, 'package.json'))('playwright-core');
const origin = 'http://127.0.0.1:8950';
const html = readFileSync(new URL('../../index.html', import.meta.url));
const migrations = new URL('../../migrations/', import.meta.url);
const id = () => crypto.randomUUID();

async function setup(t) {
  const { db: { sql }, env } = await fixture(t, false, false);
  const navigation = '0029_workbench_navigation.sql';
  migrateWorkbench(sql, navigation);
  env.WORKBENCH_DEMO = '1';
  env.WORKBENCH_WORKER_KEY = id();
  const data = Buffer.from('本地合成附件');
  env.BUCKET = { get: async () => ({ body: data }), delete: async () => {} };
  const now = Date.now();
  sql.prepare('INSERT INTO workbench_service(singleton,ready,demo,seen_ms) VALUES(1,1,1,?)').run(now);
  function seed(title, age, count = 1, status = 'completed', user = 'u0') {
    const chat = id(), time = now - age * 86400000;
    sql.prepare('INSERT INTO workbench_threads(id,user_id,title) VALUES(?,?,?)').run(chat,user,title);
    let job;
    for (let i = 1; i <= count; i++) {
      job = id();
      sql.prepare(`INSERT INTO workbench_jobs
        (id,thread_id,user_id,request_id,created_ms,updated_ms,content,reply,status,point_rate)
        VALUES(?,?,?,?,?,?,?,?,?,100)`).run(job,chat,user,id(),time,time,title + ' · ' + i,
        status === 'queued' ? null : '固定回包 ' + title + ' · ' + i,status);
    }
    return { chat, job };
  }
  const pending = seed('处理中的旧聊天', 60, 1, 'queued');
  seed('其他账号', 60, 1, 'queued', 'u1');
  for (let i = 35; i > 2; i--) seed('往期聊天 ' + i, i);
  const slow = seed('延迟回包', 1);
  const project = id(), source = seed('项目资料源', 1);
  sql.prepare("INSERT INTO workbench_projects(id,user_id,name) VALUES(?,'u0','阅读小组')").run(project);
  sql.prepare('UPDATE workbench_threads SET project_id=? WHERE id=?').run(project,source.chat);
  sql.prepare("INSERT INTO workbench_cleanup VALUES('file',?,1)").run(now + 60000);
  sql.prepare("INSERT INTO workbench_files VALUES(?,?,'assistant','资料清单.txt','text/plain',?,'file')")
    .run(id(),source.job,data.length);
  const second = seed('对照聊天', 1);
  const first = seed('长对话', 0, 40);
  // Simulate upgrading an account with history and one pending turn.
  sql.exec(readFileSync(new URL(navigation, migrations), 'utf8'));
  return { sql, env, first, second, pending, slow, project, source, seed };
}

async function serve(page, env, user, beforeReply) {
  await page.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url());
    assert.equal(url.origin, origin);
    if (url.pathname === '/') return route.fulfill({ contentType:'text/html', body:html });
    if (url.pathname === '/api/auth/me') return route.fulfill({json:{authenticated:true,user:{id:'u'+user}}});
    if (!url.pathname.startsWith('/api/workbench/')) return route.fulfill({status:204});
    const request = new Request(url, {method:req.method(), headers:{...req.headers(),cookie:'ledu_session=session-'+user},
      body:req.postDataBuffer()});
    const response = await onRequest({request, env});
    await beforeReply?.(url);
    await route.fulfill({status:response.status,headers:Object.fromEntries(response.headers),
      body:Buffer.from(await response.arrayBuffer())});
  });
}

test('desktop controls, apps, outline and responsive navigation', async t => {
  const { env, first, second } = await setup(t);
  const browser = await chromium.launch({channel:'chrome',headless:true});
  t.after(() => browser.close());
  const page = await browser.newPage({viewport:{width:923,height:1032}});
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  page.setDefaultTimeout(5000);
  await serve(page,env,0);
  const loc = selector => page.locator(selector);
  const menu = name => loc('#wbSidebarMenu').getByRole('button',{name,exact:true});
  const select = item => loc('#wbHistory .wb-thread[data-id="'+item.chat+'"]').first().click();
  await page.goto(origin);
  await loc('#wbAccount').waitFor();
  assert.ok(await loc('#wbBack').isDisabled());
  assert.equal((await loc('.sidebar').boundingBox()).width,264);
  await loc('#wbHelpMenu').click();
  await loc('#wbHelp').waitFor();
  await page.keyboard.press('Escape');
  await loc('#wbApps').click();
  await menu('学校资料').click();
  await loc('#moduleNotice').filter({hasText:'正在开发'}).waitFor();
  assert.ok(await loc('#workbenchView').isVisible());
  await loc('#wbFileMenu').click();
  await menu('新建项目').click();
  await loc('#wbCancelEdit').click();
  await loc('#wbRailSize').press('ArrowRight');
  assert.equal((await loc('.sidebar').boundingBox()).width,276);
  await loc('#wbRailSize').press('Enter');
  await loc('#wbRecentToggle').click();
  await select(first);
  await loc('#wbOutline').click();
  await loc('#wbMenuItems button').last().click();
  await select(second);
  await loc('#wbTitle').filter({hasText:'对照聊天'}).waitFor();
  await loc('#wbBack').click();
  await loc('#wbTitle').filter({hasText:'长对话'}).waitFor();
  await loc('#wbForward').click();
  await loc('#wbTitle').filter({hasText:'对照聊天'}).waitFor();
  await loc('#wbEditMenu').click();
  await menu('搜索聊天').click();
  await loc('#wbSearch').press('Escape');
  await loc('#wbViewMenu').click();
  await menu('深色').click();
  await loc('body[data-wb-dark]').waitFor();
  await page.setViewportSize({width:320,height:650});
  assert.ok(await loc('#wbDesktopBar').isHidden());
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth));
  await loc('#wbDrawerButton').click();
  await loc('#wbApps').click();
  assert.ok(await menu('辅助批改').isVisible());
  assert.deepEqual(errors,[]);
});

for (const [width,height] of [[1440,900],[390,844]]) test('navigation at ' + width, {timeout:60000}, async t => {
  const { sql, env, first, second, pending, slow, seed } = await setup(t);
  const markArchived = sql.prepare(`UPDATE workbench_threads SET archived=1,
    read_seq=(SELECT MAX(seq) FROM workbench_jobs WHERE thread_id=workbench_threads.id) WHERE id=?`);
  const oldestArchive = seed('归档记录 1', 1);
  markArchived.run(oldestArchive.chat);
  for (let i = 2; i <= 31; i++) markArchived.run(seed('归档记录 ' + i, i).chat);
  const mobile = width < 850;
  const browser = await chromium.launch({channel:'chrome',headless:true});
  t.after(() => browser.close());
  const page = await browser.newPage({viewport:{width,height},hasTouch:mobile,isMobile:mobile});
  page.setDefaultTimeout(6000);
  const errors = [], started = Promise.withResolvers(), release = Promise.withResolvers();
  const searching = Promise.withResolvers(), answer = Promise.withResolvers();
  page.on('pageerror', err => errors.push(err.message));
  await serve(page,env,0,async url => {
    if (url.pathname.endsWith('/' + slow.chat)) {
      started.resolve();
      await release.promise;
    }
    if (url.searchParams.get('search') === '往期') {
      searching.resolve();
      await answer.promise;
    }
  });
  const loc = selector => page.locator(selector);
  const chat = item => loc('#wbHistory .wb-thread[data-id="' + item.chat + '"]').first();
  const recent = loc('#wbRecentToggle');
  const open = async () => { if (mobile) await loc('#wbDrawerButton').click(); };
  const has = async text => loc('#wbTranscript').getByText(text, {exact:true}).waitFor();
  const position = () => loc('#wbStream').evaluate(el => el.scrollTop);
  await page.goto(origin);
  await open();
  await loc('#wbProcessing .wb-thread').waitFor();
  assert.equal(await loc('#wbDrawerButton').getAttribute('data-count'),'1');
  assert.equal(await loc('#wbProcessing .wb-thread').count(),1);
  assert.equal(await loc('#wbProcessing .wb-thread').textContent(),'处理中的旧聊天');
  const archive = loc('#wbProjects #wbArchive');
  assert.deepEqual(await loc('#wbProjects .wb-project-row > button:first-child span').allTextContents(), ['阅读小组', '已归档']);
  assert.equal(await archive.getAttribute('aria-expanded'),'false');
  assert.equal(await recent.textContent(),'最近');
  assert.equal(await recent.getAttribute('aria-expanded'),'false');
  assert.ok(await chat(first).isHidden());
  assert.ok(await loc('#wbMore').isHidden());
  await page.screenshot({path:join(dir,'rail-' + width + '.png'),animations:'disabled'});
  await archive.click();
  await loc('#wbArchiveMore').waitFor();
  assert.equal(await loc('#wbArchiveThreads .wb-thread').count(),30);
  assert.ok(await loc('#wbUserProjects').isVisible());
  assert.ok(await recent.isVisible());
  await loc('#wbArchiveMore').click();
  await chat(oldestArchive).waitFor();
  assert.equal(await loc('#wbArchiveThreads .wb-thread').count(),31);
  assert.equal(await loc('#wbThreads .wb-thread').filter({hasText:'归档记录'}).count(),0);
  await archive.click();
  assert.equal(await archive.getAttribute('aria-expanded'),'false');
  assert.equal(await recent.getAttribute('aria-expanded'),'false');
  if (mobile) await recent.click();
  else await recent.press('Enter');
  assert.equal(await recent.getAttribute('aria-expanded'),'true');
  await chat(first).waitFor();
  await chat(second).waitFor();
  assert.equal(await loc('#wbThreads h3').count(),0);
  await recent.click();
  assert.ok(await chat(first).isHidden());
  assert.ok(await loc('#wbMore').isHidden());
  await recent.click();
  if (mobile) {
    await page.touchscreen.tap(width - 4, height / 2);
    await loc('#wbDrawer').waitFor({state:'hidden'});
    await open();
  }
  await page.emulateMedia({colorScheme:'dark'});
  await page.waitForSelector('body[data-wb-dark]');
  const colors = await loc(mobile ? '#wbDrawer' : '.sidebar').evaluate(rail =>
    [getComputedStyle(rail).backgroundColor, getComputedStyle(rail.querySelector('#wbNew')).color]);
  assert.deepEqual(colors, ['rgb(24, 24, 24)', 'rgb(236, 236, 236)']);
  await loc('#wbSearchButton').click();
  await loc('#wbSearch').press('Escape');
  assert.ok(await chat(first).isVisible());
  await loc(mobile ? '#wbDrawer' : '.sidebar').screenshot({path:join(dir,'dark-' + width + '.png'),animations:'disabled'});
  await chat(slow).click();
  await started.promise;
  assert.ok(await loc('#wbReading').isVisible());
  await open();
  await chat(first).click();
  await has('固定回包 长对话 · 40');
  release.resolve();
  assert.ok(await loc('#wbReading').isHidden());
  await loc('#wbEarlier').click();
  await has('固定回包 长对话 · 1');
  assert.ok(!(await loc('#wbTranscript').textContent()).includes('延迟回包'));
  await loc('#wbStream').evaluate(el => { el.scrollTop = 238; });
  await open();
  await chat(second).click();
  await has('固定回包 对照聊天 · 1');
  await page.goBack();
  await has('固定回包 长对话 · 1');
  assert.equal(await position(),238);
  await page.goForward();
  await has('固定回包 对照聊天 · 1');
  await page.goBack();
  await has('固定回包 长对话 · 1');
  await page.reload();
  await has('固定回包 长对话 · 1');
  assert.equal(await position(),238);
  await loc('#wbInput').fill('长对话中的草稿');
  if (!mobile) await loc('#wbCollapse').click();
  await page.keyboard.press('Control+k');
  const search = loc('#wbSearch');
  await search.fill('往期');
  await searching.promise;
  await search.fill('资料清单');
  await loc('#wbThreads .wb-thread').waitFor();
  answer.resolve();
  assert.ok(await recent.isHidden());
  assert.equal(await recent.getAttribute('aria-expanded'),'false');
  await page.screenshot({path:join(dir,'search-' + width + '.png'),animations:'disabled'});
  assert.equal(await loc('#wbThreads .wb-thread').count(),1);
  await page.getByRole('button',{name:'文件与版本 · 项目资料源'}).click();
  await loc('#wbLibrary').getByRole('button',{name:'加入草稿',exact:true}).click();
  await loc('#wbDrafts').getByText('资料清单.txt').waitFor();
  assert.equal(await loc('#wbInput').inputValue(),'长对话中的草稿');
  await page.keyboard.press('Control+k');
  await search.fill('对照聊天');
  await loc('#wbThreads .wb-thread').waitFor();
  await search.press('ArrowDown');
  assert.equal(await page.evaluate(() => document.activeElement.dataset.id),second.chat);
  await page.keyboard.press('Enter');
  await has('固定回包 对照聊天 · 1');
  assert.equal(await loc('#wbInput').inputValue(),'');
  assert.equal(await loc('#wbDrafts .wb-file').count(),0);
  await page.keyboard.press('Control+k');
  await search.fill('阅读小组');
  await loc('#wbThreads .wb-project-row').waitFor();
  await loc('#wbThreads .wb-thread').first().click();
  await has('固定回包 项目资料源 · 1');
  await loc('#wbTitle').click();
  await loc('#wbMenuItems').getByText('项目说明与文件').click();
  await page.getByRole('textbox',{name:'项目说明'}).fill('合成项目说明');
  await page.getByText('保存项目说明').click();
  await page.getByText('已保存').waitFor();
  await loc('#wbLibrary header button').click();
  await loc('#wbTitle').click();
  await loc('#wbMenuItems').getByText('在项目中新建聊天').click();
  assert.equal(await loc('#wbTitle').textContent(),'阅读小组 · 新聊天');
  await page.goBack();
  await has('固定回包 项目资料源 · 1');
  await page.goForward();
  await page.getByText('阅读小组 · 新聊天',{exact:true}).waitFor();
  await page.reload();
  await page.getByText('阅读小组 · 新聊天',{exact:true}).waitFor();
  await loc('#wbTitle').click();
  await loc('#wbMenuItems').getByText('项目说明与文件').click();
  assert.equal(await page.getByRole('textbox',{name:'项目说明'}).inputValue(),'合成项目说明');
  await loc('#wbLibrary').getByRole('button',{name:'加入草稿',exact:true}).click();
  await loc('#wbDrafts').getByText('资料清单.txt').waitFor();
  await loc(mobile ? '#wbMobileNew' : '#wbNew').click();
  assert.equal(await loc('#wbDrafts .wb-file').count(),0);
  await page.goBack();
  await loc('#wbDrafts').getByText('资料清单.txt').waitFor();
  await open();
  await recent.click();
  await archive.click();
  await loc('#wbArchiveMore').waitFor();
  await loc('#wbMore').click();
  await loc('#wbThreads').getByText('往期聊天 35',{exact:true}).waitFor();
  assert.equal(await loc('#wbArchiveThreads .wb-thread').count(),30);
  await archive.click();
  sql.prepare("UPDATE workbench_jobs SET status='completed',reply='已交付',updated_ms=? WHERE id=?").run(Date.now(), pending.job);
  await loc('#wbProcessingTitle').waitFor({state:'hidden'});
  assert.equal(await loc('#wbDrawerButton').getAttribute('data-count'),null);
  await chat(pending).getByText('已完成').waitFor();
  await loc('#wbSearchButton').click();
  await search.fill('对照聊天');
  await search.press('Enter');
  await has('固定回包 对照聊天 · 1');
  const menu = async name => {
    await loc('#wbTitle').click();
    await loc('#wbMenuItems').getByText(name,{exact:true}).click();
  };
  const edit = async name => {
    await loc('#wbEditName').fill(name);
    await loc('#wbApplyEdit').click();
    await loc('#wbEdit').waitFor({state:'hidden'});
  };
  await menu('重命名');
  await edit('新名称');
  assert.equal(await loc('#wbTitle').textContent(),'新名称');
  await menu('移动到项目');
  await loc('#wbMoveTo').selectOption('new');
  await edit('归档项目');
  await open();
  const projectMenu = page.getByRole('button',{name:'项目选项 · 归档项目'});
  await projectMenu.click();
  await loc('#wbMenuItems').getByText('置顶项目').click();
  await loc('#wbPinned').getByText('新名称',{exact:true}).waitFor();
  await projectMenu.click();
  await loc('#wbMenuItems').getByText('删除项目').click();
  await loc('#wbConfirm [value=delete]').click();
  await loc('#wbThreads').getByText('新名称',{exact:true}).waitFor();
  if (mobile) await loc('#wbCloseDrawer').click();
  await has('固定回包 对照聊天 · 1');
  await loc('#wbTitle').click();
  await loc('#wbDeleteThread').click();
  await loc('#wbConfirm [value=delete]').click();
  await loc('#workbenchView[data-empty]').waitFor({state:'attached'});
  assert.equal(await chat(second).count(),0);
  assert.equal(await page.evaluate(() => history.state.workbench.thread),'');
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth),width);
  assert.deepEqual(errors,[]);
});

test('same account in Chrome and mobile Edge, plus an independent teacher', {timeout:80000}, async t => {
  const {sql,env,first,second,pending,source,project,seed} = await setup(t);
  sql.prepare('UPDATE workbench_threads SET project_id=? WHERE id=?').run(project,second.chat);
  const desktop = await chromium.launch({channel:'chrome',headless:true});
  t.after(() => desktop.close());
  const phone = await chromium.launch({channel:'msedge',headless:true});
  t.after(() => phone.close());
  const errors = [];
  async function client(browser, user = 0) {
    const mobile = browser === phone;
    const page = await browser.newPage({viewport:mobile ? {width:390,height:844} : {width:1440,height:900},
      hasTouch:mobile,isMobile:mobile,reducedMotion:'reduce'});
    page.setDefaultTimeout(10000);
    page.on('pageerror', e => errors.push(e.message));
    await serve(page,env,user);
    await page.goto(origin);
    if (mobile) await page.click('#wbDrawerButton');
    await page.waitForSelector('#wbArchive');
    return page;
  }
  const [a,b,other] = await Promise.all([client(desktop), client(phone), client(desktop,1)]);
  const row = (page,item) => page.locator('.wb-thread[data-id="' + item.chat + '"]:visible').first();
  const current = (page,title) => page.locator('#wbTitle').filter({hasText:title}).waitFor();
  const save = (page,chat) => page.waitForResponse(r => r.url().endsWith('/navigation/'+chat.chat) && r.request().method()==='PATCH');
  assert.equal(await row(other,first).count(),0);
  assert.equal(await a.locator('#wbUpdates').isVisible(),false);
  await a.click('#wbRecentToggle');
  await row(a,first).click();
  await a.click('#wbEarlier');
  await a.getByText('固定回包 长对话 · 1',{exact:true}).waitFor();
  const saved = save(a,first);
  await a.locator('#wbStream').evaluate(el => { el.scrollTop = el.querySelectorAll('.wb-entry')[6].offsetTop + 10; });
  assert.equal((await saved).status(),200);
  await b.click('#wbRecentToggle');
  await row(b,first).click();
  await b.getByText('固定回包 长对话 · 1',{exact:true}).waitFor();
  const offset = page => page.locator('#wbStream').evaluate(el => el.scrollTop - el.querySelectorAll('.wb-entry')[6].offsetTop);
  assert.ok(Math.abs(await offset(b) - 10) <= 3);
  const onPhone = save(b,first);
  await b.locator('#wbStream').evaluate(el => {
    const reply = el.querySelectorAll('.wb-entry')[7];
    el.scrollTop = reply.offsetTop + reply.offsetHeight / 2;
  });
  assert.equal((await onPhone).status(),200);
  assert.equal(await offset(a),10);
  const stale = save(a,first);
  await a.locator('#wbStream').evaluate(el => { el.scrollTop += 20; });
  assert.equal((await stale).status(),409);
  await a.reload();
  await a.getByText('固定回包 长对话 · 1',{exact:true}).waitFor();
  const restored = await a.locator('#wbStream').evaluate(el => {
    const reply = el.querySelectorAll('.wb-entry')[7];
    return el.scrollTop - reply.offsetTop - reply.offsetHeight / 2;
  });
  t.diagnostic('desktop deviation from same reply midpoint after stale save ' + restored + ' px');
  assert.ok(Math.abs(restored) <= 1);
  await row(a,source).click();
  await a.click('#wbProjectSwitch');
  await a.locator('#wbMenuItems').getByText('对照聊天',{exact:true}).click();
  await a.getByText('固定回包 对照聊天 · 1',{exact:true}).waitFor();
  await row(a,source).click();
  await a.click('#wbTitle');
  await a.locator('#wbMenuItems').getByText('归档聊天',{exact:true}).click();
  await row(a,source).waitFor({state:'hidden'});
  await b.click('#wbDrawerButton');
  await row(b,source).waitFor({state:'hidden'});
  await b.click('#wbArchive');
  await b.locator('#wbArchiveThreads .wb-thread[data-id="' + source.chat + '"]').waitFor();
  assert.ok(await row(b,second).isVisible());
  assert.ok(await row(b,first).isVisible());
  await b.screenshot({path:join(dir,'archive-project-390.png')});
  await b.fill('#wbSearch','资料清单');
  await b.locator('#wbThreads .wb-thread[data-id="' + source.chat + '"]').waitFor();
  await b.screenshot({path:join(dir,'archive-390.png')});
  await other.click('#wbArchive');
  await other.getByText('暂无归档聊天',{exact:true}).waitFor();
  assert.equal(await row(other,source).count(),0);
  await row(b,source).click();
  await current(b,'项目资料源');
  await b.click('#wbTitle');
  await b.locator('#wbMenuItems').getByText('恢复聊天',{exact:true}).click();
  await row(a,source).waitFor();
  await b.click('#wbProjectSwitch');
  await b.locator('#wbMenuItems').getByText('对照聊天',{exact:true}).click();
  await current(b,'对照聊天');
  const start = Date.now();
  sql.prepare("UPDATE workbench_jobs SET status='completed',reply='后台固定结果',updated_ms=? WHERE id=?").run(start,pending.job);
  await Promise.all([a.waitForSelector('#wbUpdates'),b.waitForSelector('#wbUpdates')]);
  t.diagnostic('completion visible on both devices in ' + (Date.now()-start) + ' ms');
  assert.equal(await other.locator('#wbUpdates').isVisible(),false);
  assert.match(await a.title(),/1 条新回执/);
  await b.screenshot({path:join(dir,'notification-390.png')});
  await b.click('#wbUpdates');
  await b.getByText('后台固定结果',{exact:true}).waitFor();
  await a.waitForSelector('#wbUpdates',{state:'hidden'});
  assert.doesNotMatch(await a.title(),/新回执/);
  // Simulate tab visibility in headless Chromium. The count may change while
  // hidden, but no title or reply should be rendered until re-authentication.
  const hidden = seed('后台测试',0,1,'queued');
  await row(a,hidden).waitFor();
  const visibility = value => a.evaluate(hidden => {
    Object.defineProperty(document,'hidden',{configurable:true,value:hidden});
    document.dispatchEvent(new Event('visibilitychange'));
  },value);
  await visibility(true);
  sql.prepare("UPDATE workbench_jobs SET status='completed',reply='不可提前显示',updated_ms=? WHERE id=?").run(Date.now(),hidden.job);
  await a.waitForFunction(() => document.title.includes('1 条新回执'),null,{timeout:18000});
  assert.equal(await a.locator('body.wb-checking').count(),1);
  assert.equal(await a.locator('#wbUpdates').isVisible(),false);
  assert.doesNotMatch(await a.title(),/后台测试|不可提前显示/);
  await visibility(false);
  await a.waitForSelector('#wbUpdates');
  await a.click('#wbUpdates');
  await a.getByText('不可提前显示',{exact:true}).waitFor();
  assert.deepEqual(errors,[]);
});
