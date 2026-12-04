import assert from 'node:assert/strict';
import test from 'node:test';
import { onRequestGet, onRequestPost } from '../functions/api/grading.js';
import { ARK_URL } from '../functions/api/diagnoses/_shared.js';
import { fixture } from './network-fixture.mjs';

const rubric = '1 分回答主人公，1 分引用原文说明原因。';
const template = '请引用学生英语原句，说明哪一个词写清了动作。';
const input = { subject: '英语', kind: '主观题', grade: '5', answer: 'I helped my friend.', rubric, maxScore: '2' };
const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRr0AAAAASUVORK5CYII=';
const result = {
  readability: 'clear', transcript: input.answer, summary: 'Good use of a complete sentence.',
  reviewNote: '核对题干。', score: 1, scoreReason: '给出了主人公和动作。',
  comments: [
    { kind: '亮点', quote: 'helped my friend', feedback: '使用了完整的动作表达。', suggestion: '', location: [25, 40] },
    { kind: '建议', quote: 'fabricated quote', feedback: '无效引用', suggestion: '', location: [2, 5] }
  ]
};
function upstream(value) {
  return Response.json({ status: 'completed', output: [{ type: 'function_call', name: 'return_grading', arguments: JSON.stringify(value) }] });
}
function assistantResponse(content, extra = {}) {
  return Response.json({ status: 'completed', output: [{ type: 'message', role: 'assistant', content }], ...extra });
}
function configure(env, fetcher) {
  Object.assign(env, {
    GRADING_API_URL: 'https://gateway.test/v1/responses', GRADING_MODEL: 'test-vision',
    GRADING_API_KEY: 'test-only-key', GRADING_FETCH: fetcher
  });
}

test('Ark grading must be selected explicitly and never substitutes group credentials or fetcher', async t => {
  const { env, call } = await fixture(t);
  const status = async () => (await call(onRequestGet, undefined, { method: 'GET' })).data;
  env.ARK_API_KEY = 'ark-fixture-only';
  env.ARK_FETCH = () => assert.fail('GET or default group mode must never call Ark');
  assert.deepEqual(await status(), { configured: false });
  assert.equal((await call(onRequestPost, input)).status, 503);
  configure(env, () => upstream(result));
  assert.equal((await call(onRequestPost, input)).data.source.label, '模型网关');
  env.GRADING_PROVIDER = 'ark';
  assert.deepEqual(await status(), { configured: true, provider: '火山方舟' });
  delete env.ARK_API_KEY;
  assert.deepEqual(await status(), { configured: false, provider: '火山方舟' });
  const missing = await call(onRequestPost, input);
  assert.equal(missing.status, 503);
  assert.match(missing.data.error, /火山方舟/);
  env.GRADING_PROVIDER = 'unknown';
  assert.equal((await call(onRequestPost, input)).status, 503);
});

test('Ark receives original photo on its own Responses endpoint and identifies results and gateway errors', async t => {
  const { env, call } = await fixture(t);
  configure(env, () => assert.fail('Ark mode must never call the group gateway'));
  env.GRADING_PROVIDER = 'ark';
  env.ARK_API_KEY = 'ark-fixture-only';
  env.ARK_FETCH = async (url, request) => {
    assert.equal(url, ARK_URL);
    assert.equal(request.redirect, 'error');
    assert.equal(request.headers.Authorization, 'Bearer ark-fixture-only');
    const payload = JSON.parse(request.body);
    assert.equal(payload.model, 'doubao-seed-2-0-lite-260428');
    assert.deepEqual(payload.thinking, { type: 'disabled' });
    assert.equal(payload.store, false);
    const [prompt, image] = payload.input[0].content;
    assert.equal(prompt.type, 'input_text');
    assert.ok(prompt.text.includes('readability'));
    assert.match(prompt.text, /location_1000=\[x,y\]/);
    assert.doesNotMatch(prompt.text, /百分比|location=\[/);
    assert.equal(JSON.parse(prompt.text.split('\n\n').at(-1)).template, template);
    assert.equal(image.type, 'input_image');
    assert.equal(image.image_url, `data:image/png;base64,${png}`);
    const mark = result.comments[0];
    const comments = [
      { ...mark, quote:'not in the image', location_1000:[35, 90] },
      { ...mark, location_1000:[70, 90] }, { ...mark, location_1000:[70, 510] },
      { ...mark, location_1000:[0, 1000] }, { ...mark, location_1000:[1001, 450] },
      { ...mark, location_1000:[-1, 450] }, { ...mark, location_1000:['70', 510] },
      { ...mark, location_1000:[70, 510, 40] }, mark
    ];
    return assistantResponse([{ type: 'output_text', text: JSON.stringify({ ...result, comments }) }]);
  };
  const body = new FormData();
  for (const [key, value] of Object.entries({ ...input, answer: '', template })) body.set(key, value);
  body.append('images', new File([Buffer.from(png, 'base64')], 'work.png', {type:'image/png'}));
  const photo = await onRequestPost({ env, request: new Request('https://test.invalid/api/grading', {
    method: 'POST', headers: { Cookie:'ledu_session=session-0' }, body
  }) });
  assert.equal(photo.status, 200);
  const { grading, source } = await photo.json();
  assert.deepEqual(source, { label:'火山方舟', model:'doubao-seed-2-0-lite-260428' });
  assert.ok(grading.comments.every(item => item.quote === result.comments[0].quote));
  assert.deepEqual(grading.comments.map(item => item.location), [[7, 9], [7, 51], [2, 98], null, null, null, null, null]);
  env.ARK_GRADING_MODEL = 'alternate-vision-model';
  env.ARK_FETCH = (_url, request) => {
    assert.equal(JSON.parse(request.body).model, 'alternate-vision-model');
    return assistantResponse([{ type:'output_text', text:JSON.stringify(result) }], { model:'ark-model-revision' });
  };
  assert.equal((await call(onRequestPost, input)).data.source.model, 'ark-model-revision');
  for (const status of [401, 403, 429]) {
    env.ARK_FETCH = () => new Response('upstream-internal-message', { status });
    const failure = await call(onRequestPost, input);
    assert.equal(failure.status, status === 429 ? 429 : 502);
    assert.match(failure.data.error, /火山方舟/);
    assert.doesNotMatch(failure.data.error, /Token Plan|upstream-internal-message/);
  }
  for (const status of [400, 404]) {
    env.ARK_FETCH = () => Response.json({ error: { code:'InvalidEndpoint.ClosedEndpoint', message:'upstream-internal-message' } }, { status });
    const failure = await call(onRequestPost, input);
    assert.equal(failure.status, 503);
    assert.match(failure.data.error, /火山方舟当前批改模型不可用/);
    assert.doesNotMatch(failure.data.error, /ClosedEndpoint|upstream-internal-message/);
  }
  env.ARK_FETCH = () => Response.json({ error: { code:'BadInput', message:'upstream-internal-message' } }, { status: 400 });
  const invalid = await call(onRequestPost, input);
  assert.equal(invalid.status, 502);
  assert.doesNotMatch(invalid.data.error, /模型不可用|BadInput|upstream-internal-message/);
});

test('grading requires a session and HTTPS configuration and rejects invalid input before sending', async t => {
  const { env, call } = await fixture(t);
  const run = (data, options) => call(onRequestPost, data, options);
  const status = (user = 0) => call(onRequestGet, undefined, { method: 'GET', user });
  assert.equal((await status(null)).status, 401);
  assert.deepEqual((await status()).data, { configured: false });
  assert.equal((await run(input, { user: null })).status, 401);
  const missing = await run(input);
  assert.equal(missing.status, 503);
  assert.match(missing.data.error, /真实批改模型尚未连接/);
  configure(env, () => assert.fail('Provider must receive validated requests only'));
  for (const url of ['http://gateway.test/', 'https://example@gateway.test/path', 'https://gateway.test/path?foo=bar', 'https://gateway.test/path#config']) {
    env.GRADING_API_URL = url;
    assert.deepEqual((await status()).data, { configured: false });
    assert.equal((await run(input)).status, 503);
  }
  env.GRADING_API_URL = 'https://gateway.test/company/vision';
  assert.deepEqual((await status()).data, { configured: true });
  for (const overrides of [{ subject: '数学' }, { answer: ' ' }, { grade: [1] }, { grade: 7 }, { grade: null },
    { grade: '' }, { kind: '选择题' }, { kind: '' }, { kind: null }, { maxScore: true }, { images: [{}] },
    { template: 'a'.repeat(2001) }, { template: {} }, { focus: 'a'.repeat(201) }, { followup: 'b'.repeat(601) },
    { previousSummary: 'c'.repeat(1201) }, { followup: {} }]) {
    assert.equal((await run({ ...input, ...overrides })).status, 400);
  }
});

test('a photo and a grading template reach either provider without an invented year or question type', async t => {
  const { env } = await fixture(t);
  const scoringTemplate = '你是小学英语老师。满分10分。理解题意4分、信息依据4分、表达2分。';
  const run = async () => {
    const body = new FormData();
    body.set('subject', '英语');
    body.set('template', scoringTemplate);
    body.append('images', new File([Buffer.from(png, 'base64')], 'work.png', { type: 'image/png' }));
    return onRequestPost({ env, request: new Request('https://test.invalid/api/grading', {
      method: 'POST', headers: { Cookie: 'ledu_session=session-0' }, body
    }) });
  };
  for (const provider of ['group', 'ark']) {
    const fetcher = async (_, request) => {
      const payload = JSON.parse(request.body);
      const [message, image] = payload.input[0].content;
      const instructions = payload.instructions || message.text;
      assert.match(instructions, /教师身份和提示词/);
      assert.match(instructions, /transcript 只逐字转写照片中学生自己的作答/);
      const task = JSON.parse(message.text.split('\n\n').at(-1));
      assert.equal(task.subject, '英语');
      assert.equal(task.template, scoringTemplate);
      assert.ok(!('grade' in task) && !('kind' in task));
      assert.equal(image.image_url, 'data:image/png;base64,' + png);
      return Response.json({ output_text: JSON.stringify({ ...result, score: 8, scoreSupported: true }) });
    };
    configure(env, fetcher);
    Object.assign(env, { GRADING_PROVIDER: provider, ARK_API_KEY: 'ark-fixture-only', ARK_FETCH: fetcher });
    const response = await run();
    assert.equal(response.status, 200);
    const { grading } = await response.json();
    assert.deepEqual([grading.score, grading.maxScore, grading.scoreReason], [8, 10, result.scoreReason]);
  }
});

test('template scores require named allocations adding to the total and sufficient evidence', async t => {
  const { env, call } = await fixture(t);
  const criteria = '满分30分。内容12分、结构8分、语言10分。';
  const sample = { ...result, score: 24, scoreReason: '内容10分、结构6分、语言8分。', scoreSupported: true };
  const grade = async (requirements, model = sample) => {
    configure(env, () => Response.json({ output_text: JSON.stringify(model) }));
    const response = await call(onRequestPost, { subject: '语文', template: requirements, answer: '我帮同学找到了铅笔。' });
    assert.equal(response.status, 200);
    return response.data.grading;
  };
  const supported = await grade(criteria);
  assert.deepEqual([supported.score, supported.maxScore, supported.scoreReason], [24, 30, sample.scoreReason]);
  const deductions = await grade('满分为：３０分。内容（12分）、结构（8分）、语言（10分）。错别字每处扣1分。');
  assert.equal(deductions.score, 24);
  for (const requirements of ['仅指出一个优点和下一步。', '满分30分。请给总分。', '内容12分、结构8分、语言10分。',
    '满分30分。内容10分、结构10分。', '满分30分。内容10分、内容20分。', '满分30分。总分40分。内容15分、语言15分。']) {
    const withheld = await grade(requirements);
    assert.deepEqual([withheld.score, withheld.maxScore, withheld.scoreReason], [null, null, '']);
    assert.equal(withheld.summary, result.summary);
  }
  for (const overrides of [{ scoreSupported: false }, { scoreSupported: undefined }, { readability: 'partial' },
    { readability: 'unreadable' }, { scoreReason: '' }, { score: 31 }]) {
    const withheld = await grade(criteria, { ...sample, ...overrides });
    assert.deepEqual([withheld.score, withheld.maxScore, withheld.scoreReason], [null, 30, '']);
  }
});

test('text grading anchors quotes to the submitted text and only returns a supported reference score', async t => {
  const { env, call } = await fixture(t);
  configure(env, async (url, request) => {
    assert.equal(url, 'https://gateway.test/v1/responses');
    assert.equal(request.redirect, 'error');
    assert.equal(request.headers.Authorization, 'Bearer test-only-key');
    const payload = JSON.parse(request.body);
    assert.equal(payload.store, false);
    assert.equal(payload.model, 'test-vision');
    assert.match(payload.instructions, /百分比/);
    assert.doesNotMatch(payload.instructions, /location_1000/);
    assert.deepEqual(payload.input[0].content.map(item => item.type), ['input_text']);
    const submission = JSON.parse(payload.input[0].content[0].text);
    assert.equal(submission.answer, input.answer);
    assert.equal(submission.template, template);
    assert.equal(submission.history, undefined);
    return upstream({ ...result, transcript: 'different OCR text' });
  });
  const grade = overrides => call(onRequestPost, { ...input, template, ...overrides });
  const { status, data } = await grade({ history: [{ question: '之前的问题', text: '先前的答复' }] });
  assert.equal(status, 200);
  assert.deepEqual(data.source, { label: '模型网关', model: 'test-vision' });
  assert.equal(data.grading.transcript, input.answer);
  assert.equal(data.grading.score, 1);
  assert.equal(data.grading.comments.length, 1);
  assert.equal(data.grading.comments[0].location, null);
  assert.equal((await grade({ rubric: '' })).data.grading.score, null);
  assert.equal((await grade({ maxScore: '' })).data.grading.score, null);
});

test('photo grading validates uploads, handles provider failure, and withholds scores for uncertain OCR', async t => {
  const { env } = await fixture(t);
  const file = new File([Buffer.from(png, 'base64')], 'synthetic.png', { type: 'image/png' });
  const photo = async (...files) => {
    const body = new FormData();
    for (const [name, value] of Object.entries({ ...input, answer: '' })) body.set(name, value);
    for (const upload of files) body.append('images', upload);
    return onRequestPost({ env, request: new Request('https://test.invalid/api/grading', {
      method: 'POST', headers: { Cookie: 'ledu_session=session-0' }, body
    }) });
  };
  let count = 0, state = 'partial';
  configure(env, async (_, request) => {
    count++;
    const { content } = JSON.parse(request.body).input[0];
    assert.equal(content[1].image_url, `data:image/png;base64,${png}`);
    if (state === 'limit') return new Response('sensitive upstream text', { status: 429 });
    return upstream({ ...result, readability: state });
  });
  assert.equal((await photo(file, file)).status, 400);
  assert.equal((await photo(new File(['invalid'], 'forged.png', { type: 'image/png' }))).status, 400);
  assert.equal(count, 0);
  const { grading: partial } = await (await photo(file)).json();
  assert.deepEqual(partial.comments[0].location, [25, 40]);
  assert.equal(partial.score, null);
  state = 'unreadable';
  const { grading: unreadable } = await (await photo(file)).json();
  assert.deepEqual([unreadable.transcript, unreadable.summary, unreadable.score, unreadable.comments], ['', '', null, []]);
  state = 'limit';
  const limited = await photo(file);
  assert.equal(limited.status, 429);
  assert.doesNotMatch(await limited.text(), /sensitive upstream text/);
});

test('a followup returns a direct answer and provider without a replacement grade', async t => {
  const { env, call } = await fixture(t);
  const extra = { template, focus: '动作描写', followup: '这句为什么用过去式？', previousSummary: '请核对动词。' };
  const history = [{ question: '这句的动作词是什么？', text: '原文用了 helped。' }];
  const reply = 'helped 是 help 的过去式，这句描述已经发生的事。原句可以保留：I helped my friend.';
  configure(env, async (url, request) => {
    assert.equal(url, 'https://gateway.test/approved-vision-route');
    const payload = JSON.parse(request.body);
    assert.ok(!('tools' in payload) && !('tool_choice' in payload));
    assert.ok(payload.instructions.includes('previousSummary'));
    assert.match(payload.instructions, /不重新批改、评分/);
    assert.doesNotMatch(payload.instructions, /location_1000|scoreReason/);
    const fromTeacher = JSON.parse(payload.input[0].content[0].text);
    for (const [key, value] of Object.entries(extra)) assert.equal(fromTeacher[key], value);
    assert.deepEqual(fromTeacher.history, history);
    assert.equal(fromTeacher.answer, input.answer);
    return assistantResponse([{ type: 'output_text', text: reply.slice(0, 20) },
      { type: 'output_text', text: reply.slice(20) }], { model: 'selected-vision-revision' });
  });
  env.GRADING_API_URL = 'https://gateway.test/approved-vision-route';
  const { status, data } = await call(onRequestPost, { ...input, ...extra, history: JSON.stringify(history) });
  assert.equal(status, 200);
  assert.deepEqual(data, { reply, source: { label: '模型网关', model: 'selected-vision-revision' } });
});

test('Ark photo followups send the original page and return only the requested answer', async t => {
  const { env } = await fixture(t);
  env.GRADING_PROVIDER = 'ark';
  env.ARK_API_KEY = 'ark-fixture-only';
  const followup = '这个词的时态为什么对？请给例句。';
  const reply = 'helped 表示过去发生的动作。例句：Yesterday I helped my friend.';
  env.ARK_FETCH = async (_, request) => {
    const [message, photo] = JSON.parse(request.body).input[0].content;
    assert.match(message.text, /必须直接给出完整例句/);
    assert.doesNotMatch(message.text, /location_1000|scoreReason/);
    const task = JSON.parse(message.text.split('\n\n').at(-1));
    assert.equal(task.followup, followup);
    assert.equal(task.answer, 'The class helped.');
    assert.equal(task.template, template);
    assert.equal(task.previousSummary, '');
    assert.equal(photo.image_url, `data:image/png;base64,${png}`);
    return Response.json({ output_text: reply, model: 'ark-vision' });
  };
  const body = new FormData();
  for (const [key, value] of Object.entries({ ...input, answer: 'The class helped.', template, followup })) body.set(key, value);
  body.append('images', new File([Buffer.from(png, 'base64')], 'work.png', {type:'image/png'}));
  const response = await onRequestPost({ env, request: new Request('https://test.invalid/api/grading', {
    method: 'POST', headers: { Cookie:'ledu_session=session-0' }, body
  }) });
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { reply, source: { label:'火山方舟', model:'ark-vision' } });
});

test('AI assistant rejects malformed and overlong conversation history before contacting the provider', async t => {
  const { env, call } = await fixture(t);
  configure(env, () => assert.fail('invalid turns must not be sent'));
  const turn = { question: '请用原文说明。', text: '学生写了 helped。' };
  for (const history of ['[', null, {}, [null], [{ question: 1, text: 'a' }], [{ ...turn, text: '' }],
    [{ ...turn, question: 'a'.repeat(601) }], [{ ...turn, text: 'b'.repeat(1201) }], Array(4).fill(turn)]) {
    assert.equal((await call(onRequestPost, { ...input, followup: '举例。', history: JSON.stringify(history) })).status, 400);
  }
});

test('a full-text revision can return the complete text of a long original as a first question', async t => {
  const { env, call } = await fixture(t);
  const original = 'My friend and I planted a tree. '.repeat(170);
  const revision = 'My friend and I helped plant a tree. '.repeat(170).trim();
  configure(env, (_url, request) => {
    const payload = JSON.parse(request.body);
    const task = JSON.parse(payload.input[0].content[0].text);
    assert.equal(task.previousSummary, '');
    assert.equal(task.answer, original.trim());
    return Response.json({ output_text: revision });
  });
  const response = await call(onRequestPost, { ...input, answer: original, followup: '全文润色，保留原意。' });
  assert.equal(response.status, 200);
  assert.equal(response.data.reply, revision);
  assert.equal(response.data.grading, undefined);
});

test('a regrade, refusal, incomplete or blank followup produces no reply and no new score', async t => {
  const { env, call } = await fixture(t);
  for (const upstreamReply of [
    () => Response.json({ output_text: JSON.stringify({ ...result, score: 2 }) }),
    () => upstream({ ...result, score: 2 }),
    () => assistantResponse([{ type: 'refusal', refusal: 'private upstream detail' }]),
    () => assistantResponse([{ type: 'output_text', text: 'half an answer' }], { status: 'incomplete' }),
    () => Response.json({ output_text: ' ' })
  ]) {
    configure(env, upstreamReply);
    const { status, data } = await call(onRequestPost, { ...input, followup: '请给一个例句。' });
    assert.equal(status, 502);
    assert.deepEqual(Object.keys(data), ['error']);
    assert.match(data.error, /未返回可显示的完整回答/);
    assert.match(data.error, /作业保留在本页/);
    assert.doesNotMatch(data.error, /private upstream detail/);
  }
});

test('Ark retries one pre-connection failure within the original deadline and the group provider never retries', async t => {
  const { env, call } = await fixture(t);
  const ask = () => call(onRequestPost, { ...input, followup: '请赏析一句原文。' });
  env.ARK_API_KEY = 'ark-fixture-only';
  for (const code of ['UND_ERR_CONNECT_TIMEOUT', 'EAI_AGAIN']) {
    let attempts = [];
    const fail = (_url, options) => {
      attempts.push(options);
      throw new TypeError('upstream network detail', { cause: { code } });
    };
    env.GRADING_PROVIDER = 'ark';
    env.ARK_FETCH = (url, options) => {
      if (!attempts.length) return fail(url, options);
      attempts.push(options);
      return Response.json({ output_text: '原句写清楚了具体动作。' });
    };
    const recovered = await ask();
    assert.equal(recovered.status, 200);
    assert.equal(recovered.data.reply, '原句写清楚了具体动作。');
    assert.equal(attempts.length, 2);
    assert.equal(attempts[0].signal, attempts[1].signal);
    assert.equal(attempts[0].body, attempts[1].body);

    attempts = [];
    env.ARK_FETCH = fail;
    const unavailable = await ask();
    assert.equal(attempts.length, 2);
    assert.equal(unavailable.status, code === 'UND_ERR_CONNECT_TIMEOUT' ? 504 : 502);
    assert.match(unavailable.data.error, code === 'UND_ERR_CONNECT_TIMEOUT' ? /建立到火山方舟的连接超时/ : /网络连接失败/);

    attempts = [];
    env.GRADING_PROVIDER = 'group';
    configure(env, fail);
    assert.equal((await ask()).status, code === 'UND_ERR_CONNECT_TIMEOUT' ? 504 : 502);
    assert.equal(attempts.length, 1);
  }

  const deadline = new AbortController();
  t.mock.method(AbortSignal, 'timeout', duration => {
    assert.equal(duration, 60000);
    return deadline.signal;
  });
  let count = 0;
  env.GRADING_PROVIDER = 'ark';
  env.ARK_FETCH = () => {
    count++;
    deadline.abort();
    throw new TypeError('network detail', { cause: { code: 'UND_ERR_CONNECT_TIMEOUT' } });
  };
  assert.equal((await ask()).status, 504);
  assert.equal(count, 1);
});

test('assistant reports other errors without replaying a model POST or leaking upstream details', async t => {
  const { env, call } = await fixture(t);
  const problem = 'private-upstream-detail';
  const cases = [
    [() => { throw new TypeError(problem); }, 502, /发送请求时网络连接失败/],
    [() => { throw new DOMException(problem, 'TimeoutError'); }, 504, /等待.*回复超时/],
    [() => { throw new TypeError(problem, { cause: { code: 'ETIMEDOUT' } }); }, 504, /等待.*回复超时/],
    [() => { throw new TypeError(problem, { cause: { code: 'UND_ERR_HEADERS_TIMEOUT' } }); }, 504, /等待.*回复超时/],
    [() => { throw new TypeError(problem, { cause: { code: 'ECONNRESET' } }); }, 502, /网络连接失败/],
    [() => new Response(new ReadableStream({ start(controller) { controller.error(new Error(problem)); } })), 502, /接收.*回复时连接中断/],
    [() => new Response(problem, { status: 503 }), 502, /服务暂时出错（HTTP 503）/],
    [() => new Response(problem, { status: 504 }), 504, /返回超时（HTTP 504）/],
    [() => new Response(problem, { status: 400 }), 502, /未接受本次请求（HTTP 400）/],
    [() => new Response(problem), 502, /未返回可显示的完整回答/]
  ];
  env.GRADING_PROVIDER = 'ark';
  env.ARK_API_KEY = 'ark-fixture-only';
  for (const [fetcher, expectedStatus, message] of cases) {
    let attempts = 0;
    env.ARK_FETCH = () => { attempts++; return fetcher(); };
    const { status, data } = await call(onRequestPost, { ...input, followup: '请赏析一句原文。' });
    assert.equal(attempts, 1);
    assert.equal(status, expectedStatus);
    assert.deepEqual(Object.keys(data), ['error']);
    assert.match(data.error, message);
    assert.match(data.error, /火山方舟/);
    assert.match(data.error, /作业保留在本页，可重新发送刚才的问题/);
    assert.doesNotMatch(data.error, /private-upstream-detail|ark-fixture-only/);
  }
});

test('refusal, incomplete status, invalid JSON and missing fields never surface as a successful grade', async t => {
  const { env, call } = await fixture(t);
  for (const provider of [
    () => assistantResponse([{ type: 'output_text', text: JSON.stringify(result) }, { type: 'refusal', refusal: 'private upstream detail' }]),
    () => assistantResponse([{ type: 'output_text', text: JSON.stringify(result) }], { status: 'incomplete' }),
    () => Response.json({ output: [{ type: 'message', status: 'incomplete', content: [{ type: 'output_text', text: JSON.stringify(result) }] }] }),
    () => Response.json({ output_text: '{"summary":"broken' }),
    () => Response.json({ output_text: '{"summary":"only one field"}' })
  ]) {
    configure(env, provider);
    const { status, data } = await call(onRequestPost, input);
    assert.equal(status, 502);
    assert.deepEqual(Object.keys(data), ['error']);
    assert.match(data.error, /未返回可读取的完整批改结果/);
    assert.doesNotMatch(data.error, /private upstream detail/);
  }
});

test('image grading discards unsupported quotes and coordinates and accepts an unreadable image with empty results', async t => {
  const { env } = await fixture(t);
  const run = async (value, answer = '') => {
    configure(env, () => Response.json({ output_text: JSON.stringify(value) }));
    const body = new FormData();
    for (const [key, field] of Object.entries({ ...input, answer })) body.set(key, field);
    body.append('images', new File([Buffer.from(png, 'base64')], 'work.png', { type: 'image/png' }));
    const response = await onRequestPost({ env, request: new Request('https://test.invalid/api/grading', {
      method: 'POST', headers: { Cookie: 'ledu_session=session-0' }, body
    }) });
    assert.equal(response.status, 200);
    return (await response.json()).grading;
  };
  const mark = result.comments[0];
  const grading = await run({ ...result, comments: [
    { ...mark, quote: '不存在' }, { ...mark, kind: '其他' }, { ...mark, location: [-2, 52] },
    { ...mark, location: ['20', 50] }, { ...mark, location: [15, 50, 100] }, mark,
    { ...mark, location: [70, 510], location_1000:[70, 510] }, { ...mark, location: [], location_1000:[25, 40] }
  ] });
  assert.deepEqual(grading.comments.map(item => item.location), [null, null, null, [25, 40], null, null]);
  const combined = await run({ ...result, comments: [mark, { ...mark, quote: 'outside the photo' }] }, 'I helped my friend outside the photo.');
  assert.equal(combined.transcript, result.transcript);
  assert.deepEqual(combined.comments.map(item => item.location), [[25, 40], null]);
  const unclear = await run({ ...result, readability: 'unreadable', summary: '', transcript: '' });
  assert.deepEqual([unclear.summary, unclear.transcript, unclear.comments, unclear.score], ['', '', [], null]);
});
