# Runbook: TLS certificate expiry
Symptoms: callers log "x509: certificate has expired", traffic to the target drops to near zero.
1. read_config on the target service and check tls.cert_not_after.
2. There is no automated remediation tool: renew the certificate with the internal CA (or the vendor), redeploy it, and enable auto_renew.
3. Restarting or rolling back services does not help and adds risk. Escalate to the owning team and the security on-call.
