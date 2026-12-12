from __future__ import annotations

import asyncio
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star
import astrbot.api.message_components as Comp

from .database import DatabaseError, MySQLStorage, UserPreferences
from .fapi_client import FApiClient, FApiError
from .renderers import (
    md_escape,
    money,
    render_account,
    render_announcements,
    render_balance,
    render_group_rates,
    render_checkin,
    render_lottery,
    render_points,
    render_prize_pool,
    render_service_status,
    render_subscriptions,
    render_usage,
    select_new_announcements,
    user_label,
)
from .webui import FApiDashboardAPI


GROUP_MESSAGE = filter.EventMessageType.GROUP_MESSAGE


def _resolve_reward_timezone(value: str):
    name = str(value or "Asia/Shanghai").strip()
    fixed_offsets = {
        "Asia/Shanghai": 8,
        "Asia/Chongqing": 8,
        "Asia/Hong_Kong": 8,
        "Asia/Taipei": 8,
        "UTC": 0,
    }
    if name in fixed_offsets:
        return timezone(timedelta(hours=fixed_offsets[name]))
    match = re.fullmatch(r"UTC([+-])(\d{1,2})(?::?(\d{2}))?", name, flags=re.IGNORECASE)
    if match:
        hours = int(match.group(2))
        minutes = int(match.group(3) or 0)
        if hours > 14 or minutes > 59:
            raise ValueError("时区偏移范围无效")
        offset = timedelta(hours=hours, minutes=minutes)
        if match.group(1) == "-":
            offset = -offset
        return timezone(offset)
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError("时区名称无效") from exc


class FApiGroupPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.website_url = str(config.get("website_url", "https://www.f-api.site")).rstrip("/")
        self.enable_markdown = bool(config.get("enable_markdown", True))
        self.enable_buttons = bool(config.get("enable_buttons", True))
        self.show_exact_balance = bool(config.get("show_exact_balance", False))
        self.low_balance_threshold = float(config.get("low_balance_threshold", 3.0))
        self.confirm_seconds = int(config.get("unbind_confirm_seconds", 60))
        self.button_cooldown_seconds = max(float(config.get("button_cooldown_seconds", 2.0)), 0.0)
        self.help_text = str(config.get("help_text", "")).strip()
        self.enable_availability_auto_push = bool(config.get("enable_availability_auto_push", True))
        self.availability_push_interval_seconds = max(
            5,
            min(int(config.get("availability_push_interval_minutes", 60)), 1440),
        ) * 60
        self.enable_announcement_auto_push = bool(config.get("enable_announcement_auto_push", True))
        self.announcement_check_interval_seconds = max(
            1,
            min(int(config.get("announcement_check_interval_minutes", 5)), 1440),
        ) * 60
        self.enable_reward_system = bool(config.get("enable_reward_system", True))
        self.checkin_min_points = max(0, min(int(config.get("checkin_min_points", 5)), 1000000))
        self.checkin_max_points = max(
            self.checkin_min_points,
            min(int(config.get("checkin_max_points", 15)), 1000000),
        )
        self.checkin_streak_bonus = max(0, min(int(config.get("checkin_streak_bonus", 2)), 100000))
        self.checkin_streak_bonus_cap = max(
            0, min(int(config.get("checkin_streak_bonus_cap", 20)), 1000000)
        )
        self.lottery_cost_points = max(0, min(int(config.get("lottery_cost_points", 10)), 1000000))
        self.lottery_daily_limit = max(1, min(int(config.get("lottery_daily_limit", 10)), 1000))
        self.reward_timezone_name = str(config.get("reward_timezone", "Asia/Shanghai") or "Asia/Shanghai")
        try:
            self.reward_timezone = _resolve_reward_timezone(self.reward_timezone_name)
        except ValueError:
            self.reward_timezone_name = "Asia/Shanghai"
            self.reward_timezone = _resolve_reward_timezone(self.reward_timezone_name)
        self._button_clicks: dict[tuple[str, str, str], float] = {}
        self._group_touch_at: dict[str, float] = {}
        self._auto_push_tasks: list[asyncio.Task[Any]] = []
        self.client = FApiClient(
            base_url=str(config.get("api_base_url", "https://www.f-api.site")),
            qq_bot_token=str(config.get("qq_bot_token", "")),
            admin_api_key=str(config.get("admin_api_key", "")),
            timeout=int(config.get("request_timeout", 10)),
        )
        self.storage = MySQLStorage(config)
        self.dashboard_api = FApiDashboardAPI(self)
        self.dashboard_api.register()

    async def initialize(self):
        try:
            await self.storage.initialize()
            logger.info(
                "F-API 群用户助手已连接远程 MySQL: %s:%s/%s",
                self.storage.host,
                self.storage.port,
                self.storage.database,
            )
            self._start_auto_push_tasks()
        except DatabaseError as exc:
            logger.error("F-API 群用户助手 MySQL 初始化失败: %s", exc)

    def _start_auto_push_tasks(self) -> None:
        if self._auto_push_tasks:
            return
        if self.enable_availability_auto_push:
            self._auto_push_tasks.append(asyncio.create_task(self._availability_push_loop()))
            logger.info(
                "分组可用性自动推送已启用，周期 %s 分钟",
                self.availability_push_interval_seconds // 60,
            )
        if self.enable_announcement_auto_push:
            if self.client.has_admin_api:
                self._auto_push_tasks.append(asyncio.create_task(self._announcement_push_loop()))
                logger.info(
                    "新公告自动推送已启用，检查周期 %s 分钟",
                    self.announcement_check_interval_seconds // 60,
                )
            else:
                logger.warning("新公告自动推送未启动：管理员 API Key 未配置")

    async def _stop_auto_push_tasks(self) -> None:
        for task in self._auto_push_tasks:
            task.cancel()
        if self._auto_push_tasks:
            await asyncio.gather(*self._auto_push_tasks, return_exceptions=True)
        self._auto_push_tasks.clear()

    async def apply_push_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        availability_enabled = bool(
            payload.get("enable_availability_auto_push", self.enable_availability_auto_push)
        )
        announcement_enabled = bool(
            payload.get("enable_announcement_auto_push", self.enable_announcement_auto_push)
        )
        availability_minutes = max(
            5,
            min(int(payload.get("availability_push_interval_minutes", 60)), 1440),
        )
        announcement_minutes = max(
            1,
            min(int(payload.get("announcement_check_interval_minutes", 5)), 1440),
        )
        updates = {
            "enable_availability_auto_push": availability_enabled,
            "availability_push_interval_minutes": availability_minutes,
            "enable_announcement_auto_push": announcement_enabled,
            "announcement_check_interval_minutes": announcement_minutes,
        }
        self.config.update(updates)
        save_async = getattr(self.config, "save_config_async", None)
        if callable(save_async):
            await save_async()
        else:
            save_sync = getattr(self.config, "save_config", None)
            if callable(save_sync):
                await asyncio.to_thread(save_sync)

        self.enable_availability_auto_push = availability_enabled
        self.availability_push_interval_seconds = availability_minutes * 60
        self.enable_announcement_auto_push = announcement_enabled
        self.announcement_check_interval_seconds = announcement_minutes * 60
        await self._stop_auto_push_tasks()
        self._start_auto_push_tasks()
        return updates

    async def apply_reward_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        enabled = bool(payload.get("enable_reward_system", self.enable_reward_system))
        minimum = max(0, min(int(payload.get("checkin_min_points", self.checkin_min_points)), 1000000))
        maximum = max(minimum, min(int(payload.get("checkin_max_points", self.checkin_max_points)), 1000000))
        streak_bonus = max(
            0, min(int(payload.get("checkin_streak_bonus", self.checkin_streak_bonus)), 100000)
        )
        streak_cap = max(
            0,
            min(int(payload.get("checkin_streak_bonus_cap", self.checkin_streak_bonus_cap)), 1000000),
        )
        lottery_cost = max(
            0, min(int(payload.get("lottery_cost_points", self.lottery_cost_points)), 1000000)
        )
        daily_limit = max(
            1, min(int(payload.get("lottery_daily_limit", self.lottery_daily_limit)), 1000)
        )
        timezone_name = str(payload.get("reward_timezone", self.reward_timezone_name) or "Asia/Shanghai")
        timezone_value = _resolve_reward_timezone(timezone_name)
        updates = {
            "enable_reward_system": enabled,
            "checkin_min_points": minimum,
            "checkin_max_points": maximum,
            "checkin_streak_bonus": streak_bonus,
            "checkin_streak_bonus_cap": streak_cap,
            "lottery_cost_points": lottery_cost,
            "lottery_daily_limit": daily_limit,
            "reward_timezone": timezone_name,
        }
        self.config.update(updates)
        save_async = getattr(self.config, "save_config_async", None)
        if callable(save_async):
            await save_async()
        else:
            save_sync = getattr(self.config, "save_config", None)
            if callable(save_sync):
                await asyncio.to_thread(save_sync)
        self.enable_reward_system = enabled
        self.checkin_min_points = minimum
        self.checkin_max_points = maximum
        self.checkin_streak_bonus = streak_bonus
        self.checkin_streak_bonus_cap = streak_cap
        self.lottery_cost_points = lottery_cost
        self.lottery_daily_limit = daily_limit
        self.reward_timezone_name = timezone_name
        self.reward_timezone = timezone_value
        return updates

    def _reward_dates(self) -> tuple[str, str]:
        today = datetime.now(self.reward_timezone).date()
        return today.isoformat(), (today - timedelta(days=1)).isoformat()

    async def _remember_group(self, event: AstrMessageEvent) -> None:
        group_id = self._group_id(event)
        origin = str(getattr(event, "unified_msg_origin", "") or "").strip()
        if not group_id or not origin:
            return
        cache_key = f"{group_id}|{origin}"
        now = time.monotonic()
        if now - self._group_touch_at.get(cache_key, 0.0) < 600:
            return
        try:
            await self.storage.remember_group(group_id, origin)
            self._group_touch_at[cache_key] = now
        except DatabaseError as exc:
            logger.warning("记录自动推送群失败: %s", exc)

    async def _send_group_push(self, unified_msg_origin: str, text: str) -> None:
        chain = MessageChain().message(text)
        if hasattr(chain, "use_markdown_"):
            chain.use_markdown_ = self.enable_markdown
        await self.context.send_message(unified_msg_origin, chain)

    async def _push_availability_once(self) -> dict[str, int]:
        targets = await self.storage.list_push_targets("availability")
        if not targets:
            return {"sent": 0, "total": 0, "failed": 0}
        text = render_service_status(await self.client.get_service_status())
        sent = 0
        failed = 0
        for target in targets:
            group_id = str(target.get("group_id") or "")
            origin = str(target.get("unified_msg_origin") or "")
            if not origin:
                continue
            try:
                await self._send_group_push(origin, text)
                await self.storage.mark_group_push_result(group_id, "availability")
                sent += 1
            except Exception as exc:
                failed += 1
                try:
                    await self.storage.mark_group_push_result(
                        group_id, "availability", error=str(exc)
                    )
                except DatabaseError:
                    pass
                logger.warning("分组可用性自动推送失败 group=%s: %s", target.get("group_id"), exc)
        logger.info("分组可用性自动推送完成: %s/%s 个群", sent, len(targets))
        return {"sent": sent, "total": len(targets), "failed": failed}

    async def _push_announcements_once(self) -> dict[str, int]:
        targets = await self.storage.list_push_targets("announcement")
        if not targets:
            return {"sent": 0, "total": 0, "initialized": 0, "failed": 0}
        data = await self.client.get_announcements()
        sent = 0
        initialized = 0
        failed = 0
        for target in targets:
            group_id = str(target.get("group_id") or "")
            origin = str(target.get("unified_msg_origin") or "")
            cursor = str(target.get("last_announcement_key") or "")
            new_items, latest_key = select_new_announcements(data, cursor)
            if not latest_key or latest_key == cursor:
                continue
            if not new_items:
                await self.storage.set_announcement_cursor(group_id, latest_key)
                initialized += 1
                continue
            try:
                text = render_announcements(new_items)
                await self._send_group_push(origin, text)
                await self.storage.set_announcement_cursor(group_id, latest_key)
                await self.storage.mark_group_push_result(group_id, "announcement")
                sent += 1
            except Exception as exc:
                failed += 1
                try:
                    await self.storage.mark_group_push_result(
                        group_id, "announcement", error=str(exc)
                    )
                except DatabaseError:
                    pass
                logger.warning("新公告自动推送失败 group=%s: %s", group_id, exc)
        if sent:
            logger.info("新公告自动推送完成: %s 个群", sent)
        return {
            "sent": sent,
            "total": len(targets),
            "initialized": initialized,
            "failed": failed,
        }

    async def _availability_push_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(self.availability_push_interval_seconds)
                try:
                    await self._push_availability_once()
                except (FApiError, DatabaseError) as exc:
                    logger.warning("分组可用性定时任务执行失败: %s", exc)
        except asyncio.CancelledError:
            raise

    async def _announcement_push_loop(self) -> None:
        try:
            await asyncio.sleep(min(10, self.announcement_check_interval_seconds))
            while True:
                try:
                    await self._push_announcements_once()
                except (FApiError, DatabaseError) as exc:
                    logger.warning("公告定时任务执行失败: %s", exc)
                await asyncio.sleep(self.announcement_check_interval_seconds)
        except asyncio.CancelledError:
            raise

    def _sender_id(self, event: AstrMessageEvent) -> str:
        return str(event.get_sender_id())

    def _sender_name(self, event: AstrMessageEvent) -> str:
        return str(event.get_sender_name() or "用户")

    def _group_id(self, event: AstrMessageEvent) -> str:
        getter = getattr(event, "get_group_id", None)
        if callable(getter):
            value = getter()
            if value is not None:
                return str(value)
        message_obj = getattr(event, "message_obj", None)
        group_id = getattr(message_obj, "group_id", "")
        if group_id:
            return str(group_id)
        return str(getattr(event, "unified_msg_origin", "") or "")

    def _buttons_supported(self) -> bool:
        return self.enable_buttons and hasattr(Comp, "Button") and hasattr(Comp, "ActionRow")

    def _custom_button(self, label: str, action: str, style: str = "secondary") -> Any:
        style_map = {
            "primary": Comp.Button.Style.PRIMARY,
            "success": Comp.Button.Style.SUCCESS,
            "danger": Comp.Button.Style.DANGER,
            "secondary": Comp.Button.Style.DEFAULT,
        }
        return Comp.Button(
            id=action,
            label=label,
            action=Comp.Button.CallbackAction(data={"plugin": "fapi_group"}),
            style=style_map.get(style, Comp.Button.Style.DEFAULT),
        )

    def _url_button(self, label: str, url: str, style: str = "secondary") -> Any:
        style_map = {
            "primary": Comp.Button.Style.PRIMARY,
            "success": Comp.Button.Style.SUCCESS,
            "danger": Comp.Button.Style.DANGER,
            "secondary": Comp.Button.Style.DEFAULT,
        }
        button_id = "fapi_recharge" if "充值" in label else "fapi_website"
        return Comp.Button(
            id=button_id,
            label=label,
            action=Comp.Button.UrlAction(url=url),
            style=style_map.get(style, Comp.Button.Style.DEFAULT),
        )

    def _row(self, *buttons: Any) -> Any:
        fallback = " | ".join(getattr(button, "label", "按钮") for button in buttons)
        return Comp.ActionRow(buttons=list(buttons), fallback_text=fallback)

    def _accept_button(self, event: AstrMessageEvent, action: str) -> bool:
        """拦截 QQ 客户端重复上报或用户连点同一按钮。"""
        if self.button_cooldown_seconds <= 0:
            return True
        now = time.monotonic()
        key = (self._group_id(event), self._sender_id(event), action)
        previous = self._button_clicks.get(key, 0.0)
        if now - previous < self.button_cooldown_seconds:
            return False
        self._button_clicks[key] = now
        if len(self._button_clicks) > 2000:
            cutoff = now - max(self.button_cooldown_seconds * 4, 30.0)
            self._button_clicks = {
                click_key: clicked_at
                for click_key, clicked_at in self._button_clicks.items()
                if clicked_at >= cutoff
            }
        return True

    def _result(self, event: AstrMessageEvent, markdown: str, rows: list[Any] | None = None):
        chain: list[Any] = [Comp.Plain(markdown)]
        if rows and self._buttons_supported():
            chain.extend(rows)
        result = event.chain_result(chain)
        if self.enable_markdown and hasattr(result, "use_markdown"):
            result.use_markdown(True)
        return result

    def _button_belongs_to_sender(self, event: AstrMessageEvent) -> bool:
        """群菜单为共享菜单，按钮查询始终使用实际点击者的身份。"""
        return True

    def _menu_rows(self) -> list[Any]:
        if not self._buttons_supported():
            return []
        rows = [
            self._row(
                self._custom_button("👤 绑定状态", "fapi_account", "primary"),
                self._custom_button("💰 查询余额", "fapi_balance", "primary"),
            ),
        ]
        if self.enable_reward_system:
            rows.extend(
                [
                    self._row(
                        self._custom_button("✅ 每日签到", "fapi_checkin", "success"),
                        self._custom_button("🏅 我的积分", "fapi_points"),
                    ),
                    self._row(
                        self._custom_button("🎰 积分抽奖", "fapi_lottery", "primary"),
                        self._custom_button("📡 分组可用性", "fapi_status"),
                    ),
                ]
            )
        else:
            rows.append(self._row(self._custom_button("📡 分组可用性", "fapi_status")))
        if self.client.has_admin_api:
            rows.extend(
                [
                    self._row(
                        self._custom_button("📊 查询用量", "fapi_usage"),
                        self._custom_button("📦 我的订阅", "fapi_subscription"),
                    ),
                    self._row(
                        self._custom_button("💵 分组倍率", "fapi_pricing"),
                        self._custom_button("📢 平台公告", "fapi_announcements"),
                    ),
                ]
            )
        else:
            rows.append(
                self._row(
                    self._custom_button("🔓 解除绑定", "fapi_unbind", "danger"),
                    self._url_button("🌐 打开网站", self.website_url),
                )
            )
        return rows[:5]

    def _friendly_error(self, error: Exception) -> str:
        if isinstance(error, DatabaseError):
            return "用户数据服务暂时不可用，请联系群管理员检查远程 MySQL。"
        assert isinstance(error, FApiError)
        logger.warning(
            "F-API 请求失败: status=%s reason=%s message=%s",
            error.status,
            error.reason or "-",
            error.message,
        )
        if error.reason == "QQ_NOT_BOUND":
            return "当前 QQ 还没有绑定网站账号。请先在网站个人资料页生成绑定码，然后在群内发送：`/绑定 绑定码`。"
        if error.reason in {"QQ_BOT_UNAUTHORIZED", "QQ_BOT_TOKEN_NOT_CONFIGURED", "ADMIN_API_NOT_CONFIGURED"}:
            return "账号服务配置尚未完成，请联系群管理员。"
        if error.status >= 500 or error.reason in {"TIMEOUT", "NETWORK_ERROR"}:
            return "账号服务暂时繁忙，请稍后重试。"
        return md_escape(error.message)

    @filter.event_message_type(GROUP_MESSAGE)
    async def remember_group_for_auto_push(self, event: AstrMessageEvent):
        """记录群会话地址，供定时主动推送使用。"""
        await self._remember_group(event)

    async def _bound_user(self, event: AstrMessageEvent) -> dict[str, Any]:
        self.storage.ensure_ready()
        data = await self.client.get_bound_user(self._sender_id(event))
        await self.storage.upsert_user(
            self._sender_id(event),
            self._group_id(event),
            data,
        )
        return data

    async def _preferences(self, event: AstrMessageEvent) -> UserPreferences:
        return await self.storage.get_preferences(
            self._sender_id(event),
            self._group_id(event),
            default_exact=self.show_exact_balance,
            default_threshold=self.low_balance_threshold,
        )

    async def _log_action(
        self,
        event: AstrMessageEvent,
        action: str,
        success: bool,
        reason: str = "",
    ) -> None:
        try:
            await self.storage.log_action(
                self._sender_id(event),
                self._group_id(event),
                action,
                success,
                reason,
            )
        except DatabaseError as exc:
            logger.warning("记录 F-API 插件操作日志失败: %s", exc)

    async def _account_result(self, event: AstrMessageEvent):
        try:
            data = await self._bound_user(event)
            text = render_account(self._sender_name(event), data, show_balance=False)
            await self._log_action(event, "account", True)
        except (FApiError, DatabaseError) as exc:
            await self._log_action(event, "account", False, getattr(exc, "reason", type(exc).__name__))
            text = f"# 👤 账号状态\n\n{self._friendly_error(exc)}"
        rows = []
        if self._buttons_supported():
            rows = [
                self._row(
                    self._custom_button("💰 查询余额", "fapi_balance", "primary"),
                    self._custom_button("🏠 返回菜单", "fapi_menu"),
                )
            ]
        return self._result(event, text, rows)

    async def _balance_result(self, event: AstrMessageEvent):
        try:
            data = await self._bound_user(event)
            preferences = await self._preferences(event)
            text = render_balance(
                self._sender_name(event),
                data.get("balance"),
                show_exact=preferences.show_exact_balance,
                low_threshold=preferences.low_balance_threshold,
            )
            await self._log_action(event, "balance", True)
        except (FApiError, DatabaseError) as exc:
            await self._log_action(event, "balance", False, getattr(exc, "reason", type(exc).__name__))
            text = f"# 💰 账户余额\n\n{self._friendly_error(exc)}"
        rows = []
        if self._buttons_supported():
            rows = [
                self._row(
                    self._custom_button("🔄 刷新余额", "fapi_balance", "primary"),
                    self._url_button("🌐 前往充值", self.website_url),
                ),
                self._row(self._custom_button("🏠 返回菜单", "fapi_menu")),
            ]
        return self._result(event, text, rows)

    async def _usage_result(self, event: AstrMessageEvent):
        try:
            user = await self._bound_user(event)
            data = await self.client.get_user_usage(int(user["user_id"]), "month")
            text = render_usage(self._sender_name(event), data)
            await self._log_action(event, "usage", True)
        except (KeyError, TypeError, ValueError):
            await self._log_action(event, "usage", False, "INVALID_USER_DATA")
            text = "# 📊 我的用量\n\n账号数据不完整，请稍后重试。"
        except (FApiError, DatabaseError) as exc:
            await self._log_action(event, "usage", False, getattr(exc, "reason", type(exc).__name__))
            text = f"# 📊 我的用量\n\n{self._friendly_error(exc)}"
        return self._result(event, text, self._back_refresh_rows("fapi_usage"))

    async def _subscription_result(self, event: AstrMessageEvent):
        try:
            user = await self._bound_user(event)
            data = await self.client.get_user_subscriptions(int(user["user_id"]))
            text = render_subscriptions(self._sender_name(event), data)
            await self._log_action(event, "subscription", True)
        except (KeyError, TypeError, ValueError):
            await self._log_action(event, "subscription", False, "INVALID_USER_DATA")
            text = "# 📦 我的订阅\n\n账号数据不完整，请稍后重试。"
        except (FApiError, DatabaseError) as exc:
            await self._log_action(event, "subscription", False, getattr(exc, "reason", type(exc).__name__))
            text = f"# 📦 我的订阅\n\n{self._friendly_error(exc)}"
        return self._result(event, text, self._back_refresh_rows("fapi_subscription"))

    async def _announcements_result(self, event: AstrMessageEvent):
        try:
            self.storage.ensure_ready()
            text = render_announcements(await self.client.get_announcements())
            await self._log_action(event, "announcements", True)
        except (FApiError, DatabaseError) as exc:
            await self._log_action(event, "announcements", False, getattr(exc, "reason", type(exc).__name__))
            text = f"# 📢 平台公告\n\n{self._friendly_error(exc)}"
        return self._result(event, text, self._back_refresh_rows("fapi_announcements"))

    async def _pricing_result(self, event: AstrMessageEvent):
        try:
            user = await self._bound_user(event)
            text = render_group_rates(
                self._sender_name(event),
                await self.client.get_user_group_rates(int(user["user_id"])),
            )
            await self._log_action(event, "pricing", True)
        except (KeyError, TypeError, ValueError):
            await self._log_action(event, "pricing", False, "INVALID_USER_DATA")
            text = "# 💵 我的分组倍率\n\n账号数据不完整，请稍后重试。"
        except (FApiError, DatabaseError) as exc:
            await self._log_action(event, "pricing", False, getattr(exc, "reason", type(exc).__name__))
            text = f"# 💵 我的分组倍率\n\n{self._friendly_error(exc)}"
        return self._result(event, text, self._back_refresh_rows("fapi_pricing"))

    async def _status_result(self, event: AstrMessageEvent):
        try:
            self.storage.ensure_ready()
            text = render_service_status(await self.client.get_service_status())
            await self._log_action(event, "status", True)
        except (FApiError, DatabaseError) as exc:
            await self._log_action(event, "status", False, getattr(exc, "reason", type(exc).__name__))
            text = f"# 📡 分组可用性\n\n{self._friendly_error(exc)}"
        return self._result(event, text, self._back_refresh_rows("fapi_status"))

    async def _checkin_result(self, event: AstrMessageEvent):
        if not self.enable_reward_system:
            return self._result(event, "# ✅ 每日签到\n\n签到积分功能当前已关闭。")
        day_key, yesterday_key = self._reward_dates()
        base_reward = self.checkin_min_points + secrets.randbelow(
            self.checkin_max_points - self.checkin_min_points + 1
        )
        try:
            data = await self.storage.daily_checkin(
                self._sender_id(event),
                self._group_id(event),
                day_key,
                yesterday_key,
                base_reward,
                self.checkin_streak_bonus,
                self.checkin_streak_bonus_cap,
            )
            await self._log_action(
                event,
                "checkin",
                bool(data.get("ok")),
                str(data.get("reason") or ""),
            )
            text = render_checkin(self._sender_name(event), data)
        except DatabaseError as exc:
            await self._log_action(event, "checkin", False, type(exc).__name__)
            text = f"# ✅ 每日签到\n\n{self._friendly_error(exc)}"
        rows = []
        if self._buttons_supported():
            rows = [
                self._row(
                    self._custom_button("🎰 去抽奖", "fapi_lottery", "primary"),
                    self._custom_button("🏅 我的积分", "fapi_points"),
                ),
                self._row(self._custom_button("🏠 返回菜单", "fapi_menu")),
            ]
        return self._result(event, text, rows)

    async def _points_result(self, event: AstrMessageEvent):
        if not self.enable_reward_system:
            return self._result(event, "# 🏅 我的积分\n\n签到积分功能当前已关闭。")
        try:
            data = await self.storage.get_points_account(
                self._sender_id(event), self._group_id(event)
            )
            await self._log_action(event, "points", True)
            text = render_points(self._sender_name(event), data)
        except DatabaseError as exc:
            await self._log_action(event, "points", False, type(exc).__name__)
            text = f"# 🏅 我的积分\n\n{self._friendly_error(exc)}"
        rows = []
        if self._buttons_supported():
            rows = [
                self._row(
                    self._custom_button("✅ 每日签到", "fapi_checkin", "success"),
                    self._custom_button("🎰 积分抽奖", "fapi_lottery", "primary"),
                ),
                self._row(
                    self._custom_button("🎁 查看奖池", "fapi_prize_pool"),
                    self._custom_button("🏠 返回菜单", "fapi_menu"),
                ),
            ]
        return self._result(event, text, rows)

    async def _lottery_result(self, event: AstrMessageEvent):
        if not self.enable_reward_system:
            return self._result(event, "# 🎰 积分抽奖\n\n签到积分功能当前已关闭。")
        day_key, _ = self._reward_dates()
        try:
            data = await self.storage.draw_lottery(
                self._sender_id(event),
                self._group_id(event),
                day_key,
                self.lottery_cost_points,
                self.lottery_daily_limit,
            )
            if data.get("ok"):
                text = render_lottery(self._sender_name(event), data)
                await self._log_action(event, "lottery", True)
            elif data.get("reason") == "insufficient_points":
                text = "\n".join(
                    [
                        "# 🎰 积分抽奖",
                        "",
                        user_label(self._sender_name(event)),
                        "",
                        f"抽奖需要 **{self.lottery_cost_points} 积分**。",
                        f"当前积分：**{int(data.get('points') or 0):,}**",
                        "可以先完成每日签到领取积分。",
                    ]
                )
                await self._log_action(event, "lottery", False, "insufficient_points")
            elif data.get("reason") == "daily_limit":
                text = "\n".join(
                    [
                        "# 🎰 积分抽奖",
                        "",
                        user_label(self._sender_name(event)),
                        "",
                        f"今天已经抽了 **{int(data.get('draw_count') or 0)} 次**，",
                        f"每日上限为 **{self.lottery_daily_limit} 次**。",
                    ]
                )
                await self._log_action(event, "lottery", False, "daily_limit")
            else:
                text = "# 🎰 积分抽奖\n\n奖池当前没有可抽取的奖项。"
                await self._log_action(event, "lottery", False, "empty_pool")
        except DatabaseError as exc:
            await self._log_action(event, "lottery", False, type(exc).__name__)
            text = f"# 🎰 积分抽奖\n\n{self._friendly_error(exc)}"
        rows = []
        if self._buttons_supported():
            rows = [
                self._row(
                    self._custom_button("🎰 再抽一次", "fapi_lottery", "primary"),
                    self._custom_button("🏅 我的积分", "fapi_points"),
                ),
                self._row(
                    self._custom_button("🎁 查看奖池", "fapi_prize_pool"),
                    self._custom_button("🏠 返回菜单", "fapi_menu"),
                ),
            ]
        return self._result(event, text, rows)

    async def _prize_pool_result(self, event: AstrMessageEvent):
        try:
            prizes = await self.storage.list_lottery_prizes(enabled_only=True)
            text = render_prize_pool(
                prizes, self.lottery_cost_points, self.lottery_daily_limit
            )
            await self._log_action(event, "prize_pool", True)
        except DatabaseError as exc:
            await self._log_action(event, "prize_pool", False, type(exc).__name__)
            text = f"# 🎁 积分奖池\n\n{self._friendly_error(exc)}"
        rows = []
        if self._buttons_supported():
            rows = [
                self._row(
                    self._custom_button("🎰 开始抽奖", "fapi_lottery", "primary"),
                    self._custom_button("🏠 返回菜单", "fapi_menu"),
                )
            ]
        return self._result(event, text, rows)

    def _back_refresh_rows(self, refresh_action: str) -> list[Any]:
        if not self._buttons_supported():
            return []
        return [
            self._row(
                self._custom_button("🔄 刷新", refresh_action, "primary"),
                self._custom_button("🏠 返回菜单", "fapi_menu"),
            )
        ]

    def _menu_text(self) -> str:
        return "# 🤖 F-API 用户中心"

    @filter.command("菜单", alias={"menu", "fapi"})
    @filter.event_message_type(GROUP_MESSAGE)
    async def menu(self, event: AstrMessageEvent):
        """显示 F-API 群用户菜单。"""
        yield self._result(event, self._menu_text(), self._menu_rows())

    @filter.command("绑定", alias={"bind"})
    @filter.event_message_type(GROUP_MESSAGE)
    async def bind(self, event: AstrMessageEvent, code: str = ""):
        """绑定网站账号：/绑定 绑定码。"""
        normalized = re.sub(r"[\s-]+", "", code).upper()
        if not normalized:
            text = "\n".join(
                [
                    "# 🔗 绑定网站账号",
                    "",
                    "请先在网站个人资料页生成绑定码，然后发送：",
                    "",
                    "`/绑定 K7M2QX9P`",
                    "",
                    "> 绑定码只会提交给网站，机器人回复不会重复显示。",
                ]
            )
            rows = [self._row(self._url_button("🌐 前往网站", self.website_url))] if self._buttons_supported() else []
            yield self._result(event, text, rows)
            return
        if len(normalized) > 32 or not normalized.isalnum():
            yield self._result(event, "# 🔗 绑定失败\n\n绑定码格式不正确，请重新复制网站生成的绑定命令。")
            return
        try:
            self.storage.ensure_ready()
            data = await self.client.bind(self._sender_id(event), normalized)
            await self.storage.upsert_user(
                self._sender_id(event),
                self._group_id(event),
                data,
            )
            text = "\n".join(
                [
                    "# ✅ 账号绑定成功",
                    "",
                    user_label(self._sender_name(event)),
                    "",
                    "绑定已生效，请选择功能。",
                ]
            )
            rows = self._menu_rows()
            await self._log_action(event, "bind", True)
            yield self._result(event, text, rows)
        except (FApiError, DatabaseError) as exc:
            await self._log_action(event, "bind", False, getattr(exc, "reason", type(exc).__name__))
            yield self._result(event, f"# 🔗 绑定失败\n\n{self._friendly_error(exc)}")

    @filter.command("账号", alias={"我的账号", "account"})
    @filter.event_message_type(GROUP_MESSAGE)
    async def account(self, event: AstrMessageEvent):
        """查询当前 QQ 的绑定状态。"""
        yield await self._account_result(event)

    @filter.command("余额", alias={"balance"})
    @filter.event_message_type(GROUP_MESSAGE)
    async def balance(self, event: AstrMessageEvent):
        """查询当前绑定账号余额。"""
        yield await self._balance_result(event)

    @filter.command("用量", alias={"usage"})
    @filter.event_message_type(GROUP_MESSAGE)
    async def usage(self, event: AstrMessageEvent):
        """查询当前绑定账号本月用量。"""
        yield await self._usage_result(event)

    @filter.command("订阅", alias={"subscription"})
    @filter.event_message_type(GROUP_MESSAGE)
    async def subscription(self, event: AstrMessageEvent):
        """查询当前绑定账号订阅。"""
        yield await self._subscription_result(event)

    @filter.command("公告", alias={"announcement"})
    @filter.event_message_type(GROUP_MESSAGE)
    async def announcements(self, event: AstrMessageEvent):
        """查看平台公告。"""
        yield await self._announcements_result(event)

    @filter.command("价格", alias={"倍率", "分组倍率", "模型价格", "pricing"})
    @filter.event_message_type(GROUP_MESSAGE)
    async def pricing(self, event: AstrMessageEvent):
        """查看模型价格。"""
        yield await self._pricing_result(event)

    @filter.command("状态", alias={"渠道状态", "服务状态", "status"})
    @filter.event_message_type(GROUP_MESSAGE)
    async def status(self, event: AstrMessageEvent):
        """查看模型广场的逐分组可用性探测结果。"""
        yield await self._status_result(event)

    @filter.command("签到", alias={"每日签到", "checkin"})
    @filter.event_message_type(GROUP_MESSAGE)
    async def checkin(self, event: AstrMessageEvent):
        """每日签到领取积分。"""
        yield await self._checkin_result(event)

    @filter.command("积分", alias={"我的积分", "points"})
    @filter.event_message_type(GROUP_MESSAGE)
    async def points(self, event: AstrMessageEvent):
        """查看签到积分。"""
        yield await self._points_result(event)

    @filter.command("抽奖", alias={"积分抽奖", "lottery"})
    @filter.event_message_type(GROUP_MESSAGE)
    async def lottery(self, event: AstrMessageEvent):
        """消耗积分进行抽奖。"""
        yield await self._lottery_result(event)

    @filter.command("奖池", alias={"抽奖奖池", "prizes"})
    @filter.event_message_type(GROUP_MESSAGE)
    async def prize_pool(self, event: AstrMessageEvent):
        """查看积分抽奖奖池。"""
        yield await self._prize_pool_result(event)

    @filter.command("余额模式")
    @filter.event_message_type(GROUP_MESSAGE)
    async def balance_mode(self, event: AstrMessageEvent, mode: str = ""):
        """设置当前用户在当前群的余额显示方式：精确或状态。"""
        normalized = mode.strip().lower()
        mode_map = {"精确": "exact", "exact": "exact", "状态": "status", "status": "status"}
        if normalized not in mode_map:
            yield self._result(event, "# 💰 余额显示设置\n\n使用：`/余额模式 精确` 或 `/余额模式 状态`")
            return
        try:
            preferences = await self._preferences(event)
            await self.storage.set_balance_mode(
                self._sender_id(event),
                self._group_id(event),
                mode_map[normalized],
                preferences.low_balance_threshold,
            )
            await self._log_action(event, "balance_mode", True)
            display = "精确金额" if mode_map[normalized] == "exact" else "余额状态"
            yield self._result(event, f"# ✅ 设置完成\n\n{user_label(self._sender_name(event))} 在本群查询余额时将显示：**{display}**。")
        except DatabaseError as exc:
            await self._log_action(event, "balance_mode", False, type(exc).__name__)
            yield self._result(event, f"# 💰 余额显示设置\n\n{self._friendly_error(exc)}")

    @filter.command("余额阈值")
    @filter.event_message_type(GROUP_MESSAGE)
    async def balance_threshold(self, event: AstrMessageEvent, amount: float = -1):
        """设置当前用户在当前群的低余额提醒阈值。"""
        if amount < 0 or amount > 1000000:
            yield self._result(event, "# 💰 余额阈值设置\n\n使用：`/余额阈值 3`，金额范围为 0～1000000。")
            return
        try:
            preferences = await self._preferences(event)
            await self.storage.set_balance_threshold(
                self._sender_id(event),
                self._group_id(event),
                amount,
                preferences.show_exact_balance,
            )
            await self._log_action(event, "balance_threshold", True)
            yield self._result(event, f"# ✅ 设置完成\n\n低余额提示阈值已设置为 **{money(amount)}**。")
        except DatabaseError as exc:
            await self._log_action(event, "balance_threshold", False, type(exc).__name__)
            yield self._result(event, f"# 💰 余额阈值设置\n\n{self._friendly_error(exc)}")

    @filter.command("解绑", alias={"unbind"})
    @filter.event_message_type(GROUP_MESSAGE)
    async def unbind(self, event: AstrMessageEvent):
        """发起解除账号绑定。"""
        yield await self._start_unbind_result(event)

    async def _start_unbind_result(self, event: AstrMessageEvent):
        try:
            await self.storage.create_pending_action(
                "unbind",
                self._sender_id(event),
                self._group_id(event),
                self.confirm_seconds,
            )
            await self._log_action(event, "unbind_start", True)
        except DatabaseError as exc:
            await self._log_action(event, "unbind_start", False, type(exc).__name__)
            return self._result(event, f"# 🔓 解绑操作\n\n{self._friendly_error(exc)}")
        text = "\n".join(
            [
                "# ⚠️ 解除账号绑定",
                "",
                user_label(self._sender_name(event)),
                "",
                f"请在 {self.confirm_seconds} 秒内确认解除当前 QQ 与网站账号的绑定。",
            ]
        )
        rows = []
        if self._buttons_supported():
            rows = [
                self._row(
                    self._custom_button("确认解绑", "fapi_unbind_confirm", "danger"),
                    self._custom_button("取消操作", "fapi_unbind_cancel"),
                )
            ]
        else:
            text += "\n\n当前平台未启用按钮，请使用 `/确认解绑` 或 `/取消解绑`。"
        return self._result(event, text, rows)

    @filter.command("确认解绑")
    @filter.event_message_type(GROUP_MESSAGE)
    async def confirm_unbind_command(self, event: AstrMessageEvent):
        """确认解除账号绑定。"""
        yield await self._confirm_unbind_result(event)

    @filter.command("取消解绑")
    @filter.event_message_type(GROUP_MESSAGE)
    async def cancel_unbind_command(self, event: AstrMessageEvent):
        """取消解除账号绑定。"""
        yield await self._cancel_unbind_result(event)

    @filter.command("帮助", alias={"help"})
    @filter.event_message_type(GROUP_MESSAGE)
    async def help_command(self, event: AstrMessageEvent):
        """显示 F-API 群助手使用帮助。"""
        extra = f"\n\n{md_escape(self.help_text)}" if self.help_text else ""
        text = "\n".join(
            [
                "# ❓ 使用帮助",
                "",
                "1. 在网站个人资料页生成 QQ 绑定码。",
                "2. 在群内发送 `/绑定 绑定码`。",
                "3. 绑定后即可查询余额、用量和订阅。",
                "4. 每个 QQ 只能绑定一个网站账号。",
                "5. `/余额模式 精确|状态` 可以设置本群余额显示方式。",
                "6. `/余额阈值 3` 可以设置低余额提示金额。",
                "7. `/签到` 每天领取一次积分，连续签到可获得加成。",
                "8. `/积分` 查看积分、签到次数和连续签到记录。",
                "9. `/抽奖` 消耗积分抽奖，`/奖池` 查看奖项和概率。",
            ]
        ) + extra
        rows = []
        if self._buttons_supported():
            rows = [
                self._row(
                    self._url_button("🌐 打开网站", self.website_url, "primary"),
                    self._custom_button("🏠 返回菜单", "fapi_menu"),
                )
            ]
        yield self._result(event, text, rows)

    async def _confirm_unbind_result(self, event: AstrMessageEvent):
        try:
            pending = await self.storage.consume_pending_action(
                "unbind",
                self._sender_id(event),
                self._group_id(event),
            )
            if not pending:
                await self._log_action(event, "unbind_confirm", False, "SESSION_EXPIRED")
                return self._result(event, "# 🔓 解绑操作\n\n确认已过期，或该操作不是由你发起。请重新发送 `/解绑`。")
            await self.client.unbind(self._sender_id(event))
            await self.storage.delete_user(self._sender_id(event))
            await self._log_action(event, "unbind_confirm", True)
            text = f"# ✅ 已解除绑定\n\n{user_label(self._sender_name(event))} 已解除 QQ 与网站账号的绑定。"
        except (FApiError, DatabaseError) as exc:
            await self._log_action(event, "unbind_confirm", False, getattr(exc, "reason", type(exc).__name__))
            text = f"# 🔓 解绑失败\n\n{self._friendly_error(exc)}"
        return self._result(event, text, [self._row(self._custom_button("🏠 返回菜单", "fapi_menu"))] if self._buttons_supported() else [])

    async def _cancel_unbind_result(self, event: AstrMessageEvent):
        try:
            cancelled = await self.storage.cancel_pending_action(
                "unbind",
                self._sender_id(event),
                self._group_id(event),
            )
            await self._log_action(event, "unbind_cancel", cancelled, "" if cancelled else "NO_SESSION")
        except DatabaseError as exc:
            return self._result(event, f"# 解绑操作\n\n{self._friendly_error(exc)}")
        text = "# ✅ 已取消解绑" if cancelled else "# 解绑操作\n\n当前没有等待确认的解绑操作。"
        return self._result(event, text)

    @filter.button_action("fapi_menu")
    @filter.event_message_type(GROUP_MESSAGE)
    async def button_menu(self, event: AstrMessageEvent):
        event.stop_event()
        if not self._button_belongs_to_sender(event) or not self._accept_button(event, "fapi_menu"):
            return
        yield self._result(event, self._menu_text(), self._menu_rows())

    @filter.button_action("fapi_account")
    @filter.event_message_type(GROUP_MESSAGE)
    async def button_account(self, event: AstrMessageEvent):
        event.stop_event()
        if not self._button_belongs_to_sender(event) or not self._accept_button(event, "fapi_account"):
            return
        yield await self._account_result(event)

    @filter.button_action("fapi_balance")
    @filter.event_message_type(GROUP_MESSAGE)
    async def button_balance(self, event: AstrMessageEvent):
        event.stop_event()
        if not self._button_belongs_to_sender(event) or not self._accept_button(event, "fapi_balance"):
            return
        yield await self._balance_result(event)

    @filter.button_action("fapi_usage")
    @filter.event_message_type(GROUP_MESSAGE)
    async def button_usage(self, event: AstrMessageEvent):
        event.stop_event()
        if not self._button_belongs_to_sender(event) or not self._accept_button(event, "fapi_usage"):
            return
        yield await self._usage_result(event)

    @filter.button_action("fapi_subscription")
    @filter.event_message_type(GROUP_MESSAGE)
    async def button_subscription(self, event: AstrMessageEvent):
        event.stop_event()
        if not self._button_belongs_to_sender(event) or not self._accept_button(event, "fapi_subscription"):
            return
        yield await self._subscription_result(event)

    @filter.button_action("fapi_announcements")
    @filter.event_message_type(GROUP_MESSAGE)
    async def button_announcements(self, event: AstrMessageEvent):
        event.stop_event()
        if not self._button_belongs_to_sender(event) or not self._accept_button(event, "fapi_announcements"):
            return
        yield await self._announcements_result(event)

    @filter.button_action("fapi_pricing")
    @filter.event_message_type(GROUP_MESSAGE)
    async def button_pricing(self, event: AstrMessageEvent):
        event.stop_event()
        if not self._button_belongs_to_sender(event) or not self._accept_button(event, "fapi_pricing"):
            return
        yield await self._pricing_result(event)

    @filter.button_action("fapi_status")
    @filter.event_message_type(GROUP_MESSAGE)
    async def button_status(self, event: AstrMessageEvent):
        event.stop_event()
        if not self._button_belongs_to_sender(event) or not self._accept_button(event, "fapi_status"):
            return
        yield await self._status_result(event)

    @filter.button_action("fapi_checkin")
    @filter.event_message_type(GROUP_MESSAGE)
    async def button_checkin(self, event: AstrMessageEvent):
        event.stop_event()
        if not self._button_belongs_to_sender(event) or not self._accept_button(event, "fapi_checkin"):
            return
        yield await self._checkin_result(event)

    @filter.button_action("fapi_points")
    @filter.event_message_type(GROUP_MESSAGE)
    async def button_points(self, event: AstrMessageEvent):
        event.stop_event()
        if not self._button_belongs_to_sender(event) or not self._accept_button(event, "fapi_points"):
            return
        yield await self._points_result(event)

    @filter.button_action("fapi_lottery")
    @filter.event_message_type(GROUP_MESSAGE)
    async def button_lottery(self, event: AstrMessageEvent):
        event.stop_event()
        if not self._button_belongs_to_sender(event) or not self._accept_button(event, "fapi_lottery"):
            return
        yield await self._lottery_result(event)

    @filter.button_action("fapi_prize_pool")
    @filter.event_message_type(GROUP_MESSAGE)
    async def button_prize_pool(self, event: AstrMessageEvent):
        event.stop_event()
        if not self._button_belongs_to_sender(event) or not self._accept_button(event, "fapi_prize_pool"):
            return
        yield await self._prize_pool_result(event)

    @filter.button_action("fapi_unbind")
    @filter.event_message_type(GROUP_MESSAGE)
    async def button_unbind(self, event: AstrMessageEvent):
        event.stop_event()
        if not self._button_belongs_to_sender(event) or not self._accept_button(event, "fapi_unbind"):
            return
        yield await self._start_unbind_result(event)

    @filter.button_action("fapi_unbind_confirm")
    @filter.event_message_type(GROUP_MESSAGE)
    async def button_unbind_confirm(self, event: AstrMessageEvent):
        event.stop_event()
        if not self._button_belongs_to_sender(event) or not self._accept_button(event, "fapi_unbind_confirm"):
            return
        yield await self._confirm_unbind_result(event)

    @filter.button_action("fapi_unbind_cancel")
    @filter.event_message_type(GROUP_MESSAGE)
    async def button_unbind_cancel(self, event: AstrMessageEvent):
        event.stop_event()
        if not self._button_belongs_to_sender(event) or not self._accept_button(event, "fapi_unbind_cancel"):
            return
        yield await self._cancel_unbind_result(event)

    async def terminate(self):
        await self._stop_auto_push_tasks()
        await self.client.close()
        await self.storage.close()
        logger.info("F-API 群用户助手已停止")

