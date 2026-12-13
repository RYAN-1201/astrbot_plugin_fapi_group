"""AstrBot 插件独立控制台 API。"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from astrbot.api import logger
from astrbot.api.web import error_response, json_response, request

from .database import DatabaseError
from .fapi_client import FApiError
from .renderers import announcement_body, as_float, as_int, list_items


PLUGIN_NAME = "astrbot_plugin_fapi_group"


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def _availability_payload(data: Any) -> dict[str, Any]:
    groups = list_items(data)
    groups.sort(key=lambda item: (as_int(item.get("sort_order")), as_int(item.get("id"))))
    rows: list[dict[str, Any]] = []
    rates: list[float] = []
    healthy = warning = failed = no_data = 0
    for item in groups:
        availability = item.get("availability") if isinstance(item.get("availability"), dict) else {}
        total = as_int(availability.get("total_count"))
        percent: float | None = None
        state = "none"
        if availability and total > 0:
            percent = as_float(availability.get("availability_rate"))
            if percent <= 1:
                percent *= 100
            rates.append(percent)
            if percent >= 95:
                state = "healthy"
                healthy += 1
            elif percent >= 80:
                state = "warning"
                warning += 1
            else:
                state = "failed"
                failed += 1
        else:
            no_data += 1
        rows.append(
            {
                "id": item.get("id"),
                "name": item.get("name") or f"分组 {item.get('id', '')}",
                "rate_multiplier": as_float(item.get("rate_multiplier")),
                "availability_rate": round(percent, 2) if percent is not None else None,
                "state": state,
                "success_count": as_int(availability.get("success_count")),
                "total_count": total,
                "last_status": availability.get("last_status") or "",
                "last_checked_at": availability.get("last_checked_at") or "",
            }
        )
    return {
        "groups": rows,
        "summary": {
            "total": len(rows),
            "probed": len(rates),
            "healthy": healthy,
            "warning": warning,
            "failed": failed,
            "no_data": no_data,
            "average_rate": round(sum(rates) / len(rates), 2) if rates else 0,
        },
    }


class FApiDashboardAPI:
    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin

    def register(self) -> None:
        routes = [
            ("/page/overview", self.overview, ["GET"], "F-API dashboard overview"),
            ("/page/availability", self.availability, ["GET"], "Group availability"),
            ("/page/announcements", self.announcements, ["GET"], "Announcements"),
            ("/page/targets", self.targets, ["GET"], "Push target groups"),
            ("/page/targets/update", self.update_target, ["POST"], "Update push target"),
            ("/page/logs", self.logs, ["GET"], "Recent plugin logs"),
            ("/page/config", self.get_config, ["GET"], "Push configuration"),
            ("/page/config/save", self.save_config, ["POST"], "Save push configuration"),
            ("/page/push/availability", self.push_availability, ["POST"], "Push availability now"),
            ("/page/push/announcements", self.push_announcements, ["POST"], "Check announcements now"),
            ("/page/rewards", self.rewards, ["GET"], "Reward system overview"),
            ("/page/rewards/config/save", self.save_reward_config, ["POST"], "Save reward configuration"),
            ("/page/rewards/prizes/save", self.save_prizes, ["POST"], "Save lottery prizes"),
            ("/page/rewards/records/deliver", self.deliver_prize, ["POST"], "Mark prize delivered"),
        ]
        for path, handler, methods, description in routes:
            self.plugin.context.register_web_api(
                f"/{PLUGIN_NAME}{path}", handler, methods, description
            )

    async def overview(self):
        try:
            self.plugin.storage.ensure_ready()
            targets = await self.plugin.storage.list_push_targets()
            stats = await self.plugin.storage.get_dashboard_stats(7)
            availability_data = await self.plugin.client.get_service_status()
            availability = _availability_payload(availability_data)
            return json_response(
                _jsonable(
                    {
                        "version": "0.7.0",
                        "database_ready": self.plugin.storage.ready,
                        "admin_api_ready": self.plugin.client.has_admin_api,
                        "target_count": len(targets),
                        "availability": availability,
                        "stats": stats,
                        "config": self._config_payload(),
                    }
                )
            )
        except (DatabaseError, FApiError) as exc:
            return error_response(str(exc), status_code=503)

    async def availability(self):
        try:
            return json_response(_availability_payload(await self.plugin.client.get_service_status()))
        except FApiError as exc:
            return error_response(str(exc), status_code=exc.status or 502)

    async def announcements(self):
        if not self.plugin.client.has_admin_api:
            return error_response("管理员 API Key 未配置", status_code=400)
        try:
            items = list_items(await self.plugin.client.get_announcements())
            return json_response({"items": _jsonable([
                {**item, "display_content": announcement_body(item)} for item in items
            ])})
        except FApiError as exc:
            return error_response(str(exc), status_code=exc.status or 502)

    async def targets(self):
        try:
            return json_response({"items": _jsonable(await self.plugin.storage.list_push_targets())})
        except DatabaseError as exc:
            return error_response(str(exc), status_code=503)

    async def update_target(self):
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("请求体格式错误", status_code=400)
        group_id = str(payload.get("group_id") or "").strip()
        if not group_id:
            return error_response("缺少群 ID", status_code=400)
        try:
            updated = await self.plugin.storage.set_group_push_enabled(
                group_id,
                availability_enabled=bool(payload.get("availability_enabled", True)),
                announcement_enabled=bool(payload.get("announcement_enabled", True)),
            )
            if not updated:
                return error_response("群记录不存在", status_code=404)
            return json_response({"ok": True})
        except DatabaseError as exc:
            return error_response(str(exc), status_code=503)

    async def logs(self):
        try:
            limit = max(1, min(request.query.get("limit", 50, type=int), 200))
            return json_response({"items": _jsonable(await self.plugin.storage.list_recent_logs(limit))})
        except DatabaseError as exc:
            return error_response(str(exc), status_code=503)

    def _config_payload(self) -> dict[str, Any]:
        return {
            "enable_availability_auto_push": self.plugin.enable_availability_auto_push,
            "availability_push_interval_minutes": self.plugin.availability_push_interval_seconds // 60,
            "enable_announcement_auto_push": self.plugin.enable_announcement_auto_push,
            "announcement_check_interval_minutes": self.plugin.announcement_check_interval_seconds // 60,
            "enable_markdown": self.plugin.enable_markdown,
            "enable_anti_spam": self.plugin.enable_anti_spam,
            "spam_window_seconds": self.plugin.spam_window_seconds,
            "spam_max_actions": self.plugin.spam_max_actions,
            "spam_block_seconds": self.plugin.spam_block_seconds,
            "spam_notice_cooldown_seconds": self.plugin.spam_notice_cooldown_seconds,
            "admin_api_ready": self.plugin.client.has_admin_api,
        }

    async def get_config(self):
        return json_response(self._config_payload())

    async def save_config(self):
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("请求体格式错误", status_code=400)
        try:
            saved = await self.plugin.apply_push_config(payload)
            return json_response({"ok": True, "config": saved})
        except (TypeError, ValueError) as exc:
            return error_response(f"配置值格式错误: {exc}", status_code=400)
        except Exception as exc:
            logger.exception("F-API 控制台保存配置失败")
            return error_response(f"保存配置失败: {exc}", status_code=500)

    async def push_availability(self):
        try:
            result = await self.plugin._push_availability_once()
            return json_response({"ok": True, **result})
        except (DatabaseError, FApiError) as exc:
            return error_response(str(exc), status_code=503)

    async def push_announcements(self):
        if not self.plugin.client.has_admin_api:
            return error_response("管理员 API Key 未配置", status_code=400)
        try:
            result = await self.plugin._push_announcements_once()
            return json_response({"ok": True, **result})
        except (DatabaseError, FApiError) as exc:
            return error_response(str(exc), status_code=503)

    def _reward_config_payload(self) -> dict[str, Any]:
        return {
            "enable_reward_system": self.plugin.enable_reward_system,
            "checkin_min_points": self.plugin.checkin_min_points,
            "checkin_max_points": self.plugin.checkin_max_points,
            "checkin_streak_bonus": self.plugin.checkin_streak_bonus,
            "checkin_streak_bonus_cap": self.plugin.checkin_streak_bonus_cap,
            "lottery_cost_points": self.plugin.lottery_cost_points,
            "lottery_daily_limit": self.plugin.lottery_daily_limit,
            "reward_timezone": self.plugin.reward_timezone_name,
        }

    async def rewards(self):
        try:
            day_key, _ = self.plugin._reward_dates()
            return json_response(
                _jsonable(
                    {
                        "stats": await self.plugin.storage.get_reward_stats(day_key),
                        "prizes": await self.plugin.storage.list_lottery_prizes(),
                        "records": await self.plugin.storage.list_lottery_records(100),
                        "config": self._reward_config_payload(),
                    }
                )
            )
        except DatabaseError as exc:
            return error_response(str(exc), status_code=503)

    async def save_reward_config(self):
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("请求体格式错误", status_code=400)
        try:
            saved = await self.plugin.apply_reward_config(payload)
            return json_response({"ok": True, "config": saved})
        except (TypeError, ValueError) as exc:
            return error_response(f"配置值格式错误: {exc}", status_code=400)
        except Exception as exc:
            logger.exception("F-API 控制台保存积分配置失败")
            return error_response(f"保存配置失败: {exc}", status_code=500)

    async def save_prizes(self):
        payload = await request.json(default={})
        items = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            return error_response("奖池数据格式错误", status_code=400)
        if any(
            isinstance(item, dict) and str(item.get("prize_type") or "") == "balance"
            for item in items
        ) and not self.plugin.client.has_admin_api:
            return error_response("站内余额奖项需要先配置管理员 API Key", status_code=400)
        try:
            prizes = await self.plugin.storage.replace_lottery_prizes(items)
            return json_response({"ok": True, "items": _jsonable(prizes)})
        except DatabaseError as exc:
            return error_response(str(exc), status_code=400)

    async def deliver_prize(self):
        payload = await request.json(default={})
        try:
            record_id = int(payload.get("record_id")) if isinstance(payload, dict) else 0
        except (TypeError, ValueError):
            record_id = 0
        if record_id <= 0:
            return error_response("抽奖记录 ID 无效", status_code=400)
        try:
            record = await self.plugin.storage.get_lottery_record(record_id)
            if not record:
                return error_response("抽奖记录不存在", status_code=404)
            if "credited" in payload:
                if type(payload["credited"]) is not bool:
                    return error_response("核对结果无效", status_code=400)
                if not await self.plugin.storage.reconcile_balance_delivery(record_id, payload["credited"]):
                    return error_response("发放记录已变化，请刷新后再核对", status_code=409)
                return json_response({"ok": True})
            if str(record.get("prize_type") or "") == "balance":
                result = await self.plugin.deliver_balance_prize(record_id)
                if not result.get("ok"):
                    return error_response(
                        str(result.get("message") or "站内余额发放失败"),
                        status_code=503,
                    )
                return json_response({"ok": True, "delivery": _jsonable(result)})
            updated = await self.plugin.storage.mark_lottery_delivered(record_id)
            if not updated:
                return error_response("记录不存在或已经发放", status_code=404)
            return json_response({"ok": True})
        except DatabaseError as exc:
            return error_response(str(exc), status_code=503)
