-- Local reversible execution evidence. Never clone or reset the hospital DB.
CREATE TABLE IF NOT EXISTS openhis_agent_table (
 table_oid oid PRIMARY KEY, schema_name text NOT NULL, table_name text NOT NULL,
 key_columns text[] NOT NULL, shape text NOT NULL, UNIQUE(schema_name,table_name));
CREATE TABLE IF NOT EXISTS openhis_agent_task_fence (
 task_id text PRIMARY KEY, epoch bigint NOT NULL DEFAULT 0, archived_batch text);
CREATE TABLE IF NOT EXISTS openhis_agent_cache_epoch (id integer PRIMARY KEY CHECK(id=1),epoch bigint NOT NULL);
INSERT INTO openhis_agent_cache_epoch VALUES(1,0) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS openhis_agent_call (
 call_id text PRIMARY KEY, task_id text NOT NULL, operation_id text NOT NULL,
 route text NOT NULL, body_hash text NOT NULL, started_at timestamptz NOT NULL DEFAULT now(),
 ended_at timestamptz, http_status integer, receiver text NOT NULL, bound boolean NOT NULL DEFAULT false);
ALTER TABLE openhis_agent_call ADD COLUMN IF NOT EXISTS bound boolean NOT NULL DEFAULT false;
CREATE INDEX IF NOT EXISTS openhis_agent_call_operation ON openhis_agent_call(operation_id);
CREATE SEQUENCE IF NOT EXISTS openhis_agent_change_sequence;
CREATE TABLE IF NOT EXISTS openhis_agent_change (
 sequence bigint PRIMARY KEY DEFAULT nextval('openhis_agent_change_sequence'),
 task_id text NOT NULL, operation_id text NOT NULL, call_id text NOT NULL,
 table_oid oid NOT NULL, row_key jsonb NOT NULL, before_image jsonb, after_image jsonb,
 shape text NOT NULL, transaction_id bigint NOT NULL DEFAULT txid_current(), created_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS openhis_agent_change_operation ON openhis_agent_change(operation_id,sequence);
CREATE TABLE IF NOT EXISTS openhis_agent_touch (
 table_oid oid NOT NULL, row_key jsonb NOT NULL, sequence bigint NOT NULL,
 task_id text, operation_id text, PRIMARY KEY(table_oid,row_key));
CREATE TABLE IF NOT EXISTS openhis_agent_gap (
 id bigserial PRIMARY KEY, task_id text NOT NULL, operation_id text NOT NULL,
 table_name text NOT NULL, reason text NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS openhis_agent_recycle (
 id text PRIMARY KEY, root_task text NOT NULL, root_operation text,
 task_ids jsonb NOT NULL, operation_ids jsonb NOT NULL, status text NOT NULL,
 reason text NOT NULL, actor_id text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 restored_at timestamptz, restored_by text, manifest jsonb NOT NULL, restore_guard text);
CREATE INDEX IF NOT EXISTS openhis_agent_recycle_task ON openhis_agent_recycle(root_task,created_at DESC);

-- Explicit additive migrations only. Raw historical events/manifests stay immutable.
CREATE TABLE IF NOT EXISTS openhis_agent_schema_migration (
 table_oid oid NOT NULL, from_shape text NOT NULL, to_shape text NOT NULL,
 null_columns jsonb NOT NULL, migration text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(table_oid,from_shape));

CREATE OR REPLACE FUNCTION openhis_agent_evidence_shape(rel oid,old_shape text) RETURNS text LANGUAGE sql STABLE AS $$
 SELECT COALESCE((SELECT m.to_shape FROM openhis_agent_schema_migration m
  WHERE m.table_oid=rel AND m.from_shape=old_shape AND m.to_shape=(
   SELECT md5(string_agg(a.attname||':'||a.atttypid||':'||a.atttypmod,',' ORDER BY a.attnum))
   FROM pg_attribute a WHERE a.attrelid=rel AND a.attnum>0 AND NOT a.attisdropped)),old_shape)
$$;

CREATE OR REPLACE FUNCTION openhis_agent_row_image(rel oid,image jsonb) RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
DECLARE col record;
BEGIN
 IF image IS NULL THEN RETURN NULL; END IF;
 -- JDBC uses Asia/Shanghai while the SQL bridge uses UTC. JSON offsets are
 -- presentation, not a business mutation. Never alter the session timezone.
 FOR col IN SELECT attname FROM pg_attribute WHERE attrelid=rel AND attnum>0 AND NOT attisdropped AND atttypid='timestamptz'::regtype LOOP
  IF image->>col.attname IS NOT NULL AND lower(image->>col.attname) NOT IN('infinity','-infinity') THEN
   image:=jsonb_set(image,ARRAY[col.attname],to_jsonb(to_char((image->>col.attname)::timestamptz AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"')));
  END IF;
 END LOOP;
 -- Only fill absent, audited nullable columns. Never replace an existing value.
 FOR col IN SELECT m.null_columns FROM openhis_agent_schema_migration m
  WHERE m.table_oid=rel AND openhis_agent_evidence_shape(rel,m.from_shape)=m.to_shape LOOP
  image:=col.null_columns||image;
 END LOOP;
 RETURN image;
END $$;

CREATE OR REPLACE FUNCTION openhis_agent_bind(task text,operation text,call text,epoch bigint) RETURNS integer
LANGUAGE plpgsql AS $$
BEGIN
 PERFORM pg_advisory_xact_lock_shared(hashtextextended('openhis-agent-task:'||task,0));
 IF EXISTS(SELECT 1 FROM openhis_agent_task_fence WHERE task_id=task AND archived_batch IS NOT NULL) THEN RETURN 0; END IF;
 IF COALESCE((SELECT f.epoch FROM openhis_agent_task_fence f WHERE task_id=task),0)<>epoch THEN RETURN -1; END IF;
 PERFORM set_config('openhis.agent_task',task,true);
 PERFORM set_config('openhis.agent_operation',operation,true);
 PERFORM set_config('openhis.agent_call',call,true);
 RETURN 1;
END $$;

CREATE OR REPLACE FUNCTION openhis_agent_capture_row() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE task text:=nullif(current_setting('openhis.agent_task',true),'');
 operation text:=nullif(current_setting('openhis.agent_operation',true),'');
 a jsonb; b jsonb; k jsonb; meta openhis_agent_table; n bigint;
BEGIN
 a:=CASE WHEN TG_OP='DELETE' THEN NULL ELSE openhis_agent_row_image(TG_RELID,to_jsonb(NEW)) END;
 b:=CASE WHEN TG_OP='INSERT' THEN NULL ELSE openhis_agent_row_image(TG_RELID,to_jsonb(OLD)) END;
 IF a IS NOT DISTINCT FROM b THEN RETURN COALESCE(NEW,OLD); END IF;
 SELECT * INTO meta FROM openhis_agent_table WHERE table_oid=TG_RELID;
 IF current_setting('openhis.agent_replaying',true)='yes' THEN
  SELECT jsonb_object_agg(x,COALESCE(a,b)->x) INTO k FROM unnest(meta.key_columns) x;
  IF jsonb_build_object('table_oid',TG_RELID,'row_key',k) IS DISTINCT FROM nullif(current_setting('openhis.agent_replay_row',true),'')::jsonb THEN
   RAISE EXCEPTION '撤销或恢复引发了快照之外的级联变更，整次操作未生效';
  END IF;
  RETURN COALESCE(NEW,OLD);
 END IF;
 IF meta.table_oid IS NULL OR cardinality(meta.key_columns)=0 THEN
  IF task IS NOT NULL THEN INSERT INTO openhis_agent_gap(task_id,operation_id,table_name,reason)
   VALUES(task,operation,TG_TABLE_SCHEMA||'.'||TG_TABLE_NAME,'没有可恢复的唯一主键'); END IF;
  RETURN COALESCE(NEW,OLD);
 END IF;
 IF TG_OP='UPDATE' AND EXISTS(SELECT 1 FROM unnest(meta.key_columns) x WHERE a->x IS DISTINCT FROM b->x) THEN
  IF task IS NOT NULL THEN INSERT INTO openhis_agent_gap(task_id,operation_id,table_name,reason)
   VALUES(task,operation,TG_TABLE_SCHEMA||'.'||TG_TABLE_NAME,'操作改变了主键，不能自动撤销'); END IF;
 END IF;
 SELECT jsonb_object_agg(x,COALESCE(a,b)->x) INTO k FROM unnest(meta.key_columns) x;
 n:=nextval('openhis_agent_change_sequence');
 INSERT INTO openhis_agent_touch VALUES(TG_RELID,k,n,task,operation)
 ON CONFLICT(table_oid,row_key) DO UPDATE SET sequence=EXCLUDED.sequence,task_id=EXCLUDED.task_id,operation_id=EXCLUDED.operation_id;
 IF task IS NOT NULL THEN
  INSERT INTO openhis_agent_change(sequence,task_id,operation_id,call_id,table_oid,row_key,before_image,after_image,shape)
   VALUES(n,task,operation,COALESCE(current_setting('openhis.agent_call',true),''),TG_RELID,k,b,a,meta.shape);
 END IF;
 RETURN COALESCE(NEW,OLD);
END $$;

CREATE OR REPLACE FUNCTION openhis_agent_capture_truncate() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF nullif(current_setting('openhis.agent_task',true),'') IS NOT NULL OR current_setting('openhis.agent_replaying',true)='yes' THEN
  RAISE EXCEPTION '不支持自动撤销TRUNCATE，业务尚未执行';
 END IF;
 UPDATE openhis_agent_touch SET sequence=nextval('openhis_agent_change_sequence'),task_id=NULL,operation_id=NULL WHERE table_oid=TG_RELID;
 RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION openhis_agent_current_row(rel oid,k jsonb) RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE meta openhis_agent_table; answer jsonb; predicate text;
BEGIN
 SELECT * INTO meta FROM openhis_agent_table WHERE table_oid=rel;
 IF meta.table_oid IS NULL THEN RAISE EXCEPTION '未登记的业务表'; END IF;
 SELECT string_agg(format('t.%I IS NOT DISTINCT FROM (jsonb_populate_record(NULL::%I.%I,$1)).%I',x,meta.schema_name,meta.table_name,x),' AND ') INTO predicate FROM unnest(meta.key_columns) x;
 EXECUTE format('SELECT openhis_agent_row_image(%s,to_jsonb(t)) FROM %I.%I t WHERE %s',rel,meta.schema_name,meta.table_name,predicate) INTO answer USING k;
 RETURN answer;
END $$;

CREATE OR REPLACE FUNCTION openhis_agent_footprint(events jsonb) RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE r record; answer jsonb:='[]'; shape_now text; touch openhis_agent_touch;
BEGIN
 FOR r IN SELECT DISTINCT c.table_oid,c.row_key FROM openhis_agent_change c
  WHERE c.sequence IN(SELECT value::bigint FROM jsonb_array_elements_text(events)) ORDER BY c.table_oid,c.row_key LOOP
  SELECT md5(string_agg(a.attname||':'||a.atttypid||':'||a.atttypmod,',' ORDER BY a.attnum)) INTO shape_now
   FROM pg_attribute a WHERE a.attrelid=r.table_oid AND a.attnum>0 AND NOT a.attisdropped;
  SELECT * INTO touch FROM openhis_agent_touch WHERE table_oid=r.table_oid AND row_key=r.row_key;
  answer:=answer||jsonb_build_array(jsonb_build_object('table_oid',r.table_oid,'row_key',r.row_key,
   'current',openhis_agent_current_row(r.table_oid,r.row_key),'touch',touch.sequence,
   'touch_task',touch.task_id,'touch_operation',touch.operation_id,'shape',shape_now));
 END LOOP;
 RETURN answer;
END $$;

CREATE OR REPLACE FUNCTION openhis_agent_references(ids jsonb,owned jsonb) RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE meta openhis_agent_table; r record; answer jsonb:='[]'; k jsonb; predicate text;
BEGIN
 IF jsonb_array_length(ids)=0 THEN RETURN answer; END IF;
 FOR meta IN SELECT * FROM openhis_agent_table WHERE cardinality(key_columns)>0 ORDER BY table_oid LOOP
  FOR r IN EXECUTE format($q$SELECT to_jsonb(t) v FROM %I.%I t WHERE EXISTS(
   SELECT 1 FROM jsonb_path_query(to_jsonb(t),'$.**') x, jsonb_array_elements_text($1) i
   WHERE jsonb_typeof(x) IN ('number','string') AND
    ((x #>> '{}')=i OR i=ANY(regexp_split_to_array(x #>> '{}','[^A-Za-z0-9_-]+')))) ORDER BY to_jsonb(t)::text$q$,meta.schema_name,meta.table_name) USING ids LOOP
   SELECT jsonb_object_agg(x,openhis_agent_row_image(meta.table_oid,r.v)->x) INTO k FROM unnest(meta.key_columns) x;
   IF NOT EXISTS(SELECT 1 FROM jsonb_array_elements(owned) o WHERE (o->>'table_oid')::oid=meta.table_oid AND o->'row_key'=k) THEN
    answer:=answer||jsonb_build_array(jsonb_build_object('table_oid',meta.table_oid,'row_key',k,
     'table_name',meta.table_name,'task_id',(SELECT task_id FROM openhis_agent_touch WHERE table_oid=meta.table_oid AND row_key=k)));
   END IF;
  END LOOP;
 END LOOP;
 RETURN answer;
END $$;

CREATE OR REPLACE FUNCTION openhis_agent_apply_image(rel oid,k jsonb,expected jsonb,image jsonb) RETURNS void LANGUAGE plpgsql AS $$
DECLARE meta openhis_agent_table; predicate text; cols text; values_sql text; assign_sql text; seq bigint;
BEGIN
 SELECT * INTO meta FROM openhis_agent_table WHERE table_oid=rel;
 expected:=openhis_agent_row_image(rel,expected);image:=openhis_agent_row_image(rel,image);
 IF openhis_agent_current_row(rel,k) IS DISTINCT FROM expected THEN RAISE EXCEPTION '业务记录已被其他操作修改，未执行撤销或恢复'; END IF;
 -- The native patient service checks identities in code; this installation
 -- has no DB UNIQUE constraint on id_card/bus_no. Recheck under replay locks.
 IF meta.schema_name='public' AND meta.table_name='adm_patient' AND image IS NOT NULL AND NOT COALESCE((image->>'is_deleted')::boolean,false) THEN
  IF EXISTS(SELECT 1 FROM adm_patient p WHERE p.id<>(image->>'id')::bigint AND p.tenant_id=(image->>'tenant_id')::bigint AND NOT p.is_deleted AND
    ((nullif(image->>'id_card','') IS NOT NULL AND p.id_card=image->>'id_card') OR (nullif(image->>'bus_no','') IS NOT NULL AND p.bus_no=image->>'bus_no'))) THEN
   RAISE EXCEPTION '患者证件号或病历号已被其他档案使用，不能撤销或恢复重复身份';
  END IF;
 END IF;
 PERFORM set_config('openhis.agent_replay_row',jsonb_build_object('table_oid',rel,'row_key',k)::text,true);
 SELECT string_agg(format('t.%I IS NOT DISTINCT FROM (jsonb_populate_record(NULL::%I.%I,$1)).%I',x,meta.schema_name,meta.table_name,x),' AND ') INTO predicate FROM unnest(meta.key_columns) x;
 IF image IS NULL THEN EXECUTE format('DELETE FROM %I.%I t WHERE %s',meta.schema_name,meta.table_name,predicate) USING k;
 ELSE
  SELECT string_agg(quote_ident(attname),',' ORDER BY attnum),
    string_agg(format('(jsonb_populate_record(NULL::%I.%I,$2)).%I',meta.schema_name,meta.table_name,attname),',' ORDER BY attnum),
    string_agg(format('%I=(jsonb_populate_record(NULL::%I.%I,$2)).%I',attname,meta.schema_name,meta.table_name,attname),',' ORDER BY attnum)
   INTO cols,values_sql,assign_sql FROM pg_attribute WHERE attrelid=rel AND attnum>0 AND NOT attisdropped AND attgenerated='';
  IF expected IS NULL THEN EXECUTE format('INSERT INTO %I.%I (%s) OVERRIDING SYSTEM VALUE SELECT %s',meta.schema_name,meta.table_name,cols,values_sql) USING k,image;
  ELSE EXECUTE format('UPDATE %I.%I t SET %s WHERE %s',meta.schema_name,meta.table_name,assign_sql,predicate) USING k,image; END IF;
 END IF;
 seq:=nextval('openhis_agent_change_sequence');
 INSERT INTO openhis_agent_touch VALUES(rel,k,seq,NULL,current_setting('openhis.agent_replay_label',true))
  ON CONFLICT(table_oid,row_key) DO UPDATE SET sequence=EXCLUDED.sequence,task_id=NULL,operation_id=EXCLUDED.operation_id;
END $$;

-- Metadata, audit evidence and globally monotonic identifiers are not business
-- rows to rewind. Unsupported keyed business extensions are recorded as gaps.
DO $$ DECLARE r record; keys text[]; shape text; BEGIN
 FOR r IN SELECT c.oid,n.nspname,c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname='public' AND c.relkind='r' AND c.relname NOT LIKE 'openhis_agent_%'
  AND c.relname NOT LIKE 'flyway_%' AND c.relname NOT LIKE 'whale_qrtz_%'
  AND c.relname NOT IN ('whale_sequence','whale_user_login_session','whale_audit_logs','allergy_native_audit',
   'allergy_workflow_migration','allergy_catalog_seed','allergy_catalog_display_migration') LOOP
  SELECT array_agg(a.attname ORDER BY u.ord) INTO keys FROM pg_index i
   JOIN LATERAL unnest(i.indkey) WITH ORDINALITY u(num,ord) ON true
   JOIN pg_attribute a ON a.attrelid=i.indrelid AND a.attnum=u.num WHERE i.indrelid=r.oid AND i.indisprimary;
  IF keys IS NULL AND EXISTS(SELECT 1 FROM pg_index i JOIN pg_attribute a ON a.attrelid=i.indrelid AND a.attnum=i.indkey[0]
   WHERE i.indrelid=r.oid AND i.indisunique AND i.indnkeyatts=1 AND i.indpred IS NULL AND a.attname='id' AND a.attnotnull) THEN keys:=ARRAY['id']; END IF;
  SELECT md5(string_agg(attname||':'||atttypid||':'||atttypmod,',' ORDER BY attnum)) INTO shape FROM pg_attribute WHERE attrelid=r.oid AND attnum>0 AND NOT attisdropped;
  INSERT INTO openhis_agent_table VALUES(r.oid,r.nspname,r.relname,COALESCE(keys,'{}'),shape)
   ON CONFLICT(table_oid) DO UPDATE SET key_columns=EXCLUDED.key_columns,shape=EXCLUDED.shape;
  EXECUTE format('DROP TRIGGER IF EXISTS openhis_agent_change_capture ON %I.%I',r.nspname,r.relname);
  EXECUTE format('CREATE TRIGGER openhis_agent_change_capture AFTER INSERT OR UPDATE OR DELETE ON %I.%I FOR EACH ROW EXECUTE FUNCTION openhis_agent_capture_row()',r.nspname,r.relname);
  EXECUTE format('DROP TRIGGER IF EXISTS openhis_agent_truncate_guard ON %I.%I',r.nspname,r.relname);
  EXECUTE format('CREATE TRIGGER openhis_agent_truncate_guard BEFORE TRUNCATE ON %I.%I FOR EACH STATEMENT EXECUTE FUNCTION openhis_agent_capture_truncate()',r.nspname,r.relname);
 END LOOP;
END $$;

CREATE OR REPLACE FUNCTION openhis_agent_history(tasks jsonb) RETURNS text LANGUAGE sql STABLE AS $$
 SELECT md5(jsonb_build_object(
 'changes',COALESCE((SELECT jsonb_agg(to_jsonb(c) ORDER BY sequence) FROM openhis_agent_change c WHERE task_id IN(SELECT jsonb_array_elements_text(tasks))),'[]'),
 'calls',COALESCE((SELECT jsonb_agg(to_jsonb(c) ORDER BY call_id) FROM openhis_agent_call c WHERE task_id IN(SELECT jsonb_array_elements_text(tasks))),'[]'),
 'gaps',COALESCE((SELECT jsonb_agg(to_jsonb(c) ORDER BY id) FROM openhis_agent_gap c WHERE task_id IN(SELECT jsonb_array_elements_text(tasks))),'[]'),
 'fences',COALESCE((SELECT jsonb_agg(to_jsonb(c) ORDER BY task_id) FROM openhis_agent_task_fence c WHERE task_id IN(SELECT jsonb_array_elements_text(tasks))),'[]'))::text);
$$;

REVOKE ALL ON openhis_agent_table,openhis_agent_task_fence,openhis_agent_cache_epoch,openhis_agent_call,
 openhis_agent_change,openhis_agent_touch,openhis_agent_gap,openhis_agent_recycle FROM PUBLIC;
