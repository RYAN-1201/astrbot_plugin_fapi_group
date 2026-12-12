import unittest

from database import DatabaseError, validate_table_prefix
from renderers import (
    mask_id,
    mask_name,
    render_balance,
    render_group_rates,
    render_service_status,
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

    def test_subscriptions_nested_plan(self):
        text = render_subscriptions(
            "用户",
            {
                "items": [
                    {
                        "plan": {
                            "id": 8,
                            "name": "生图体验年卡",
                            "daily_limit_usd": 10,
                            "total_limit_usd": None,
                        },
                        "status": "active",
                        "expires_at": "2027-11-19T00:00:00+08:00",
                    },
                    {
                        "plan": {
                            "id": 5,
                            "name": "个人开发者月卡",
                            "total_limit_usd": 120,
                        },
                        "status": "active",
                        "expires_at": "2026-12-18T00:00:00+08:00",
                    },
                ]
            },
        )
        self.assertIn("生图体验年卡", text)
        self.assertIn("每日额度：$10.00", text)
        self.assertIn("个人开发者月卡", text)
        self.assertIn("总额度：$120.00", text)
        self.assertNotIn("{'id':", text)

    def test_group_rates(self):
        text = render_group_rates(
            "用户",
            [
                {"name": "GPT--特惠组", "rate_multiplier": 0.05, "customized": False},
                {"name": "GPT--稳定组", "rate_multiplier": 0.08, "customized": True},
            ],
        )
        self.assertIn("GPT--特惠组", text)
        self.assertIn("0.05x", text)
        self.assertIn("0.08x", text)
        self.assertIn("个性", text)

    def test_group_availability(self):
        text = render_service_status(
            {
                "group": {
                    "12": {
                        "group_id": 12,
                        "group_name": "GPT--特惠组",
                        "available_count": 1,
                        "error_count": 0,
                        "rate_limit_count": 0,
                        "total_providers": 1,
                    },
                    "33": {
                        "group_id": 33,
                        "group_name": "GPT--生图组",
                        "available_count": 1,
                        "error_count": 0,
                        "rate_limit_count": 0,
                        "total_providers": 2,
                    },
                }
            }
        )
        self.assertIn("渠道状态", text)
        self.assertIn("GPT--特惠组", text)
        self.assertIn("🟢 正常", text)
        self.assertIn("GPT--生图组", text)
        self.assertIn("🟡 部分可用", text)
        self.assertIn("1/2", text)


class DatabaseTests(unittest.TestCase):
    def test_table_prefix(self):
        self.assertEqual(validate_table_prefix("astrbot_fapi"), "astrbot_fapi")

    def test_invalid_table_prefix(self):
        with self.assertRaises(DatabaseError):
            validate_table_prefix("bad-prefix")


if __name__ == "__main__":
    unittest.main()

