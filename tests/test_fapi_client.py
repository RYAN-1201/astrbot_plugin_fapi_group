import unittest
from unittest.mock import AsyncMock, MagicMock

from fapi_client import FApiClient, FApiError


class FApiClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_balance_requires_valid_response_and_no_automatic_replay(self):
        client = FApiClient("https://example.invalid", "", "fake")
        session = MagicMock()
        client._get_session = AsyncMock(return_value=session)
        response = session.request.return_value.__aenter__.return_value
        for status, payload in [(200, ValueError()), (200, {}), (200, {"code": 0, "data": None}),
                                (200, {"code": False, "data": {"id": 7, "balance": 3}}),
                                (200, {"code": 0, "data": {"id": 9, "balance": 3}}),
                                (200, {"code": 0, "data": {"id": 7, "balance": float("nan")}}),
                                (503, {"message": "busy"})]:
            session.request.reset_mock()
            response.status = status
            response.json = AsyncMock(side_effect=[payload])
            with self.assertRaises(FApiError):
                await client.add_user_balance(7, 1, lottery_record_id=1, notes="test")
            session.request.assert_called_once()
        response.status = 200
        response.json = AsyncMock(return_value={"code": 0, "data": {"id": 7, "balance": 0}})
        self.assertEqual((await client.add_user_balance(7, 1, lottery_record_id=1, notes="test"))["id"], 7)

    async def test_paginated_active_notices(self):
        client = FApiClient("https://example.invalid", "", "fake")
        client._request = AsyncMock(side_effect=[
            {"items": [{"id": i} for i in range(7, 2, -1)], "total": 7},
            {"items": [{"id": 2}, {"id": 1}], "total": 7},
        ])
        self.assertEqual(len(await client.get_active_announcements()), 7)
        self.assertEqual(client._request.await_args.kwargs["params"]["page"], 2)
        self.assertEqual(client._request.await_args.kwargs["params"]["status"], "active")
        client._request = AsyncMock(return_value={"items": [], "total": 7})
        with self.assertRaises(FApiError):
            await client.get_active_announcements()

    async def test_add_user_balance_uses_add_and_stable_idempotency_key(self):
        client = FApiClient(
            base_url="https://www.f-api.site",
            qq_bot_token="qqb_test",
            admin_api_key="admin_test",
        )
        calls = []

        async def fake_request(method, path, **kwargs):
            calls.append((method, path, kwargs))
            return {"id": 7, "balance": 12.5}

        client._request = fake_request
        result = await client.add_user_balance(
            7,
            1.25,
            lottery_record_id=88,
            notes="AstrBot 积分抽奖 #88",
        )

        self.assertEqual(result["balance"], 12.5)
        self.assertEqual(len(calls), 1)
        method, path, kwargs = calls[0]
        self.assertEqual(method, "POST")
        self.assertEqual(path, "/users/7/balance")
        self.assertTrue(kwargs["admin"])
        self.assertEqual(
            kwargs["json"],
            {
                "balance": 1.25,
                "operation": "add",
                "notes": "AstrBot 积分抽奖 #88",
            },
        )
        self.assertEqual(kwargs["idempotency_key"], "astrbot-fapi-lottery-88")


if __name__ == "__main__":
    unittest.main()
