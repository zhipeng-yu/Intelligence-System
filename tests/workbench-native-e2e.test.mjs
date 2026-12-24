// Real Windows Codex App Server using its local environment and a loopback Responses fixture.
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import { mkdir, mkdtemp, readFile, realpath, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { basename, dirname, join } from 'node:path';
import { createInterface } from 'node:readline';
import test from 'node:test';
import { setTimeout as wait } from 'node:timers/promises';

test('native loopback resumes one chat, preserves both XLSX versions and bills only per-turn deltas',
  { skip: process.platform !== 'win32', timeout: 180000 }, async t => {
    const { SystemRoot, USERPROFILE, LOCALAPPDATA, PATH } = process.env;
    const powershell = join(SystemRoot, 'System32/WindowsPowerShell/v1.0/powershell.exe');
    const installed = spawnSync(powershell, ['-NoProfile', '-NonInteractive', '-Command',
      "if (!(Get-AppxPackage -Name OpenAI.Codex | Where-Object { $_.PackageFamilyName -eq 'OpenAI.Codex_2p2nqsd0c76g0' })) { exit 77 }"
    ], { windowsHide: true, timeout: 15000 });
    if (installed.status === 77) return t.skip('Windows Codex package is not installed');
    assert.equal(installed.status, 0, 'check the registered Windows Codex package');

    const tempRoot = await realpath(tmpdir());
    const dir = await mkdtemp(join(tempRoot, 'ledu-native-test-'));
    const events = join(dir, 'native/events');
    await mkdir(events, { recursive: true });
    const env = { SystemRoot, USERPROFILE, LOCALAPPDATA, PATH, TEMP: dir, TMP: dir,
      LEDU_PREVIEW_PORT: '0', LEDU_BENCH_EVENTS: events };
    const preview = spawn(process.execPath, [
      'preview-server.mjs', '--workbench-demo', '--native-fixture', '--exit-on-stdin-close'
    ], { cwd: import.meta.dirname, windowsHide: true, env });
    const closed = once(preview, 'close');
    t.after(async () => {
      preview.stdin.end();
      const result = await Promise.race([closed, wait(12000, null, { ref: false })]);
      if (!result) {
        preview.kill();
        await closed;
      }
      const target = await realpath(dir);
      assert.equal(dirname(target), tempRoot);
      assert.match(basename(target), /^ledu-native-test-[a-z0-9]{6}$/i);
      await rm(target, { recursive: true, force: true, maxRetries: 5 });
      assert.deepEqual(result, [0, null], 'native preview must exit cleanly');
    });
    preview.stderr.resume();
    const lines = createInterface({ input: preview.stdout });
    const [ready] = await once(lines, 'line', { signal: AbortSignal.timeout(10000) });
    const origin = /^Local acceptance page ready at (http:\/\/127\.0\.0\.1:[1-9]\d*)$/.exec(ready)?.[1];
    assert.ok(origin);
    const headers = { Origin: origin };
    async function request(path, body) {
      const response = await fetch(origin + '/api/workbench/' + path, {
        method: body ? 'POST' : 'GET', body, headers, redirect: 'error', signal: AbortSignal.timeout(5000)
      });
      assert.equal(response.status, body ? 202 : 200, path);
      return response;
    }
    async function poll(path, ready) {
      const until = Date.now() + 40000;
      do {
        const value = await (await request(path)).json();
        if (ready(value)) return value;
        await wait(200);
      } while (Date.now() < until);
      assert.fail(path + ' timed out');
    }
    const status = await poll('status', result => result.online);
    assert.equal(status.demo, true);
    assert.equal(status.quota.used, 0);
    headers['X-Workbench-User'] = status.user_id;
    let threadId;
    const versions = [];
    for (const version of [1, 2]) {
      const body = new FormData();
      const requestId = crypto.randomUUID();
      body.set('request_id', requestId);
      body.set('content', version === 1 ? '把甲乙班人数做成可编辑表格，附图。' : '沿用上一版另存第二版。');
      if (threadId) body.set('thread_id', threadId);
      const receipt = await (await request('messages', body)).json();
      threadId ??= receipt.thread_id;
      assert.equal(receipt.thread_id, threadId);
      assert.equal(receipt.request_id, requestId);
      const { thread, messages } = await poll('threads/' + threadId, data => data.thread.status !== 'processing');
      assert.equal(thread.status, 'completed');
      assert.equal(messages.length, version * 2);
      const answer = messages.at(-1);
      const calls = (await readFile(join(events, requestId + '.jsonl'), 'utf8')).trim().split('\n').map(JSON.parse);
      assert.ok(calls.some(c => c.name === 'commandExecution' && c.status === 'completed'));
      for (const call of calls) assert.deepEqual(Object.keys(call).sort(), ['elapsed', 'event', 'name', 'status']);
      assert.equal(answer.role, 'assistant');
      assert.equal(answer.request_id, requestId);
      assert.equal(answer.model, 'gpt-6.2-sol');
      assert.equal(answer.effort, 'medium');
      assert.ok(answer.content.includes('第 ' + version + ' 版'));
      assert.match(answer.content, /固定回复，未调用在线模型/);
      assert.match(answer.content, /!\[两个班的人数对比\]\(班级\.png\)/);
      assert.match(answer.content, /\[下载可编辑表格\]\(汇总\.xlsx\)/);
      assert.doesNotMatch(answer.content, /[a-z]:[\\/]|native_scope|CHECKED/i);
      const xlsx = answer.files.find(file => file.name === '汇总.xlsx');
      const png = answer.files.find(file => file.name === '班级.png');
      assert.ok(xlsx && png);
      const image = await request('files/' + png.id + '?preview=1');
      assert.equal(image.headers.get('content-disposition'), 'inline');
      assert.equal(image.headers.get('content-type'), 'image/png');
      const bytes = Buffer.from(await image.arrayBuffer());
      assert.deepEqual([bytes.readUInt32BE(16), bytes.readUInt32BE(20)], [840, 216]);
      versions.push(xlsx.id);
      assert.equal(messages[1].files.find(file => file.name === xlsx.name).id, versions[0]);
      const { quota } = await (await request('status')).json();
      assert.equal(quota.used, version * 300);
      assert.equal(quota.reserved, 0);
      assert.equal(quota.remaining, quota.limit - quota.used);
    }
    assert.notEqual(versions[0], versions[1]);
    for (const [index, id] of versions.entries()) {
      const file = await request('files/' + id);
      assert.match(file.headers.get('content-disposition'), /^attachment/);
      const check = spawnSync('python', ['-I', '-B', '-X', 'utf8', '-c', [
        'import io, sys, openpyxl',
        'sheet = openpyxl.load_workbook(io.BytesIO(sys.stdin.buffer.read())).active',
        'assert [sheet[c].value for c in ("B2", "B3", "B4")] == [18, 24, "=SUM(B2:B3)"]',
        'assert sheet["D1"].value == int(sys.argv[1])'
      ].join('\n'), String(index + 1)], { input: Buffer.from(await file.arrayBuffer()), windowsHide: true, env, timeout: 10000 });
      assert.equal(check.status, 0, 'verify downloaded workbook data, formula and version');
    }
  });
