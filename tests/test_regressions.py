"""Exercise real plugin handlers with isolated AstrBot, QQ and HTTP boundaries."""

import asyncio
from collections import deque
from datetime import datetime, timezone
import importlib
import json
from pathlib import Path
import sqlite3
import sys
import time
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch


def load_plugin():
    pkg = ModuleType("fapi_test_plugin")
    pkg.__path__ = [str(Path(__file__).resolve().parents[1])]
    filters = MagicMock()
    filters.command = filters.button_action = filters.event_message_type = lambda *a, **kw: lambda f: f
    api = ModuleType("astrbot.api")
    api.logger = MagicMock()
    api.AstrBotConfig = dict
    api.message_components = MagicMock()
    with patch.dict(sys.modules, {
        pkg.__name__: pkg, "astrbot": SimpleNamespace(api=api), "astrbot.api": api,
        "astrbot.api.message_components": api.message_components,
        "astrbot.api.event": SimpleNamespace(filter=filters, AstrMessageEvent=object, MessageChain=MagicMock()),
        "astrbot.api.star": SimpleNamespace(Context=object, Star=object), "astrbot.api.web": MagicMock(),
    }):
        return importlib.import_module(pkg.__name__ + ".main")


mod = load_plugin()


def notice(n, **kw):
    return {"id": n, "title": f"消息{n}", "status": "active", **kw}


class PluginTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        p = self.p = mod.FApiGroupPlugin.__new__(mod.FApiGroupPlugin)
        p.storage = AsyncMock()
        p.storage.ensure_ready = MagicMock()
        p.client = AsyncMock()
        p.client.has_admin_api = True
        p._announcement_lock = asyncio.Lock()
        self.group = dict(group_id="g", unified_msg_origin="qq:g")
        p.storage.list_push_targets.return_value = [self.group]

        async def save(group, cursor, seen):
            self.group.update(last_announcement_key=cursor, announcement_seen=json.dumps(sorted(seen)))

        p.storage.set_announcement_cursor.side_effect = save
        p._send_group_push = AsyncMock(side_effect=lambda *args: None)
        p._log_action = AsyncMock()
        p._result = lambda event, text, *args: text
        p.enable_reward_system = True
        p.enable_buttons = False
        p.lottery_cost_points = p.lottery_daily_limit = 10
        p._reward_dates = lambda: ("2026-12-13", "2026-12-12")
        self.event = SimpleNamespace(get_sender_id=lambda: "qq", get_group_id=lambda: "g")
        p.storage.list_lottery_prizes.return_value = [
            dict(prize_type="balance", name="余额奖", weight=20),
            dict(prize_type="none", name="谢谢参与", weight=80),
        ]
        p.storage.get_lottery_record.return_value = dict(
            status="pending", openid="qq", fapi_user_id=7, prize_type="balance", prize_value=1.25,
        )
        p.client.get_bound_user.return_value = {"user_id": 7, "qq": "qq"}

    async def test_sender_name_uses_raw_nickname_before_id(self):
        event = SimpleNamespace(
            get_sender_name=lambda: "用户",
            get_sender_id=lambda: "openid-123",
            message_obj=SimpleNamespace(
                sender=None,
                raw_message={"sender": {"card": "群名片", "nickname": "QQ昵称"}},
            ),
        )
        self.assertEqual(self.p._sender_name(event), "群名片")

    async def test_sender_name_falls_back_to_sender_id(self):
        event = SimpleNamespace(
            get_sender_name=lambda: "用户",
            get_sender_id=lambda: "openid-123",
            message_obj=SimpleNamespace(sender=None, raw_message={}),
        )
        self.assertEqual(self.p._sender_name(event), "openid-123")

    async def test_speech_ranking_delivers_and_publishes_once(self):
        p = self.p
        p._speech_ranking_lock = asyncio.Lock()
        p.reward_timezone = timezone.utc
        p.speech_ranking_limit = 10
        p.speech_balance_rewards = [1.0, 0.5]
        p.storage.list_push_targets.return_value = [
            {"group_id": "g", "unified_msg_origin": "qq:g"}
        ]
        p.storage.create_speech_ranking_run.side_effect = [
            {"published_at": None}, {"published_at": "2026-12-13 23:00:01"}
        ]
        p.storage.get_speech_ranking.return_value = [
            {"openid": "qq", "display_name": "张三", "message_count": 25}
        ]
        p.storage.create_speech_reward.return_value = {
            "id": 9, "status": "pending", "openid": "qq",
            "display_name": "张三", "message_count": 25, "balance_amount": 1.0,
        }
        p.client.get_bound_user.return_value = {"user_id": 7, "qq": "qq"}
        p._send_group_push = AsyncMock()

        now = datetime(2026, 12, 13, 23, 0, tzinfo=timezone.utc)
        first = await p._publish_speech_rankings(now)
        second = await p._publish_speech_rankings(now)

        self.assertEqual(first["sent"], 1)
        self.assertEqual(second["skipped"], 1)
        p.client.add_speech_reward_balance.assert_awaited_once_with(
            7,
            1.0,
            reward_record_id=9,
            notes="2026-12-13 群 g 发言榜第 1 名奖励",
        )
        sent_text = p._send_group_push.await_args.args[1]
        self.assertIn("张三", sent_text)
        self.assertIn("25 条", sent_text)
        self.assertIn("+$1", sent_text)
        p.storage.mark_speech_ranking_run.assert_awaited_once_with(
            "2026-12-13", "g", published=True
        )

    async def test_visible_only_and_manual_latest(self):
        date = "2026-12-13T08:00:00+08:00"
        rows = [notice(1), notice(2, starts_at=date), notice(3, ends_at=date),
                notice(4, status="draft"), notice(5, status="archived"),
                notice(6, targeting={"any_of": [{}]}), notice(7, starts_at="bad"),
                notice(8, starts_at="2026-12-14T00:00:00Z")]
        items = mod.public_announcements(rows, datetime(2026, 12, 13, tzinfo=timezone.utc))
        self.assertEqual([a["id"] for a in items], [2, 1])
        self.assertNotIn("消息1", mod.render_announcements(items))

    async def test_latest_full_text_query_and_push_once(self):
        p = self.p
        self.group["last_announcement_key"] = "id:39"
        body = "开头。\n\n" + "正文。" * 130 + "\n\n最后一段。"
        p.client.get_active_announcements.return_value = [notice(39), notice(40, content=body)]
        manual = await p._announcements_result(self.event)
        await p._push_announcements_once()
        await p._push_announcements_once()
        p._send_group_push.assert_awaited_once()
        for text in (manual, p._send_group_push.await_args.args[1]):
            self.assertEqual(text.count(body), 1)
            self.assertNotIn("消息39", text)

    async def test_first_empty_then_scheduled_and_concurrent(self):
        p = self.p
        p.client.get_active_announcements.return_value = []
        await p._push_announcements_once()
        p._send_group_push.assert_not_awaited()
        p.client.get_active_announcements.return_value = [notice(3)]
        async def send(*args):
            await asyncio.sleep(0)
        p._send_group_push.side_effect = send
        await asyncio.gather(p._push_announcements_once(), p._push_announcements_once())
        p._send_group_push.assert_awaited_once()
        p.client.get_active_announcements.return_value = [notice(3), notice(2)]
        await p._push_announcements_once()
        self.assertIn("消息2", p._send_group_push.await_args.args[1])
        self.assertNotIn("消息3", p._send_group_push.await_args.args[1])

    async def test_deleted_latest_and_legacy_cursor(self):
        p = self.p
        self.group["last_announcement_key"] = "id:5"
        p.client.get_active_announcements.return_value = [notice(4), notice(3)]
        await p._push_announcements_once()
        p._send_group_push.assert_not_awaited()
        p.client.get_active_announcements.return_value = [notice(6), notice(4)]
        await p._push_announcements_once()
        p.client.get_active_announcements.return_value = [notice(4)]
        await p._push_announcements_once()
        p._send_group_push.assert_awaited_once()
        self.assertNotIn("消息4", p._send_group_push.await_args.args[1])

    async def test_batch_failure_only_retries_unsent(self):
        p = self.p
        self.group["last_announcement_key"] = "id:1"
        p.client.get_active_announcements.return_value = [notice(i) for i in range(1, 9)]
        p._send_group_push.side_effect = [None, RuntimeError("QQ"), None]
        self.assertEqual((await p._push_announcements_once())["failed"], 1)
        self.assertEqual((await p._push_announcements_once())["sent"], 1)
        self.assertEqual((await p._push_announcements_once())["sent"], 0)
        last = p._send_group_push.await_args.args[1]
        self.assertEqual(last.count("## "), 2)
        self.assertIn("消息2", last)
        self.assertNotIn("消息1", last)

    async def test_spam_cleanup_preserves_active_block(self):
        p = self.p
        p.enable_anti_spam = True
        p.spam_window_seconds, p.spam_max_actions = 10, 5
        p.spam_block_seconds, p.spam_notice_cooldown_seconds = 60, 15
        p._spam_events = {("g", i): deque([time.monotonic()]) for i in range(3000)}
        p._spam_blocked_until, p._spam_notice_at = {}, {}
        results = [p._consume_user_action(self.event)[0] for _ in range(7)]
        self.assertEqual(results, [True]*5 + [False, False])
        p._cleanup_spam_state(time.monotonic()+121)
        self.assertEqual(p._spam_blocked_until, {})

    async def test_pool_odds_match_eligibility(self):
        p = self.p
        self.assertIn("20.00%", await p._prize_pool_result(self.event))
        p.client.get_bound_user.side_effect = mod.FApiError("unbound", "QQ_NOT_BOUND", 404)
        text = await p._prize_pool_result(self.event)
        self.assertNotIn("余额奖 |", text)
        self.assertIn("100.00%", text)

    async def test_no_cached_binding_or_charge_on_lookup_failure(self):
        p = self.p
        p.client.get_bound_user.side_effect = mod.FApiError("timeout", "TIMEOUT")
        self.assertIn("未扣积分", await p._lottery_result(self.event))
        p.storage.draw_lottery.assert_not_awaited()
        p.storage.get_user.assert_not_awaited()

    async def test_rebind_blocks_delivery(self):
        p = self.p
        p.client.get_bound_user.return_value = {"user_id": 8}
        self.assertFalse((await p.deliver_balance_prize(10))["ok"])
        p.client.add_user_balance.assert_not_awaited()
        p.storage.mark_lottery_delivery_failed.assert_awaited_once()

    async def test_uncertain_write_requires_review(self):
        p = self.p
        p.client.add_user_balance.side_effect = mod.FApiError("timeout", "TIMEOUT")
        result = await p.deliver_balance_prize(10)
        self.assertTrue(result["review"])
        p.storage.mark_lottery_delivery_failed.assert_awaited_once_with(10, "timeout", review=True)
        p.storage.mark_lottery_delivered.assert_not_awaited()

    async def test_only_one_delivery_claim_wins(self):
        p = self.p
        p.storage.claim_balance_delivery.side_effect = [True, False]
        await asyncio.gather(p.deliver_balance_prize(10), p.deliver_balance_prize(10))
        p.client.add_user_balance.assert_awaited_once()
        p.storage.mark_lottery_delivered.assert_awaited_once_with(10)

    async def test_sql_status_transitions_and_cross_day_counts(self):
        # Execute actual statements in memory, translating only the MySQL dialect.
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.create_function("IF", 3, lambda condition, a, b: a if condition else b)
        db.executescript('''
            CREATE TABLE astrbot_fapi_points_accounts(points, total_earned, total_spent, last_checkin_date);
            CREATE TABLE astrbot_fapi_lottery_records(id, prize_type, status, draw_date, delivery_error, delivery_started_at, delivered_at);
            INSERT INTO astrbot_fapi_lottery_records VALUES
            (1,'balance','pending','2026-12-12',NULL,NULL,NULL),
            (2,'item','pending','2026-12-13',NULL,NULL,NULL);
        ''')
        storage = mod.MySQLStorage({})

        def run(sql, args):
            sql = sql.replace("%s", "?").replace("UTC_TIMESTAMP(6)", "1000").replace("INTERVAL 10 MINUTE", "600")
            return db.execute(sql, args)

        async def execute(sql, args):
            return run(sql, args).rowcount

        async def fetch(sql, args):
            return dict(run(sql, args).fetchone())

        storage._execute, storage._fetchone = execute, fetch
        stats = await storage.get_reward_stats("2026-12-13")
        self.assertEqual((stats["draws_today"], stats["pending_items"]), (1, 2))
        self.assertTrue(await storage.claim_balance_delivery(1))
        self.assertFalse(await storage.claim_balance_delivery(1))
        self.assertFalse(await storage.reconcile_balance_delivery(1, False))
        self.assertTrue(await storage.mark_lottery_delivery_failed(1, "timeout", review=True))
        self.assertFalse(await storage.claim_balance_delivery(1))
        self.assertTrue(await storage.reconcile_balance_delivery(1, False))
        self.assertTrue(await storage.claim_balance_delivery(1))
        self.assertTrue(await storage.mark_lottery_delivered(1))
        self.assertFalse(await storage.claim_balance_delivery(1))
        self.assertFalse(await storage.claim_balance_delivery(2))
        self.assertTrue(await storage.mark_lottery_delivered(2))
        self.assertEqual((await storage.get_reward_stats("2026-12-13"))["pending_items"], 0)
