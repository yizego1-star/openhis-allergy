-- Local simulation workflow v1. Existing clinical encounters/orders are not changed.
BEGIN;
SELECT pg_advisory_xact_lock(hashtext('allergy-workflow-20261010'));
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM adm_organization WHERE id=322663105141149696 AND name='测试医院' AND tenant_id=1 AND NOT is_deleted) THEN
  RAISE EXCEPTION 'Not the configured simulation hospital';
 END IF;
 IF EXISTS(SELECT 1 FROM adm_organization WHERE id=331011000000030010 AND bus_no<>'SIM-ALLERGY-TECH') THEN
  RAISE EXCEPTION 'Reserved TECH id conflict';
 END IF;
END $$;
INSERT INTO adm_organization(id,tenant_id,created_at,created_by,is_deleted,version,name,bus_no,parent_id,type_enum,class_enum,status_enum,active_flag,display_order)
VALUES(331011000000030010,1,now(),1,false,0,'过敏医技科（模拟）','SIM-ALLERGY-TECH',322663105141149696,'DEPARTMENT','TECH','ACTIVE',true,21)
ON CONFLICT(id) DO NOTHING;
INSERT INTO whale_organization_units(id,code,display_name,parent_id,sort_order,is_enabled,tenant_id,created_at,created_by,is_deleted)
VALUES(331011000000030011,'SIM-ALLERGY-TECH','过敏医技科（模拟）',322663105157926912,21,true,1,now(),1,false)
ON CONFLICT(id) DO NOTHING;
-- Explicit login links support native builds without assignment-sync as well.
INSERT INTO whale_user_organization_units(id,user_id,organization_unit_id,tenant_id,created_at,created_by,is_deleted)
SELECT 331011000000030050+v.n,u.id,331011000000030011,1,now(),1,false
FROM (VALUES(0::bigint,'admin'),(1::bigint,'xinxike'))v(n,login)
JOIN whale_users u ON u.user_name=v.login AND NOT u.is_deleted
WHERE NOT EXISTS(SELECT 1 FROM whale_user_organization_units b WHERE b.user_id=u.id AND b.organization_unit_id=331011000000030011)
ON CONFLICT(id) DO NOTHING;
INSERT INTO adm_location(id,tenant_id,created_at,created_by,is_deleted,version,name,bus_no,status_enum,operational_enum,form_enum,mode_enum,type_json,organization_id,display_order)
VALUES(331011000000030020,1,now(),1,false,0,'过敏检查室（模拟）','SIM-ALLERGY-EXAM','ACTIVE','NOT_IN_USE','HOUSE','INSTANCE','{}',331011000000030010,1),
 (331011000000030021,1,now(),1,false,0,'过敏检验室（模拟）','SIM-ALLERGY-LAB','ACTIVE','NOT_IN_USE','HOUSE','INSTANCE','{}',331011000000030010,2)
ON CONFLICT(id) DO NOTHING;
-- Existing accounts, narrowly scoped assignments; no credential creation/change.
INSERT INTO adm_pr_assign(id,tenant_id,created_at,created_by,is_deleted,version,name,active_flag,practitioner_id,org_id,role_id)
SELECT 331011000000030030+v.n,1,now(),1,false,0,'本地模拟流程执行岗位',true,p.id,v.org,v.role
FROM (VALUES(0::bigint,'admin',331011000000030010::bigint,15::bigint),
 (1,'xinxike',331011000000030010,15),(2,'shoufei',322663815429754880,19),
 (3,'admin',322663815429754880,19))v(n,login,org,role)
JOIN whale_users u ON u.user_name=v.login AND u.is_active AND NOT u.is_deleted
JOIN adm_practitioner p ON p.user_id=u.id AND p.active_flag AND NOT p.is_deleted
WHERE NOT EXISTS(SELECT 1 FROM adm_pr_assign a WHERE a.practitioner_id=p.id AND a.org_id=v.org AND a.role_id=v.role AND NOT a.is_deleted)
ON CONFLICT(id) DO NOTHING;
INSERT INTO whale_user_roles(id,tenant_id,user_id,role_id,created_at,created_by,is_deleted)
SELECT 331011000000030040+v.n,1,u.id,v.role,now(),1,false
FROM (VALUES(0::bigint,'admin',15::bigint),(1,'xinxike',15),(2,'shoufei',19),(3,'admin',19))v(n,login,role)
JOIN whale_users u ON u.user_name=v.login AND NOT u.is_deleted
WHERE NOT EXISTS(SELECT 1 FROM whale_user_roles r WHERE r.user_id=u.id AND r.role_id=v.role AND NOT r.is_deleted)
ON CONFLICT(id) DO NOTHING;
-- Versioned routing migration only for the exact 14 SIM catalog definitions.
CREATE TABLE IF NOT EXISTS allergy_workflow_migration(version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now(), before_routes jsonb NOT NULL);
INSERT INTO allergy_workflow_migration(version,before_routes)
SELECT '20261010.1',COALESCE(jsonb_agg(jsonb_build_object('id',id::text,'org_id',org_id::text,'location_id',location_id::text)),'[]')
FROM wkf_activity_definition WHERE id BETWEEN 331010000000020101 AND 331010000000020114
ON CONFLICT DO NOTHING;
UPDATE wkf_activity_definition SET org_id=331011000000030010,
 location_id=CASE WHEN category_code='22' THEN 331011000000030021 ELSE 331011000000030020 END,
 updated_at=now(),updated_by=1,version=version+1
WHERE id BETWEEN 331010000000020101 AND 331010000000020114
 AND bus_no LIKE 'SIM-ALLERGY-S%' AND tenant_id=1 AND NOT is_deleted
 AND org_id=331009000000010000 AND location_id=331009000000010010;
INSERT INTO cus_activity_execution_location(id,tenant_id,created_at,created_by,is_deleted,version,organization_id,activity_definition_id,activity_category_code,execution_org_id,execution_location_id,start_time,end_time,priority,display_order,remark)
SELECT 331011000000030100+(d.id-331010000000020100),1,now(),1,false,0,331009000000010000,d.id,d.category_code,
 331011000000030010,d.location_id,'00:00:00','23:59:59',100,1,'本地模拟过敏科请求 → 独立医技科；不修改历史已开申请'
FROM wkf_activity_definition d WHERE d.id BETWEEN 331010000000020101 AND 331010000000020114 AND d.bus_no LIKE 'SIM-ALLERGY-S%'
ON CONFLICT(id) DO NOTHING;
-- Append-only manual simulation result revisions, anchored to native executions.
-- Preserve every existing value; native default varchar(255) truncates full
-- reports. Widen only report payload fields, never rewrite clinical rows.
ALTER TABLE cln_procedure ALTER COLUMN report_json TYPE text;
ALTER TABLE cln_procedure ALTER COLUMN result_text TYPE text;
-- Native CHECK-category signing requires a work-item capability. SIM-MANUAL
-- is isolated from real DICOM modalities; no device/AE/remote endpoint is added.
INSERT INTO pacs_modality_capability(id,tenant_id,created_at,created_by,is_deleted,activity_id,modality_code,enabled_flag,organization_id)
SELECT 331011000000030200+(d.id-331010000000020100),1,now(),1,false,d.id,'SIM-MANUAL',true,331011000000030010
FROM wkf_activity_definition d
WHERE d.id BETWEEN 331010000000020101 AND 331010000000020114 AND d.bus_no LIKE 'SIM-ALLERGY-S%' AND d.category_code='23'
AND NOT EXISTS(SELECT 1 FROM pacs_modality_capability c WHERE c.activity_id=d.id AND c.tenant_id=1)
ON CONFLICT(id) DO NOTHING;
CREATE TABLE IF NOT EXISTS allergy_simulation_report_revision(
 id bigserial PRIMARY KEY, tenant_id bigint NOT NULL, procedure_id bigint NOT NULL REFERENCES cln_procedure(id),
 revision integer NOT NULL CHECK(revision>0), state text NOT NULL CHECK(state IN ('DRAFT','FINAL','AMENDED')),
 payload jsonb NOT NULL, reason text NOT NULL DEFAULT '', user_id bigint NOT NULL,
 practitioner_id bigint NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(tenant_id,procedure_id,revision));
DO $$ BEGIN
 IF (SELECT count(*) FROM wkf_activity_definition d WHERE d.id BETWEEN 331010000000020101 AND 331010000000020114
  AND d.bus_no LIKE 'SIM-ALLERGY-S%' AND d.tenant_id=1 AND NOT d.is_deleted AND d.org_id=331011000000030010
  AND d.location_id=CASE WHEN d.category_code='22' THEN 331011000000030021 ELSE 331011000000030020 END)<>14 THEN
  RAISE EXCEPTION '模拟检查路由不完整或被修改，请人工核查';
 END IF;
 IF EXISTS(SELECT 1 FROM wkf_activity_definition d WHERE d.id BETWEEN 331010000000020101 AND 331010000000020114 AND d.category_code='23'
  AND NOT EXISTS(SELECT 1 FROM pacs_modality_capability c WHERE c.activity_id=d.id AND c.tenant_id=1 AND c.enabled_flag AND NOT c.is_deleted AND c.modality_code='SIM-MANUAL')) THEN
  RAISE EXCEPTION '模拟检查签发能力缺失，请人工核查';
 END IF;
END $$;
COMMIT;
