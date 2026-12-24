// Windows only. Run node tests/workbench_bench/native_wallclock.mjs [--full|--wait|--lease|--extended] [--https].
// Production Functions + Python worker + signed local App Server. Only Responses,
// accounts, R2 and D1 are local fixtures. No clock adjustment or production requests.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdir, mkdtemp, readFile, readdir, realpath, rm } from 'node:fs/promises';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { basename, dirname, join } from 'node:path';
import { setTimeout as wait } from 'node:timers/promises';
import { fixture } from '../network-fixture.mjs';
import { onRequest } from '../../functions/api/workbench/[[path]].js';

assert.equal(process.platform, 'win32');
const full = process.argv[2] === '--full';
const questionRun = process.argv[2] === '--wait';
const extended = process.argv[2] === '--extended';
const leaseRun = process.argv[2] === '--lease' || extended;
const https = process.argv.at(-1) === '--https';
assert.deepEqual(process.argv.slice(2), [...(full ? ['--full'] : questionRun ? ['--wait'] : extended ? ['--extended'] : leaseRun ? ['--lease'] : []),
  ...(https ? ['--https'] : [])]);
const steps = full ? 94 : extended ? 24 : 2;
const long = full || questionRun;
const { env, db } = await fixture({ after() {} }, false, false);
const migrations = new URL('../../migrations/', import.meta.url);
for (const name of (await readdir(migrations)).sort()) {
  if (name >= '0011' && !name.startsWith('0023') && name.endsWith('.sql')) {
    db.sql.exec(await readFile(new URL(name, migrations), 'utf8'));
  }
}
const objects = new Map();
env.BUCKET = {
  async put(k, stream) { objects.set(k, new Uint8Array(await new Response(stream).arrayBuffer())); },
  async get(k) { return { body: objects.get(k) }; },
  async delete(keys) { for (const k of [keys].flat()) objects.delete(k); }
};
env.WORKBENCH_DEMO = https ? '0' : '1';
env.WORKBENCH_ENABLED = '1';
env.WORKBENCH_WORKER_KEY = crypto.randomUUID();

// Observe ownership changes without ever exporting lease values.
db.sql.exec(`CREATE TEMP TABLE owners (at_ms INTEGER);
  CREATE TEMP TRIGGER observe_owner AFTER UPDATE ON workbench_jobs
  WHEN NEW.status='running' AND (OLD.status<>'running' OR OLD.lease_hash IS NOT NEW.lease_hash)
  BEGIN INSERT INTO owners VALUES(NEW.started_ms); END;`);
const renewals = [];
let origin;
const server = createServer(async (req, res) => {
  try {
    if (req.method !== 'POST' || !/^\/api\/workbench\/worker\/[a-z-]+$/.test(req.url)) {
      res.writeHead(404).end();
      return;
    }
    const request = new Request(origin + req.url, {
      method: 'POST', headers: req.headers, body: req, duplex: 'half'
    });
    const response = await onRequest({ env, request });
    if (response.ok && req.url.endsWith('/renew')) renewals.push(Date.now());
    res.writeHead(response.status).end(Buffer.from(await response.arrayBuffer()));
  } catch { res.writeHead(500).end(); }
});
const temp = await realpath(tmpdir());
const dir = await mkdtemp(join(temp, 'ledu-wall-'));
const events = join(dir, 'native/events');
await mkdir(events, { recursive: true });
server.listen(0, '127.0.0.1');
await once(server, 'listening');
origin = 'http://127.0.0.1:' + server.address().port;
const { SystemRoot, USERPROFILE, LOCALAPPDATA, PATH } = process.env;
const requestId = crypto.randomUUID();
const worker = spawn('python', ['-B', '-X', 'utf8', '-m', 'tests.workbench_bench.native_wallclock',
  origin, full ? 'full' : extended ? 'extended' : 'short', https ? 'https' : 'offline'], {
  windowsHide: true, cwd: new URL('../../', import.meta.url), stdio: ['pipe', 'ignore', 'inherit'],
  env: { SystemRoot, USERPROFILE, LOCALAPPDATA, PATH, TEMP: dir, TMP: dir,
    WORKBENCH_WORKER_KEY: env.WORKBENCH_WORKER_KEY, LEDU_BENCH_EVENTS: events, TEST_REQUEST: requestId }
});
const closed = once(worker, 'close');
const log = data => console.log(JSON.stringify({ utc: new Date().toISOString(), ...data }));
async function teacher(path, body, user = 0, expected = 200) {
  const headers = { Origin: origin, Cookie: 'ledu_session=session-' + user, 'X-Workbench-User': 'u' + user };
  if (body && !(body instanceof FormData)) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(body);
  }
  const request = new Request(origin + '/api/workbench/' + path, {
    headers, method: body ? 'POST' : 'GET', body
  });
  const response = await onRequest({ request, env });
  assert.equal(response.status, expected, path.split('/')[0]);
  return path.startsWith('files/') ? response.text() : response.json();
}

try {
  const ready = performance.now();
  while (!(await teacher('status')).online) {
    assert.equal(worker.exitCode, null);
    assert.ok(performance.now() - ready < 90000, 'native readiness');
    await wait(300);
  }
  const status = await teacher('status');
  assert.equal(status.demo, !https);
  assert.equal(status.quota.used, 0);
  assert.equal(db.sql.prepare('SELECT parallel FROM workbench_service').get().parallel, 8);
  const body = new FormData();
  body.set('request_id', requestId);
  body.set('content', '请先确认日期，再按顺序计算平方，逐行写入文件。');
  const start = performance.now();
  const req = await teacher('messages', body, 0, 202);
  assert.equal(req.request_id, requestId);
  log({ phase: 'submitted', fixedResponses: true, steps, https });
  const thread = 'threads/' + req.thread_id;
  const progress = thread + '/progress?request_id=' + requestId;
  let asked, answered, after30, lastTokens = 0, lastPrint = -60000;
  const cutoffs = long ? [1680, 1740, 1800, 1860] : [];
  const commands = async () => (await readFile(join(events, requestId + '.jsonl'), 'utf8'))
    .trim().split('\n').filter(Boolean).map(JSON.parse)
    .filter(e => e.name === 'commandExecution' && e.status === 'completed');
  for (;;) {
    await wait(750);
    assert.equal(worker.exitCode, null);
    assert.ok(performance.now() - start < (long ? 2700000 : extended ? 1200000 : leaseRun ? 300000 : 180000), 'test watchdog');
    const state = await teacher(progress);
    if (state.status !== 'processing') {
      log({ phase: state.status, renewals: renewals.length, lastTokens });
      if (state.status === 'failed') {
        log({ failure: db.sql.prepare("SELECT reply FROM workbench_jobs WHERE status='failed'").get().reply });
      }
      assert.equal(state.status, 'completed');
      break;
    }
    if (state.question && !answered) {
      assert.equal(typeof state.question.blocking, 'boolean');
      if (!asked) {
        asked = performance.now();
        log({ phase: 'waiting', blocking: state.question.blocking });
        await teacher(progress, undefined, 1, 404);
      }
      if (performance.now() - asked >= (questionRun ? 1865000 : leaseRun ? 125000 : 2000)) {
        const fields = { question_id: state.question.id, answers: ['周二'] };
        await teacher('questions/' + requestId, fields, 1, 404);
        await teacher('questions/' + requestId, fields);
        answered = performance.now();
        log({ phase: 'answered', waitedMs: Math.round(answered - asked), renewals: renewals.length });
      }
    }
    const row = db.sql.prepare("SELECT started_ms,lease_until FROM workbench_jobs WHERE status='running'").get();
    if (!row) continue;
    const elapsed = Date.now() - row.started_ms;
    const cutoff = elapsed >= cutoffs[0] * 1000;
    if (elapsed - lastPrint >= 60000 || cutoff) {
      const { quota } = await teacher('status');
      assert.ok(quota.used >= lastTokens);
      lastTokens = quota.used;
      const counts = { tokens: lastTokens, commands: asked ? (await commands()).length : 0 };
      if (elapsed >= 1800000) after30 ??= counts;
      log({ phase: 'running', elapsed, leaseLeft: row.lease_until - Date.now(),
        renewals: renewals.length, ...counts, ...(cutoff && { crossedSeconds: cutoffs.shift() }) });
      lastPrint = elapsed;
    }
  }
  assert.ok(answered);
  assert.equal(cutoffs.length, 0);
  const { messages } = await teacher(thread);
  assert.equal(messages.length, 2);
  const reply = messages[1];
  assert.equal(reply.request_id, requestId);
  assert.ok(reply.content.includes('已确认周二'));
  if (https) {
    const events = reply.activity.steps;
    const answer = events.find(row => row.kind === 'answer');
    assert.equal(answer?.quote, '读书会安排在哪一天？');
    assert.equal(answer.title, '周二');
    const first = events.find(row => row.kind === 'commandExecution' && row.output?.includes('STEP=1;'));
    assert.ok(first?.command && first.exitCode === 0 && events.indexOf(first) > events.indexOf(answer));
  }
  assert.equal(reply.files.length, https ? 5 : 1);
  const path = 'files/' + reply.files.find(f => f.name === 'series.txt').id;
  await teacher(path, undefined, 1, 404);
  const lines = (await teacher(path)).trim().split(/\r?\n/).map(Number);
  assert.deepEqual(lines, Array.from({ length: steps }, (_, i) => (i + 1) ** 2));
  const calls = await commands();
  assert.equal(calls.length, steps + (https ? 4 : 0));
  if (https) {
    for (const name of ['curl0', 'python1', 'curl2', 'python3']) {
      const url = 'files/' + reply.files.find(f => f.name === name + '.txt').id;
      await teacher(url, undefined, 1, 404);
      const data = await teacher(url);
      const sha256 = createHash('sha256').update(data).digest('hex');
      assert.equal(sha256, '714d11bfcbc001f98cd8a92291a19e3f670c2236ad02771092e0eea826acd13a');
      log({ phase: 'download', name, bytes: Buffer.byteLength(data), sha256 });
    }
  }
  const { quota } = await teacher('status');
  const waits = Number(/等待调用 (\d+) 次/.exec(reply.content)[1]);
  assert.equal(quota.used, (calls.length + 2 + waits) * 150);
  assert.equal(quota.reserved, 0);
  for (const table of ['workbench_token_holds', 'workbench_questions', 'workbench_progress']) {
    assert.equal(db.sql.prepare('SELECT count(*) n FROM ' + table).get().n, 0);
  }
  assert.equal(db.sql.prepare('SELECT count(*) n FROM owners').get().n, 1);
  const { started_ms, updated_ms } = db.sql.prepare('SELECT started_ms,updated_ms FROM workbench_jobs').get();
  const times = [started_ms, ...renewals, updated_ms];
  const maxGap = Math.max(...times.slice(1).map((t, i) => t - times[i]));
  const duration = updated_ms - started_ms;
  const commandMs = calls.reduce((n, c) => n + c.elapsed, 0);
  assert.ok(maxGap < 90000);
  assert.ok(duration >= steps * 20000 && commandMs >= steps * 20000);
  if (long) {
    assert.ok(quota.used > after30.tokens && calls.length > after30.commands);
    assert.ok(renewals.some(t => t - started_ms > 1860000));
  }
  if (questionRun) assert.ok(answered - asked > 1860000);
  if (leaseRun) assert.ok(answered - asked > 120000);
  log({ phase: 'verified', fixedResponses: true, duration, monotonicMs: Math.round(performance.now() - start),
    owners: 1, renewals: renewals.length, maxGap, questionMs: Math.round(answered - asked),
    commands: calls.length, commandMs, waits, tokens: quota.used, downloadedRows: lines.length, crossUser: 404 });
} finally {
  worker.stdin.end();
  const result = await Promise.race([closed, wait(15000, null, { ref: false })]);
  if (!result) {
    worker.kill();
    await closed;
  }
  server.close();
  db.sql.close();
  const target = await realpath(dir);
  assert.equal(dirname(target), temp);
  assert.match(basename(target), /^ledu-wall-[a-z0-9]{6}$/i);
  await rm(target, { recursive: true, maxRetries: 4 });
  assert.deepEqual(result, [0, null], 'worker exit');
}
