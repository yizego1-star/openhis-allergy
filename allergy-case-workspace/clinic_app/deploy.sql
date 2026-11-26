-- Local simulation only. Additive, transactional and idempotent; no clinical import.
BEGIN;
DO $$ BEGIN
 IF NOT EXISTS (SELECT 1 FROM adm_organization WHERE id=322663105141149696 AND name='测试医院' AND tenant_id=1 AND NOT is_deleted) THEN
  RAISE EXCEPTION 'Expected local test hospital not found; deployment refused';
 END IF;
 IF EXISTS (SELECT 1 FROM adm_organization WHERE id=331009000000010000 AND bus_no<>'OR0007.ALLERGY') THEN
  RAISE EXCEPTION 'Reserved department ID already used';
 END IF;
END $$;
INSERT INTO adm_organization(id,tenant_id,created_at,created_by,is_deleted,version,name,bus_no,parent_id,type_enum,class_enum,status_enum,active_flag,display_order)
VALUES(331009000000010000,1,now(),1,false,0,'过敏反应科','OR0007.ALLERGY',322663105141149696,'DEPARTMENT','CLINIC','ACTIVE',true,20)
ON CONFLICT(id) DO NOTHING;
INSERT INTO whale_organization_units(id,code,display_name,parent_id,sort_order,is_enabled,tenant_id,created_at,created_by,is_deleted)
VALUES(331009000000010001,'OR0007.ALLERGY','过敏反应科',322663105157926912,20,true,1,now(),1,false)
ON CONFLICT(id) DO NOTHING;
INSERT INTO adm_location(id,tenant_id,created_at,created_by,name,bus_no,status_enum,operational_enum,form_enum,mode_enum,type_json,organization_id,display_order)
VALUES(331009000000010010,1,now(),1,'过敏原检查室','ALLERGY-TEST','ACTIVE','NOT_IN_USE','HOUSE','INSTANCE','{}',331009000000010000,1),
      (331009000000010011,1,now(),1,'脱敏治疗观察室','ALLERGY-AIT','ACTIVE','NOT_IN_USE','HOUSE','INSTANCE','{}',331009000000010000,2)
ON CONFLICT(id) DO NOTHING;
-- Retain all previous assignments. Demo doctor and nurse gain this department.
INSERT INTO adm_pr_assign(id,tenant_id,created_at,created_by,name,active_flag,practitioner_id,org_id,role_id)
SELECT 331009000000010100 + v.n,1,now(),1,'过敏反应科模拟岗位',true,p.id,331009000000010000,v.role_id
FROM (VALUES(1::bigint,'admin',10::bigint),(2,'admin',11),(3,'yisheng',10),(4,'hushi',11)) v(n,user_name,role_id)
JOIN whale_users u ON u.user_name=v.user_name AND NOT u.is_deleted
JOIN adm_practitioner p ON p.user_id=u.id AND p.tenant_id=1 AND NOT p.is_deleted
ON CONFLICT(id) DO NOTHING;
INSERT INTO whale_menus(id,code,name,display_name,icon,path,component,permission_name,parent_id,sort_order,is_enabled,is_hidden,is_external,menu_type,tenant_id,created_at,created_by,is_deleted,keep_alive)
VALUES(331009000000010200,'AllergyDepartment','AllergyDepartment','过敏反应科','lucide:stethoscope','/allergy/department','/allergy/department/index','Navigation.AllergyDepartment',null,8,true,false,false,'MENU',null,now(),1,false,false),
      (331009000000010201,'AllergyCaseReview','AllergyCaseReview','病例审核管理','lucide:clipboard-check','/allergy/case-review','/allergy/case-review/index','Navigation.AllergyCaseReview',null,9,true,false,false,'MENU',null,now(),1,false,false)
ON CONFLICT(id) DO NOTHING;
INSERT INTO whale_permission_grants(id,permission_name,provider_name,provider_key,tenant_id,created_at,created_by,is_deleted)
SELECT 331009000000010300+v.n,v.permission,'R',v.role_key,1,now(),1,false
FROM (VALUES (1::bigint,'Navigation.AllergyDepartment','1'),(2,'Navigation.AllergyDepartment','10'),(3,'Navigation.AllergyDepartment','11'),
             (4,'Navigation.AllergyCaseReview','1'),(5,'Navigation.AllergyCaseReview','10')) v(n,permission,role_key)
ON CONFLICT(id) DO NOTHING;
COMMIT;
