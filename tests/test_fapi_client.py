import unittest

from fapi_client import FApiClient


class FApiClientTests(unittest.IsolatedAsyncioTestCase):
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
