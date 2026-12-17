# Runbook: database connection exhaustion
Symptoms: clients log "timeout acquiring connection from pool", the database logs "too many clients", active_connections pinned at max_connections.
1. query_metrics active_connections on the database to find the saturation onset.
2. Identify the top client (database logs list top clients by connections).
3. If the top client was deployed just before onset, check its pool size in read_config and rollback_deploy.
4. If no deploy explains it, the client is probably leaking connections: restart_service on that client.
5. Do NOT restart the database: it drops every in-flight transaction and does not fix the client.
