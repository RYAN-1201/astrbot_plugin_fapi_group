from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable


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
        plan = first(item, "plan_name", "name", "plan", "title", default=f"订阅 {index}")
        status = first(item, "status", default="unknown")
        expires = first(item, "expires_at", "end_at", "end_time", "valid_until")
        used = first(item, "used", "used_quota", "usage", "consumed", default=0)
        total = first(item, "quota", "total_quota", "limit", "amount", default=0)
        lines.extend(
            [
                f"## {index}. {md_escape(plan)}",
                f"状态：{md_escape(status)}",
                f"到期：{md_escape(_format_time(expires))}",
                f"额度：{money(used)} / {money(total)}",
                "",
            ]
        )
    return "\n".join(lines).rstrip()


def render_announcements(data: Any) -> str:
    items = list_items(data)
    lines = ["# 📢 平台公告", ""]
    if not items:
        lines.append("当前没有新公告。")
        return "\n".join(lines)
    for index, item in enumerate(items[:5], 1):
        title = first(item, "title", "name", default=f"公告 {index}")
        content = str(first(item, "content", "summary", "body", default="")).strip()
        content = content.replace("\r", " ").replace("\n", " ")
        if len(content) > 100:
            content = content[:100] + "…"
        created = first(item, "published_at", "created_at", "updated_at", default="")
        lines.append(f"## {index}. {md_escape(title)}")
        if created:
            lines.append(f"时间：{md_escape(_format_time(created))}")
        if content:
            lines.append(md_escape(content))
        lines.append("")
    return "\n".join(lines).rstrip()


def render_pricing(data: Any) -> str:
    items = list_items(data)
    lines = ["# 💵 模型价格", ""]
    if not items:
        lines.append("暂时没有可展示的价格数据。")
        return "\n".join(lines)
    lines.extend(["| 模型 | 输入 | 输出 |", "|---|---:|---:|"])
    for item in items[:8]:
        name = first(item, "model", "model_name", "name", "id", default="未知模型")
        input_price = first(item, "input_price", "prompt_price", "input", default=0)
        output_price = first(item, "output_price", "completion_price", "output", default=0)
        lines.append(
            f"| {md_escape(name)} | {money(input_price)} | {money(output_price)} |"
        )
    lines.extend(["", "> 价格单位以网站后台返回的数据为准。"])
    return "\n".join(lines)


def _walk_dicts(value: Any) -> Iterable[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_dicts(child)


def render_service_status(data: Any) -> str:
    healthy = 0
    degraded = 0
    unavailable = 0
    for item in _walk_dicts(data):
        raw = str(first(item, "status", "state", "health", default="")).lower()
        if raw in {"healthy", "available", "active", "ok", "normal", "up"}:
            healthy += 1
        elif raw in {"degraded", "warning", "partial", "busy", "rate_limited"}:
            degraded += 1
        elif raw in {"down", "unavailable", "disabled", "error", "failed", "offline"}:
            unavailable += 1
    total = healthy + degraded + unavailable
    if unavailable:
        overall = "🟠 部分服务异常"
    elif degraded:
        overall = "🟡 部分服务繁忙"
    elif healthy:
        overall = "🟢 服务正常"
    else:
        overall = "🟢 服务状态已更新"
    lines = ["# 🟢 服务状态", "", f"整体状态：**{overall}**"]
    if total:
        lines.extend(
            [
                "",
                f"正常节点：{healthy}",
                f"繁忙节点：{degraded}",
                f"异常节点：{unavailable}",
            ]
        )
    return "\n".join(lines)

