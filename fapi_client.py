from __future__ import annotations

import asyncio
from dataclasses import dataclass
import math
import time
from typing import Any
from urllib.parse import quote

import aiohttp


@dataclass(slots=True)
class FApiError(Exception):
    message: str
    reason: str = ""
    status: int = 0

    def __str__(self) -> str:
        return self.message


class FApiClient:
    """F-API 的 QQ 绑定、管理员查询和抽奖余额发放客户端。"""

    def __init__(
        self,
        base_url: str,
        qq_bot_token: str,
        admin_api_key: str = "",
        timeout: int = 10,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.qq_bot_token = qq_bot_token.strip()
        self.admin_api_key = admin_api_key.strip()
        self.timeout = max(3, min(int(timeout), 60))
        self._session: aiohttp.ClientSession | None = None
        self._group_rate_catalog: list[dict[str, Any]] = []
        self._group_rate_catalog_at = 0.0
        self._group_rate_cache_seconds = 60.0

    @property
    def has_admin_api(self) -> bool:
        return bool(self.admin_api_key)

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=self.timeout)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def _request(
        self,
        method: str,
        path: str,
        *,
        admin: bool = False,
        public: bool = False,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        idempotency_key: str = "",
    ) -> Any:
        if public:
            headers = {"Accept-Language": "zh-CN"}
            prefix = "/api/v1"
        elif admin:
            if not self.admin_api_key:
                raise FApiError("扩展查询功能尚未配置", "ADMIN_API_NOT_CONFIGURED")
            headers = {
                "x-api-key": self.admin_api_key,
                "Accept-Language": "zh-CN",
            }
            prefix = "/api/v1/admin"
        else:
            if not self.qq_bot_token:
                raise FApiError("账号服务尚未配置", "QQ_BOT_TOKEN_NOT_CONFIGURED")
            headers = {
                "Authorization": f"Bearer {self.qq_bot_token}",
                "Accept-Language": "zh-CN",
            }
            prefix = "/api/v1/qq-bot"

        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        session = await self._get_session()
        url = f"{self.base_url}{prefix}{path}"
        # A timeout after a write is ambiguous; only retry reads automatically.
        attempts = 3 if method.upper() == "GET" else 1
        retry_statuses = {429, 500, 502, 503, 504}
        for attempt in range(attempts):
            try:
                async with session.request(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json=json,
                    allow_redirects=False,
                ) as response:
                    try:
                        body = await response.json(content_type=None)
                    except ValueError:
                        body = {}
                    if idempotency_key and 200 <= response.status < 300 and (
                        not isinstance(body, dict) or type(body.get("code")) is not int
                        or body["code"] != 0 or "data" not in body
                    ):
                        raise FApiError("余额接口响应异常，请核对网站流水", "INVALID_DELIVERY", response.status)
                    if 200 <= response.status < 300 and (
                        not isinstance(body, dict) or body.get("code", 0) == 0
                    ):
                        if isinstance(body, dict) and "data" in body:
                            return body["data"]
                        return body

                    if isinstance(body, dict):
                        message = str(body.get("message") or "接口请求失败")
                        reason = str(body.get("reason") or "")
                    else:
                        message = "接口请求失败"
                        reason = ""
                    if attempt + 1 < attempts and response.status in retry_statuses:
                        await asyncio.sleep(0.4 * (2**attempt))
                        continue
                    raise FApiError(message, reason, response.status)
            except FApiError:
                raise
            except TimeoutError as exc:
                if attempt + 1 < attempts:
                    await asyncio.sleep(0.4 * (2**attempt))
                    continue
                raise FApiError("接口响应超时，请稍后重试", "TIMEOUT") from exc
            except aiohttp.ClientError as exc:
                if attempt + 1 < attempts:
                    await asyncio.sleep(0.4 * (2**attempt))
                    continue
                raise FApiError("暂时无法连接账号服务，请稍后重试", "NETWORK_ERROR") from exc

        raise FApiError("接口请求失败", "RETRY_EXHAUSTED")

    async def bind(self, qq: str, code: str) -> dict[str, Any]:
        data = await self._request(
            "POST",
            "/bind",
            json={"qq": qq, "code": code},
        )
        return data if isinstance(data, dict) else {}

    async def get_bound_user(self, qq: str) -> dict[str, Any]:
        data = await self._request("GET", f"/users/{quote(qq, safe='')}")
        return data if isinstance(data, dict) else {}

    async def unbind(self, qq: str) -> dict[str, Any]:
        data = await self._request("DELETE", f"/users/{quote(qq, safe='')}")
        return data if isinstance(data, dict) else {}

    async def get_user_usage(self, user_id: int, period: str = "month") -> Any:
        return await self._request(
            "GET",
            f"/users/{user_id}/usage",
            admin=True,
            params={"period": period},
        )

    async def get_user_subscriptions(self, user_id: int) -> Any:
        return await self._request(
            "GET",
            f"/users/{user_id}/subscriptions",
            admin=True,
            params={"page": 1, "page_size": 20},
        )

    async def add_user_balance(
        self,
        user_id: int,
        amount: float,
        *,
        lottery_record_id: int,
        notes: str,
    ) -> dict[str, Any]:
        if user_id <= 0 or lottery_record_id <= 0 or not math.isfinite(amount) or amount <= 0:
            raise FApiError("余额发放参数错误", "INVALID_PRIZE")
        data = await self._request(
            "POST",
            f"/users/{int(user_id)}/balance",
            admin=True,
            json={
                "balance": float(amount),
                "operation": "add",
                "notes": str(notes or "")[:500],
            },
            idempotency_key=f"astrbot-fapi-lottery-{int(lottery_record_id)}",
        )
        if (
            not isinstance(data, dict)
            or type(data.get("id")) is not int or data["id"] != user_id
            or type(data.get("balance")) not in (int, float)
            or not math.isfinite(data["balance"])
        ):
            raise FApiError("余额接口未返回匹配的用户及余额，请核对网站流水", "INVALID_DELIVERY")
        return data

    async def add_speech_reward_balance(
        self,
        user_id: int,
        amount: float,
        *,
        reward_record_id: int,
        notes: str,
    ) -> dict[str, Any]:
        if user_id <= 0 or reward_record_id <= 0 or not math.isfinite(amount) or amount <= 0:
            raise FApiError("余额发放参数错误", "INVALID_PRIZE")
        data = await self._request(
            "POST",
            f"/users/{int(user_id)}/balance",
            admin=True,
            json={
                "balance": float(amount),
                "operation": "add",
                "notes": str(notes or "")[:500],
            },
            idempotency_key=f"astrbot-fapi-speech-{int(reward_record_id)}",
        )
        if (
            not isinstance(data, dict)
            or type(data.get("id")) is not int or data["id"] != user_id
            or type(data.get("balance")) not in (int, float)
            or not math.isfinite(data["balance"])
        ):
            raise FApiError("余额接口未返回匹配的用户及余额，请核对网站流水", "INVALID_DELIVERY")
        return data

    async def get_announcements(self) -> Any:
        return await self._request(
            "GET",
            "/announcements",
            admin=True,
            params={"page": 1, "page_size": 5, "sort_by": "created_at", "sort_order": "desc"},
        )

    async def get_active_announcements(self) -> list[dict[str, Any]]:
        """Read a complete snapshot; never advance a group baseline on a broken page."""
        items: dict[int, dict[str, Any]] = {}
        page = 1
        while True:
            data = await self._request(
                "GET", "/announcements", admin=True,
                params={"page": page, "page_size": 100, "status": "active",
                        "sort_by": "id", "sort_order": "desc"},
            )
            rows = data.get("items") if isinstance(data, dict) else data
            total = data.get("total") if isinstance(data, dict) else None
            if not isinstance(rows, list) or (total is not None and (type(total) is not int or total < 0)):
                raise FApiError("公告列表格式异常", "INVALID_ANNOUNCEMENTS")
            for row in rows:
                if not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] <= 0:
                    raise FApiError("公告 ID 格式异常", "INVALID_ANNOUNCEMENTS")
                if row["id"] in items:
                    raise FApiError("公告分页发生变化，请稍后重试", "ANNOUNCEMENTS_CHANGED")
                items[row["id"]] = row
            if (total is not None and len(items) == total) or (total is None and len(rows) < 100):
                return list(items.values())
            if not rows or (total is not None and len(items) > total):
                raise FApiError("公告分页不完整", "INVALID_ANNOUNCEMENTS")
            page += 1

    async def get_user_group_rates(self, user_id: int) -> list[dict[str, Any]]:
        now = time.monotonic()
        if not self._group_rate_catalog or now - self._group_rate_catalog_at >= self._group_rate_cache_seconds:
            groups_data = await self._request("GET", "/groups/all", admin=True)
            groups = groups_data if isinstance(groups_data, list) else []
            active_groups = [
                group
                for group in groups
                if isinstance(group, dict) and str(group.get("status") or "active") == "active"
            ]
            semaphore = asyncio.Semaphore(4)

            async def load_group(group: dict[str, Any]) -> dict[str, Any]:
                group_id = int(group.get("id") or 0)
                overrides: list[dict[str, Any]] = []
                if group_id > 0:
                    try:
                        async with semaphore:
                            response = await self._request(
                                "GET",
                                f"/groups/{group_id}/rate-multipliers",
                                admin=True,
                            )
                        if isinstance(response, list):
                            overrides = [entry for entry in response if isinstance(entry, dict)]
                    except FApiError:
                        overrides = []
                return {
                    "id": group_id,
                    "name": str(group.get("name") or f"分组 {group_id}"),
                    "default_rate_multiplier": float(group.get("rate_multiplier") or 0),
                    "sort_order": int(group.get("sort_order") or 0),
                    "overrides": overrides,
                }

            catalog = await asyncio.gather(*(load_group(group) for group in active_groups))
            self._group_rate_catalog = sorted(catalog, key=lambda item: (item["sort_order"], item["id"]))
            self._group_rate_catalog_at = time.monotonic()

        result: list[dict[str, Any]] = []
        for group in self._group_rate_catalog:
            effective_rate = float(group["default_rate_multiplier"])
            customized = False
            for entry in group["overrides"]:
                try:
                    matched = int(entry.get("user_id") or 0) == user_id
                except (TypeError, ValueError):
                    matched = False
                if matched:
                    effective_rate = float(entry.get("rate_multiplier") or 0)
                    customized = True
                    break
            result.append(
                {
                    "id": group["id"],
                    "name": group["name"],
                    "rate_multiplier": effective_rate,
                    "default_rate_multiplier": group["default_rate_multiplier"],
                    "customized": customized,
                    "sort_order": group["sort_order"],
                }
            )
        return result

    async def get_service_status(self) -> Any:
        return await self._request(
            "GET",
            "/marketplace/models",
            public=True,
            params={"include_capacity": "false"},
        )

