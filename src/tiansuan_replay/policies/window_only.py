"""Contact-window-only policy ignoring thermal, battery, and quality constraints."""

from __future__ import annotations

from ..models import BYTE_EPS, Action, Observation, TaskSpec
from .base import Policy


class WindowOnlyPolicy(Policy):
    """Chooses onboard compute whenever raw image size exceeds remaining window capacity."""

    name = "window_only"

    def decide(self, task: TaskSpec, obs: Observation) -> Action:
        usable_cap_bytes = 0.0
        for window in obs.windows:
            eff_start = max(window.start_s, obs.now)
            eff_end = min(window.end_s, task.deadline_s)
            if eff_end > eff_start:
                usable_cap_bytes += (eff_end - eff_start) * window.rate_bytes_per_s

        free_cap_bytes = usable_cap_bytes - obs.committed_downlink_bytes
        if task.raw_bytes <= free_cap_bytes + BYTE_EPS:
            return Action.DIRECT
        return Action.ONBOARD_COMPUTE
