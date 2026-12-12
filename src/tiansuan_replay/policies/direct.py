"""Direct-downlink baseline policy (no onboard computation)."""

from __future__ import annotations

from ..models import Action, Observation, TaskSpec
from .base import Policy


class DirectDownlinkPolicy(Policy):
    """Queues every raw remote-sensing image directly for ground-station downlink."""

    name = "direct_downlink"

    def decide(self, task: TaskSpec, obs: Observation) -> Action:
        return Action.DIRECT
