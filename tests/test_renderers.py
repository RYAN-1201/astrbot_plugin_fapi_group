import unittest

from database import DatabaseError, validate_table_prefix
from renderers import (
    mask_id,
    mask_name,
    render_account,
    render_balance,
    render_announcements,
    render_group_rates,
    render_service_status,
    render_subscriptions,
    render_usage,
    select_new_announcements,
)


class RendererTests(unittest.TestCase):
    def test_masks(self):
        self.assertEqual(mask_name("alice"), "al***")
        self.assertEqual(mask_id(1024), "1**")

    def test_balance_exact(self):
        text = render_balance("张三", 12.5, show_exact=True, low_threshold=3)
        self.assertIn("$12.50", text)
        self.assertIn("余额充足", text)

    def test_account_shows_full_user_id(self):
        text = render_account("张三", {"user_id": 1024, "username": "alice", "status": "active"})
        self.assertIn("用户 ID：**1024**", text)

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

    def test_usage_period_is_chinese(self):
        text = render_usage("张三", {"period": "month"})
        self.assertIn("统计周期：本月", text)
        self.assertNotIn("统计周期：month", text)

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

    def test_subscriptions_only_active_and_clean_html(self):
        text = render_subscriptions(
            "用户",
            {
                "items": [
                    {
                        "plan": {"name": "个人开发者<br />月卡", "total_limit_usd": 120},
                        "status": "active",
                        "total_limit_usd": 0,
                        "used_usd": 25,
                    },
                    {"plan": {"name": "旧套餐"}, "status": "expired"},
                ]
            },
        )
        self.assertIn("个人开发者 月卡", text)
        self.assertIn("$25.00 / $120.00", text)
        self.assertIn("生效中", text)
        self.assertNotIn("旧套餐", text)
        self.assertNotIn("<br", text)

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

    def test_new_announcement_selection(self):
        data = {
            "items": [
                {"id": 3, "title": "公告三", "created_at": "2026-12-12"},
                {"id": 2, "title": "公告二", "created_at": "2026-12-11"},
                {"id": 1, "title": "公告一", "created_at": "2026-12-10"},
            ]
        }
        first_run, cursor = select_new_announcements(data, "")
        self.assertEqual(first_run, [])
        self.assertEqual(cursor, "id:3")

        new_items, cursor = select_new_announcements(data, "id:1")
        self.assertEqual([item["id"] for item in new_items], [3, 2])
        self.assertEqual(cursor, "id:3")
        self.assertIn("公告三", render_announcements(new_items))

        unchanged, cursor = select_new_announcements(data, "id:3")
        self.assertEqual(unchanged, [])
        self.assertEqual(cursor, "id:3")

    def test_group_availability(self):
        text = render_service_status(
            [
                {
                    "id": 12,
                    "name": "GPT--特惠组",
                    "rate_multiplier": 0.05,
                    "availability": {
                        "success_count": 635,
                        "total_count": 647,
                        "availability_rate": 0.98145285935085,
                    },
                },
                {
                    "id": 33,
                    "name": "GPT--生图组",
                    "rate_multiplier": 1,
                    "availability": None,
                },
            ]
        )
        self.assertIn("分组可用性", text)
        self.assertIn("GPT--特惠组", text)
        self.assertIn("×0.05", text)
        self.assertIn("🟢 98.15%", text)
        self.assertIn("GPT--生图组", text)
        self.assertIn("⚪ 暂无探测", text)
        self.assertIn("不是上游供应商数量", text)


class DatabaseTests(unittest.TestCase):
    def test_table_prefix(self):
        self.assertEqual(validate_table_prefix("astrbot_fapi"), "astrbot_fapi")

    def test_invalid_table_prefix(self):
        with self.assertRaises(DatabaseError):
            validate_table_prefix("bad-prefix")


if __name__ == "__main__":
    unittest.main()

