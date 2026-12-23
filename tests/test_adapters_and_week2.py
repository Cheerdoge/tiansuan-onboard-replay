"""Unit tests for Group-A adapters (A1/A2/A3), A1 first-order RC thermal physics,
quality attribution, Week-2 hand calculation, and Week-2 paired 10-task scenarios.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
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
    inspect_a1_telemetry_csv,
    instantiate_tasks_from_a3,
    load_a1_satellite_config,
    load_a2_windows,
    load_a3_task_profiles,
    offset_s_to_utc,
    parse_utc,
    utc_to_offset_s,
)
from tiansuan_replay.policies import (  # noqa: E402
    DirectDownlinkPolicy,
    JointPolicy,
    OfflineOraclePolicy,
    ProcessThenDownlinkPolicy,
    ThermalBatteryOnlyPolicy,
    WindowOnlyPolicy,
)

A1_SYNTH_CONFIG = ROOT_DIR / "data" / "week2" / "a1_synthetic_thermal.json"
A1_SYNTH_TELEM = ROOT_DIR / "data" / "week2" / "a1_telemetry_placeholder.csv"
A1_WEEK2_MODEL = ROOT_DIR / "data" / "upstream" / "a1_bupt1" / "week2_model.json"
A1_A4_SAMPLE = ROOT_DIR / "data" / "upstream" / "a1_bupt1" / "a4_sample.csv"
A1_FULL_MODELS = ROOT_DIR / "data" / "upstream" / "a1_bupt1" / "models.json"
A2_WINDOWS = ROOT_DIR / "data" / "upstream" / "a2_iss_bj_3d" / "windows.csv"
A2_META = ROOT_DIR / "data" / "upstream" / "a2_iss_bj_3d" / "metadata.json"
A3_COSTS = ROOT_DIR / "data" / "upstream" / "a3_run_a3" / "task_costs.csv"
A3_META = ROOT_DIR / "data" / "upstream" / "a3_run_a3" / "device_and_run_metadata.json"
SCENE1 = ROOT_DIR / "data" / "week2" / "scene1_baseline.json"
SCENE2 = ROOT_DIR / "data" / "week2" / "scene2_shifted_window.json"


class TestUtcAndAdapters(unittest.TestCase):
    """Verify UTC parsing and A1/A2/A3 upstream adapters and edge cases."""

    def test_utc_helpers_and_validation(self) -> None:
        epoch = "2023-04-06T02:40:00Z"
        ts = "2023-04-06T02:45:02.631476Z"
        offset = utc_to_offset_s(ts, epoch)
        self.assertAlmostEqual(offset, 302.631476, places=6)
        self.assertEqual(offset_s_to_utc(offset, epoch), ts)

        # Reject naive or non-UTC timestamps.
        for bad in ("", "2023-04-06T02:40:00", "2023-04-06T10:40:00+08:00", "not-a-date"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_utc(bad)

    def test_a1_synthetic_placeholder_compatibility(self) -> None:
        summary = inspect_a1_telemetry_csv(A1_SYNTH_TELEM)
        self.assertEqual(summary["total_rows"], 6)
        self.assertEqual(summary["missing_rows"], 1)
        self.assertEqual(summary["valid_temp_rows"], 5)
        self.assertEqual(summary["median_step_s"], 60.0)
        self.assertAlmostEqual(summary["initial_valid_temp_c"], 42.0)

        sat, prov = load_a1_satellite_config(
            A1_SYNTH_CONFIG,
            telemetry_csv_path=A1_SYNTH_TELEM,
            overrides={"reserve_energy_j": 2000.0},
        )
        self.assertIsNone(sat.thermal_model)
        self.assertAlmostEqual(sat.t_init_c, 42.0)
        self.assertAlmostEqual(sat.energy_budget_j, 13000.0)
        self.assertEqual(prov["data_source"], "synthetic")
        self.assertTrue(prov["gap_notes"])

    def test_a1_real_week2_and_dual_device_models(self) -> None:
        # 1. Inspect real 19-column BUPT-1 ATLAS_B telemetry sample (60 rows).
        telem = inspect_a1_telemetry_csv(A1_A4_SAMPLE)
        self.assertEqual(telem["devices"], ["ATLAS_B"])
        self.assertEqual(telem["total_rows"], 60)
        self.assertEqual(telem["missing_rows"], 0)
        self.assertEqual(telem["missing_chip_temp_rows"], 0)
        self.assertEqual(telem["missing_power_rows"], 0)
        self.assertEqual(telem["missing_surface_temp_rows"], 32)
        self.assertEqual(telem["task_active_rows"], 60)
        self.assertAlmostEqual(telem["initial_valid_temp_c"], 17.0)

        # 2. Load A1 Week-2 model.json and cross-check against published predictions.csv rows.
        sat_w2, prov_w2 = load_a1_satellite_config(
            A1_WEEK2_MODEL,
            telemetry_csv_path=A1_A4_SAMPLE,
            overrides={"p_idle_w": 3.5, "p_compute_w": 4.5, "t_max_c": 70.0},
        )
        self.assertEqual(prov_w2["data_source"], "bupt1_on_orbit_fitted")
        self.assertEqual(prov_w2["device_id"], "ATLAS_B")
        self.assertAlmostEqual(sat_w2.t_init_c, 17.0)
        self.assertIsNotNone(sat_w2.thermal_model)
        assert sat_w2.thermal_model is not None

        # Exact cross-check against A1 outputs/week2/predictions.csv (5-minute = 300 s horizon):
        # Row 2023-06-29T05:31:00Z -> 05:36:00Z: initial=39.125, power=8.195733333333333 -> 38.43696668592202
        # Row 2023-06-29T05:36:00Z -> 05:41:00Z: initial=40.483333333333334, power=8.228 -> 39.41381344608635
        self.assertAlmostEqual(
            sat_w2.thermal_model.predict_temp_c(39.125, 8.195733333333333, 300.0),
            38.43696668592202,
            places=12,
        )
        self.assertAlmostEqual(
            sat_w2.thermal_model.predict_temp_c(40.483333333333334, 8.228, 300.0),
            39.41381344608635,
            places=12,
        )

        # 3. Dual-device models.json: ATLAS_B requires t_max_c override & flags out-of-range power.
        with self.assertRaisesRegex(ValueError, "chip_threshold_c=null"):
            load_a1_satellite_config(A1_FULL_MODELS, device="ATLAS_B")

        _, prov_extrap = load_a1_satellite_config(
            A1_FULL_MODELS,
            device="ATLAS_B",
            overrides={"p_idle_w": 1.0, "p_compute_w": 14.0, "t_init_c": 25.0, "t_max_c": 75.0},
        )
        self.assertEqual(len(prov_extrap["warnings"]), 3)  # threshold + idle low + active high

        # 4. Dual-device models.json: PI_A automatically adopts chip_threshold_c = 80.0 C.
        sat_pia, prov_pia = load_a1_satellite_config(
            A1_FULL_MODELS,
            device="PI_A",
            overrides={"p_idle_w": 2.0, "p_compute_w": 3.0, "t_init_c": 40.0},
        )
        self.assertAlmostEqual(sat_pia.t_max_c, 80.0)
        self.assertEqual(prov_pia["a1_chip_threshold_c"], 80.0)
        self.assertEqual(prov_pia["warnings"], [])

    def test_first_order_rc_closed_form_over_temp_and_policy_guard(self) -> None:
        # Use real BUPT-1 PI_A thermal model (t_max_c = 80.0 C, eq@5.2W = 89.85 C, eq@2.0W = 37.37 C).
        sat_pia, _ = load_a1_satellite_config(
            A1_FULL_MODELS,
            device="PI_A",
            overrides={"p_idle_w": 2.0, "p_compute_w": 3.2, "p_tx_w": 2.0, "t_init_c": 75.0},
        )
        assert sat_pia.thermal_model is not None

        # Verify closed-form advance over 600s heating + 600s cooling matches 1s subdivision
        # and 0.01s numerical Riemann integration of T(t) > 80.0 C.
        t_heat, peak_heat, over_heat = sat_pia.advance_thermal(75.0, 600.0, is_computing=True)
        t_cool, peak_cool, over_cool = sat_pia.advance_thermal(t_heat, 600.0, is_computing=False)
        closed_over_s = over_heat + over_cool
        closed_peak_c = max(peak_heat, peak_cool)

        cur_t = 75.0
        sub_peak = 75.0
        sub_over = 0.0
        for step_idx in range(1200):
            cur_t, p_c, o_s = sat_pia.advance_thermal(cur_t, 1.0, is_computing=(step_idx < 600))
            sub_peak = max(sub_peak, p_c)
            sub_over += o_s

        self.assertAlmostEqual(t_cool, cur_t, places=9)
        self.assertAlmostEqual(closed_peak_c, sub_peak, places=9)
        self.assertAlmostEqual(closed_over_s, sub_over, places=9)
        self.assertGreater(closed_over_s, 300.0)

        # Verify online thermal guard on PI_A: starting at 78 C, 120s compute at 5.2W exceeds 80 C.
        hot_pia = replace(sat_pia, t_init_c=78.0)
        sc = Scenario(
            scenario_id="pia_thermal_guard_check",
            epoch_utc="2026-01-01T00:00:00Z",
            horizon_s=300.0,
            satellite=hot_pia,
            windows=(ContactWindow("W1", 150.0, 250.0, 1000.0),),
            tasks=(TaskSpec("T_heavy", 0.0, 250.0, 200_000.0, 120.0, 10_000.0),),
        )
        r_win = ReplaySimulator(sc).run(WindowOnlyPolicy())
        self.assertEqual(r_win.task_records[0].action, "onboard_compute")
        self.assertGreater(r_win.thermal_ledger.peak_temp_c, 80.0)
        self.assertGreater(r_win.thermal_ledger.over_temp_s, 0.0)

        for safe_pol in (ThermalBatteryOnlyPolicy(), JointPolicy()):
            r_safe = ReplaySimulator(sc).run(safe_pol)
            self.assertEqual(r_safe.task_records[0].action, "direct")
            self.assertEqual(r_safe.thermal_ledger.over_temp_s, 0.0)

    def test_a2_full_unscaled_and_minimal_csv(self) -> None:
        windows, epoch_utc, prov = load_a2_windows(A2_WINDOWS, metadata_path=A2_META)
        self.assertEqual(epoch_utc, "2023-04-06T00:00:00Z")
        self.assertEqual(len(windows), 17)
        self.assertEqual(prov["stations"], ["BJ_GS"])
        self.assertAlmostEqual(
            sum(w.capacity_bytes for w in windows), 2_681_632_650.0, places=3
        )
        w1 = windows[0]
        self.assertEqual(w1.id, "W0001")
        self.assertAlmostEqual(w1.duration_s, 309.567957, places=5)
        self.assertAlmostEqual(w1.capacity_bytes, 174_131_975.0, places=3)

        with TemporaryDirectory() as tmp:
            csv_file = Path(tmp) / "min_windows.csv"
            csv_file.write_text(
                "scenario_id,station_id,start_utc,end_utc,capacity_bytes,capacity_basis\n"
                "s1,BJ_GS,2026-01-01T00:01:00Z,2026-01-01T00:01:10Z,0,short_pass_zero_cap\n"
                "s1,BJ_GS,2026-01-01T00:02:00Z,2026-01-01T00:03:00Z,60000,configured_1kbps\n",
                encoding="utf-8",
            )
            wins, ep, p = load_a2_windows(csv_file, epoch_utc="2026-01-01T00:00:00Z")
            self.assertEqual(ep, "2026-01-01T00:00:00Z")
            self.assertEqual(len(wins), 1)
            self.assertEqual(p["skipped_zero_capacity_windows"], 1)
            self.assertAlmostEqual(wins[0].start_s, 120.0)
            self.assertAlmostEqual(wins[0].end_s, 180.0)
            self.assertAlmostEqual(wins[0].rate_bytes_per_s, 1000.0)

    def test_a3_full_unscaled_and_energy_policy_branches(self) -> None:
        profiles, prov = load_a3_task_profiles(
            A3_COSTS, metadata_path=A3_META, quality_threshold=0.6
        )
        self.assertEqual(len(profiles), 20)
        self.assertAlmostEqual(prov["total_raw_bytes"], 349_267.0)
        self.assertAlmostEqual(prov["total_proc_bytes"], 27_908.0)
        self.assertEqual(prov["direct_qualified_count"], 14)
        self.assertEqual(prov["proc_qualified_count"], 12)
        self.assertEqual(prov["energy_source_types"], ["estimated"])

        self.assertTrue(profiles["S2V_0008"].direct_quality_passed)
        self.assertFalse(profiles["S2V_0008"].proc_quality_passed)
        self.assertTrue(profiles["S2V_0030"].direct_quality_passed)
        self.assertFalse(profiles["S2V_0030"].proc_quality_passed)

        sched = [{"task_id": "S2V_0002", "arrival_s": 0.0, "deadline_s": 100.0}]
        t_meas, m_meas = instantiate_tasks_from_a3(
            profiles, sched, epoch_utc="2023-04-06T00:00:00Z", energy_policy="measured_only"
        )
        self.assertIsNone(t_meas[0].compute_energy_j)
        self.assertEqual(m_meas["tasks_using_a3_energy_j"], 0)

        t_all, m_all = instantiate_tasks_from_a3(
            profiles, sched, epoch_utc="2023-04-06T00:00:00Z", energy_policy="use_all"
        )
        self.assertIsNotNone(t_all[0].compute_energy_j)
        self.assertEqual(m_all["tasks_using_a3_energy_j"], 1)

        sat = SatelliteConfig(
            p_idle_w=1.0,
            p_compute_w=10.0,
            p_tx_w=2.0,
            t_init_c=40.0,
            t_amb_c=40.0,
            t_max_c=70.0,
            heat_rate_c_per_s=0.5,
            cool_rate_c_per_s=0.2,
        )
        sc = Scenario(
            scenario_id="a3_energy_branch_check",
            epoch_utc="2023-04-06T00:00:00Z",
            horizon_s=10.0,
            satellite=sat,
            windows=(ContactWindow("W1", 1.0, 5.0, 10_000.0),),
            tasks=t_all,
        )
        res = ReplaySimulator(sc).run(ProcessThenDownlinkPolicy())
        self.assertAlmostEqual(
            res.energy_ledger.compute_j, profiles["S2V_0002"].proc_energy_j, places=9
        )

    def test_zero_byte_onboard_filter_completes_without_window(self) -> None:
        sat = SatelliteConfig(1.0, 5.0, 2.0, 40.0, 40.0, 70.0, 0.5, 0.2)
        sc = Scenario(
            scenario_id="filter_discard_check",
            epoch_utc="2026-01-01T00:00:00Z",
            horizon_s=30.0,
            satellite=sat,
            windows=(),
            tasks=(
                TaskSpec(
                    id="NEG_TILE",
                    arrival_s=0.0,
                    deadline_s=20.0,
                    raw_bytes=42_366.0,
                    compute_s=4.0,
                    proc_bytes=0.0,
                    proc_transmitted=False,
                    direct_quality_passed=True,
                    proc_quality_passed=True,
                ),
            ),
        )
        res = ReplaySimulator(sc).run(JointPolicy())
        self.assertEqual(res.qualified_delivered_tasks, 1)
        self.assertAlmostEqual(res.task_records[0].delivery_s, 4.0)
        self.assertEqual(res.task_records[0].delivery_utc, "2026-01-01T00:00:04Z")
        self.assertAlmostEqual(res.byte_ledger.compressed_bytes, 42_366.0)
        self.assertAlmostEqual(res.byte_ledger.balance_error_bytes, 0.0, places=6)


class TestWeek2HandCalculation(unittest.TestCase):
    """Exact hand-calculated check of transmission duration, bytes, and qualified tasks
    using real A1 ATLAS_B model, A2 W0001 geometry, and A3 measurements (S2V_0002/0008/0015).
    """

    def setUp(self) -> None:
        epoch = "2023-04-06T02:40:00Z"
        windows, _, _ = load_a2_windows(
            A2_WINDOWS,
            metadata_path=A2_META,
            epoch_utc=epoch,
            station_id="BJ_GS",
            window_ids=["W0001"],
            capacity_override_bytes={"W0001": 30_000.0},
        )
        profiles, _ = load_a3_task_profiles(
            A3_COSTS, metadata_path=A3_META, quality_threshold=0.6
        )
        schedule = [
            {"task_id": "S2V_0002", "arrival_s": 30.0, "deadline_s": 660.0},
            {"task_id": "S2V_0008", "arrival_s": 60.0, "deadline_s": 660.0},
            {"task_id": "S2V_0015", "arrival_s": 90.0, "deadline_s": 660.0},
        ]
        tasks, _ = instantiate_tasks_from_a3(
            profiles, schedule, epoch_utc=epoch, energy_policy="measured_only"
        )
        sat, _ = load_a1_satellite_config(
            A1_WEEK2_MODEL,
            telemetry_csv_path=A1_A4_SAMPLE,
            overrides={"p_idle_w": 3.5, "p_compute_w": 4.5, "p_tx_w": 4.0, "t_max_c": 70.0},
        )
        self.window = windows[0]
        self.scenario = Scenario(
            scenario_id="week2_hand_calc_3task",
            epoch_utc=epoch,
            horizon_s=700.0,
            satellite=sat,
            windows=windows,
            tasks=tasks,
        )
        self.sim = ReplaySimulator(self.scenario)

    def test_hand_calculated_bytes_durations_and_outcomes(self) -> None:
        w = self.window
        self.assertAlmostEqual(w.start_s, 317.631476, places=6)
        self.assertAlmostEqual(w.end_s, 627.199433, places=6)
        rate = 30_000.0 / (627.199433 - 317.631476)
        self.assertAlmostEqual(w.rate_bytes_per_s, rate, places=9)

        # 1. Direct downlink
        r_dir = self.sim.run(DirectDownlinkPolicy())
        self.assertEqual(r_dir.qualified_delivered_tasks, 2)
        self.assertEqual(r_dir.failed_tasks, 1)
        self.assertAlmostEqual(r_dir.byte_ledger.generated_raw_bytes, 42_910.0)
        self.assertAlmostEqual(r_dir.byte_ledger.delivered_bytes, 28_560.0)
        self.assertAlmostEqual(r_dir.byte_ledger.wasted_tx_bytes, 1_440.0, places=5)
        self.assertAlmostEqual(r_dir.byte_ledger.dropped_unsent_bytes, 12_910.0, places=5)
        self.assertAlmostEqual(r_dir.byte_ledger.balance_error_bytes, 0.0, places=6)
        self.assertAlmostEqual(
            r_dir.task_records[0].delivery_s, 317.631476 + 10_365.0 / rate, places=5
        )
        self.assertAlmostEqual(
            r_dir.task_records[1].delivery_s, 317.631476 + 28_560.0 / rate, places=5
        )
        self.assertEqual(r_dir.task_records[2].failure_reason, "deadline_missed")

        # 2. Process then downlink
        r_proc = self.sim.run(ProcessThenDownlinkPolicy())
        self.assertEqual(r_proc.delivered_tasks, 3)
        self.assertEqual(r_proc.qualified_delivered_tasks, 2)
        self.assertEqual(r_proc.quality_failed_tasks, 1)
        self.assertAlmostEqual(r_proc.byte_ledger.delivered_bytes, 3_012.0)
        self.assertAlmostEqual(r_proc.byte_ledger.compressed_bytes, 39_898.0)
        self.assertAlmostEqual(r_proc.time_ledger.tx_active_s, 3_012.0 / rate, places=5)
        self.assertEqual(r_proc.task_records[1].failure_reason, "quality_failed")

        # 3. Joint & Offline Oracle
        for pol in (JointPolicy(), OfflineOraclePolicy()):
            res = self.sim.run(pol)
            self.assertEqual(res.qualified_delivered_tasks, 3)
            self.assertEqual(res.quality_failed_tasks, 0)
            self.assertEqual(res.failed_tasks, 0)
            self.assertAlmostEqual(res.byte_ledger.balance_error_bytes, 0.0, places=6)


class TestWeek2PairedScenarios(unittest.TestCase):
    """Regression verification for the two Week-2 10-task equal-capacity scenarios (A1+A2+A3)."""

    def test_equal_capacity_and_window_shift_comparison(self) -> None:
        sc1 = Scenario.from_json(SCENE1)
        sc2 = Scenario.from_json(SCENE2)

        self.assertIsNotNone(sc1.satellite.thermal_model)
        self.assertAlmostEqual(sc1.satellite.t_init_c, 17.0)
        assert sc1.provenance is not None
        self.assertEqual(
            sc1.provenance["a1_thermal_and_power"]["data_source"], "bupt1_on_orbit_fitted"
        )

        cap1 = sum(w.capacity_bytes for w in sc1.windows)
        cap2 = sum(w.capacity_bytes for w in sc2.windows)
        self.assertAlmostEqual(cap1, 92_000.0, places=5)
        self.assertAlmostEqual(cap2, 92_000.0, places=5)
        self.assertEqual([t.id for t in sc1.tasks], [t.id for t in sc2.tasks])

        sim1 = ReplaySimulator(sc1)
        sim2 = ReplaySimulator(sc2)

        expected_scene1 = [
            (DirectDownlinkPolicy(), 5, 5, 0, 5),
            (ProcessThenDownlinkPolicy(), 8, 10, 2, 0),
            (WindowOnlyPolicy(), 7, 8, 1, 2),
            (ThermalBatteryOnlyPolicy(), 8, 10, 2, 0),
            (JointPolicy(), 7, 7, 0, 3),
            (OfflineOraclePolicy(), 10, 10, 0, 0),
        ]
        for pol, qual, ontime, qfail, ddlmiss in expected_scene1:
            with self.subTest(scene="baseline", policy=pol.name):
                res = sim1.run(pol)
                self.assertEqual(res.qualified_delivered_tasks, qual)
                self.assertEqual(res.delivered_tasks, ontime)
                self.assertEqual(res.quality_failed_tasks, qfail)
                self.assertEqual(res.failed_tasks, ddlmiss)
                self.assertEqual(res.energy_ledger.over_budget_j, 0.0)
                self.assertAlmostEqual(res.thermal_ledger.peak_temp_c, 22.4601, places=3)
                self.assertEqual(res.thermal_ledger.over_temp_s, 0.0)
                self.assertAlmostEqual(res.byte_ledger.balance_error_bytes, 0.0, places=6)

        expected_scene2 = [
            (DirectDownlinkPolicy(), 2, 2, 0, 8),
            (ProcessThenDownlinkPolicy(), 8, 10, 2, 0),
            (WindowOnlyPolicy(), 8, 10, 2, 0),
            (ThermalBatteryOnlyPolicy(), 8, 10, 2, 0),
            (JointPolicy(), 3, 3, 0, 7),
            (OfflineOraclePolicy(), 9, 10, 1, 0),
        ]
        for pol, qual, ontime, qfail, ddlmiss in expected_scene2:
            with self.subTest(scene="shifted_window", policy=pol.name):
                res = sim2.run(pol)
                self.assertEqual(res.qualified_delivered_tasks, qual)
                self.assertEqual(res.delivered_tasks, ontime)
                self.assertEqual(res.quality_failed_tasks, qfail)
                self.assertEqual(res.failed_tasks, ddlmiss)
                self.assertEqual(res.energy_ledger.over_budget_j, 0.0)
                self.assertAlmostEqual(res.thermal_ledger.peak_temp_c, 22.4601, places=3)
                self.assertEqual(res.thermal_ledger.over_temp_s, 0.0)
                self.assertAlmostEqual(res.byte_ledger.balance_error_bytes, 0.0, places=6)


if __name__ == "__main__":
    unittest.main()
