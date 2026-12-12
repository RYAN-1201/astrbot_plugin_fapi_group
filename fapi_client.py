from __future__ import annotations

from dataclasses import dataclass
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
    """F-API 的 QQ 绑定接口和只读管理员接口客户端。"""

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
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> Any:
        if admin:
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

        session = await self._get_session()
        url = f"{self.base_url}{prefix}{path}"
        try:
            async with session.request(
                method,
                url,
                headers=headers,
                params=params,
                json=json,
            ) as response:
                try:
                    body = await response.json(content_type=None)
                except Exception:
                    body = {}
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
                raise FApiError(message, reason, response.status)
        except FApiError:
            raise
        except TimeoutError as exc:
            raise FApiError("接口响应超时，请稍后重试", "TIMEOUT") from exc
        except aiohttp.ClientError as exc:
            raise FApiError("暂时无法连接账号服务，请稍后重试", "NETWORK_ERROR") from exc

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

    async def get_announcements(self) -> Any:
        return await self._request(
            "GET",
            "/announcements",
            admin=True,
            params={"page": 1, "page_size": 5, "sort": "created_at", "order": "desc"},
        )

    async def get_pricing(self) -> Any:
        return await self._request("GET", "/pricing/defaults", admin=True)

    async def get_service_status(self) -> Any:
        return await self._request("GET", "/ops/provider-availability", admin=True)

