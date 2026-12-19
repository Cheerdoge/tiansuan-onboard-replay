"""Abstract policy interface for onboard compute vs. direct downlink decisions."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from ..models import Action, Observation, SimulationResult, TaskSpec

if TYPE_CHECKING:
    from ..simulator import ReplaySimulator


class Policy(ABC):
    """Base interface implemented by all online scheduling policies."""

    name: str = "base"

    @abstractmethod
    def decide(self, task: TaskSpec, obs: Observation) -> Action:
        """Choose whether `task` should be downlinked directly or computed onboard."""


class OfflinePolicy(ABC):
    """Offline solvers may examine the entire scenario, including future tasks."""

    @abstractmethod
    def solve(self, simulator: ReplaySimulator) -> SimulationResult:
        """Return the selected plan's actual replay result."""
