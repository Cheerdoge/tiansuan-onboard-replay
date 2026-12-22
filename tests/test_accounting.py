"""Unit tests verifying hand-calculated ledgers and simulator edge cases (in bytes, s, UTC, °C, W, J)."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from tiansuan_replay import (  # noqa: E402
    ContactWindow,
    ReplaySimulator,
    SatelliteConfig,
    Scenario,
    TaskSpec,
)
from tiansuan_replay.policies import DirectDownlinkPolicy, WindowOnlyPolicy  # noqa: E402

DEMO_SCENARIO = ROOT_DIR / "data" / "synthetic" / "two_window_demo.json"
MB = 1_000_000.0


class TestTwoWindowHandCalculation(unittest.TestCase):
    """Exact verification against the Week-1 hand-calculated two-window scenario."""

    def setUp(self) -> None:
        self.scenario = Scenario.from_json(DEMO_SCENARIO)
        self.sim = ReplaySimulator(self.scenario)

    def test_direct_downlink_ledgers_and_trace(self) -> None:
        res = self.sim.run(DirectDownlinkPolicy())

        self.assertEqual(res.total_tasks, 4)
        self.assertEqual(res.delivered_tasks, 2)
        self.assertEqual(res.qualified_delivered_tasks, 2)
        self.assertEqual(res.quality_failed_tasks, 0)
        self.assertEqual(res.failed_tasks, 2)
        self.assertEqual(res.incomplete_tasks, 0)
        self.assertAlmostEqual(res.on_time_delivery_rate, 0.5)
        self.assertAlmostEqual(res.qualified_delivery_rate, 0.5)

        # Byte ledger: 100M delivered + 20M wasted tx + 80M dropped unsent = 200M bytes
        b = res.byte_ledger
        self.assertAlmostEqual(b.generated_raw_bytes, 200.0 * MB)
        self.assertAlmostEqual(b.compressed_bytes, 0.0)
        self.assertAlmostEqual(b.delivered_bytes, 100.0 * MB)
        self.assertAlmostEqual(b.wasted_tx_bytes, 20.0 * MB)
        self.assertAlmostEqual(b.dropped_unsent_bytes, 80.0 * MB)
        self.assertAlmostEqual(b.remaining_bytes, 0.0)
        self.assertAlmostEqual(b.total_transmitted_bytes, 120.0 * MB)
        self.assertAlmostEqual(b.balance_error_bytes, 0.0, places=5)

        # Time ledger
        t = res.time_ledger
        self.assertAlmostEqual(t.compute_active_s, 0.0)
        self.assertAlmostEqual(t.tx_active_s, 120.0)
        self.assertAlmostEqual(t.window_total_s, 120.0)
        self.assertAlmostEqual(t.window_idle_s, 0.0)

        # Energy ledger: 600 idle + 0 compute + 600 tx = 1200 J
        e = res.energy_ledger
        self.assertAlmostEqual(e.idle_j, 600.0)
        self.assertAlmostEqual(e.compute_j, 0.0)
        self.assertAlmostEqual(e.tx_j, 600.0)
        self.assertAlmostEqual(e.total_j, 1200.0)

        # Thermal ledger
        th = res.thermal_ledger
        self.assertAlmostEqual(th.peak_temp_c, 40.0)
        self.assertAlmostEqual(th.final_temp_c, 40.0)
        self.assertAlmostEqual(th.over_temp_s, 0.0)

        # Per-task trace & UTC handoff fields verification
        rec_by_id = {r.task_id: r for r in res.task_records}
        self.assertEqual(rec_by_id["T1"].scenario_id, "two_window_hand_calc_v1")
        self.assertEqual(rec_by_id["T1"].policy_name, "direct_downlink")
        self.assertEqual(rec_by_id["T1"].status, "delivered")
        self.assertTrue(rec_by_id["T1"].quality_passed)
        self.assertTrue(rec_by_id["T1"].qualified_on_time)
        self.assertEqual(rec_by_id["T1"].arrival_utc, "2026-01-01T00:00:00Z")
        self.assertEqual(rec_by_id["T1"].deadline_utc, "2026-01-01T00:02:00Z")
        self.assertEqual(rec_by_id["T1"].delivery_utc, "2026-01-01T00:01:50Z")
        self.assertAlmostEqual(rec_by_id["T1"].downlink_start_s, 60.0)
        self.assertAlmostEqual(rec_by_id["T1"].downlink_end_s, 110.0)

        self.assertEqual(rec_by_id["T2"].status, "failed")
        self.assertFalse(rec_by_id["T2"].qualified_on_time)
        self.assertIsNone(rec_by_id["T2"].delivery_utc)
        self.assertEqual(rec_by_id["T2"].failure_reason, "deadline_missed")
        self.assertAlmostEqual(rec_by_id["T2"].tx_sent_bytes, 10.0 * MB)
        self.assertAlmostEqual(rec_by_id["T2"].dropped_unsent_bytes, 40.0 * MB)

        self.assertEqual(rec_by_id["T3"].status, "delivered")
        self.assertAlmostEqual(rec_by_id["T3"].downlink_start_s, 200.0)
        self.assertAlmostEqual(rec_by_id["T3"].downlink_end_s, 250.0)

        self.assertEqual(rec_by_id["T4"].status, "failed")
        self.assertEqual(rec_by_id["T4"].failure_reason, "deadline_missed")
        self.assertAlmostEqual(rec_by_id["T4"].tx_sent_bytes, 10.0 * MB)
        self.assertAlmostEqual(rec_by_id["T4"].dropped_unsent_bytes, 40.0 * MB)

    def test_window_only_ledgers_and_trace(self) -> None:
        res = self.sim.run(WindowOnlyPolicy())

        self.assertEqual(res.total_tasks, 4)
        self.assertEqual(res.delivered_tasks, 4)
        self.assertEqual(res.qualified_delivered_tasks, 4)
        self.assertEqual(res.failed_tasks, 0)
        self.assertEqual(res.incomplete_tasks, 0)
        self.assertAlmostEqual(res.on_time_delivery_rate, 1.0)
        self.assertAlmostEqual(res.qualified_delivery_rate, 1.0)

        # Byte ledger: 120M delivered + 80M compressed away = 200M bytes
        b = res.byte_ledger
        self.assertAlmostEqual(b.generated_raw_bytes, 200.0 * MB)
        self.assertAlmostEqual(b.compressed_bytes, 80.0 * MB)
        self.assertAlmostEqual(b.delivered_bytes, 120.0 * MB)
        self.assertAlmostEqual(b.wasted_tx_bytes, 0.0)
        self.assertAlmostEqual(b.dropped_unsent_bytes, 0.0)
        self.assertAlmostEqual(b.remaining_bytes, 0.0)
        self.assertAlmostEqual(b.balance_error_bytes, 0.0, places=5)

        # Time ledger
        t = res.time_ledger
        self.assertAlmostEqual(t.compute_active_s, 40.0)
        self.assertAlmostEqual(t.tx_active_s, 120.0)
        self.assertAlmostEqual(t.window_total_s, 120.0)
        self.assertAlmostEqual(t.window_idle_s, 0.0)

        # Energy ledger: 600 idle + 400 compute + 600 tx = 1600 J
        e = res.energy_ledger
        self.assertAlmostEqual(e.idle_j, 600.0)
        self.assertAlmostEqual(e.compute_j, 400.0)
        self.assertAlmostEqual(e.tx_j, 600.0)
        self.assertAlmostEqual(e.total_j, 1600.0)

        # Thermal ledger: T2 heats [10,30] to 60C, cools to 40C; T4 heats [140,160] to 60C
        th = res.thermal_ledger
        self.assertAlmostEqual(th.peak_temp_c, 60.0)
        self.assertAlmostEqual(th.final_temp_c, 40.0)
        self.assertAlmostEqual(th.over_temp_s, 0.0)

        rec_by_id = {r.task_id: r for r in res.task_records}
        self.assertEqual(rec_by_id["T1"].action, "direct")
        self.assertEqual(rec_by_id["T2"].action, "onboard_compute")
        self.assertAlmostEqual(rec_by_id["T2"].compute_start_s, 10.0)
        self.assertAlmostEqual(rec_by_id["T2"].compute_end_s, 30.0)
        self.assertAlmostEqual(rec_by_id["T2"].downlink_start_s, 110.0)
        self.assertAlmostEqual(rec_by_id["T2"].downlink_end_s, 120.0)

        self.assertEqual(rec_by_id["T3"].action, "direct")
        self.assertEqual(rec_by_id["T4"].action, "onboard_compute")
        self.assertAlmostEqual(rec_by_id["T4"].compute_start_s, 140.0)
        self.assertAlmostEqual(rec_by_id["T4"].compute_end_s, 160.0)
        self.assertAlmostEqual(rec_by_id["T4"].downlink_start_s, 250.0)
        self.assertAlmostEqual(rec_by_id["T4"].downlink_end_s, 260.0)


class TestSimulatorEdgeCases(unittest.TestCase):
    """Verify exact thermal over-temp integration, cross-window resume, and conservation."""

    def _base_sat(self) -> SatelliteConfig:
        return SatelliteConfig(
            p_idle_w=2.0,
            p_compute_w=10.0,
            p_tx_w=5.0,
            t_init_c=40.0,
            t_amb_c=40.0,
            t_max_c=70.0,
            heat_rate_c_per_s=1.0,
            cool_rate_c_per_s=0.5,
        )

    def test_exact_over_temperature_duration(self) -> None:
        # Two back-to-back 20s compute tasks heat 40 -> 80C (10s > 70C),
        # then cooling 80 -> 70C at 0.5 C/s adds 20s > 70C, total = 30s.
        scenario = Scenario(
            scenario_id="over_temp_check",
            epoch_utc="2026-01-01T00:00:00Z",
            horizon_s=200.0,
            satellite=self._base_sat(),
            windows=(ContactWindow("W1", 80.0, 120.0, 1.0 * MB),),
            tasks=(
                TaskSpec("T1", 0.0, 120.0, 50.0 * MB, 20.0, 10.0 * MB),
                TaskSpec("T2", 0.0, 120.0, 50.0 * MB, 20.0, 10.0 * MB),
            ),
        )
        res = ReplaySimulator(scenario).run(WindowOnlyPolicy())
        self.assertAlmostEqual(res.thermal_ledger.peak_temp_c, 80.0)
        self.assertAlmostEqual(res.thermal_ledger.over_temp_s, 30.0)
        self.assertAlmostEqual(res.byte_ledger.balance_error_bytes, 0.0, places=5)

    def test_cross_window_pause_and_resume(self) -> None:
        # Single 80M-byte raw task spans W1 (60M) and W2 (20M) and finishes at t=220.
        scenario = Scenario(
            scenario_id="cross_window_resume",
            epoch_utc="2026-01-01T00:00:00Z",
            horizon_s=300.0,
            satellite=self._base_sat(),
            windows=(
                ContactWindow("W1", 60.0, 120.0, 1.0 * MB),
                ContactWindow("W2", 200.0, 260.0, 1.0 * MB),
            ),
            tasks=(TaskSpec("T1", 0.0, 260.0, 80.0 * MB, 20.0, 10.0 * MB),),
        )
        res = ReplaySimulator(scenario).run(DirectDownlinkPolicy())
        self.assertEqual(res.delivered_tasks, 1)
        self.assertAlmostEqual(res.task_records[0].downlink_start_s, 60.0)
        self.assertAlmostEqual(res.task_records[0].downlink_end_s, 220.0)
        self.assertAlmostEqual(res.time_ledger.tx_active_s, 80.0)
        self.assertAlmostEqual(res.time_ledger.window_idle_s, 40.0)
        self.assertAlmostEqual(res.energy_ledger.tx_j, 400.0)
        self.assertAlmostEqual(res.byte_ledger.balance_error_bytes, 0.0, places=5)

    def test_compute_deadline_miss_and_horizon_incomplete_conservation(self) -> None:
        scenario = Scenario(
            scenario_id="compute_fail_and_horizon",
            epoch_utc="2026-01-01T00:00:00Z",
            horizon_s=50.0,
            satellite=self._base_sat(),
            windows=(ContactWindow("W1", 40.0, 50.0, 1.0 * MB),),
            tasks=(
                # Cannot fit 50M in 10M window -> onboard compute 20s, but deadline is 15s
                TaskSpec("T_comp_fail", 0.0, 15.0, 50.0 * MB, 20.0, 10.0 * MB),
                # Arrives at 45s with deadline 100s -> unfinished at horizon 50s
                TaskSpec("T_horizon", 45.0, 100.0, 50.0 * MB, 20.0, 10.0 * MB),
            ),
        )
        res = ReplaySimulator(scenario).run(WindowOnlyPolicy())
        rec = {r.task_id: r for r in res.task_records}
        self.assertEqual(rec["T_comp_fail"].status, "failed")
        self.assertEqual(rec["T_comp_fail"].failure_reason, "deadline_missed")
        self.assertAlmostEqual(rec["T_comp_fail"].dropped_unsent_bytes, 50.0 * MB)

        self.assertEqual(rec["T_horizon"].status, "incomplete")
        self.assertEqual(rec["T_horizon"].failure_reason, "horizon_reached")
        self.assertAlmostEqual(rec["T_horizon"].remaining_bytes, 50.0 * MB)
        self.assertAlmostEqual(res.byte_ledger.balance_error_bytes, 0.0, places=5)


if __name__ == "__main__":
    unittest.main()
