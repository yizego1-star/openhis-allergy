"""Synthetic encounter safety tests; no writes to the developer's HIS."""
import copy
import unittest
from unittest.mock import Mock,patch
from clinic_app.encounter_archive import (TABLES,EncounterArchive,blockers,management_allowed,
                                         table_scope,validate_change)

ACTOR={'user_id':'123','practitioner_id':'100','tenant_id':'1','hospital_id':'322663105141149696',
       'department_id':'10','doctor':True}


def fixture():
    return {'visit':{'id':'9000000000000000001','patient_id':'456','version':2,'bus_no':'SIM-9000000000000000001',
                     'simulation':True,'class_enum':'AMB','organization_id':'10','doctor_ids':['100'],
                     'patient_deleted':False,'is_deleted':False},
            'tables':{t:[] for t in TABLES},
            'protected':{k:[] for k in ('accounts','payments','document_versions','report_revisions','supply_requests',
                        'supply_deliveries','locks','linked_visits','cross_observations','cross_requests')},
            'labels':{'medications':{},'services':{},'dictionary':[]}}


def body(**changes):
    result={'patient_id':'456','encounter_id':'9000000000000000001','mode':'reset','expected_version':2,
            'guard_token':'a'*32,'confirm_bus_no':'SIM-9000000000000000001','reason':'场景A结束','confirmed':True}
    result.update(changes);return result


class EncounterArchiveTests(unittest.TestCase):
    def test_identifiers_and_explicit_confirmation(self):
        for changes in ({'encounter_id':'1;DROP TABLE x'},{'patient_id':'0'},{'mode':'restore'},
            {'expected_version':True},{'expected_version':-1},{'guard_token':'guess'},
            {'reason':''},{'reason':'a'*501},{'confirm_bus_no':''},{'confirmed':1}):
            with self.assertRaises(ValueError):validate_change(body(**changes))
        self.assertEqual(validate_change(body())[0],'9000000000000000001')

    def test_only_explicit_allowlist_exact_encounter_scope(self):
        for table in ('adm_patient','allergy_history_binding','wkf_inventory_item','emr_document_version'):
            with self.assertRaises(ValueError):table_scope(table,'123')
        with self.assertRaises(ValueError):table_scope('emr_document','1 OR 1=1')
        self.assertIn('t.encounter_id',table_scope('emr_document','9000000000000000001'))
        self.assertIn('t.id=9000000000000000001',table_scope('adm_encounter','9000000000000000001'))

    def test_department_and_responsible_doctor_not_merely_matching_creator(self):
        visit=fixture()['visit']
        self.assertTrue(management_allowed(ACTOR,visit))
        for changes in ({'practitioner_id':'101'},{'department_id':'11'},{'doctor':False,'nurse':True}):
            self.assertFalse(management_allowed({**ACTOR,**changes},visit))
        self.assertTrue(management_allowed({'is_admin':True},visit))

    def test_simulation_reset_keeps_completed_physical_facts_not_fake_returns(self):
        snapshot=fixture()
        snapshot['tables']['med_medication_dispense']=[{'status_enum':'COMPLETED','dispense_quantity':1,'prepare_time':'2026-01-01'}]
        snapshot['tables']['cln_procedure']=[{'status_enum':'COMPLETED'}]
        snapshot['tables']['adm_charge_item']=[{'total_price':0,'unit_price':0,'status_enum':'SETTLED'}]
        before=copy.deepcopy(snapshot)
        self.assertEqual(blockers(snapshot,ACTOR,'reset'),[])
        self.assertEqual(snapshot,before)

    def test_money_balances_external_and_incomplete_payments_block(self):
        cases=[('tables','adm_charge_item',{'total_price':1}),('protected','accounts',{'balance':1}),
               ('protected','accounts',{'yb_area_no':'医保'}),('protected','payments',{'display_amount':10}),
               ('protected','payments',{'display_amount':0,'status_enum':'IN_PROGRESS'}),
               ('protected','payments',{'display_amount':0,'status_enum':'SUCCESS','issuer_enum':'EXTERNAL'})]
        for location,key,value in cases:
            s=fixture();s[location][key]=[value]
            self.assertTrue(blockers(s,ACTOR,'reset'),(key,value))

    def test_busy_pharmacy_treatment_locks_and_cross_visit_dependencies_block(self):
        for key in ('locks','linked_visits','cross_observations','cross_requests','supply_requests','supply_deliveries','unsupported_links'):
            s=fixture();s['protected'][key]=[{'id':1}]
            self.assertTrue(blockers(s,ACTOR,'reset'),key)
        for table,value in [('cln_procedure',{'status_enum':'IN_PROGRESS'}),
                            ('pacs_work_item',{'status_enum':'IN_PROGRESS'}),
                            ('adm_charge_item',{'status_enum':'PENDING_REFUND','total_price':0}),
                            ('med_medication_dispense',{'status_enum':'PREPARATION','prepare_time':'2026-01-01'})]:
            s=fixture();s['tables'][table]=[value];self.assertTrue(blockers(s,ACTOR,'reset'))

    def test_mismatched_patient_and_deleted_or_inpatient_target_fail_closed(self):
        for changes in ({'patient_deleted':True},{'is_deleted':True},{'class_enum':'IMP'}):
            s=fixture();s['visit'].update(changes);self.assertTrue(blockers(s,ACTOR,'reset'))
        s=fixture();s['tables']['emr_document']=[{'patient_id':'999','status':'DRAFT'}]
        self.assertTrue(blockers(s,ACTOR,'reset'))

    def test_native_new_draft_can_delete_but_not_erase_signed_or_executed_care(self):
        s=fixture();s['visit']['simulation']=False
        s['tables']['emr_document']=[{'status':'DRAFT'}]
        self.assertEqual(blockers(s,ACTOR,'delete'),[])
        self.assertEqual(blockers(s,ACTOR,'reset'),[])
        s['tables']['emr_document'][0]['status']='SIGNED'
        self.assertTrue(blockers(s,ACTOR,'delete'))
        s['tables']['emr_document']=[];s['tables']['cln_procedure']=[{'status_enum':'COMPLETED'}]
        self.assertTrue(blockers(s,ACTOR,'delete'))
        s['tables']['cln_procedure']=[];s['tables']['pacs_work_item']=[{'status_enum':'COMPLETED'}]
        self.assertTrue(blockers(s,ACTOR,'reset'))

    def test_stale_guard_wrong_patient_and_confirmation_never_write(self):
        service=EncounterArchive(Mock(),query=Mock());service.read_snapshot=Mock(return_value={'snapshot':fixture(),'guard_token':'a'*32})
        for changes,error in [({'guard_token':'b'*32},RuntimeError),({'patient_id':'457'},ValueError),
                              ({'confirm_bus_no':'wrong'},ValueError),({'expected_version':3},RuntimeError)]:
            with self.assertRaises(error):service.change(ACTOR,body(**changes))
        service.query.assert_not_called()

    def test_atomic_archive_before_image_and_metadata_only_update(self):
        schema={t:['id','tenant_id','is_deleted','encounter_id','deleted_at','deleted_by','updated_at','version'] for t in TABLES}
        schema['emr_document'].remove('version')
        query=Mock(side_effect=[schema,{'archived':True}]);service=EncounterArchive(Mock(),query=query)
        service.read_snapshot=Mock(return_value={'snapshot':fixture(),'guard_token':'a'*32})
        self.assertTrue(service.change(ACTOR,body())['archived'])
        statement=query.call_args.args[0]
        for marker in ('BEGIN;','COMMIT;','ACCESS EXCLUSIVE MODE','md5(','patient-master-456',
                       'INSERT INTO allergy_native_audit','version=version+1','SET is_deleted=true'):
            self.assertIn(marker,statement)
        for forbidden in ('DELETE FROM','TRUNCATE','UPDATE adm_patient','UPDATE wkf_inventory_item',
                          'UPDATE fin_payment','status_enum=','content=','version_no=','created_by='):
            self.assertNotIn(forbidden,statement)

    def test_schema_drift_rejects_before_any_mutation(self):
        query=Mock(return_value={});service=EncounterArchive(Mock(),query=query)
        service.read_snapshot=Mock(return_value={'snapshot':fixture(),'guard_token':'a'*32})
        with self.assertRaisesRegex(RuntimeError,'表结构'):service.change(ACTOR,body())
        self.assertEqual(query.call_count,1)


if __name__=='__main__':unittest.main()
