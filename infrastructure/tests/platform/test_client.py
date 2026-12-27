"""Caller contract tests complement the native mTLS probes."""
import unittest
from unittest.mock import patch

from adapter import authorized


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
