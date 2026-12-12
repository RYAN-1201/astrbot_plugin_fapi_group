import unittest

from database import DatabaseError, validate_table_prefix
from renderers import (
    mask_id,
    mask_name,
    render_balance,
    render_subscriptions,
    render_usage,
)


class RendererTests(unittest.TestCase):
    def test_masks(self):
        self.assertEqual(mask_name("alice"), "al***")
        self.assertEqual(mask_id(1024), "1**")

    def test_balance_exact(self):
        text = render_balance("张三", 12.5, show_exact=True, low_threshold=3)
        self.assertIn("$12.50", text)
        self.assertIn("余额充足", text)

    def test_balance_private_mode(self):
        text = render_balance("张三", 1.5, show_exact=False, low_threshold=3)
        self.assertNotIn("$1.50", text)
        self.assertIn("余额偏低", text)

    def test_usage_common_fields(self):
        text = render_usage(
            "张三",
            {"total_cost": 2.5, "request_count": 12, "total_tokens": 3456, "top_model": "gpt-test"},
        )
        self.assertIn("$2.50", text)
        self.assertIn("3,456", text)
        self.assertIn("gpt-test", text)

    def test_subscriptions_items(self):
        text = render_subscriptions(
            "张三",
            {"items": [{"plan_name": "Pro", "status": "active", "quota": 100, "used": 25}]},
        )
        self.assertIn("Pro", text)
        self.assertIn("$25.00 / $100.00", text)


class DatabaseTests(unittest.TestCase):
    def test_table_prefix(self):
        self.assertEqual(validate_table_prefix("astrbot_fapi"), "astrbot_fapi")

    def test_invalid_table_prefix(self):
        with self.assertRaises(DatabaseError):
            validate_table_prefix("bad-prefix")


if __name__ == "__main__":
    unittest.main()

