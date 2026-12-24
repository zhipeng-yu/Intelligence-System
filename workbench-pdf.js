// Shared structural checks only. /Encrypt may describe permissions on a
// freely readable document. It does not tell us whether opening needs a password.
export function pdfIssue(head, tail) {
  const decoder = new TextDecoder();
  if (!/^[\s\0]*%PDF-\d\.\d/.test(decoder.decode(head))) {
    return '未识别到 PDF 文件头。请确认文件格式或重新导出 PDF。';
  }
  const end = decoder.decode(tail);
  // PDF whitespace includes NUL. Some exporters also append comment lines.
  const eof = end.lastIndexOf('%%EOF');
  if (eof < 0 || !end.slice(eof + 5).split(/[\r\n]/).every((line, i) =>
    /^[\s\0]*$/.test(line) || (i > 0 && /^[\s\0]*%/.test(line)))) {
    return '未识别到有效的 PDF 结束标记。请检查文件是否完整，或重新导出 PDF。';
  }
  return '';
}

export async function checkPdf(file, checkAccess) {
  const head = await file.slice(0, 32).arrayBuffer();
  const tail = await file.slice(-2048).arrayBuffer();
  const issue = pdfIssue(head, tail);
  if (issue || !checkAccess) return issue;
  if (/\/Encrypt\b/.test(new TextDecoder().decode(tail))) return checkAccess(file);
  return '';
}
