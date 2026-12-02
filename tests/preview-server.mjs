// Local-only UI acceptance with synthetic identities; no external service calls.
import { createServer } from 'node:http';
import { readFileSync } from 'node:fs';
import { fixture } from './network-fixture.mjs';
import { onRequestGet as profile } from '../functions/api/profile/index.js';
import { onRequestGet as bindingGet, onRequestPost as bindingPost } from '../functions/api/network/binding.js';
import { onRequestGet as accounts, onRequestPost as add } from '../functions/api/network/accounts/index.js';
import { onRequestGet as searches, onRequestPost as search } from '../functions/api/network/searches/index.js';
import { onRequestPost as claim } from '../functions/api/network/worker/claim.js';
import { onRequestPost as report } from '../functions/api/network/worker/binding.js';
import { onRequestGet as diagnoses, onRequestPost as createDiagnosis } from '../functions/api/diagnoses/index.js';
import { onRequestPatch as updateDiagnosis } from '../functions/api/diagnoses/[id].js';
import { onRequestGet as diagnosisImage } from '../functions/api/diagnoses/[id]/images/[imageId].js';
import { onRequestGet as gradingStatus, onRequestPost as grade } from '../functions/api/grading.js';
const previewPort = Number(process.env.LEDU_PREVIEW_PORT || 8788);
const { env, call, db } = await fixture({ after() {} }, false, false);
const imageObjects = new Map();
env.BUCKET = {
  async put(key, stream) { imageObjects.set(key, new Uint8Array(await new Response(stream).arrayBuffer())); },
  async get(key) { const bytes = imageObjects.get(key); return bytes ? { body: bytes, arrayBuffer: async () => bytes.buffer } : null; },
  async delete(key) { imageObjects.delete(key); }
};
let failNextAI = false;
let repeatNextAI = false;
let failNextGrading = false;
const syntheticEssay = '雨后的操场\n\n雨停了，操场上留下几个小水洼。风从树梢跑过，把水里的云吹皱了。我蹲下来，看见一片叶子在水里打转。\n\n我把叶子捞出来，轻轻放在台阶上。上课铃响了，我就回教室了。';
const gradingFixtureEnv = { ...env,
  GRADING_API_URL: 'https://gateway.test/v1/responses', GRADING_MODEL: 'local-vision',
  GRADING_API_KEY: 'local-synthetic-key',
  GRADING_FETCH: async (_, options) => {
    if (failNextGrading) { failNextGrading = false; return new Response(null, { status: 429 }); }
    const { content } = JSON.parse(options.body).input[0];
    const { answer, kind, followup } = JSON.parse(content[0].text);
    const transcript = answer || syntheticEssay;
    const quote = answer ? answer.slice(0, 40) : '风从树梢跑过，把水里的云吹皱了。';
    const comments = [{ kind: '亮点', quote, feedback: kind === '作文' ? '写出了具体的画面，让读者能跟着你观察。' : '作答使用了一个完整的表达。', suggestion: '', location: [86, 30] }];
    if (!answer) comments.push({ kind: '建议', quote: '上课铃响了，我就回教室了。', feedback: '这句交代了离开的时间，结尾可以回到你最难忘的画面。', suggestion: '试着补一句离开前看见的水洼或叶子。', location: [84, 59] });
    const value = { readability: 'clear', transcript, comments, score: null, scoreReason: '',
      summary: followup ? '本地追问样例：可以让学生再读一遍结尾，找出最想写下的一个细节。'
        : kind === '作文' ? '你写出了雨后操场的画面。试着在结尾留下一处你最难忘的细节。' : '请核对题目要求和作答要点，再补一句理由。',
      reviewNote: '离线样例中的固定批注，仅用于检查画布。' };
    return Response.json({ status: 'completed', output: [{ type: 'message', role: 'assistant',
      content: [{ type: 'output_text', text: JSON.stringify(value) }] }] });
  }
};
const aiTurns = [
  { status: 'question', question: '这几名未交学生是否一直是同一批？', problem: '', evidence: [], solution: '', verification: '' },
  { status: 'question', question: '老师对这些固定未交学生具体做过什么？', problem: '', evidence: [], solution: '', verification: '' },
  { status: 'complete', question: '', problem: '主讲老师只做了群提醒，没有跟进固定未交学生',
    evidence: ['未交集中在固定 6 名学生', '老师没有逐一联系', '同期作业难度和出勤未变化'],
    solution: '教学人员请主讲老师本周逐一联系这 6 名学生，确认困难并约定提交时间。',
    verification: '下两讲核对这 6 名学生的提交情况，并确认家长是否收到跟进。' },
  { status: 'question', question: '请举一条反馈，老师写出了孩子的哪些具体表现？', problem: '', evidence: [], solution: '', verification: '' }
];
const baseConclusion = aiTurns.find(turn => turn.status === 'complete');
env.ARK_API_KEY = 'local-synthetic-key';
env.ARK_FETCH = async (url, options) => {
  if (failNextAI) { failNextAI = false; return new Response('Simulated failure', { status: 503 }); }
  const input = JSON.parse(options.body).input;
  const prompt = typeof input === 'string' ? input : input[0].content[0].text;
  const data = JSON.parse(prompt.slice(prompt.lastIndexOf('\n\n') + 2));
  const question = text => ({ status: 'question', question: text, problem: '', evidence: [], solution: '', verification: '' });
  const conclusion = { ...baseConclusion, problem: '已能定位的可改行为：未核实原出错学生在无提示新题上的表现',
    evidence: ['这是本地模拟输出，仅用于验证更新与保存界面，不评价真实教学质量'],
    solution: '明天让原出错学生无提示独立做同类新题，检查完整过程；缺少原题时先核对题型。',
    verification: '记录原错误是否减少，下一讲用同类新题复查；改善只支持初步改善，不能确认原因。' };
  let value;
  if (data.name === '王老师作业跟进' && !data.previous_conclusion) value = aiTurns.shift();
  else if (repeatNextAI) { repeatNextAI = false; value = question(data.interview.find(item => item.role === 'assistant')?.content || '请补充事实。'); }
  else if (data.previous_conclusion) value = { ...conclusion,
    problem: data.interview.at(-1)?.content.includes('反例') ? '尚不能定位：补充的反例需要核实' : conclusion.problem,
    solution: '补充后已更新：' + conclusion.solution };
  else if (data.name.includes('证据不足')) value = { ...conclusion, problem: '尚不能定位：只有主观感受，缺少具体观察', solution: '先收集一次独立任务的过程和提示条件。' };
  else if (data.name.includes('长案例') && !data.final_turn) value = question(`第${data.answers_received + 1}问：为了区分观察条件，请补充本轮具体事实。`);
  else if (data.answers_received >= 2) value = conclusion;
  else value = question(data.answers_received === 0 ? '为区分主观感觉与实际表现，请举一次具体课堂任务。' : '为核实是否有提示，那次任务是在什么条件下完成的？');
  return Response.json({ output: [{
    type: 'function_call', name: 'continue_teaching_diagnosis', arguments: JSON.stringify(value)
  }] });
};
const seeded = await call(createDiagnosis, {
  name: '王老师作业跟进', phenomenon: '连续三周未提交人数由 2 人增加到 8 人，教学人员已发现这个问题。'
});
const seededId = seeded.data.diagnosis.id;
await call(updateDiagnosis, { answer: '集中在八年级一班固定 6 名学生；同期出勤和作业难度没有变化。' }, { method: 'PATCH', id: seededId });
await call(updateDiagnosis, { answer: '只在班级群统一提醒，没有逐一联系这些学生。' }, { method: 'PATCH', id: seededId });
const longCase = (await call(createDiagnosis, { name: '合成长案例（12轮）', phenomenon: '本地跳转验收用合成案例。' })).data.diagnosis;
for (let index = 0; index < 12; index++) await call(updateDiagnosis, { answer: `第${index + 1}次补充的合成记录：` + '记录当时的任务、提示条件和独立表现，不涉及真实学生。'.repeat(12) }, { method: 'PATCH', id: longCase.id });
let errors = 0;
let authenticated = true;
let bindingMode = 'ready';
const routes = { '/api/profile': { GET: profile }, '/api/network/binding': { GET: bindingGet, POST: bindingPost },
  '/api/network/accounts': { GET: accounts, POST: add }, '/api/network/searches': { GET: searches, POST: search },
  '/api/diagnoses': { GET: diagnoses, POST: createDiagnosis }, '/api/grading': { GET: gradingStatus, POST: grade },
  '/test/grading': { GET: gradingStatus, POST: grade } };
createServer(async (incoming, outgoing) => {
  const url = new URL(incoming.url, `http://127.0.0.1:${previewPort}`);
  let response;
  if (url.pathname === '/mobile') response = new Response('<iframe title="390px 页面" src="/?binding=' + (['ready','blocked','expired'].includes(url.searchParams.get('binding')) ? url.searchParams.get('binding') : 'ready') + '" style="width:390px;height:844px;border:1px solid #ccc"></iframe>');
  else if (url.pathname === '/favicon.ico') response = new Response(null, { status: 204 });
  else if (['/', '/login', '/screenshot', '/test/grading-demo'].includes(url.pathname)) {
    const gradingDemo = url.pathname === '/test/grading-demo';
    authenticated = url.pathname !== '/login';
    bindingMode = ['ready','blocked','expired'].includes(url.searchParams.get('binding')) ? url.searchParams.get('binding') : 'ready';
    const screenshotSetup = url.pathname === '/screenshot' ? `
      window.addEventListener('load', async () => {
        document.getElementById('diagnosisNav').click();
        for (let count = 0; count < 20 && !document.querySelector('#diagnosisList .diagnosis-case'); count++) await new Promise(resolve => setTimeout(resolve, 50));
        [...document.querySelectorAll('#diagnosisList .diagnosis-case')].find(button => button.textContent.includes('本轮分析结束'))?.click();
        document.getElementById('diagnosisWorkspace')?.scrollIntoView({block:'start'});
      });` : '';
    const gradingSetup = gradingDemo || ['demo', 'workbench'].includes(url.searchParams.get('grading')) ? `
      window.addEventListener('load', async () => {
        function waitForState(ready, failure) {
          if (ready()) return Promise.resolve();
          return new Promise((resolve, reject) => {
            const observer = new MutationObserver(() => {
              if (!ready()) return;
              clearTimeout(timeout);
              observer.disconnect();
              resolve();
            });
            const timeout = setTimeout(() => {
              observer.disconnect();
              reject(new Error(failure));
            }, 10000);
            observer.observe(document.body, { subtree: true, attributes: true, childList: true, characterData: true });
          });
        }
        await waitForState(() => !document.getElementById('appShell').hidden, '本地验收账号未就绪');
        document.getElementById('gradingNav').click();
        ${gradingDemo ? `
        const canvas = document.createElement('canvas');
        canvas.width = 650; canvas.height = 780;
        const ctx = canvas.getContext('2d');
        ctx.fillStyle = '#ede5ce'; ctx.fillRect(0, 0, 650, 780);
        ctx.fillStyle = '#fffaf0'; ctx.fillRect(19, 19, 612, 742);
        ctx.strokeStyle = '#c8ad88'; ctx.strokeRect(45, 128, 560, 570);
        for (let x = 45; x < 605; x += 35) {
          ctx.beginPath(); ctx.moveTo(x, 128); ctx.lineTo(x, 698); ctx.stroke();
        }
        for (let y = 128; y < 698; y += 57) {
          ctx.beginPath(); ctx.moveTo(45, y); ctx.lineTo(605, y); ctx.stroke();
        }
        ctx.fillStyle = '#423a30';
        ctx.font = '24px Microsoft YaHei, sans-serif';
        ctx.fillText('雨后的操场', 260, 91);
        const lines = ['　　雨停了，操场上留下几个小水洼', '。风从树梢跑过，把水里的云吹皱了',
          '。我蹲下来，看见一片叶子在水里打', '转。', '　　我把叶子捞出来，轻轻放在台阶',
          '上。上课铃响了，我就回教室了。'];
        ctx.font = '22px KaiTi, Microsoft YaHei, sans-serif';
        lines.forEach((line, row) => [...line].forEach((char, col) =>
          ctx.fillText(char, 51 + col * 35, 164 + row * 57 + Math.sin(col + row * 3) * 2)));
        ctx.font = '15px Microsoft YaHei, sans-serif';
        ctx.fillText('本地验收用合成作业', 45, 735);
        const blob = await new Promise(resolve => canvas.toBlob(resolve));
        const file = new File([blob], '合成作业.png', {type:'image/png'});
        const transfer = new DataTransfer(); transfer.items.add(file);
        const field = document.getElementById('gradingFile');
        field.files = transfer.files;
        field.dispatchEvent(new Event('change', {bubbles:true}));
        await waitForState(() => !document.getElementById('gradingPhoto').hidden &&
          !document.getElementById('gradingZoom').disabled, '合成作业照片尚未解码');
        const year = document.getElementById('gradingYear');
        year.value = '5';
        year.dispatchEvent(new Event('change', { bubbles: true }));
        const prompt = document.getElementById('gradingPrompt');
        prompt.value = '写写雨后校园的一处景物。';
        prompt.dispatchEvent(new Event('input', { bubbles: true }));
        const submit = document.getElementById('gradingSubmit');
        await waitForState(() => document.getElementById('gradingConnection').dataset.configured === 'yes' &&
          !submit.disabled, '离线批改验收接口尚未就绪');
        document.getElementById('gradingForm').requestSubmit(submit);
        ` : ''}
      });` : '';
    const page = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
    const html = (gradingDemo ? page.replaceAll("'/api/grading'", "'/test/grading'") : page).replace('<script>', `<style>
      body:has(#appShell.grading-active) #testDiagnostics { position:absolute; width:1px; height:1px; margin:0; overflow:hidden; clip-path:inset(50%); }
      #gradingView .fixture-notice { margin:0; padding:4px 22px; background:#312c20; color:#f5dc9a; font:12px/1.5 sans-serif; }
    </style><script>
      window.turnstile = {
        render(selector, options) {
          const button = document.createElement('button'); button.type = 'button'; button.className = 'action-button';
          button.textContent = '本地合成验证 · 点击继续'; button.addEventListener('click', () => options.callback());
          document.querySelector(selector).append(button); return selector;
        }, getResponse() { return 'local-synthetic'; }, reset() {}
      };
      window.addEventListener('DOMContentLoaded', () => {
        const notice = document.createElement('div');
        notice.textContent = ${JSON.stringify(gradingDemo ? '离线交互验收 · 合成作业与固定批注' : '本地预览 · 合成账号')};
        if (${gradingDemo}) notice.className = 'fixture-notice';
        else notice.style.cssText = 'background:#fff8e8;color:#785319;padding:8px 12px;margin-bottom:20px;font:12px sans-serif;border:1px solid #e8d8b5;border-radius:8px';
        document.querySelector(${JSON.stringify(gradingDemo ? '#gradingView' : 'main')}).prepend(notice);
        for (const id of ['caseImages', 'answerImages']) {
          const button = document.createElement('button');
          button.type = 'button'; button.className = 'action-button'; button.textContent = '测试：选择合成图片';
          button.addEventListener('click', async () => {
            const canvas = document.createElement('canvas'); canvas.width = 480; canvas.height = 240;
            const ctx = canvas.getContext('2d'); ctx.fillStyle = '#fffdf8'; ctx.fillRect(0,0,480,240);
            ctx.fillStyle = '#122a2e'; ctx.font = '20px sans-serif'; ctx.fillText('SYNTHETIC CLASS NOTE', 24, 36);
            ['Group reminder', 'Individual follow-up', 'Next lesson check'].forEach((text, index) => {
              ctx.fillStyle = index ? '#5f6f6f' : '#a92d20'; ctx.fillText(text, 24, 84 + index * 54);
              ctx.fillRect(280, 65 + index * 54, index ? 24 : 160, 24);
            });
            const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
            const transfer = new DataTransfer(); transfer.items.add(new File([blob], '合成课堂记录.png', {type:'image/png'}));
            const input = document.getElementById(id); input.files = transfer.files;
            input.dispatchEvent(new Event('change', {bubbles:true}));
          });
          document.getElementById(id).after(button);
        }
        const failButton = document.createElement('button'); failButton.textContent = '测试：下次 AI 失败'; failButton.type = 'button'; failButton.className = 'action-button';
        failButton.addEventListener('click', () => fetch('/test-ai-failure', {method:'POST'}));
        document.getElementById('diagnosisAnswerForm').append(failButton);
        const repeatButton = document.createElement('button'); repeatButton.textContent = '测试：下一问重复'; repeatButton.type = 'button'; repeatButton.className = 'action-button';
        repeatButton.addEventListener('click', () => fetch('/test-ai-repeat', {method:'POST'}));
        document.getElementById('diagnosisAnswerForm').append(repeatButton);
      });
      window.addEventListener('error', () => fetch('/test-error', {method:'POST'}));
      window.addEventListener('unhandledrejection', () => fetch('/test-error', {method:'POST'}));
      setInterval(() => { let check = document.getElementById('testDiagnostics');
        if (!check) { check = document.createElement('p'); check.id = 'testDiagnostics'; document.body.append(check); }
        check.textContent = '测试检查：页面宽度 ' + innerWidth + '；横向溢出 ' + (document.documentElement.scrollWidth > innerWidth) + '；焦点 ' + (document.activeElement.id || document.activeElement.tagName);
      }, 500);
      ${screenshotSetup}
      ${gradingSetup}
    </script><script>`);
    response = new Response(html, { headers: { 'Content-Type': 'text/html; charset=utf-8' } });
  } else if (url.pathname === '/test-error') { errors++; response = new Response('ok'); }
  else if (url.pathname === '/test-ai-failure') { failNextAI = true; response = new Response('ok'); }
  else if (url.pathname === '/test-ai-repeat') { repeatNextAI = true; response = new Response('ok'); }
  else if (url.pathname === '/test-grading-failure') { failNextGrading = true; response = new Response('ok'); }
  else if (url.pathname === '/diagnostics') response = Response.json({ errors });
  else if (url.pathname === '/api/auth/me') response = Response.json({ authenticated, user: { id: 'u0', phone_last4: '1234', note: '测试用户' }, turnstile_site_key: 'local-preview' });
  else if (url.pathname === '/api/auth/login' || url.pathname === '/api/auth/logout') { authenticated = url.pathname.endsWith('/login'); response = Response.json({ ok: true }); }
  else if (url.pathname === '/api/documents') response = Response.json({ documents: [], is_admin: false });
  else if (routes[url.pathname]?.[incoming.method] || (incoming.method === 'PATCH' && /^\/api\/diagnoses\/[^/]+$/.test(url.pathname)) || /^\/api\/diagnoses\/[^/]+\/images\/[^/]+$/.test(url.pathname)) {
    const chunks = []; for await (const chunk of incoming) chunks.push(chunk);
    const body = Buffer.concat(chunks);
    const parts = url.pathname.split('/');
    const diagnosisId = url.pathname.startsWith('/api/diagnoses/') ? decodeURIComponent(parts[3]) : '';
    const imageId = parts[4] === 'images' ? decodeURIComponent(parts[5]) : '';
    const handler = imageId ? diagnosisImage : diagnosisId ? updateDiagnosis : routes[url.pathname][incoming.method];
    const gradingFixture = url.pathname === '/test/grading';
    response = await handler({ env: gradingFixture ? gradingFixtureEnv : env, params: { id: diagnosisId, imageId }, request: new Request(url, {
      method: incoming.method, headers: { Cookie: 'ledu_session=session-0', 'Content-Type': incoming.headers['content-type'] || 'application/json' },
      body: body.length ? body : undefined
    }) });
    if (gradingFixture && incoming.method === 'POST' && response.ok) {
      const { grading } = await response.json();
      response = Response.json({ grading, source: { label: '离线测试样例' } }, { headers: { 'Cache-Control': 'no-store' } });
    }
    if (url.pathname === '/api/network/binding' && incoming.method === 'POST' && response.status === 202) {
      setTimeout(async () => {
        const job = (await call(claim, { user_sessions: true }, { worker: true })).data.job;
        if (!job) return;
        if (job.status === 'unbinding') await call(report, { profile_id: job.profile_id, claim_token: job.claim_token, status: 'unbound' }, { worker: true });
        else {
          await call(report, { profile_id: job.profile_id, claim_token: job.claim_token, status: 'waiting',
            png: 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLbtAAAAABJRU5ErkJggg==' }, { worker: true });
          const outcome = bindingMode;
          if (outcome === 'expired') {
            db.sql.prepare('UPDATE network_bindings SET expires_at=? WHERE profile_id=?')
              .run(new Date(Date.now() + 5000).toISOString(), job.profile_id);
            setTimeout(() => call(report, { profile_id: job.profile_id, claim_token: job.claim_token,
              status: 'expired' }, { worker: true }), 5000);
          }
          else setTimeout(() => call(report, { profile_id: job.profile_id, claim_token: job.claim_token,
            status: outcome === 'blocked' ? 'blocked' : 'ready' }, { worker: true }), 7000);
        }
      }, 2500);
    }
  } else response = new Response('Not found', { status: 404 });
  outgoing.writeHead(response.status, Object.fromEntries(response.headers));
  outgoing.end(Buffer.from(await response.arrayBuffer()));
}).listen(previewPort, '127.0.0.1', () => console.log(`Local acceptance page ready at http://127.0.0.1:${previewPort}`));
