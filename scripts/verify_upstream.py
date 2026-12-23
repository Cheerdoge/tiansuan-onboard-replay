"""Verify full unscaled ingestion of upstream A1, A2, and A3 delivery artifacts."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from tiansuan_replay.adapters import (  # noqa: E402
    instantiate_tasks_from_a3,
    load_a1_satellite_config,
    load_a2_windows,
    load_a3_task_profiles,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Verify full unscaled A4 ingestion of A1 BUPT-1 thermal models, A2 windows, and A3 task_costs."
    )
    parser.add_argument(
        "--a1-week2-model",
        type=Path,
        default=ROOT_DIR / "data" / "upstream" / "a1_bupt1" / "week2_model.json",
        help="Path to A1 Week-2 model.json.",
    )
    parser.add_argument(
        "--a1-telemetry",
        type=Path,
        default=ROOT_DIR / "data" / "upstream" / "a1_bupt1" / "a4_sample.csv",
        help="Path to A1 a4_sample.csv.",
    )
    parser.add_argument(
        "--a1-full-models",
        type=Path,
        default=ROOT_DIR / "data" / "upstream" / "a1_bupt1" / "models.json",
        help="Path to A1 dual-device models.json (optional check if file exists).",
    )
    parser.add_argument(
        "--a2-windows",
        type=Path,
        default=ROOT_DIR / "data" / "upstream" / "a2_iss_bj_3d" / "windows.csv",
        help="Path to A2 windows.csv.",
    )
    parser.add_argument(
        "--a3-costs",
        type=Path,
        default=ROOT_DIR / "data" / "upstream" / "a3_run_a3" / "task_costs.csv",
        help="Path to A3 task_costs.csv.",
    )
    parser.add_argument(
        "--quality-threshold",
        type=float,
        default=0.6,
        help="Task quality F1 threshold for qualification check.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=ROOT_DIR / "outputs" / "upstream_verification" / "verification_report.json",
        help="Output JSON report path.",
    )
    args = parser.parse_args()

    # 1. Verify A1 Week-2 handoff model + 60-row telemetry sample.
    sat_w2, a1_w2_prov = load_a1_satellite_config(
        args.a1_week2_model,
        telemetry_csv_path=args.a1_telemetry,
        overrides={"p_idle_w": 3.5, "p_compute_w": 4.5, "p_tx_w": 4.0, "t_max_c": 70.0},
    )
    assert sat_w2.thermal_model is not None
    five_min_pred_c = sat_w2.thermal_model.predict_temp_c(
        sat_w2.t_init_c, power_w=8.228, dt_s=300.0
    )

    # Also verify dual-device models.json (ATLAS_B and PI_A) when present.
    dual_models_check = {}
    if args.a1_full_models.is_file():
        sat_atlas, prov_atlas = load_a1_satellite_config(
            args.a1_full_models,
            telemetry_csv_path=args.a1_telemetry,
            device="ATLAS_B",
            overrides={"p_idle_w": 3.5, "p_compute_w": 4.5, "t_max_c": 70.0},
        )
        sat_pia, prov_pia = load_a1_satellite_config(
            args.a1_full_models,
            device="PI_A",
            overrides={"p_idle_w": 2.0, "p_compute_w": 3.0},
        )
        assert sat_atlas.thermal_model is not None and sat_pia.thermal_model is not None
        dual_models_check = {
            "ATLAS_B": {
                "t_init_c": sat_atlas.t_init_c,
                "t_max_c": sat_atlas.t_max_c,
                "pred_15min_at_8w_c": round(
                    sat_atlas.thermal_model.predict_temp_c(25.0, 8.0, 900.0), 6
                ),
                "warnings": prov_atlas["warnings"],
            },
            "PI_A": {
                "t_init_c": round(sat_pia.t_init_c, 4),
                "t_max_c": sat_pia.t_max_c,
                "active_equilibrium_at_5w_c": round(
                    sat_pia.thermal_model.equilibrium_temp_c(5.0), 4
                ),
                "warnings": prov_pia["warnings"],
            },
        }

    # 2. Verify A2 contact windows.
    windows, epoch_utc, a2_prov = load_a2_windows(args.a2_windows)

    # 3. Verify A3 paired task costs and energy source branches.
    profiles, a3_prov = load_a3_task_profiles(
        args.a3_costs, quality_threshold=args.quality_threshold
    )
    dummy_schedule = [
        {"task_id": tid, "arrival_s": idx * 10.0, "deadline_s": 3600.0}
        for idx, tid in enumerate(profiles.keys())
    ]
    energy_branches = {}
    for branch in ("measured_only", "use_all", "satellite_model"):
        specs, sched_meta = instantiate_tasks_from_a3(
            profiles, dummy_schedule, epoch_utc=epoch_utc, energy_policy=branch
        )
        energy_branches[branch] = {
            **sched_meta,
            "total_task_compute_energy_j_if_present": sum(
                t.compute_energy_j for t in specs if t.compute_energy_j is not None
            ),
        }

    degraded_tasks = [
        {
            "task_id": p.task_id,
            "direct_f1": p.direct_quality_score,
            "proc_f1": p.proc_quality_score,
            "direct_passed": p.direct_quality_passed,
            "proc_passed": p.proc_quality_passed,
        }
        for p in profiles.values()
        if p.direct_quality_passed and not p.proc_quality_passed
    ]

    report = {
        "epoch_utc": epoch_utc,
        "a1_check": {
            "week2_handoff": {
                "t_init_c": sat_w2.t_init_c,
                "five_min_rollout_at_8_228w_c": round(five_min_pred_c, 6),
                "provenance": a1_w2_prov,
            },
            "dual_device_models": dual_models_check,
        },
        "a2_check": a2_prov,
        "a3_check": {
            **a3_prov,
            "quality_degraded_under_compression": degraded_tasks,
            "energy_policy_branches": energy_branches,
        },
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, ensure_ascii=False)

    telem = a1_w2_prov["telemetry_inspection"]
    print(
        f"A1 loaded: device={a1_w2_prov['device_id']} source={a1_w2_prov['data_source']} "
        f"rows={telem['total_rows']} (surface_missing={telem.get('missing_surface_temp_rows')}) "
        f"t_init_c={sat_w2.t_init_c} C, 5-min@8.228W={five_min_pred_c:.4f} C"
    )
    if dual_models_check:
        print(
            f"A1 dual models: ATLAS_B 15-min@8W={dual_models_check['ATLAS_B']['pred_15min_at_8w_c']:.4f} C, "
            f"PI_A t_max={dual_models_check['PI_A']['t_max_c']} C "
            f"(eq@5W={dual_models_check['PI_A']['active_equilibrium_at_5w_c']:.2f} C)"
        )
    print(
        f"A2 loaded: {a2_prov['active_windows_loaded']}/{a2_prov['total_rows_read']} windows, "
        f"stations={a2_prov['stations']}, total_capacity={a2_prov['total_capacity_bytes']:.0f} B"
    )
    print(
        f"A3 loaded: {a3_prov['paired_task_count']} paired tasks "
        f"({a3_prov['direct_mode']} vs {a3_prov['proc_mode']}), "
        f"raw={a3_prov['total_raw_bytes']:.0f} B -> proc={a3_prov['total_proc_bytes']:.0f} B, "
        f"qualified(F1>={args.quality_threshold:g}): direct={a3_prov['direct_qualified_count']} "
        f"proc={a3_prov['proc_qualified_count']}"
    )
    print(f"Saved verification report to: {args.out}")


if __name__ == "__main__":
    main()
