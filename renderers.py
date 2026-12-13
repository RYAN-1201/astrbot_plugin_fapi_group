from __future__ import annotations

from datetime import datetime, timezone
from html import unescape
import re
from typing import Any


def md_escape(value: Any) -> str:
    text = str(value or "")
    for char in ("\\", "*", "_", "`", "[", "]", "(", ")", "#", ">", "|"):
        text = text.replace(char, f"\\{char}")
    return text


def mask_name(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return "未设置"
    if len(text) <= 2:
        return text[0] + "*"
    return text[:2] + "*" * min(3, len(text) - 2)


def mask_id(value: Any) -> str:
    text = str(value or "")
    if len(text) <= 2:
        return "**"
    if len(text) <= 4:
        return text[0] + "**"
    return text[:2] + "*" * (len(text) - 4) + text[-2:]


def as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        if isinstance(value, str):
            cleaned = unescape(re.sub(r"<\s*br\s*/?\s*>", " ", value, flags=re.IGNORECASE))
            match = re.search(r"[-+]?\d+(?:\.\d+)?", cleaned.replace(",", ""))
            if match:
                try:
                    return float(match.group(0))
                except ValueError:
                    pass
        return default


def as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def money(value: Any) -> str:
    return f"${as_float(value):,.2f}"


def first(data: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return default


def list_items(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in ("items", "list", "records", "data", "subscriptions", "announcements", "models"):
            value = data.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
        if data and all(isinstance(value, dict) for value in data.values()):
            result: list[dict[str, Any]] = []
            for key, value in data.items():
                item = dict(value)
                item.setdefault("name", key)
                result.append(item)
            return result
    return []


def user_label(sender_name: str) -> str:
    return f"**{md_escape(sender_name or '用户')}**"


def clean_inline(value: Any) -> str:
    text = unescape(str(value or ""))
    text = re.sub(r"<\s*br\s*/?\s*>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def render_account(sender_name: str, data: dict[str, Any], *, show_balance: bool = True) -> str:
    status = str(data.get("status") or "unknown")
    status_text = "正常" if status == "active" else "已停用" if status == "disabled" else md_escape(status)
    lines = [
        "# 👤 账号状态",
        "",
        user_label(sender_name),
        "",
        "绑定状态：✅ 已绑定",
        f"账号：{md_escape(mask_name(data.get('username') or data.get('email')))}",
        f"用户 ID：**{md_escape(data.get('user_id'))}**",
        f"账户状态：{status_text}",
    ]
    if show_balance:
        lines.append(f"当前余额：**{money(data.get('balance'))}**")
    return "\n".join(lines)


def render_balance(
    sender_name: str,
    balance: Any,
    *,
    show_exact: bool,
    low_threshold: float,
) -> str:
    amount = as_float(balance)
    if amount <= 0:
        state = "🔴 余额已用完"
    elif amount < low_threshold:
        state = "🟠 余额偏低"
    else:
        state = "🟢 余额充足"
    display = money(amount) if show_exact else state
    lines = ["# 💰 账户余额", "", user_label(sender_name), "", f"当前余额：**{display}**", f"余额状态：{state}"]
    if 0 < amount < low_threshold:
        lines.extend(["", f"> 余额低于 {money(low_threshold)}，可以前往网站充值。"])
    return "\n".join(lines)


def render_usage(sender_name: str, data: Any) -> str:
    payload = data if isinstance(data, dict) else {}
    current = payload.get("current") if isinstance(payload.get("current"), dict) else payload
    cost = first(current, "total_cost", "cost", "amount", "usage", "total_amount", default=0)
    requests = first(current, "request_count", "requests", "total_requests", "count", default=0)
    input_tokens = first(current, "input_tokens", "prompt_tokens", default=0)
    output_tokens = first(current, "output_tokens", "completion_tokens", default=0)
    total_tokens = first(current, "total_tokens", "tokens", default=as_int(input_tokens) + as_int(output_tokens))
    model = first(current, "top_model", "model", "most_used_model", default="暂无")
    period = str(first(payload, "period", "range", default="month") or "month").lower()
    period_text = {
        "day": "今日",
        "today": "今日",
        "week": "本周",
        "month": "本月",
        "year": "本年",
    }.get(period, clean_inline(period))
    return "\n".join(
        [
            "# 📊 我的用量",
            "",
            user_label(sender_name),
            "",
            f"统计周期：{md_escape(period_text)}",
            f"消费金额：**{money(cost)}**",
            f"请求次数：{as_int(requests):,} 次",
            f"Token 用量：{as_int(total_tokens):,}",
            f"主要模型：{md_escape(model)}",
        ]
    )


def _format_time(value: Any) -> str:
    if value is None or value == "":
        return "未设置"
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value).strftime("%Y-%m-%d")
        except (ValueError, OSError):
            return str(value)
    text = str(value)
    return text[:10] if len(text) >= 10 else text


def render_subscriptions(sender_name: str, data: Any) -> str:
    items = [
        item
        for item in list_items(data)
        if str(first(item, "status", default="")).strip().lower() == "active"
    ]
    lines = ["# 📦 我的订阅", "", user_label(sender_name), ""]
    if not items:
        lines.append("当前没有有效订阅。")
        return "\n".join(lines)
    for index, item in enumerate(items[:3], 1):
        plan_data: dict[str, Any] = {}
        for key in ("plan", "product", "subscription_plan"):
            if isinstance(item.get(key), dict):
                plan_data = item[key]
                break
        plan: Any = None
        for source in (item, plan_data):
            for key in ("plan_name", "product_name", "name", "title"):
                candidate = source.get(key)
                if isinstance(candidate, str) and clean_inline(candidate):
                    plan = clean_inline(candidate)
                    break
            if plan:
                break
        if not plan:
            plan = f"订阅 {index}"
        status = first(item, "status", default="unknown")
        expires = first(item, "expires_at", "end_at", "end_time", "valid_until")
        used = first(
            item,
            "used",
            "used_quota",
            "usage",
            "consumed",
            "used_usd",
            "total_used_usd",
            "total_usage_usd",
        )
        total = first(item, "quota", "total_quota", "limit", "amount", "total_limit_usd")
        plan_total = first(plan_data, "total_limit_usd")
        if total is None or (as_float(total) <= 0 < as_float(plan_total)):
            total = plan_total
        daily = first(item, "daily_limit_usd")
        plan_daily = first(plan_data, "daily_limit_usd")
        if daily is None or (as_float(daily) <= 0 < as_float(plan_daily)):
            daily = plan_daily
        weekly = first(item, "weekly_limit_usd")
        plan_weekly = first(plan_data, "weekly_limit_usd")
        if weekly is None or (as_float(weekly) <= 0 < as_float(plan_weekly)):
            weekly = plan_weekly
        monthly = first(item, "monthly_limit_usd")
        plan_monthly = first(plan_data, "monthly_limit_usd")
        if monthly is None or (as_float(monthly) <= 0 < as_float(plan_monthly)):
            monthly = plan_monthly
        status_text = {
            "active": "生效中",
            "expired": "已到期",
            "revoked": "已撤销",
        }.get(str(status).lower(), clean_inline(status))
        lines.extend(
            [
                f"## {index}. {md_escape(plan)}",
                f"状态：{md_escape(status_text)}",
                f"到期：{md_escape(_format_time(expires))}",
            ]
        )
        if total is not None:
            if used is not None:
                lines.append(f"总额度：{money(used)} / {money(total)}")
            else:
                lines.append(f"总额度：{money(total)}")
        if monthly is not None:
            lines.append(f"每月额度：{money(monthly)}")
        if weekly is not None:
            lines.append(f"每周额度：{money(weekly)}")
        if daily is not None:
            lines.append(f"每日额度：{money(daily)}")
        if total is None and monthly is None and weekly is None and daily is None:
            lines.append("额度：以套餐配置为准")
        lines.append("")
    return "\n".join(lines).rstrip()


def announcement_body(item: dict[str, Any]) -> str:
    """Keep the full text and paragraph breaks, preferring either body over a summary."""
    text = next((str(item[k]).strip() for k in ("content", "body", "summary")
                 if item.get(k) and str(item[k]).strip()), "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"^#{1,6}[ \t]+", "", text, flags=re.MULTILINE)
    text = re.sub(r"(\*\*|~~|`)([^\n]+?)\1", r"\2", text)
    return re.sub(r"!?\[([^\]\n]*)\]\(([^)\n]+)\)", r"\1（\2）", text)


def public_announcements(data: Any, now: datetime | None = None) -> list[dict[str, Any]]:
    """The admin list also contains scheduled and audience-restricted entries."""
    now = now or datetime.now(timezone.utc)
    visible = []
    for item in list_items(data):
        if item.get("status") != "active" or item.get("targeting") not in (None, {}, {"any_of": []}, {"any_of": None}):
            continue
        try:
            start = item.get("starts_at")
            end = item.get("ends_at")
            if start is not None and now < datetime.fromisoformat(start.replace("Z", "+00:00")):
                continue
            if end is not None and now >= datetime.fromisoformat(end.replace("Z", "+00:00")):
                continue
        except (ValueError, TypeError, AttributeError):
            continue
        visible.append(item)
    return sorted(visible, key=lambda item: item["id"], reverse=True)


def render_announcements(data: Any, *, push: bool = False) -> str:
    items = list_items(data)
    lines = ["# 📢 平台新公告" if push else "# 📢 最新公告", ""]
    if not items:
        lines.append("当前没有新公告。")
        return "\n".join(lines)
    for index, item in enumerate(items if push else items[:1], 1):
        title = first(item, "title", "name", default=f"公告 {index}")
        content = announcement_body(item)
        created = first(item, "published_at", "starts_at", "created_at", "updated_at", default="")
        prefix = f"{index}. " if push and len(items) > 1 else ""
        lines.append(f"## {prefix}{md_escape(clean_inline(title))}")
        if created:
            lines.append(f"时间：{md_escape(_format_time(created))}")
        if content:
            lines.extend(["", md_escape(content)])
        lines.append("")
    return "\n".join(lines).rstrip()


def select_new_announcements(data: Any, cursor: str, seen: set[int] | None = None) -> tuple[list[dict[str, Any]], str]:
    """Migrate the old high-water mark once. Later, lower IDs may go live on schedule."""
    items = list_items(data)
    last = int(cursor[3:]) if re.fullmatch(r"id:\d+", cursor or "") else 0
    high = max([last, *(item["id"] for item in items)])
    if seen is None:
        new = [item for item in items if last and item["id"] > last]
    else:
        new = [item for item in items if item["id"] not in seen]
    return new, f"id:{high}"


def render_group_rates(sender_name: str, data: Any) -> str:
    items = list_items(data)
    lines = ["# 💵 我的分组倍率", "", user_label(sender_name), ""]
    if not items:
        lines.append("暂时没有可展示的分组。")
        return "\n".join(lines)
    lines.extend(["| 分组 | 当前倍率 |", "|---|---:|"])
    for item in items:
        name = first(item, "name", default="未知分组")
        rate = as_float(first(item, "rate_multiplier", default=0))
        marker = " · 个性" if bool(item.get("customized")) else ""
        lines.append(f"| {md_escape(name)} | **{rate:g}x**{marker} |")
    lines.extend(["", "> 标记“个性”的倍率是当前账号的专属覆盖。"])
    return "\n".join(lines)


def render_checkin(sender_name: str, data: dict[str, Any]) -> str:
    if not data.get("ok"):
        return "\n".join(
            [
                "# ✅ 每日签到",
                "",
                user_label(sender_name),
                "",
                "今天已经签到过了。",
                f"连续签到：**{as_int(data.get('streak'))} 天**",
                f"当前积分：**{as_int(data.get('points')):,}**",
            ]
        )
    lines = [
        "# ✅ 签到成功",
        "",
        user_label(sender_name),
        "",
        f"本次获得：**+{as_int(data.get('reward'))} 积分**",
        f"连续签到：**{as_int(data.get('streak'))} 天**",
        f"当前积分：**{as_int(data.get('points')):,}**",
    ]
    bonus = as_int(data.get("bonus"))
    if bonus > 0:
        lines.extend(["", f"> 本次包含连续签到加成 **+{bonus}**。"])
    return "\n".join(lines)


def render_points(sender_name: str, data: dict[str, Any]) -> str:
    last_checkin = _format_time(data.get("last_checkin_date"))
    return "\n".join(
        [
            "# 🏅 我的积分",
            "",
            user_label(sender_name),
            "",
            f"当前积分：**{as_int(data.get('points')):,}**",
            f"累计获得：{as_int(data.get('total_earned')):,}",
            f"累计消费：{as_int(data.get('total_spent')):,}",
            f"签到次数：{as_int(data.get('checkin_count')):,}",
            f"连续签到：{as_int(data.get('current_streak'))} 天",
            f"最高连续：{as_int(data.get('best_streak'))} 天",
            f"最近签到：{md_escape(last_checkin)}",
        ]
    )


def render_lottery(sender_name: str, data: dict[str, Any]) -> str:
    prize = data.get("prize") if isinstance(data.get("prize"), dict) else {}
    prize_name = clean_inline(prize.get("name") or "奖品")
    prize_type = str(prize.get("prize_type") or "none")
    lines = [
        "# 🎰 抽奖结果",
        "",
        user_label(sender_name),
        "",
        f"抽中：**{md_escape(prize_name)}**",
        f"消耗积分：**-{as_int(data.get('cost_points'))}**",
    ]
    reward_points = as_int(data.get("reward_points"))
    if prize_type == "points" and reward_points > 0:
        lines.append(f"获得积分：**+{reward_points}**")
    elif prize_type == "balance":
        reward_balance = as_float(data.get("reward_balance") or prize.get("balance_amount"))
        lines.append(f"获得站内余额：**+${reward_balance:.2f}**")
        if data.get("balance_delivered"):
            lines.append("发放状态：**已自动到账**")
        elif data.get("status") == "review":
            lines.append("发放状态：**待核对，请联系管理员核对网站流水**")
            lines.append(f"领取编号：**#{as_int(data.get('record_id'))}**")
        else:
            lines.append("发放状态：**自动发放失败，已进入控制台重试队列**")
            lines.append(f"领取编号：**#{as_int(data.get('record_id'))}**")
    elif prize_type == "item":
        lines.append("领取状态：**等待管理员发放**")
        lines.append(f"领取编号：**#{as_int(data.get('record_id'))}**")
    elif prize_type == "none":
        lines.append("本次没有获得额外积分。")
    lines.extend(
        [
            f"剩余积分：**{as_int(data.get('points')):,}**",
            f"今日次数：{as_int(data.get('draw_count'))}/{as_int(data.get('daily_limit'))}",
        ]
    )
    description = clean_inline(prize.get("description"))
    if description:
        lines.extend(["", f"> {md_escape(description)}"])
    return "\n".join(lines)


def render_prize_pool(data: Any, cost_points: int, daily_limit: int) -> str:
    items = list_items(data)
    enabled = [
        item
        for item in items
        if bool(item.get("enabled", True)) and as_int(item.get("weight")) > 0
        and (item.get("stock") is None or as_int(item["stock"]) > 0)
    ]
    total_weight = sum(as_int(item.get("weight")) for item in enabled)
    lines = [
        "# 🎁 积分奖池",
        "",
        f"每次消耗：**{as_int(cost_points)} 积分**",
        f"每日上限：**{as_int(daily_limit)} 次**",
        "",
        "| 奖项 | 概率 | 库存 |",
        "|---|---:|---:|",
    ]
    for item in enabled:
        probability = as_int(item.get("weight")) / total_weight * 100 if total_weight else 0
        stock = item.get("stock")
        stock_text = "不限" if stock is None else f"{as_int(stock)}"
        lines.append(
            f"| {md_escape(clean_inline(item.get('name') or '奖品'))} | {probability:.2f}% | {stock_text} |"
        )
    if not enabled:
        lines.append("| 暂无可用奖项 | 0% | 0 |")
    return "\n".join(lines)


def render_service_status(data: Any) -> str:
    groups = list_items(data)
    groups.sort(key=lambda item: (as_int(item.get("sort_order")), as_int(item.get("id"))))
    lines = ["# 📡 分组可用性", "", "近 24 小时模型广场探测结果：", ""]
    if not groups:
        lines.append("暂时没有可展示的分组探测数据。")
        return "\n".join(lines)

    lines.extend(["| 分组 | 倍率 | 可用率 |", "|---|---:|---:|"])
    for item in groups:
        name = str(item.get("name") or f"分组 {item.get('id', '')}")
        rate = as_float(item.get("rate_multiplier"))
        availability = item.get("availability") if isinstance(item.get("availability"), dict) else {}
        total = as_int(availability.get("total_count"))
        if not availability or total <= 0:
            availability_text = "⚪ 暂无探测"
        else:
            percent = as_float(availability.get("availability_rate"))
            if percent <= 1:
                percent *= 100
            icon = "🟢" if percent >= 95 else "🟡" if percent >= 80 else "🔴"
            availability_text = f"{icon} {percent:.2f}%"
        lines.append(f"| {md_escape(name)} | **×{rate:g}** | **{availability_text}** |")
    lines.extend(["", "> 可用率来自模型广场分组探测，不是上游供应商数量。"])
    return "\n".join(lines)

