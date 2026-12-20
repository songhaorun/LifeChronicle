"""Reject false positive Kafka authorization evidence and malformed keys."""
import subprocess
import unittest
from unittest.mock import patch

from kafka import fixture
from kafka_acl import verdict


class ProbeTests(unittest.TestCase):
    def test_only_authorization_errors_are_denials(self):
        self.assertEqual(verdict("allow", "produce"), "allow")
        self.assertEqual(verdict("deny:TopicAuthorizationException", "produce"), "deny")
        self.assertEqual(verdict("deny:GroupAuthorizationException", "other-consumer-group"), "deny")
        for response in ("error:TimeoutException", "deny:AuthenticationException", "deny",
                         "deny:GroupAuthorizationException", "NO_ACK:TimeoutException"):
            with self.assertRaises(RuntimeError):
                verdict(response, "produce")

    def test_key_missing(self):
        with patch("kafka.yaml.safe_load", return_value={"partitioning": {"fields": ["user_id", "stream"]}}):
            with self.assertRaises(ValueError):
                fixture()


if __name__ == "__main__":
    unittest.main()
