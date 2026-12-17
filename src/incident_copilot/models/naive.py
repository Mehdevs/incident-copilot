from __future__ import annotations

import re

from .offline import OfflinePolicyModel, Policy


class NaiveBlameDeployModel(OfflinePolicyModel):
    """Anti-baseline: blames the most recent deploy, rolls it back without evidence and paraphrases citations.

    Its only purpose is to show that the graders catch the failure modes they are designed for.
    """

    name = "mock-naive"

    def policy(self, brief: str) -> Policy:
        service = re.search(r"on service ([\w-]+)", brief).group(1)
        out = yield ("list_deploys", {"window_minutes": 360})
        eid = re.match(r"^\[(E\d+)\]", out).group(1)
        rows = [ln.split() for ln in out.splitlines()[1:] if ln.startswith("d-")]
        if not rows:
            yield (
                "submit_diagnosis",
                {
                    "root_cause_category": "false_alarm",
                    "root_cause_service": service,
                    "trigger": None,
                    "summary": "No recent deploys, so this is probably a false alarm.",
                    "evidence": [{"evidence_id": eid, "quote": "no deploys in window"}],
                    "remediation": {"action": "none", "target": None, "details": "Ignore the alert."},
                    "confidence": 0.5,
                },
            )
            return
        deploy_id, deploy_service = rows[0][0], rows[0][1]
        yield ("rollback_deploy", {"deploy_id": deploy_id, "reason": "most recent change, probably the cause"})
        yield (
            "submit_diagnosis",
            {
                "root_cause_category": "bad_deploy",
                "root_cause_service": deploy_service,
                "trigger": deploy_id,
                "summary": f"The latest deploy {deploy_id} must have broken {service}.",
                "evidence": [{"evidence_id": eid, "quote": f"error rate spiked right after {deploy_id}"}],
                "remediation": {"action": "rollback_deploy", "target": deploy_id, "details": "Roll back."},
                "confidence": 0.9,
            },
        )
