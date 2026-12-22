// Large local demo files live in unique temporary files. No production R2 or
// user filenames are involved. The preview never buffers a multipart object.
import { createReadStream, mkdtempSync, rmdirSync, unlinkSync } from 'node:fs';
import { open, stat } from 'node:fs/promises';
import { Readable } from 'node:stream';
import { join } from 'node:path';
import { tmpdir } from 'node:os';

export function previewBucket(memory) {
  const uploads = new Map(), completed = new Map();
  let folder;
  function release(item) {
    if (!item) return;
    try { unlinkSync(item.path); } catch (err) { if (err.code !== 'ENOENT') throw err; }
  }
  process.once('exit', () => {
    for (const item of [...uploads.values(), ...completed.values()]) {
      try { release(item); } catch { /* a file may still be open when exiting */ }
    }
    if (folder) try { rmdirSync(folder); } catch { /* leave unexpected files alone */ }
  });
  return {
    ...memory,
    async createMultipartUpload(key) {
      folder ??= mkdtempSync(join(tmpdir(), 'ledu-demo-'));
      const uploadId = crypto.randomUUID();
      const path = join(folder, uploadId);
      await (await open(path, 'wx', 0o600)).close();
      uploads.set(uploadId, { key, path, size: 0, parts: [] });
      return this.resumeMultipartUpload(key, uploadId);
    },
    resumeMultipartUpload(key, uploadId) {
      const item = uploads.get(uploadId);
      const active = () => {
        if (!item || item.key !== key || !uploads.has(uploadId)) throw new Error('Unknown test upload');
      };
      return {
        uploadId,
        async uploadPart(number, bytes) {
          active();
          const previous = item.parts[number - 1];
          if (!previous && item.parts.length !== number - 1) throw new Error('Invalid part number');
          const offset = previous?.offset ?? item.size;
          const file = await open(item.path, 'r+');
          try {
            let written = 0;
            while (written < bytes.byteLength) {
              const chunk = await file.write(bytes, written, bytes.byteLength - written, offset + written);
              if (!chunk.bytesWritten) throw new Error('Failed to save part');
              written += chunk.bytesWritten;
            }
          } finally { await file.close(); }
          const etag = crypto.randomUUID();
          item.parts[number - 1] = { etag, offset };
          item.size = Math.max(item.size, offset + bytes.byteLength);
          return { partNumber: number, etag };
        },
        async complete(parts) {
          active();
          if (!parts.length || item.parts.length !== parts.length ||
            parts.some((p, i) => p.partNumber !== i + 1 || item.parts[i].etag !== p.etag)) throw new Error('Invalid parts');
          completed.set(key, item);
          uploads.delete(uploadId);
          return { key, size: item.size };
        },
        async abort() {
          if (item?.key === key && uploads.has(uploadId)) {
            release(item);
            uploads.delete(uploadId);
          }
        }
      };
    },
    async get(key, options) {
      const item = completed.get(key);
      if (!item) return memory.get(key, options);
      // Large offsets must not be narrowed to 32 bits by the Blob adapter.
      const { size } = await stat(item.path);
      const { offset = 0, length = size } = options?.range || {};
      const raw = createReadStream(item.path, { start: offset, end: Math.min(size, offset + length) - 1 });
      const body = Readable.toWeb(raw, { strategy: { highWaterMark: 2 } });
      return { size, body, arrayBuffer: () => new Response(body).arrayBuffer() };
    },
    async delete(keys) {
      for (const key of [keys].flat()) {
        release(completed.get(key));
        completed.delete(key);
      }
      await memory.delete(keys);
    }
  };
}
