import { json } from '../../_shared.js';
import { missing, statement, one, readBody } from './_store.js';

// Resolve ownership and the immutable version in the same statement. No model
// turn is created and no earlier message is repointed to a different object.
export async function version(db, user, id, request) {
  if (request.method === 'POST') {
    await readBody(request, false);
    const saved = await statement(db, `INSERT INTO workbench_file_heads(thread_id,name,file_id)
      SELECT j.thread_id,f.name,f.id FROM workbench_files f JOIN workbench_jobs j ON j.id=f.job_id
      WHERE f.id=?1 AND j.user_id=?2
      ON CONFLICT(thread_id,name) DO UPDATE SET file_id=excluded.file_id`, id,user).run();
    return saved.meta.changes ? json({ current_id:id }) : missing();
  }
  if (request.method !== 'GET') return missing();
  const row = await one(db, `SELECT COALESCE(h.file_id,(
      SELECT v.id FROM workbench_jobs k JOIN workbench_files v ON v.job_id=k.id
      WHERE k.thread_id=j.thread_id AND v.name=f.name ORDER BY v.rowid DESC LIMIT 1
    )) AS current_id FROM workbench_files f JOIN workbench_jobs j ON j.id=f.job_id
    LEFT JOIN workbench_file_heads h ON h.thread_id=j.thread_id AND h.name=f.name
    WHERE f.id=?1 AND j.user_id=?2`,id,user);
  return row ? json(row) : missing();
}

// Rank before paging so the same file cannot reappear on a later page.
export async function currentFiles(db, user, thread, project, before) {
  return statement(db, `WITH ranked AS (
    SELECT f.rowid AS pos,f.id,f.name,f.mime,f.size,f.role,t.id AS thread_id,t.title,j.updated_ms,
      row_number() OVER (PARTITION BY t.id,f.name ORDER BY (h.file_id=f.id) DESC,f.rowid DESC) AS rank
    FROM workbench_threads t JOIN workbench_jobs j ON j.thread_id=t.id
    JOIN workbench_files f ON f.job_id=j.id LEFT JOIN workbench_file_heads h ON h.thread_id=t.id AND h.name=f.name
    WHERE t.user_id=?1 AND t.${thread ? 'id' : 'project_id'}=?2
  ) SELECT * FROM ranked WHERE rank=1 AND pos<?3 ORDER BY pos DESC LIMIT 51`,
    user,thread || project,before).all();
}
