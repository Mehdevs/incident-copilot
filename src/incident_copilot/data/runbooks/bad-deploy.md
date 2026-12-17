# Runbook: suspected bad deploy
Symptoms: error rate or latency step change that starts within minutes of a deploy; errors tagged with the new version.
1. Confirm the onset with query_metrics (first anomaly) and compare it to the deploy time from list_deploys.
2. Check that error logs carry the new version tag (version=...). A deploy without matching log evidence is a coincidence, not a cause.
3. Mitigate with rollback_deploy on the offending deploy id. Rollback is preferred over restart or scale.
4. After rollback, watch error_rate_pct for 10 minutes. Open a postmortem and add a regression test.
