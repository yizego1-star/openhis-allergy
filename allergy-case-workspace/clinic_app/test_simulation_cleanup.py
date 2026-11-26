"""Read-only unit tests: never clean the developer's database from a test."""
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from clinic_app.reset_simulated_outpatients import (
    TABLES, build_archive_sql, scope, target_predicate,
)


class SimulationCleanupTests(unittest.TestCase):
    def test_rejects_unproven_ids_and_arbitrary_tables(self):
        for ids in [[], ['0'], ['1;DROP TABLE x'], ['1.0'], ['1e18']]:
            with self.assertRaises(ValueError):
                scope('adm_encounter', ids)
        with self.assertRaises(ValueError):
            scope('adm_patient', ['123'])

    def test_provenance_and_hospital_are_required(self):
        predicate = target_predicate()
        for marker in ["class_enum='AMB'", "bus_no='SIM-'", 'allergy_simulation_registration',
                       "->>'simulation'='true'", "->>'source'='local-simulation-bridge'",
                       'parent_id=322663105141149696', 'tenant_id=1', 'NOT e.is_deleted']:
            self.assertIn(marker, predicate)

    def test_preserves_id_precision_and_emr_text_ids(self):
        value = '1640921102210868481'
        self.assertIn(value, scope('adm_encounter', [value]))
        self.assertIn(value.encode().hex(), scope('emr_document', [value]))
        self.assertIn('t.encounter_id', scope('emr_document', [value]))

    def statement(self):
        tables = {'adm_encounter': ['id', 'version', 'deleted_at', 'updated_at'],
                  'emr_document': ['id', 'content', 'version_no', 'deleted_at', 'updated_at']}
        rows = [{'id': '123', 'version': 4}]
        expected = {t: {'count': 1, 'hash': 'fixturehash'} for t in tables}
        return build_archive_sql(rows, tables, expected, '/explicit/backup')

    def test_atomic_guard_against_new_writes_and_changed_scope(self):
        value = self.statement()
        for marker in ['BEGIN;', 'COMMIT;', 'LOCK TABLE', 'SHARE ROW EXCLUSIVE',
                       'e.version=4', 'RAISE EXCEPTION', 'md5(', 'fixturehash'.encode().hex()]:
            self.assertIn(marker, value)

    def test_soft_archive_only_and_preserve_native_authors_and_clinical_values(self):
        value = self.statement()
        for marker in ['DELETE FROM', 'TRUNCATE', 'DROP TABLE', 'content=',
                       'version_no=', 'created_by=', 'status_enum=', 'updated_by=']:
            # Guard has class/status comparisons, never a SET status or content.
            self.assertNotIn(marker, value)
        self.assertIn('SET is_deleted=true', value)
        self.assertIn('version=version+1', value)
        self.assertIn('allergy_simulation_cleanup', value)

    def test_excludes_patient_history_templates_finance_and_stock(self):
        for table in ['adm_patient', 'allergy_history_binding', 'emr_template',
                      'adm_account', 'adm_charge_item', 'fin_payment_reconciliation',
                      'med_medication_dispense', 'wkf_supply_delivery']:
            self.assertNotIn(table, TABLES)
            self.assertNotIn('UPDATE public.'+table+' ', self.statement())


if __name__ == '__main__':
    unittest.main()
