import unittest
from decimal import Decimal
from clinic_app.deploy_allergy_catalog import load_manifest, rows, statement, BASE, PHARMACY


class AllergyCatalogTests(unittest.TestCase):
    def setUp(self): self.data = load_manifest()

    def test_counts_and_unique_ids(self):
        self.assertEqual([len(self.data[k]) for k in ('medications','services','references')], [8,14,9])
        records = rows(self.data)
        ids = [(table, fields['id']) for table, fields in records]
        self.assertEqual(len(ids), len(set(ids)))

    def test_no_patient_order_or_role_write(self):
        tables = {table for table, _ in rows(self.data)}
        self.assertEqual(tables, {'ter_concept','cus_supplier','med_medication_definition',
            'adm_charge_item_definition','wkf_inventory_item','wkf_activity_definition'})
        script = statement(self.data)
        self.assertNotIn('UPDATE ', script)
        self.assertNotIn('DELETE ', script)
        self.assertIn('ON CONFLICT(id) DO NOTHING', script)
        self.assertIn('pg_advisory_xact_lock', script)

    def test_no_auto_dose_or_real_codes(self):
        for table, fields in rows(self.data):
            if table != 'med_medication_definition': continue
            self.assertTrue(fields['name'].endswith('（模拟）'))
            self.assertFalse(fields['yb_match_flag'])
            for key in ('dose','rate_code','approval_number','yb_no','national_drug_code'):
                self.assertNotIn(key, fields)

    def test_stock_and_lot_pricing_match(self):
        records = rows(self.data)
        for table, fields in records:
            if table == 'adm_charge_item_definition': self.assertEqual(fields['price_value'], 0)
            if table != 'wkf_inventory_item': continue
            self.assertEqual(fields['location_id'], PHARMACY)
            self.assertTrue(fields['lot_number'].startswith('SIM-ALLERGY-'))
            prices = [f for t,f in records if t=='adm_charge_item_definition' and
                f['instance_id']==fields['item_id'] and f['lot_no']==fields['lot_number']]
            self.assertEqual({x['price_type_code'] for x in prices}, {'LOT_NUMBER_COST','LOT_NUMBER_PRICE'})

    def test_spray_and_tablet_conversion(self):
        meds = {f['id']:f for t,f in rows(self.data) if t=='med_medication_definition'}
        tablet = meds[BASE+1]
        self.assertEqual(Decimal(10)/Decimal(tablet['dose_unit_ratio']), 1)  # 10mg=1片
        nasal = meds[BASE+5]
        self.assertEqual(Decimal(200)/Decimal(nasal['dose_unit_ratio']), 4)  # 200μg=4喷
        self.assertEqual(nasal['package_unit_ratio'], 120)  # 1瓶=120喷
        self.assertEqual(nasal['part_attribute_enum'], '2')  # 整瓶不拆
        self.assertEqual(nasal['method_code'], 'ALLERGY-INTRANASAL')

    def test_references_not_executable(self):
        names = {f.get('name') for _,f in rows(self.data)}
        for item in self.data['references']:
            self.assertNotIn(item['name']+'（模拟）', names)
        self.assertEqual(len([f for t,f in rows(self.data) if t=='wkf_activity_definition']), 14)

    def test_sources_and_species_are_explicit(self):
        services = {x['key']:x for x in self.data['services']}
        self.assertIn('pteronyssinus', services['d1']['warnings'])
        self.assertIn('farinae', services['d2']['warnings'])
        for item in self.data['medications'] + self.data['services']:
            self.assertTrue(item['sources'])
            self.assertTrue(item['warnings'])


if __name__ == '__main__': unittest.main()
