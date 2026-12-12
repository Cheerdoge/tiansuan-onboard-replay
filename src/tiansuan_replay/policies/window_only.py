"""Contact-window-only policy ignoring thermal and battery constraints."""

from __future__ import annotations

from ..models import Action, Observation, TaskSpec
from .base import Policy

EPS = 1e-9


class WindowOnlyPolicy(Policy):
    """Chooses onboard compute whenever raw image size exceeds remaining window capacity."""

    name = "window_only"

    def decide(self, task: TaskSpec, obs: Observation) -> Action:
        usable_cap_mb = 0.0
        for window in obs.windows:
            eff_start = max(window.start_s, obs.now)
            eff_end = min(window.end_s, task.deadline_s)
            if eff_end > eff_start:
                usable_cap_mb += (eff_end - eff_start) * window.rate_mb_per_s

        free_cap_mb = usable_cap_mb - obs.committed_downlink_mb
        if task.raw_mb <= free_cap_mb + EPS:
            return Action.DIRECT
        return Action.ONBOARD_COMPUTE
