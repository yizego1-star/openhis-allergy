-- Local simulation bridge. History remains an immutable, versioned source;
-- patient identity and all new clinical encounters stay in native OpenHIS.
BEGIN;
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM adm_organization WHERE id=322663105141149696
   AND tenant_id=1 AND name='测试医院' AND NOT is_deleted) THEN
  RAISE EXCEPTION 'Not the configured local test hospital';
 END IF;
END $$;
CREATE TABLE IF NOT EXISTS allergy_history_binding (
 tenant_id bigint NOT NULL, case_id text NOT NULL,
 patient_id bigint REFERENCES adm_patient(id), state text NOT NULL,
 created_by bigint NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(tenant_id,case_id), UNIQUE(tenant_id,patient_id)
);
CREATE TABLE IF NOT EXISTS allergy_native_audit (
 id bigserial PRIMARY KEY, tenant_id bigint NOT NULL, user_id bigint NOT NULL,
 organization_id bigint NOT NULL, action text NOT NULL,
 patient_id bigint, case_id text, details jsonb NOT NULL DEFAULT '{}',
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS allergy_simulation_registration (
 tenant_id bigint NOT NULL, request_id text NOT NULL,
 patient_id bigint NOT NULL REFERENCES adm_patient(id),
 encounter_id bigint NOT NULL REFERENCES adm_encounter(id),
 user_id bigint NOT NULL, organization_id bigint NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(tenant_id,request_id)
);
UPDATE whale_menus SET display_name='过敏专科资料'
 WHERE id=331009000000010200 AND code='AllergyDepartment';
INSERT INTO emr_document_type(id,tenant_id,code,name,is_enabled,sort_order,category_code,created_at,created_by,is_deleted)
 VALUES(331009000000010400,1,'ALLERGY_NOTE','过敏专科记录',true,30,'OUTPATIENT',localtimestamp,1,false)
 ON CONFLICT DO NOTHING;
-- Same hospital's standard outpatient dispensing routes: no stock/price edits.
-- Reuse the native outpatient rules, preserving any manually configured allergy rule.
INSERT INTO cus_service_location_template(id,tenant_id,created_at,created_by,is_deleted,version,
 organization_id,item_table,distribution_category_code,def_location_id,item_definition_id,
 type_code,method_code,start_time,end_time,priority,display_order,remark)
SELECT 331009000000010600+t.display_order,1,now(),1,false,0,
 331009000000010000,t.item_table,t.distribution_category_code,t.def_location_id,
 t.item_definition_id,t.type_code,t.method_code,t.start_time,t.end_time,t.priority,t.display_order,
 '过敏门诊使用全院门诊药房及耗材房；沿用门诊标准取药规则'
FROM cus_service_location_template t
JOIN adm_location l ON l.id=t.def_location_id AND l.tenant_id=t.tenant_id
WHERE t.tenant_id=1 AND t.organization_id=322663218269917184 AND NOT t.is_deleted
 AND t.item_definition_id IS NULL AND t.method_code IS NULL AND t.type_code IS NULL
 AND l.organization_id=322663105141149696 AND l.form_enum='PHARMACY' AND NOT l.is_deleted
 AND NOT EXISTS(SELECT 1 FROM cus_service_location_template a WHERE a.tenant_id=1
  AND a.organization_id=331009000000010000 AND a.item_table=t.item_table
  AND a.distribution_category_code=t.distribution_category_code AND NOT a.is_deleted)
ON CONFLICT DO NOTHING;
INSERT INTO emr_document_type(id,tenant_id,code,name,is_enabled,sort_order,category_code,created_at,created_by,is_deleted)
 VALUES(331009000000010401,1,'ALLERGY_IP_NOTE','过敏住院专科记录',true,31,'INPATIENT',localtimestamp,1,false)
 ON CONFLICT DO NOTHING;
-- Local dictionary identifiers, NOT fabricated ICD/insurance codes.
INSERT INTO cln_condition_definition(id,tenant_id,created_at,created_by,is_deleted,version,
 source_enum,condition_code,name,type_code,description,yb_flag,yb_match_flag,status_enum)
SELECT 331009000000010500+v.n,1,now(),1,false,0,'general_dx','ALLERGY-LOCAL-'||lpad(v.n::text,2,'0'),v.name,'1',
 '模拟医院本地诊断目录；不是ICD或医保映射。诊断由医生建立，不从检查阳性自动推断。',false,false,'ACTIVE'
FROM (VALUES(1::bigint,'过敏性鼻炎'),(2,'支气管哮喘'),(3,'特应性皮炎'),(4,'荨麻疹'),
 (5,'过敏性结膜炎'),(6,'食物过敏'),(7,'药物超敏反应'),(8,'严重过敏反应'))v(n,name)
WHERE NOT EXISTS(SELECT 1 FROM cln_condition_definition d WHERE d.tenant_id=1 AND d.name=v.name AND NOT d.is_deleted)
ON CONFLICT DO NOTHING;
-- Backfill ONLY bridge-created SIM encounters. No funds, payments or fees.
INSERT INTO adm_account(id,tenant_id,created_at,created_by,is_deleted,version,patient_id,encounter_id,
 type_code,bus_no,name,balance,billing_status_enum,contract_no,default_flag,status_enum)
SELECT r.encounter_id+1,1,now(),r.user_id,false,0,r.patient_id,r.encounter_id,
 'PERSONAL_CASH_ACCOUNT','SIM-A-'||r.encounter_id,'本地模拟就诊自费账户',0,'OPEN',
 (SELECT bus_no FROM fin_contract WHERE tenant_id=1 AND category_enum='1' AND active_flag AND NOT is_deleted ORDER BY COALESCE(display_order,0),id LIMIT 1),true,'ACTIVE'
FROM allergy_simulation_registration r JOIN adm_encounter e ON e.id=r.encounter_id
WHERE r.tenant_id=1 AND e.tenant_id=1 AND e.bus_no='SIM-'||e.id AND NOT e.is_deleted
 AND (e.class_json::jsonb->>'simulation')='true'
 AND EXISTS(SELECT 1 FROM fin_contract WHERE tenant_id=1 AND category_enum='1' AND active_flag AND NOT is_deleted)
 AND NOT EXISTS(SELECT 1 FROM adm_account a WHERE a.tenant_id=1 AND a.encounter_id=r.encounter_id AND a.type_code='PERSONAL_CASH_ACCOUNT' AND NOT a.is_deleted)
ON CONFLICT DO NOTHING;
COMMIT;
