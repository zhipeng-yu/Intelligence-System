-- Keep the running-teacher lookup fast while allowing a spare slot to serve
-- a different conversation of the same teacher. No job or lease is rewritten.
-- workbench_one_turn and the two global running-cap triggers remain in force.
CREATE INDEX workbench_running_teachers ON workbench_jobs(user_id) WHERE status='running';
DROP INDEX workbench_one_teacher;
