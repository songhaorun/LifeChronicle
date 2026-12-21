"""Reject false positive Kafka authorization evidence and malformed keys."""
import unittest
from unittest.mock import patch

from payload import fixture, encoded_key
from kafka_acl import verdict
from kafka import collector_response


class ProbeTests(unittest.TestCase):
    def test_only_authorization_errors_are_denials(self):
        self.assertEqual(verdict("allow", "produce"), "allow")
        self.assertEqual(verdict("deny:TopicAuthorizationException", "produce"), "deny")
        self.assertEqual(verdict("deny:GroupAuthorizationException", "other-consumer-group"), "deny")
        for response in ("error:TimeoutException", "deny:AuthenticationException", "deny",
                         "deny:GroupAuthorizationException", "NO_ACK:TimeoutException"):
            with self.assertRaises(RuntimeError):
                verdict(response, "produce")

    def test_no_durable_offset_no_success(self):
        self.assertEqual(collector_response("ack:0"), (200, 0))
        for result in ("allow", "ack:", "ack:-1", "ack:0:1", "NO_ACK:TimeoutException",
                       "NO_ACK:NotEnoughReplicasException", "error:AuthenticationException"):
            self.assertEqual(collector_response(result), (503, None))

    def test_key_missing(self):
        for bad in ([], ["missing"], ["", "0"], [None, "0"]):
            with self.assertRaises(ValueError):
                encoded_key(bad, 2)
        self.assertEqual(encoded_key(["é", "0"], 2).hex(), "00000002c3a90000000130")
        with patch("payload.yaml.safe_load", return_value={"partitioning": {"fields": ["user_id", "stream"]}}):
            with self.assertRaises(ValueError):
                fixture()


if __name__ == "__main__":
    unittest.main()
