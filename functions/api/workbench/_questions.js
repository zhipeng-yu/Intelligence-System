import { json } from '../../_shared.js';
import { bad, missing, one, readBody, statement, uuid, validText } from './_store.js';

export const missingQuestionsTable = error => /no such table:\s*(?:main\.)?workbench_questions\b/i.test(String(error));
const text = (s, max) => validText(s, max) && s.trim().length > 0;
const option = o => text(o, 500) || (o && text(o.label, 500) && validText(o.description, 1000)
  && Object.keys(o).length === 2);
const question = q => q && text(q.title, 1000) && Array.isArray(q.options)
  && q.options.length <= 10 && q.options.every(option) && Object.keys(q).length === (q.form === true ? 3 : 2);
const conflict = () => bad('问题已关闭或内容已变更。', 409);

export const validAnswerReceipt = row => uuid(row?.question_id)
  && Number.isSafeInteger(row.sent_at) && row.sent_at > 0;

export function recordAnswers(db, id, hash, now, current, receipts) {
  return statement(db, `INSERT OR IGNORE INTO workbench_answer_receipts(job_id,question_id,sent_at,questions,answers)
    SELECT q.job_id,q.question_id,json_extract(a.value,'$.sent_at'),q.questions,q.answers
    FROM workbench_questions q JOIN json_each(?4) a ON q.question_id=json_extract(a.value,'$.question_id')
    WHERE q.job_id=?1 AND q.answers IS NOT NULL AND EXISTS(SELECT 1 FROM workbench_jobs WHERE ${current})`,
    id, hash, now, JSON.stringify(receipts));
}

export async function workerQuestion(db, body, [id, hash], current) {
  const { question_id, questions, blocking, sent_at } = body;
  if (Object.keys(body).length !== 5 + Number(sent_at !== undefined) || !uuid(question_id) || typeof blocking !== 'boolean'
      || !Array.isArray(questions) || questions.length > 10 || !questions.every(question)
      || (sent_at !== undefined && (questions.length || !validAnswerReceipt(body)))) {
    return bad('追问内容无效。');
  }
  // Canonical field order makes equivalent retries match across JSON clients.
  const encoded = questions.length ? JSON.stringify(questions, ['title', 'options', 'label', 'description', 'form']) : null;
  // Check the lease on every poll. Do not rewrite the question or extend the
  // lease while waiting for the teacher. An explicit close erases both bodies.
  const args = () => [id, hash, Date.now(), question_id, encoded, Number(blocking)];
  try {
    if (encoded) {
      const existing = await one(db, `SELECT questions=?5 AND blocking=?6 AS matches,answers
        FROM workbench_questions WHERE job_id=(SELECT id FROM workbench_jobs WHERE ${current})
        AND question_id=?4`, ...args());
      if (existing) return existing.matches
        ? json({ ok: true, answers: JSON.parse(existing.answers) }) : conflict();
    }
    // If publication raced another worker retry, keep exactly the first
    // prompt and answer. Closed IDs stay closed for the rest of this lease.
    const write = statement(db, `INSERT INTO workbench_questions(job_id,question_id,questions,blocking)
      SELECT id,?4,?5,?6 FROM workbench_jobs WHERE ${current}
      ON CONFLICT(job_id,question_id) DO UPDATE SET questions=excluded.questions,
        answers=CASE WHEN excluded.questions IS NULL THEN NULL ELSE answers END
      WHERE excluded.questions IS NULL OR (questions=excluded.questions AND blocking=excluded.blocking)
      RETURNING answers`, ...args());
    if (sent_at !== undefined) {
      const [_, closed] = await db.batch([recordAnswers(db, id, hash, Date.now(), current, [body]), write]);
      return closed.meta.changes ? json({ ok: true, answers: null }) : conflict();
    }
    const row = await write.first();
    return row ? json({ ok: true, answers: JSON.parse(row.answers) }) : conflict();
  } catch (error) {
    if (missingQuestionsTable(error)) return bad('当前版本暂不支持追问。', 503);
    throw error;
  }
}

export async function teacherAnswer(db, userId, requestId, request) {
  const body = await readBody(request, false, 60000 + 1024);
  const { question_id, answers } = body;
  if (Object.keys(body).length !== 2 || !uuid(question_id) || !Array.isArray(answers)
      || !answers.length || answers.length > 10 || !answers.every(a => text(a, 1000))) {
    return bad('请为每个问题填写 1 到 1000 个字的回答。');
  }
  const encoded = JSON.stringify(answers);
  const match = `job_id=(SELECT id FROM workbench_jobs WHERE user_id=?1 AND request_id=?2
    AND status='running' AND lease_until>?3) AND question_id=?4 AND questions IS NOT NULL`;
  const keys = () => [userId, requestId, Date.now(), question_id];
  try {
    const saved = await one(db, `UPDATE workbench_questions SET answers=?5 WHERE ${match}
      AND answers IS NULL AND json_array_length(questions)=?6 RETURNING question_id`, ...keys(), encoded, answers.length);
    if (!saved) {
      const row = await one(db, `SELECT json_array_length(questions) AS n,answers=?5 AS matches
        FROM workbench_questions WHERE ${match}`, ...keys(), encoded);
      if (!row) return missing();
      if (row.n !== answers.length) return bad('回答数量与问题不一致。');
      if (!row.matches) return bad('这组问题已回答。', 409);
    }
    return json({ ok: true });
  } catch (error) {
    if (missingQuestionsTable(error)) return missing();
    throw error;
  }
}
