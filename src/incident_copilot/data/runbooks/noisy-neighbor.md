# Runbook: noisy neighbor / CPU contention
Symptoms: latency rises on a service whose own load is unchanged; it logs CPU throttling; another workload on the same node saturates CPU.
1. list_services to find workloads sharing the node.
2. query_metrics cpu_pct on co-located workloads; the one pinned near 100% is the neighbor.
3. Mitigate by scaling the victim (more replicas land on other nodes) or scaling the neighbor down if it is a batch job.
4. Long term: move batch workloads to a dedicated node pool with CPU limits.
