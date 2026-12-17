from __future__ import annotations

import pytest

from incident_copilot.approval import DenyAllGate, PolicyGate
from incident_copilot.sandbox import Infra
from incident_copilot.scenario import load_scenario
from incident_copilot.tools import Toolbox


@pytest.fixture
def scenario():
    return load_scenario("bad-deploy-checkout")


@pytest.fixture
def infra(scenario):
    return Infra(scenario)


@pytest.fixture
def toolbox(infra):
    return Toolbox(infra, PolicyGate(infra.scenario.allowed_actions))


@pytest.fixture
def deny_toolbox(infra):
    return Toolbox(infra, DenyAllGate())
