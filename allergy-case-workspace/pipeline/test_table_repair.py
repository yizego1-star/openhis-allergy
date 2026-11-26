import unittest
from apply_table_repair import essential_uncertainty, injection_uncertainty_keys


class RepairReminderTests(unittest.TestCase):
    def test_short_uncertainty_marker_is_not_silently_accepted(self):
        self.assertEqual(injection_uncertainty_keys({'结束时间':'11:20/待核对','开始时间':'10:50','医生签名':'签名存在/字迹待人工核对'}),['结束时间'])
        self.assertTrue(essential_uncertainty({'字段':'既往治疗—其他','值':'待核对'}))
        self.assertFalse(essential_uncertainty({'字段':'联系人电话','值':'待人工核对'}))

    def test_empty_or_unsigned_does_not_invent_clinical_uncertainty(self):
        self.assertEqual(injection_uncertainty_keys({'医生签名':'签名存在/字迹待人工核对','备注':'原表空白'}),[])


if __name__ == '__main__':
    unittest.main()
