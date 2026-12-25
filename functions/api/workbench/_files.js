import { checkPdf, pdfIssue } from '../../../workbench-pdf.js';

export const MAX_BYTES = 5000 * 1024 * 1024;
export const DIRECT_BYTES = 50 * 1024 * 1024;

// The first MIME is canonical. Browsers may report no type or a generic binary
// type, especially for files selected on mobile devices. Always check the bytes.
const types = {
  jpg: ['image/jpeg', 'image/jpg', 'image/pjpeg'],
  png: ['image/png', 'image/x-png'],
  webp: ['image/webp'],
  svg: ['image/svg+xml'],
  mp4: ['video/mp4', 'video/x-m4v'],
  mov: ['video/quicktime', 'video/mp4'],
  webm: ['video/webm', 'audio/webm'],
  m4a: ['audio/mp4', 'audio/x-m4a', 'audio/m4a'],
  mp3: ['audio/mpeg', 'audio/mp3'],
  wav: ['audio/wav', 'audio/x-wav', 'audio/wave', 'audio/vnd.wave'],
  ogg: ['audio/ogg', 'application/ogg'],
  flac: ['audio/flac', 'audio/x-flac'],
  pdf: ['application/pdf', 'application/x-pdf'],
  docx: ['application/vnd.openxmlformats-officedocument.wordprocessingml.document'],
  xlsx: ['application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'],
  pptx: ['application/vnd.openxmlformats-officedocument.presentationml.presentation'],
  zip: ['application/zip', 'application/x-zip-compressed', 'application/x-zip'],
  txt: ['text/plain'],
  md: ['text/markdown', 'text/x-markdown'],
  csv: ['text/csv', 'application/vnd.ms-excel'],
  tsv: ['text/tab-separated-values'],
  json: ['application/json'],
  html: ['text/html'],
  css: ['text/css'],
  js: ['text/javascript', 'application/javascript', 'application/x-javascript'],
  xml: ['application/xml', 'text/xml'],
  yaml: ['text/plain', 'application/yaml', 'text/yaml', 'application/x-yaml', 'text/x-yaml'],
  ts: ['text/plain', 'text/typescript', 'application/typescript', 'video/mp2t'],
  sql: ['text/plain', 'application/sql', 'text/x-sql']
};
for (const ext of ['jsx', 'tsx', 'py', 'java', 'c', 'h', 'cpp', 'hpp', 'go', 'rs']) types[ext] = types.txt;
Object.assign(types, {
  jpeg: types.jpg, htm: types.html, mjs: types.js, cjs: types.js, yml: types.yaml, markdown: types.md
});
export const EXTENSIONS = Object.freeze(Object.keys(types));

const officeMain = {
  docx: ['word/document.xml', 'wordprocessingml.document.main+xml'],
  xlsx: ['xl/workbook.xml', 'spreadsheetml.sheet.main+xml'],
  pptx: ['ppt/presentation.xml', 'presentationml.presentation.main+xml']
};
const isText = ext => types[ext][0].startsWith('text/') || ext === 'json' || ext === 'xml' || ext === 'svg';
function acceptsMime(ext, type) {
  if (!type || type === 'application/octet-stream' || types[ext].includes(type)) return true;
  if (Object.hasOwn(officeMain, ext)) return types.zip.includes(type);
  return isText(ext) && (type === 'text/plain' || /^text\/x-[a-z0-9+.-]+$/.test(type));
}

function validPart(name) {
  return name && name.length <= 255 && name === name.trim() && !name.endsWith('.') &&
    !/[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069<>:"/\\|?*]/.test(name) &&
    !/^(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³]) *(?:\.|$)/i.test(name);
}

function extension(name) {
  const i = name.lastIndexOf('.');
  return i > 0 ? name.slice(i + 1).toLowerCase() : '';
}

async function bytes(blob, start, end) {
  return new Uint8Array(await blob.slice(start, end).arrayBuffer());
}

function signature(data, expected, offset = 0) {
  return expected.every((b, i) => data[offset + i] === b);
}

function validBinary(ext, size, head, tail) {
  const view = new DataView(head.buffer, head.byteOffset, head.length);
  switch (ext) {
    case 'mp4':
    case 'mov':
    case 'm4a':
      // ISO base media files share the same file-type box.
      return size >= 24 && signature(head, [102, 116, 121, 112], 4) &&
        view.getUint32(0) >= 16 && view.getUint32(0) <= size - 8;
    case 'webm':
      return size >= 32 && signature(head, [26, 69, 223, 163]);
    case 'mp3':
      return size >= 10 && (signature(head, [73, 68, 51]) || (head[0] === 255 && (head[1] & 224) === 224));
    case 'wav':
      return size >= 44 && signature(head, [82, 73, 70, 70]) && signature(head, [87, 65, 86, 69], 8);
    case 'ogg':
      return size >= 27 && signature(head, [79, 103, 103, 83, 0]);
    case 'flac':
      return size >= 42 && signature(head, [102, 76, 97, 67]);
    case 'jpg':
    case 'jpeg':
      return size >= 5 && signature(head, [255, 216, 255]) && signature(tail, [255, 217], tail.length - 2);
    case 'png':
      return size >= 45 && signature(head, [137, 80, 78, 71, 13, 10, 26, 10, 0, 0, 0, 13, 73, 72, 68, 82]) &&
        view.getUint32(16) > 0 && view.getUint32(20) > 0 &&
        signature(tail, [0, 0, 0, 0, 73, 69, 78, 68, 174, 66, 96, 130], tail.length - 12);
    case 'webp':
      return head.length >= 20 && signature(head, [82, 73, 70, 70]) && view.getUint32(4, true) + 8 === size &&
        signature(head, [87, 69, 66, 80, 86, 80, 56], 8) && [32, 76, 88].includes(head[15]) &&
        view.getUint32(16, true) <= size - 20;
    case 'pdf': return !pdfIssue(head, tail);
    default: return false;
  }
}

// Keep the beginning and end of a compressed member, not an expanded copy of
// every PDF or image. Only Office inside a ZIP needs random access afterwards.
async function inspectStream(stream, size, ext, collect = false) {
  const text = ext && isText(ext) ? new TextDecoder('utf-8', { fatal: true }) : null;
  const head = new Uint8Array(Math.min(size, 32));
  const tail = new Uint8Array(ext && !text ? Math.min(size, 2048) : 0);
  const chunks = [];
  let seen = 0, nonblank = false;
  for await (const chunk of stream) {
    if (seen + chunk.length > size) return null;
    if (seen < head.length) head.set(chunk.subarray(0, head.length - seen), seen);
    if (tail.length && seen + chunk.length > size - tail.length) {
      const offset = seen - (size - tail.length);
      tail.set(chunk.subarray(Math.max(0, -offset)), Math.max(0, offset));
    }
    if (text) {
      const value = text.decode(chunk, { stream: true });
      if (/[\u0000-\u0008\u000b\u000e-\u001f\u007f]/.test(value)) return null;
      nonblank ||= /\S/.test(value);
    }
    if (collect) chunks.push(chunk);
    seen += chunk.length;
  }
  if (seen !== size) return null;
  if (text) {
    text.decode(); // Reject an incomplete multibyte character.
    return nonblank && !signature(head, [37, 80, 68, 70, 45]);
  }
  if (ext) return validBinary(ext, size, head, tail);
  if (collect) return new Blob(chunks);
  return !signature(head, [80, 75, 3, 4]) && !signature(head, [208, 207, 17, 224]);
}

// Standard single-disk ZIP only. Check both directory and local names before
// processing members. The server never writes archive paths to disk.
function safeExtra(extra) {
  const view = new DataView(extra.buffer, extra.byteOffset, extra.length);
  for (let i = 0; i < extra.length;) {
    const kind = view.getUint16(i, true);
    if (kind === 1 || kind === 0x7075) return false; // ZIP64 or alternate path
    i += 4 + view.getUint16(i + 2, true);
    if (i > extra.length) return false;
  }
  return true;
}

async function directory(file, budget) {
  // A ZIP comment occupies at most 65535 bytes after the end record.
  const tail = await bytes(file, -65557);
  const end = new DataView(tail.buffer);
  let i = tail.length - 22;
  while (i >= 0 && (end.getUint32(i, true) !== 0x06054b50 || i + 22 + end.getUint16(i + 20, true) !== tail.length)) i--;
  if (i < 0 || end.getUint32(i + 4, true)) return null;
  const count = end.getUint16(i + 10, true);
  const length = end.getUint32(i + 12, true);
  const offset = end.getUint32(i + 16, true);
  if (!count || count !== end.getUint16(i + 8, true) || (budget.entries -= count) < 0 ||
      length > 2 * 1024 * 1024 || offset + length !== file.size - tail.length + i) return null;

  const data = await bytes(file, offset, offset + length);
  const view = new DataView(data.buffer);
  const u16 = at => view.getUint16(at, true);
  const u32 = at => view.getUint32(at, true);
  const names = new Set();
  const entries = [];
  let pos = 0;
  for (let n = 0; n < count; n++) {
    if (u32(pos) !== 0x02014b50 || u16(pos + 34)) return null;
    const flags = u16(pos + 8), method = u16(pos + 10);
    const compressed = u32(pos + 20), size = u32(pos + 24);
    const mode = u16(pos + 40) & 0xf000;
    const raw = data.subarray(pos + 46, pos + 46 + u16(pos + 28));
    const extra = data.subarray(pos + 46 + raw.length, pos + 46 + raw.length + u16(pos + 30));
    const path = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(raw).normalize('NFC');
    const folder = path.endsWith('/');
    const key = (folder ? path.slice(0, -1) : path).toLowerCase();
    if (flags & ~0x080e || ![0, 8].includes(method) || (!method && size !== compressed) ||
        (mode && mode !== (folder ? 0x4000 : 0x8000)) || (folder && size) || !safeExtra(extra) ||
        key.length > 512 || !key.split('/').every(validPart) || names.has(key) ||
        (budget.bytes -= size) < 0) return null;
    names.add(key);
    entries.push({ key, folder, raw, flags, method, size, compressed, crc: u32(pos + 16), start: u32(pos + 42) });
    pos += 46 + raw.length + extra.length + u16(pos + 32);
  }
  if (pos !== length) return null;
  entries.sort((a, b) => a.start - b.start);
  if (entries[0].start !== 0) return null;
  for (const [n, entry] of entries.entries()) entry.end = entries[n + 1]?.start ?? offset;
  return entries;
}

async function member(file, entry) {
  const { start, end, raw, flags, method, compressed, size, crc } = entry;
  const local = new DataView((await bytes(file, start, start + 30)).buffer);
  if (local.getUint32(0, true) !== 0x04034b50 || flags !== local.getUint16(6, true) ||
      method !== local.getUint16(8, true) || raw.length !== local.getUint16(26, true)) return null;
  const body = start + 30 + raw.length + local.getUint16(28, true);
  const fields = await bytes(file, start + 30, body);
  if (!signature(fields, raw) || !safeExtra(fields.subarray(raw.length))) return null;
  const after = body + compressed;
  if (flags & 8) {
    if (![12, 16].includes(end - after)) return null;
    const descriptor = new DataView((await bytes(file, after, end)).buffer);
    const p = end - after - 12;
    if ((p && descriptor.getUint32(0, true) !== 0x08074b50) || descriptor.getUint32(p, true) !== crc ||
        descriptor.getUint32(p + 4, true) !== compressed || descriptor.getUint32(p + 8, true) !== size) return null;
  } else if (after !== end || local.getUint32(14, true) !== crc ||
             local.getUint32(18, true) !== compressed || local.getUint32(22, true) !== size) return null;
  return file.slice(body, after);
}

// OPC supports a type declared for every XML part without an Override.
// The official spreadsheet runtime uses this for xl/workbook.xml.
function hasMainType(xml, [path, subtype]) {
  xml = xml.replace(/<!--[\s\S]*?-->/g, '');
  if (/<!/.test(xml)) return false;
  const type = 'application/vnd.openxmlformats-officedocument.' + subtype;
  let fallback, override;
  for (const [tag, kind] of xml.matchAll(/<(default|override)\s[^<>]*>/g)) {
    const attr = name => tag.match(new RegExp('\\s' + name + '\\s*=\\s*(["\\x27])([^"\\x27]*)\\1'))?.[2];
    if (kind === 'default' && attr('extension') === 'xml') {
      if (fallback !== undefined) return false;
      fallback = attr('contenttype') || '';
    }
    if (kind === 'override' && attr('partname') === '/' + path) {
      if (override !== undefined) return false;
      override = attr('contenttype') || '';
    }
  }
  return (override ?? fallback) === type;
}

async function validArchive(file, ext, budget) {
  const entries = await directory(file, budget);
  if (!entries) return false;
  const office = ext !== 'zip';
  const main = officeMain[ext];
  let manifest = false, document = false, hasFiles = false;
  for (const entry of entries) {
    const { key, folder, method, size } = entry;
    const innerExt = extension(key.split('/').pop());
    if (!folder && !office && (!EXTENSIONS.includes(innerExt) || innerExt === 'zip' ||
        (Object.hasOwn(officeMain, innerExt) && size > DIRECT_BYTES))) return false;
    if (office && !folder && /(?:^|\/)(?:activex|embeddings|macrosheets|vba[^/]*)(?:\/|$)|\.(?:exe|dll|js|vbs|ps1|bat|cmd|zip)$/i.test(key)) return false;
    const content = await member(file, entry);
    if (!content) return false;
    const isManifest = office && key === '[content_types].xml';
    if (isManifest && size > 1024 * 1024) return false;
    const nestedOffice = !office && !folder && Object.hasOwn(officeMain, innerExt);
    const leafType = office || folder || nestedOffice ? null : innerExt;
    const stream = method ? content.stream().pipeThrough(new DecompressionStream('deflate-raw')) : content.stream();
    const data = await inspectStream(stream, size, leafType, isManifest || nestedOffice);
    if (!data) return false;
    if (folder) continue;
    hasFiles = true;
    if (nestedOffice) {
      if (!await validArchive(data, innerExt, budget)) return false;
    } else if (isManifest) {
      const xml = (await data.text()).toLowerCase();
      if (/macroenabled|vbaproject|activex|oleobject/.test(xml)) return false;
      manifest = hasMainType(xml, main);
    } else if (office && key === main[0] && size) document = true;
  }
  return office ? manifest && document : hasFiles;
}

export function metadata({ name, mime = '', size }) {
  if (typeof name !== 'string' || typeof mime !== 'string' || !Number.isSafeInteger(size) || size < 1) {
    return { error: '请选择非空文件。', status: 400 };
  }
  if (size > MAX_BYTES) return { error: '单个文件不能超过 5000 MiB。', status: 413 };
  name = name.normalize('NFC');
  if (!validPart(name)) return { error: '文件名无效，请重命名后重试。', status: 400 };
  const ext = extension(name);
  if (!EXTENSIONS.includes(ext)) return { error: '暂不支持该文件格式。', status: 400 };
  if (!acceptsMime(ext, mime.split(';')[0].trim().toLowerCase())) {
    return { error: '文件类型与扩展名不符。', status: 400 };
  }
  return { name, mime: types[ext][0], size };
}

// Each text part is validated before it reaches R2. Persist at most the three
// bytes of a UTF-8 sequence that straddles a boundary, never a decoded excerpt.
export function textPart(name, data, previous, last) {
  if (!isText(extension(name))) return null;
  const invalid = '请使用 UTF-8 纯文本文件。';
  if (!previous && signature(data, [37, 80, 68, 70, 45])) return { error: invalid };
  let end = data.length;
  if (!last) {
    let start = end - 1;
    while (start > end - 4 && (data[start] & 192) === 128) start--;
    const lead = data[start];
    const width = lead >= 240 ? 4 : lead >= 224 ? 3 : lead >= 192 ? 2 : 1;
    if (start + width > end) end = start;
  }
  let filled = previous?.filled || false;
  try {
    const decoder = new TextDecoder('utf-8', { fatal: true });
    if (previous?.tail.length) decoder.decode(Uint8Array.from(previous.tail), { stream: true });
    for (let i = 0; i < end; i += 65536) {
      const value = decoder.decode(data.subarray(i, Math.min(i + 65536, end)), { stream: true });
      if (/[\u0000-\u0008\u000b\u000e-\u001f\u007f]/.test(value)) return { error: invalid };
      filled ||= /\S/.test(value);
    }
    decoder.decode();
  } catch { return { error: invalid }; }
  return last && !filled ? { error: invalid } : { filled, tail: Array.from(data.subarray(end)) };
}

export async function validateFile(file) {
  if (typeof File === 'undefined' || !(file instanceof File)) return { error: '请选择非空文件。', status: 400 };
  const info = metadata({ name: file.name, mime: file.type, size: file.size });
  if (info.error) return info;
  return validateContent(info, file);
}

export async function validateContent(info, file, checkedText = false) {
  const ext = extension(info.name);
  try {
    if (ext === 'pdf') {
      const issue = await checkPdf(file);
      return issue ? { error: issue, status: 400 } : info;
    }
    let valid;
    if (ext === 'zip' || Object.hasOwn(officeMain, ext)) {
      valid = await validArchive(file, ext, { entries: 1024, bytes: 100 * 1024 * 1024 });
    } else if (isText(ext)) {
      valid = checkedText || await inspectStream(file.stream(), file.size, ext);
    } else {
      valid = validBinary(ext, file.size, await bytes(file, 0, 32), await bytes(file, -2048));
    }
    if (valid) return info;
  } catch (error) {
    if (error instanceof Response) throw error;
    if (ext === 'pdf') return { error: '暂时无法读取 PDF，请稍后重试。', status: 503 };
    // Invalid encoding, truncated records and deflate errors are bad uploads.
  }
  const error = ext === 'zip' || Object.hasOwn(officeMain, ext)
    ? '压缩包或办公文档无效，请检查文件格式、大小、嵌套、加密或宏。'
    : isText(ext) ? '请使用 UTF-8 纯文本文件。' : '文件内容与格式不符，或文件已损坏、加密。';
  return { error, status: 400 };
}
