package system.authz

import rego.v1

default allow := false

allow if {
	input.method == "POST"
	some caller in {"lc-control-api", "lc-query", "lc-ingestion", "lc-public-api", "lc-projection"}
	input.identity == concat("", ["CN=", caller])
	input.path == ["v1", "data", "lc", "decision", caller]
}
