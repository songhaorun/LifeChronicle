"""Offline failure cases and role checks for the security bootstrap."""
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import foundation
import matrix
import operators
import privacy


class SecurityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = foundation.render("local")
        cls.zones = {o["metadata"]["name"][3:] for o in yaml.safe_load_all(cls.raw)
                     if o["kind"] == "Namespace"}

    def test_no_zone_only_peer(self):
        docs = list(yaml.safe_load_all(self.raw))
        outgoing = next(o for o in docs if o["metadata"]["name"] == "out-lc-public-api-lc-snapshot-read")
        del outgoing["spec"]["egress"][0]["to"][0]["podSelector"]
        with self.assertRaises((AssertionError, KeyError)):
            matrix.check(foundation.CHART, docs, self.zones)

    def test_duplicate_inventory(self):
        with self.assertRaises(ValueError):
            foundation.inventory(self.raw + "\n" + self.raw)

    def test_controller_authority(self):
        role = {"kind": "ClusterRole", "metadata": {"name": "argocd-application-controller"},
                "rules": [{"verbs": ["*"]}]}
        spec = {"initContainers": [{}]}
        redis = {"kind": "Deployment", "metadata": {"name": "argocd-redis"},
                 "spec": {"template": {"spec": spec}}}
        roles = foundation.restrict_core([role, redis], list(yaml.safe_load_all(self.raw)))
        self.assertFalse(spec["automountServiceAccountToken"])
        self.assertEqual(len(roles), 2 * len(self.zones))
        for obj in [role, *roles]:
            for rule in obj.get("rules", []):
                self.assertNotIn("secrets", rule["resources"])
                self.assertNotIn("*", rule["verbs"])
                if set(rule["verbs"]) - {"get", "list", "watch"}:
                    self.assertTrue(rule["resourceNames"])

    def test_operator_scope(self):
        role = {"kind": "ClusterRole", "metadata": {"name": "cert-manager-controller-certificates"},
                "rules": [{"resources": ["orders"]}]}
        self.assertTrue(operators.narrow(role))
        self.assertEqual((role["kind"], role["metadata"]["namespace"]), ("Role", "lc-control"))
        self.assertEqual(role["rules"][0]["resources"], ["certificaterequests"])
        self.assertFalse(operators.narrow({"kind": "ClusterRole", "metadata": {"name": "unknown"}}))
        bad = {"metadata": {"namespace": "lc-control"},
               "spec": {"template": {"spec": {"serviceAccountName": "cert-manager-webhook"}}}}
        with self.assertRaises(ValueError):
            operators.policy(bad, [])

    def test_credential_contract(self):
        root = foundation.ROOT / "operators"
        source = yaml.safe_load((root / "credential.yaml").read_text())
        for key in ("owner", "scope", "consumer", "rotation_period", "revoke_runbook"):
            self.assertTrue(source["metadata"]["annotations"]["lifechronicle.io/" + key])
        self.assertEqual(source["kind"], "ExternalSecret")
        self.assertEqual(source["spec"]["secretStoreRef"], {"name": "lc-provider", "kind": "SecretStore"})
        self.assertEqual({r["remoteRef"]["property"] for r in source["spec"]["data"]}, {"active", "previous"})
        for path in root.glob("*.yaml"):
            self.assertFalse(privacy.sensitive(path.read_bytes()))

    def test_secret_stdin_is_quiet(self):
        with patch.object(subprocess, "run") as call:
            foundation.run("kubectl", "create", "-f", "-", data='{"stringData":{}}')
            self.assertEqual(call.call_args.kwargs["stderr"], subprocess.PIPE)


if __name__ == "__main__":
    unittest.main()
