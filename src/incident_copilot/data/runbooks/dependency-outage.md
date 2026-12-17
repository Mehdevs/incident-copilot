# Runbook: third-party dependency outage
Symptoms: calls to an external provider return 5xx; circuit breakers open; nothing changed on our side.
1. Confirm the errors are confined to calls to the external dependency.
2. Check the provider status page and open a ticket with the vendor.
3. No rollback, restart or scale on our side fixes a vendor outage. Keep the circuit breaker open, enable degraded mode if available, and communicate status.
