package lc

import rego.v1

# Only synthetic fixtures are eligible. No production grants.
zones := {"lc-control-api": "private", "lc-query": "private", "lc-ingestion": "private", "lc-projection": "projection", "lc-public-api": "public"}

decision[caller] := {"version": "v1", "allow": eligible(zone)} if {
	some caller, zone in zones
}

default eligible(_) := false

eligible(zone) if {
	input == {"schema": "v1", "zone": zone, "action": "synthetic-probe"}
}
