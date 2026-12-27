"""Caller contract tests complement the native mTLS probes."""
import os
import unittest
from unittest.mock import patch

from adapter import authorized, probe


class CacheTTL(unittest.TestCase):
    @patch.dict(os.environ, CACHE_TTL_SECONDS="37")
    @patch("adapter.cache", side_effect=["PONG", "OK", "fixture"])
    def test_client_uses_configured_expiry(self, cache):
        probe("lc-ingestion", "lc-valkey", "ingestion-cache-rw")
        cache.assert_any_call("lc-ingestion", "SET", "ingestion:probe", "fixture", "EX", "37")

    @patch("adapter.cache", return_value="PONG")
    def test_invalid_expiry_never_writes(self, cache):
        for ttl in ("0", "-1", "86401", "unknown"):
            with patch.dict(os.environ, CACHE_TTL_SECONDS=ttl), self.assertRaises(ValueError):
                probe("lc-control-api", "lc-valkey", "control-cache-rw")
        self.assertTrue(all(call.args[1] == "PING" for call in cache.call_args_list))


class FailClosed(unittest.TestCase):
    @patch("adapter.policy")
    def test_invalid_response(self, decide):
        for account in ("lc-projection", "lc-public-api", "lc-control-api", "lc-query", "lc-ingestion"):
            for value in [None, {}, [], {"allow": True}, {"version": "v2", "allow": True},
                          {"version": "v1", "allow": 1}, {"version": "v1", "allow": False},
                          {"version": "v1", "allow": True, "extra": "unexpected"}]:
                decide.return_value = value
                self.assertFalse(authorized(account, {}))

    @patch("adapter.policy")
    def test_outages(self, decide):
        for fault in (TimeoutError, ConnectionRefusedError, KeyError, ValueError):
            decide.side_effect = fault
            self.assertFalse(authorized("lc-projection", {}))


if __name__ == "__main__":
    unittest.main()
