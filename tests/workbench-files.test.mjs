import assert from 'node:assert/strict';
import test from 'node:test';
import { crc32, deflateRawSync } from 'node:zlib';
import { EXTENSIONS, MAX_BYTES, metadata, textPart, validateFile } from '../functions/api/workbench/_files.js';
import { checkPdf } from '../workbench-pdf.js';

const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLbtAAAAABJRU5ErkJggg==', 'base64');
const webp = Buffer.from('UklGRiQAAABXRUJQVlA4IBgAAAAwAQCdASoBAAEAAUAmJaQAA3AA/vz0AAA=', 'base64');
const pdf = '%PDF-1.7\n% test\n%%EOF\n';
const check = (name, bytes, type = '') => validateFile(new File([bytes], name, { type }));

// Build in-memory ZIP fixtures, including data descriptors and malformed
// metadata, without writing any files or invoking an external archiver.
function zip(entries) {
  let offset = 0;
  const local = [], directory = [];
  for (const [path, data, overrides = {}] of entries) {
    const name = Buffer.from(path), plain = Buffer.from(data);
    const packed = overrides.store ? plain : deflateRawSync(plain);
    const flags = 0x800 | (overrides.flags || 0);
    const descriptor = Buffer.alloc(16);
    descriptor.writeUInt32LE(0x08074b50);
    descriptor.writeUInt32LE(crc32(plain), 4);
    descriptor.writeUInt32LE(packed.length, 8);
    descriptor.writeUInt32LE(overrides.size ?? plain.length, 12);
    const record = Buffer.alloc(30);
    record.writeUInt32LE(0x04034b50);
    record.writeUInt16LE(20, 4);
    record.writeUInt16LE(flags, 6);
    record.writeUInt16LE(overrides.store ? 0 : 8, 8);
    if (!(flags & 8)) descriptor.copy(record, 14, 4);
    record.writeUInt16LE(name.length, 26);
    const header = Buffer.alloc(46);
    header.writeUInt32LE(0x02014b50);
    header.writeUInt16LE(0x0314, 4);
    record.copy(header, 6, 4);
    descriptor.copy(header, 16, 4);
    header.writeUInt16LE(overrides.mode || 0, 40);
    header.writeUInt32LE(offset, 42);
    local.push(record, name, packed);
    if (flags & 8) local.push(descriptor);
    directory.push(header, name);
    offset += 30 + name.length + packed.length + (flags & 8 ? 16 : 0);
  }
  const central = Buffer.concat(directory), end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50);
  end.writeUInt16LE(entries.length, 8);
  end.writeUInt16LE(entries.length, 10);
  end.writeUInt32LE(central.length, 12);
  end.writeUInt32LE(offset, 16);
  return Buffer.concat([...local, central, end]);
}

test('PDF samples allow ordinary exporter padding and diagnose the failing marker', async () => {
  const padded = '\ufeff \r\n' + pdf + '\x00\r\n% exported\n';
  assert.equal((await check('讲义.PDF', padded)).mime, 'application/pdf');
  for (const [body, reason] of [
    ['html\n%%EOF', /文件头/], ['%PDF-1.7\ntrailer', /结束标记/],
    [pdf + 'not PDF data', /结束标记/], ['%PDF-1.7\ntrailer <</Encrypt 7 0 R>>', /结束标记/]
  ]) {
    const issue = await check('讲义.pdf', body);
    assert.equal(issue.status, 400);
    assert.match(issue.error, reason);
  }
  assert.equal((await check('讲义.pdf', '%PDF-1.7\n/EncryptMetadata false\n%%EOF')).mime, 'application/pdf');
});

test('the encryption entry requests a reader check, not an automatic rejection', async () => {
  const sample = '%PDF-1.7\ntrailer <</Encrypt 7 0 R>>\nstartxref\n9\n%%EOF\n';
  const file = new File([sample], '示例.pdf');
  let opens = 0;
  const canRead = async f => { opens++; assert.equal(f, file); return ''; };
  assert.equal(await checkPdf(file, canRead), '');
  assert.equal(await checkPdf(file, async () => '需要打开密码'), '需要打开密码');
  assert.equal(await checkPdf(new File([pdf], '普通.pdf'), canRead), '');
  assert.equal(opens, 1);
  assert.equal((await validateFile(file)).mime, 'application/pdf');
  assert.equal((await check('资料.zip', zip([['示例.pdf', sample]]))).mime, 'application/zip');
});

test('workbench names, declared MIME and actual bytes are independently checked', async () => {
  assert.deepEqual(await check('练习题.PNG', png, 'image/png'), { name: '练习题.PNG', size: png.length, mime: 'image/png' });
  assert.equal((await check('练习题.pdf', pdf, 'application/octet-stream')).mime, 'application/pdf');
  assert.equal((await check('照片.jpeg', Uint8Array.of(255, 216, 255, 224, 255, 217), 'image/jpeg')).mime, 'image/jpeg');
  assert.equal((await check('照片.webp', webp, 'image/webp')).mime, 'image/webp');
  for (const name of ['../x.png', 'dir\\x.png', 'test.png:bad.png', 'test\u202egnp.png',
    'AUX.png', 'COM1.png', '.png', 'x.png ', 'a'.repeat(252) + '.png', 'x.exe', 'x.docm']) {
    assert.equal((await check(name, png)).status, 400, name);
  }
  assert.equal((await validateFile('x')).status, 400);
  assert.equal((await check('题目.txt', '')).status, 400);
  const oversized = new File(['x'], '大文件.txt');
  Object.defineProperty(oversized, 'size', { value: MAX_BYTES + 1 });
  assert.equal((await validateFile(oversized)).status, 413);
  for (const args of [
    ['x.png', png, 'application/pdf'], ['x.pdf', png, 'application/pdf'], ['x.png', png.subarray(0, -1)],
    ['x.jpg', png], ['x.webp', png], ['x.pdf', '%PDF-1.7'], ['x.pdf', '%PDF-1.7\n/Encrypt 1 0 R'],
    ['x.png', pdf], ['x.txt', pdf], ['x.md', png], ['x.json', '{}', 'image/jpeg']
  ]) assert.equal((await check(...args)).status, 400, args[0]);
});

test('media headers are recognized on direct files and inside ZIP', async () => {
  for (const [ext, prefix, mime] of [
    ['mp4','0000001866747970','video/mp4'], ['mov','0000001466747970','video/quicktime'],
    ['m4a','0000002066747970','audio/mp4'], ['webm','1a45dfa3','video/webm'],
    ['mp3','494433','audio/mpeg'], ['wav','524946463800000057415645','audio/wav'],
    ['ogg','4f67675300','audio/ogg'], ['flac','664c6143','audio/flac']
  ]) {
    const header = Buffer.alloc(64);
    header.write(prefix, 'hex');
    const name = '样例.' + ext;
    assert.equal((await check(name, header)).mime, mime);
    assert.equal((await check(name, png)).status, 400);
    assert.equal((await check(name, header.subarray(0, 4))).status, 400);
    assert.equal((await check('media.zip', zip([[name, header]]))).mime, 'application/zip');
    assert.equal((await check('media.zip', zip([[name, png]]))).status, 400);
  }
});

test('workbench allows 5000 MiB and validates UTF-8 across every possible multi-byte split', () => {
  assert.equal(MAX_BYTES, 5242880000);
  for (const size of [MAX_BYTES, 50 * 1024 * 1024 + 1]) {
    assert.equal(metadata({ name: '资料.pdf', size }).size, size);
  }
  for (const size of [0, -1, false, null, 1.5, MAX_BYTES + 1]) assert.ok(metadata({ name: '文档.txt', size }).error);
  for (const c of ['ñ','中','🍎']) {
    const bytes = Buffer.from(c);
    for (let n = 1; n < bytes.length; n++) {
      const state = textPart('课件.txt', Buffer.concat([Buffer.alloc(8,32),bytes.subarray(0,n)]), null, false);
      assert.equal(state.filled, false);
      assert.ok(textPart('课件.txt', bytes.subarray(n), state, true).filled);
      assert.ok(textPart('课件.txt', Buffer.from('y'), state, true).error);
      assert.ok(textPart('课件.txt', bytes.subarray(0,n), null, true).error);
    }
  }
  for (const data of ['%PDF-1.7', '   ', '输入\0']) assert.ok(textPart('x.txt', Buffer.from(data), null, true).error);
});

test('text attachments accept UTF-8 with or without a known type and reject invalid text', async () => {
  for (const [ext, type] of [['md', 'text/markdown'], ['csv', 'application/vnd.ms-excel'], ['html', 'text/html'],
    ['json', 'application/json'], ['py', 'text/x-python'], ['js', 'application/javascript'], ['css', ''], ['tsx', '']]) {
    assert.ok(EXTENSIONS.includes(ext));
    assert.equal((await check('课件.' + ext, '{"标题":"课件"}', type)).name, '课件.' + ext);
  }
  assert.equal((await check('课件.txt', 'a'.repeat(100000) + '\0')).status, 400);
  assert.equal((await check('课件.md', Uint8Array.of(0x62, 0xC1, 0x80))).status, 400);
  assert.equal((await check('空白课件.md', '\uFEFF \r\n')).status, 400);
});

test('ZIP accepts stored and compressed materials but rejects unsafe paths and disguised files', async () => {
  const material = zip([['习题/', ''], ['习题/讲义.pdf', pdf, { store: true }], ['习题/照片.png', png, { flags: 8 }]]);
  assert.equal((await check('材料.zip', material, 'application/x-zip-compressed')).mime, 'application/zip');
  const longPdf = '%PDF-1.7\n' + ' '.repeat(65530) + '\n%%EOF\n';
  assert.equal((await check('讲义.zip', zip([['材料.pdf', longPdf]]))).mime, 'application/zip');
  for (const path of ['../notes.txt', '/notes.txt', 'E:/notes.txt', 'x/../notes.txt', 'a\\notes.txt',
    'a//x.txt', 'doc.exe', 'doc.xlsm', 'nul.txt', 'a.txt:b.txt', 'a.cmd']) {
    assert.equal((await check('压缩包.zip', zip([[path, '1']]))).status, 400, path);
  }
  const mismatched = Buffer.from(material);
  mismatched[30] = 46; // Local path disagrees with the central entry.
  for (const bad of [
    mismatched, material.subarray(0, -5), zip([['A.txt', '1'], ['a.TXT', '2']]),
    zip([['x.txt', material]]), zip([['x.zip', material]]), zip([['x.png', 'text']]),
    zip([['x.txt', 'a', { flags: 1 }]]), zip([['x.txt', 'a', { mode: 0xa1ff }]]),
    zip([['x.txt', 'a'.repeat(8000), { size: 10 }]]), zip([['x.txt', 'a', { size: 105 * 1024 * 1024 }]]),
    zip(Array.from({ length: 1025 }, (_, i) => [i + '.txt', 'a', { store: true }]))
  ]) assert.equal((await check('压缩包.zip', bad)).status, 400);
});

test('Office containers match the declared document type and reject macros, active content and embeddings', async () => {
  for (const [ext, path, type] of [
    ['docx', 'word/document.xml', 'wordprocessingml.document.main+xml'],
    ['xlsx', 'xl/workbook.xml', 'spreadsheetml.sheet.main+xml'],
    ['pptx', 'ppt/presentation.xml', 'presentationml.presentation.main+xml']
  ]) {
    const xml = '<Types><Override PartName="/' + path + '" ContentType="application/vnd.openxmlformats-officedocument.' + type + '"/></Types>';
    const parts = [['[Content_Types].xml', xml], [path, '<test/>']];
    const data = zip(parts);
    // Native Office exporters can use the OPC default XML type for the main part.
    const defaults = xml.replace('Override PartName="/' + path + '"', 'Default Extension="xml"');
    const withDefaults = extra => zip([['[Content_Types].xml', defaults.replace('</Types>', extra + '</Types>')],
      parts[1], ['ppt/embeddings/', '']]);
    assert.equal((await check('原生.' + ext, withDefaults(''))).name, '原生.' + ext);
    for (const conflict of ['<Override PartName="/' + path + '" ContentType="application/xml"/>',
      '<Default Extension="xml" ContentType="application/xml"/>', '<!--macroEnabled-->']) {
      assert.equal((await check('冲突.' + ext, withDefaults(conflict))).status, 400);
    }
    assert.equal((await check('错误.' + ext, zip([['[Content_Types].xml',
      defaults.replace('Extension="xml"', 'Extension="rels"')], parts[1]]))).status, 400);
    assert.equal((await check('文档.' + ext, data)).name, '文档.' + ext);
    assert.equal((await check('文件.zip', zip([['文档.' + ext, data]]))).mime, 'application/zip');
    assert.equal((await check(ext === 'docx' ? '改名.xlsx' : '改名.docx', data)).status, 400);
    assert.equal((await check('缺少正文.' + ext, zip(parts.slice(0, 1)))).status, 400);
    for (const unsafe of ['xl/vbaProject.bin', 'word/activeX/activeX1.bin', 'ppt/embeddings/book.xlsx', 'xl/macrosheets/m.xml']) {
      assert.equal((await check('文档.' + ext, zip([...parts, [unsafe, 'unsafe']]))).status, 400);
    }
    assert.equal((await check('文档.' + ext, zip([...parts, ['media/伪装.png', data]]))).status, 400);
    assert.equal((await check('文档.' + ext, zip([['[Content_Types].xml', xml + 'macroEnabled'], parts[1]]))).status, 400);
  }
});
