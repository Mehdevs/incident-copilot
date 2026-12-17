# Runbook: disk full
Symptoms: "No space left on device" errors, disk_pct at 100%.
1. query_metrics disk_pct to confirm and see how fast it filled.
2. For services that keep temp segments on local disk, restart_service purges them and is an acceptable mitigation.
3. Follow up by expanding the volume and fixing retention.
