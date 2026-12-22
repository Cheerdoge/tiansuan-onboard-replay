"""Decision boundaries and hand-calculated comparisons across all policies."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tiansuan_replay import ContactWindow, ReplaySimulator, Scenario, TaskSpec  # noqa: E402
from tiansuan_replay.policies import (  # noqa: E402
    DirectDownlinkPolicy,
    JointPolicy,
    OfflineOraclePolicy,
    ProcessThenDownlinkPolicy,
    ThermalBatteryOnlyPolicy,
    WindowOnlyPolicy,
)

DEMO = Scenario.from_json(ROOT / "data/synthetic/two_window_demo.json")
TRADEOFF = Scenario.from_json(ROOT / "data/synthetic/resource_tradeoff.json")
MB = 1_000_000.0


class TestResourcePolicies(unittest.TestCase):
    def test_invalid_budget_and_rate(self) -> None:
        for fields in (
            {"initial_energy_j": -1},
            {"initial_energy_j": float("inf")},
            {"reserve_energy_j": -1},
            {"reserve_energy_j": 1},
            {"initial_energy_j": 10, "reserve_energy_j": 11},
            {"nominal_tx_rate_bytes_per_s": 0},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                replace(DEMO.satellite, **fields)

    def test_backlog_heat_and_energy_without_windows(self) -> None:
        # At t=5 the first task has 10 s left. Both computations reach exactly
        # 70 C. Nominal transmission of 20M bytes at 2M B/s costs 50 J.
        # Total projection: 200 idle + 300 compute + 50 tx = 550 J.
        tasks = (
            TaskSpec("A", 0, 100, 50 * MB, 15, 10 * MB),
            TaskSpec("B", 5, 100, 50 * MB, 15, 10 * MB),
        )
        for initial, limit, expected in (
            (600, 70, "onboard_compute"),
            (599, 70, "direct"),
            (600, 69, "direct"),
        ):
            with self.subTest(initial=initial, limit=limit):
                sat = replace(
                    DEMO.satellite,
                    initial_energy_j=initial,
                    reserve_energy_j=50,
                    nominal_tx_rate_bytes_per_s=2 * MB,
                    t_max_c=limit,
                )
                scenario = replace(DEMO, satellite=sat, horizon_s=100, windows=(), tasks=tasks)
                result = ReplaySimulator(scenario).run(ThermalBatteryOnlyPolicy())
                self.assertEqual(result.task_records[0].action, "onboard_compute")
                self.assertEqual(result.task_records[1].action, expected)
                self.assertEqual(result.thermal_ledger.over_temp_s, 0)
                self.assertEqual(result.energy_ledger.tx_j, 0)

    def test_joint_respects_readiness_deadline_and_variable_rates(self) -> None:
        # The first window closes before compute ends. W2 provides exactly
        # 10M bytes at 2M B/s. Full projection is 50 idle + 200 compute + 25 tx.
        windows = (
            ContactWindow("W1", 0, 10, 1 * MB),
            ContactWindow("W2", 20, 25, 2 * MB),
        )
        for duration, deadline, budget, expected in (
            (20, 25, 275, "onboard_compute"),
            (21, 25, 300, "direct"),
            (20, 24, 300, "direct"),
            (20, 25, 274, "direct"),
        ):
            with self.subTest(duration=duration, deadline=deadline, budget=budget):
                scenario = replace(
                    DEMO,
                    horizon_s=25,
                    windows=windows,
                    satellite=replace(DEMO.satellite, initial_energy_j=budget),
                    tasks=(TaskSpec("A", 0, deadline, 50 * MB, duration, 10 * MB),),
                )
                result = ReplaySimulator(scenario).run(JointPolicy())
                self.assertEqual(result.task_records[0].action, expected)
                self.assertEqual(result.delivered_tasks, int(expected == "onboard_compute"))
                self.assertEqual(result.energy_ledger.over_budget_j, 0)

    def test_joint_includes_compute_queue_in_ready_time(self) -> None:
        # Total capacity fits two 10M results, but B would be ready at 30 s.
        scenario = replace(
            DEMO,
            windows=(ContactWindow("W", 15, 35, 1 * MB),),
            tasks=(
                TaskSpec("A", 0, 35, 50 * MB, 15, 10 * MB),
                TaskSpec("B", 0, 35, 50 * MB, 15, 10 * MB),
            ),
        )
        result = ReplaySimulator(scenario).run(JointPolicy())
        self.assertEqual([r.action for r in result.task_records], ["onboard_compute", "direct"])

    def test_joint_can_send_prior_data_while_computing(self) -> None:
        # A transmits from 0 to 10. At t=5 B arrives and computes until t=10.
        # Its 10M result fits exactly across the remaining two windows.
        scenario = replace(
            DEMO,
            windows=(
                ContactWindow("W1", 0, 14, 1 * MB),
                ContactWindow("W2", 20, 23, 2 * MB),
            ),
            tasks=(
                TaskSpec("A", 0, 23, 10 * MB, 5, 2 * MB),
                TaskSpec("B", 5, 23, 50 * MB, 5, 10 * MB),
            ),
            satellite=replace(DEMO.satellite, initial_energy_j=735),
        )
        result = ReplaySimulator(scenario).run(JointPolicy())
        self.assertEqual(result.delivered_tasks, 2)
        self.assertEqual(result.task_records[1].compute_end_s, 10)
        self.assertEqual(result.task_records[1].downlink_end_s, 23)
        self.assertEqual(result.energy_ledger.total_j, 735)

    def test_joint_can_compress_for_energy_even_when_raw_fits(self) -> None:
        # Direct costs 600 + 250 J, compute costs 600 + 50 + 50 J.
        task = replace(DEMO.tasks[0], compute_s=5)
        for budget, expected in ((850, "direct"), (700, "onboard_compute")):
            scenario = replace(
                DEMO, tasks=(task,), satellite=replace(DEMO.satellite, initial_energy_j=budget)
            )
            result = ReplaySimulator(scenario).run(JointPolicy())
            self.assertEqual(result.task_records[0].action, expected)
            self.assertEqual(result.energy_ledger.total_j, budget)

    def test_no_size_reduction(self) -> None:
        scenario = replace(DEMO, tasks=(replace(DEMO.tasks[0], proc_bytes=50 * MB),), windows=())
        for policy in (ThermalBatteryOnlyPolicy(), JointPolicy()):
            result = ReplaySimulator(scenario).run(policy)
            self.assertEqual(result.task_records[0].action, "direct")


class TestOfflineOracle(unittest.TestCase):
    def test_original_scenario_tie_break_and_repeatability(self) -> None:
        sim = ReplaySimulator(DEMO)
        oracle = OfflineOraclePolicy()
        result = sim.run(oracle)
        self.assertEqual(result, sim.run(oracle))
        self.assertEqual(result.policy_name, "offline_oracle")
        win_records = sim.run(WindowOnlyPolicy()).task_records
        self.assertEqual(
            [replace(r, policy_name="window_only") for r in result.task_records],
            list(win_records),
        )
        self.assertIsNone(result.energy_ledger.budget_j)

    def test_temperature_precedes_energy_for_equal_delivery(self) -> None:
        task = replace(DEMO.tasks[0], compute_s=5)
        for limit, expected in ((44, "direct"), (45, "onboard_compute")):
            scenario = replace(
                DEMO, tasks=(task,), satellite=replace(DEMO.satellite, t_max_c=limit)
            )
            result = ReplaySimulator(scenario).run(OfflineOraclePolicy())
            self.assertEqual(result.task_records[0].action, expected)
            self.assertEqual(result.delivered_tasks, 1)

    def test_budget_and_unavoidable_overrun(self) -> None:
        # Only compression delivers (850 J). Direct spends 650 J.
        for budget, expected, excess in ((850, 1, 0), (800, 0, 0), (600, 0, 50)):
            scenario = replace(
                DEMO,
                tasks=DEMO.tasks[:1],
                windows=(ContactWindow("W", 60, 70, 1 * MB),),
                satellite=replace(DEMO.satellite, initial_energy_j=budget),
            )
            result = ReplaySimulator(scenario).run(OfflineOraclePolicy())
            self.assertEqual(result.delivered_tasks, expected)
            self.assertEqual(result.energy_ledger.over_budget_j, excess)

    def test_delivery_precedes_temperature_within_budget(self) -> None:
        scenario = replace(
            DEMO,
            tasks=DEMO.tasks[:1],
            windows=(ContactWindow("W", 60, 70, 1 * MB),),
            satellite=replace(DEMO.satellite, initial_energy_j=850, t_max_c=55),
        )
        result = ReplaySimulator(scenario).run(OfflineOraclePolicy())
        self.assertEqual(result.delivered_tasks, 1)
        self.assertEqual(result.thermal_ledger.over_temp_s, 15)

    def test_task_limit_counts_only_admitted_tasks(self) -> None:
        oracle = OfflineOraclePolicy()
        tasks = tuple(replace(DEMO.tasks[0], id=str(i)) for i in range(oracle.max_tasks + 1))
        with self.assertRaisesRegex(ValueError, "at most"):
            ReplaySimulator(replace(DEMO, tasks=tasks)).run(oracle)
        future = tuple(replace(t, arrival_s=301, deadline_s=400) for t in tasks)
        empty = ReplaySimulator(replace(DEMO, tasks=future)).run(oracle)
        self.assertEqual(empty.total_tasks, 0)
        self.assertEqual(empty.energy_ledger.total_j, 600)


class TestPolicyComparisons(unittest.TestCase):
    def test_resource_tradeoff(self) -> None:
        sim = ReplaySimulator(TRADEOFF)
        for policy, actions, delivered, energy, excess, peak, hot_s in (
            (DirectDownlinkPolicy(), "DDDD", 2, 1200, 0, 40, 0),
            (ProcessThenDownlinkPolicy(), "CCCC", 4, 1600, 250, 77.5, 37.5),
            (WindowOnlyPolicy(), "DCDC", 4, 1650, 300, 75, 15),
            (ThermalBatteryOnlyPolicy(), "CDCD", 3, 1500, 150, 65, 0),
            (JointPolicy(), "DCDD", 3, 1300, 0, 50, 0),
            (OfflineOraclePolicy(), "DCCD", 4, 1350, 0, 50, 0),
        ):
            with self.subTest(policy=policy.name):
                result = sim.run(policy)
                self.assertEqual(result.policy_name, policy.name)
                expected = ["direct" if a == "D" else "onboard_compute" for a in actions]
                self.assertEqual([r.action for r in result.task_records], expected)
                self.assertEqual(result.delivered_tasks, delivered)
                self.assertEqual(result.qualified_delivered_tasks, delivered)
                self.assertEqual(result.energy_ledger.total_j, energy)
                ledger = result.summary_dict()["energy_ledger"]
                self.assertEqual(ledger["budget_j"], 1350)
                self.assertEqual(ledger["over_budget_j"], excess)
                self.assertEqual(result.thermal_ledger.peak_temp_c, peak)
                self.assertEqual(result.thermal_ledger.over_temp_s, hot_s)
                self.assertAlmostEqual(result.byte_ledger.balance_error_bytes, 0, places=5)


if __name__ == "__main__":
    unittest.main()
