from __future__ import annotations

from datetime import datetime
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
        f"用户 ID：{md_escape(mask_id(data.get('user_id')))}",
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
    period = first(payload, "period", "range", default="本月")
    return "\n".join(
        [
            "# 📊 我的用量",
            "",
            user_label(sender_name),
            "",
            f"统计周期：{md_escape(period)}",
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
    items = list_items(data)
    lines = ["# 📦 我的订阅", "", user_label(sender_name), ""]
    if not items:
        lines.append("当前没有有效订阅。")
        return "\n".join(lines)
    for index, item in enumerate(items[:3], 1):
        plan_data = item.get("plan") if isinstance(item.get("plan"), dict) else {}
        plan = first(item, "plan_name", "product_name", "name", "title")
        if plan is None:
            plan = first(plan_data, "name", "product_name", "title", default=f"订阅 {index}")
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
        if total is None:
            total = first(plan_data, "total_limit_usd")
        daily = first(item, "daily_limit_usd")
        if daily is None:
            daily = first(plan_data, "daily_limit_usd")
        weekly = first(item, "weekly_limit_usd")
        if weekly is None:
            weekly = first(plan_data, "weekly_limit_usd")
        monthly = first(item, "monthly_limit_usd")
        if monthly is None:
            monthly = first(plan_data, "monthly_limit_usd")
        lines.extend(
            [
                f"## {index}. {md_escape(plan)}",
                f"状态：{md_escape(status)}",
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


def _markdown_excerpt(value: Any, limit: int = 100) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ")
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"(^|\s)#{1,6}\s*", r"\1", text)
    text = re.sub(r"[*_`~>|]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text


def render_announcements(data: Any) -> str:
    items = list_items(data)
    lines = ["# 📢 平台公告", ""]
    if not items:
        lines.append("当前没有新公告。")
        return "\n".join(lines)
    for index, item in enumerate(items[:5], 1):
        title = first(item, "title", "name", default=f"公告 {index}")
        content = _markdown_excerpt(first(item, "content", "summary", "body", default=""))
        created = first(item, "published_at", "created_at", "updated_at", default="")
        lines.append(f"## {index}. {md_escape(title)}")
        if created:
            lines.append(f"时间：{md_escape(_format_time(created))}")
        if content:
            lines.append(md_escape(content))
        lines.append("")
    return "\n".join(lines).rstrip()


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


def render_service_status(data: Any) -> str:
    payload = data if isinstance(data, dict) else {}
    group_map = payload.get("group") if isinstance(payload.get("group"), dict) else {}
    groups = [item for item in group_map.values() if isinstance(item, dict)]
    groups.sort(key=lambda item: as_int(item.get("group_id")))
    lines = ["# 🟢 渠道状态", ""]
    if not groups:
        lines.append("暂时没有可展示的渠道可用性数据。")
        return "\n".join(lines)

    normal = 0
    partial = 0
    failed = 0
    rows: list[tuple[str, str, int, int]] = []
    for item in groups:
        name = str(item.get("group_name") or f"分组 {item.get('group_id', '')}")
        available = as_int(item.get("available_count"))
        total = as_int(item.get("total_providers"))
        errors = as_int(item.get("error_count"))
        limited = as_int(item.get("rate_limit_count"))
        if total > 0 and available >= total and errors == 0 and limited == 0:
            state = "🟢 正常"
            normal += 1
        elif available > 0:
            state = "🟡 部分可用"
            partial += 1
        else:
            state = "🔴 异常"
            failed += 1
        rows.append((name, state, available, total))

    if failed:
        overall = "🔴 存在异常分组"
    elif partial:
        overall = "🟡 部分分组可用"
    else:
        overall = "🟢 全部分组正常"
    lines.extend(
        [
            f"整体状态：**{overall}**",
            f"分组数量：{len(groups)}（正常 {normal} / 部分可用 {partial} / 异常 {failed}）",
            "",
            "| 分组 | 状态 | 可用渠道 |",
            "|---|---|---:|",
        ]
    )
    for name, state, available, total in rows:
        lines.append(f"| {md_escape(name)} | {state} | {available}/{total} |")
    return "\n".join(lines)

