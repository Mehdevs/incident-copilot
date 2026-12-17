# Runbook: feature flag incidents
Symptoms: errors mention a flag-gated code path, or behavior changes exactly when a flag was flipped.
1. list_flags and check last_changed: a flag that has not changed in days is unlikely to be the trigger.
2. If the flag change lines up with the onset, toggle_flag back to its previous value. This is the fastest and safest mitigation.
3. Kill switches (flags that disable protections such as caching) must be re-enabled, not disabled.
