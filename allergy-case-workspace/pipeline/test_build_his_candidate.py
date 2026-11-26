import unittest

from build_his_candidate import is_unselected_template_event


class TemplatePromotionTests(unittest.TestCase):
    def test_unchecked_choices_are_not_clinical_actions(self):
        self.assertTrue(is_unselected_template_event({
            "source_text": "☐氯雷他定 ☐孟鲁司特钠",
            "data": {"本次治疗": "☐氯雷他定 ☐孟鲁司特钠"},
        }))
        self.assertTrue(is_unselected_template_event({
            "source_text": "注射记录 1 2 3",
            "data": {"table_rows": ["1", "2", "3"], "status": "blank_template_no_recorded_values"},
        }))
        self.assertFalse(is_unselected_template_event({
            "source_text": "☑氯雷他定 ☐孟鲁司特钠",
            "data": {"本次治疗": "☑氯雷他定"},
        }))
        self.assertFalse(is_unselected_template_event({
            "source_text": "☐食物过敏：荨麻疹",
            "data": {"个人过敏史": "☐食物过敏：荨麻疹"},
        }))


if __name__ == "__main__":
    unittest.main()
