package lc_test

import rego.v1

test_isolation if {
	result := data.lc.decision with input as {"schema": "v1", "zone": "private", "action": "synthetic-probe"}
	result["lc-query"].allow
	not result["lc-public-api"].allow
	not result["lc-projection"].allow
	not data.lc.decision["lc-query"].allow with input as {}
}

test_routes if {
	data.system.authz.allow with input as {"method": "POST", "identity": "CN=lc-query", "path": ["v1", "data", "lc", "decision", "lc-query"]}
	not data.system.authz.allow with input as {"method": "GET", "identity": "CN=lc-query", "path": ["v1", "data"]}
}
