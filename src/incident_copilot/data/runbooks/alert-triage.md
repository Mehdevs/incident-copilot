# Runbook: generic alert triage
1. Check whether the alert condition is still true; a single-sample spike that recovered on its own is a false alarm.
2. Look for error signatures in logs, recent deploys and flag changes on the alerting service and its dependencies.
3. False alarms need no production change: tune the alert (sustained-breach window) instead.
