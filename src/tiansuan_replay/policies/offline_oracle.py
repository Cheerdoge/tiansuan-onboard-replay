"""Exhaustive reference for small scenarios under the simulator's FIFO rules."""

from __future__ import annotations

from itertools import product
from typing import TYPE_CHECKING

from ..models import Action, Observation, SimulationResult, TaskSpec
from .base import OfflinePolicy, Policy

if TYPE_CHECKING:
    from ..simulator import ReplaySimulator


class _FixedPlan(Policy):
    """Consume one action per admitted task, in the simulator's arrival order."""

    def __init__(self, name: str, actions: tuple[Action, ...]) -> None:
        self.name = name
        self._actions = iter(actions)

    def decide(self, task: TaskSpec, obs: Observation) -> Action:
        return next(self._actions)


def _score(result: SimulationResult) -> tuple[float, int, int, float, float]:
    # Prefer budget-feasible plans; maximize quality-qualified on-time deliveries first.
    return (
        round(result.energy_ledger.over_budget_j, 9),
        -result.qualified_delivered_tasks,
        -result.delivered_tasks,
        round(result.thermal_ledger.over_temp_s, 9),
        round(result.energy_ledger.total_j, 9),
    )


class OfflineOraclePolicy(OfflinePolicy):
    """Enumerate all binary decisions without altering dispatch or accounting."""

    name = "offline_oracle"
    max_tasks = 12

    def solve(self, simulator: ReplaySimulator) -> SimulationResult:
        count = len(simulator.replay_tasks)
        if count > self.max_tasks:
            raise ValueError(f"{self.name} supports at most {self.max_tasks} tasks, got {count}")

        # min keeps the first equal result, so ties prefer DIRECT at the first
        # differing decision. Even an empty scenario has one plan.
        plans = product((Action.DIRECT, Action.ONBOARD_COMPUTE), repeat=count)
        return min((simulator.run(_FixedPlan(self.name, plan)) for plan in plans), key=_score)
