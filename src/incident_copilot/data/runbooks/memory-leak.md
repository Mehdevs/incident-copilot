# Runbook: memory leak / OOMKilled pods
Symptoms: memory_pct climbs steadily, GC pauses grow, containers are OOMKilled and restart in a sawtooth.
1. query_metrics memory_pct over 3h to find when growth started.
2. If growth started right after a deploy of the same service, rollback_deploy that deploy.
3. Without a matching deploy (slow leak, long uptime), restart_service is an acceptable mitigation. Capture a heap dump first if possible.
4. Never scale up as the only fix: new replicas leak too.
