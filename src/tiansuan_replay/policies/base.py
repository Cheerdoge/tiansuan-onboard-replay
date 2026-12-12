"""Abstract policy interface for onboard compute vs. direct downlink decisions."""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..models import Action, Observation, TaskSpec


class Policy(ABC):
    """Base interface implemented by all online scheduling policies."""

    name: str = "base"

    @abstractmethod
    def decide(self, task: TaskSpec, obs: Observation) -> Action:
        """Choose whether `task` should be downlinked directly or computed onboard."""
