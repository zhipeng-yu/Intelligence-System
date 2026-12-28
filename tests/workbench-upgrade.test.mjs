import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import test from 'node:test';
import { fixture } from './network-fixture.mjs';

test('upgrade from 0027 preserves history, versions and usage while moving grants to Plus and Pro',async t=>{
  const {db:{sql}}=await fixture(t,false,false);
  const folder=new URL('../migrations/',import.meta.url);
  const files=readdirSync(folder).filter(name=>name>='0011' && name.endsWith('.sql')).sort();
  const apply=file=>sql.exec(readFileSync(new URL(file,folder),'utf8'));
  for(const file of files.filter(f=>f<'0028')) apply(file);
  sql.exec(`
    INSERT INTO workbench_service(singleton,ready,demo,seen_ms,parallel) VALUES(1,1,0,unixepoch()*1000,8);
    INSERT INTO workbench_token_limits(user_id,weekly_tokens) VALUES('u0',35000000),('u1',100000000);
    INSERT INTO workbench_threads(id,user_id,title) VALUES('a','u0','数学'),('b','u1','数学');
    INSERT INTO workbench_jobs(id,user_id,thread_id,request_id,content,reply,created_ms,updated_ms,status,point_rate)
      VALUES('job1','u0','a','msg1','第一版','旧回复',100,101,'completed',100),
            ('job2','u0','a','msg2','第二版','新回复',110,111,'completed',100),
            ('job3','u1','b','msg3','另一账号','会话',120,121,'completed',100);
    INSERT INTO workbench_cleanup(object_key,due_ms,staging) VALUES
      ('o1',unixepoch()*1000+60000,1),('o2',unixepoch()*1000+60000,1),('o3',unixepoch()*1000+60000,1);
    INSERT INTO workbench_files(rowid,id,job_id,role,name,mime,size,object_key) VALUES
      (4,'f1','job1','assistant','图表.xlsx','application/octet-stream',121,'o1'),
      (19,'f2','job2','assistant','图表.xlsx','application/octet-stream',152,'o2'),
      (32,'f3','job3','user','图表.xlsx','application/octet-stream',123,'o3');
    INSERT INTO workbench_token_weeks(user_id,week,used,point_units) VALUES('u0',2,152,15200);
  `);
  const snapshot=()=>[
    'SELECT rowid,* FROM workbench_files ORDER BY rowid',
    'SELECT id,user_id,title FROM workbench_threads ORDER BY id',
    'SELECT seq,id,user_id,thread_id,content,reply,status,point_rate FROM workbench_jobs ORDER BY seq',
    'SELECT user_id,week,used,images,incomplete,point_units FROM workbench_token_weeks ORDER BY rowid',
    ...['workbench_cleanup','workbench_token_holds','users']
      .map(table=>'SELECT * FROM '+table+' ORDER BY rowid')
  ].map(q=>sql.prepare(q).all());
  const before=snapshot();
  sql.exec('BEGIN');
  for(const file of files.filter(f=>f>='0028')) apply(file);
  sql.exec('COMMIT');
  assert.deepEqual(snapshot(),before);
  assert.equal(sql.prepare('SELECT ultra FROM workbench_token_weeks').get().ultra,0);
  assert.deepEqual(sql.prepare('SELECT weekly_tokens FROM workbench_token_limits ORDER BY user_id').all()
    .map(r => r.weekly_tokens), [40000000,200000000]);
  assert.deepEqual(sql.prepare('PRAGMA foreign_key_check').all(),[]);
  assert.equal(sql.prepare('PRAGMA integrity_check').get().integrity_check,'ok');
  assert.equal(sql.prepare("SELECT read_seq FROM workbench_threads WHERE id='a'").get().read_seq,2);
  sql.exec("DELETE FROM workbench_files WHERE id='f1'");
  assert.equal(sql.prepare("SELECT object_key FROM workbench_cleanup").get().object_key,'o1');
  assert.equal(sql.prepare('SELECT count(*) n FROM workbench_files').get().n,2);
});
