"""Process-then-downlink baseline policy (always executes onboard processing first)."""

from __future__ import annotations

from ..models import Action, Observation, TaskSpec
from .base import Policy


class ProcessThenDownlinkPolicy(Policy):
    """Routes every task through onboard processing before downlink."""

    name = "process_then_downlink"

    def decide(self, task: TaskSpec, obs: Observation) -> Action:
        return Action.ONBOARD_COMPUTE
