// Browser and Pages use the same small samples. This is a format check,
// not a full PDF parser. Never decode or send a whole file for preflight.
export function pdfIssue(head, tail) {
  const decoder = new TextDecoder();
  if (!/^[\s\0]*%PDF-\d\.\d/.test(decoder.decode(head))) {
    return '未识别到 PDF 文件头。请确认文件格式或重新导出 PDF。';
  }
  const end = decoder.decode(tail);
  if (/\/Encrypt\b/.test(end)) return '检测到 PDF 加密标记。请使用获授权的未加密版本。';
  // PDF whitespace includes NUL. Some exporters also append comment lines.
  const eof = end.lastIndexOf('%%EOF');
  if (eof < 0 || !end.slice(eof + 5).split(/[\r\n]/).every((line, i) =>
    /^[\s\0]*$/.test(line) || (i > 0 && /^[\s\0]*%/.test(line)))) {
    return '未识别到有效的 PDF 结束标记。请检查文件是否完整，或重新导出 PDF。';
  }
  return '';
}

export async function checkPdf(file) {
  const head = await file.slice(0, 32).arrayBuffer();
  const tail = await file.slice(-2048).arrayBuffer();
  return pdfIssue(head, tail);
}
