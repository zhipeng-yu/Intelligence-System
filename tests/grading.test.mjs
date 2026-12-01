import assert from 'node:assert/strict';
import test from 'node:test';
import { onRequestPost } from '../functions/api/grading.js';
import { fixture } from './network-fixture.mjs';

const rubric = '1 分回答主人公，1 分引用原文说明原因。';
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
function configure(env, fetcher) {
  Object.assign(env, {
    GRADING_API_URL: 'https://gateway.test/v1/responses', GRADING_MODEL: 'test-vision',
    GRADING_API_KEY: 'test-only-key', GRADING_FETCH: fetcher
  });
}

test('grading requires a session and HTTPS configuration and rejects invalid input before sending', async t => {
  const { env, call } = await fixture(t);
  const run = (data, options) => call(onRequestPost, data, options);
  assert.equal((await run(input, { user: null })).status, 401);
  assert.equal((await run(input)).status, 503);
  configure(env, () => assert.fail('Provider must receive validated requests only'));
  env.GRADING_API_URL = 'http://gateway.test/v1/responses';
  assert.equal((await run(input)).status, 503);
  env.GRADING_API_URL = 'https://gateway.test/v1/responses';
  for (const overrides of [{ subject: '数学' }, { answer: ' ' }, { grade: [1] }, { maxScore: true }, { images: [{}] }]) {
    assert.equal((await run({ ...input, ...overrides })).status, 400);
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
    assert.deepEqual(payload.input[0].content.map(item => item.type), ['input_text']);
    assert.equal(JSON.parse(payload.input[0].content[0].text).answer, input.answer);
    return upstream({ ...result, transcript: 'different OCR text' });
  });
  const { status, data } = await call(onRequestPost, input);
  assert.equal(status, 200);
  assert.equal(data.grading.transcript, input.answer);
  assert.equal(data.grading.score, 1);
  assert.equal(data.grading.comments.length, 1);
  assert.equal(data.grading.comments[0].location, null);
  assert.equal((await call(onRequestPost, { ...input, rubric: '' })).data.grading.score, null);
  assert.equal((await call(onRequestPost, { ...input, maxScore: '' })).data.grading.score, null);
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
