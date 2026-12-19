"""Replay a scenario and compare online policies with a small-case offline oracle."""

from __future__ import annotations

import argparse
import csv
from dataclasses import fields
import json
from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from tiansuan_replay import ReplaySimulator, Scenario, SimulationResult, TaskRecord  # noqa: E402
from tiansuan_replay.policies import (  # noqa: E402
    DirectDownlinkPolicy,
    JointPolicy,
    OfflineOraclePolicy,
    ThermalBatteryOnlyPolicy,
    WindowOnlyPolicy,
)


def _fmt_interval(start: float | None, end: float | None) -> str:
    if start is None or end is None:
        return "-"
    return f"[{start:g}, {end:g}]"


def _write_task_csv(path: Path, result: SimulationResult) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=[field.name for field in fields(TaskRecord)])
        writer.writeheader()
        writer.writerows(r.to_dict() for r in result.task_records)


def _print_comparison(results: list[SimulationResult]) -> None:
    print(f"Scenario: {results[0].scenario_id}")
    header = f"{'Metric':<30}" + "".join(f"{r.policy_name:>22}" for r in results)
    print("=" * len(header))
    print(header)
    print("-" * len(header))

    rows = [
        (
            "On-time delivery",
            [f"{r.delivered_tasks}/{r.total_tasks} ({r.on_time_delivery_rate * 100:.1f}%)" for r in results],
        ),
        (
            "Generated raw (MB)",
            [f"{r.byte_ledger.generated_raw_mb:.1f}" for r in results],
        ),
        (
            "Delivered (MB)",
            [f"{r.byte_ledger.delivered_mb:.1f}" for r in results],
        ),
        (
            "Compressed away (MB)",
            [f"{r.byte_ledger.compressed_mb:.1f}" for r in results],
        ),
        (
            "Wasted tx (MB)",
            [f"{r.byte_ledger.wasted_tx_mb:.1f}" for r in results],
        ),
        (
            "Dropped unsent (MB)",
            [f"{r.byte_ledger.dropped_unsent_mb:.1f}" for r in results],
        ),
        (
            "Remaining (MB)",
            [f"{r.byte_ledger.remaining_mb:.1f}" for r in results],
        ),
        (
            "Byte balance error (MB)",
            [f"{r.byte_ledger.balance_error_mb:.6f}" for r in results],
        ),
        (
            "Compute active (s)",
            [f"{r.time_ledger.compute_active_s:.1f}" for r in results],
        ),
        (
            "Downlink active (s)",
            [f"{r.time_ledger.tx_active_s:.1f} / {r.time_ledger.window_total_s:.1f}" for r in results],
        ),
        (
            "Energy idle / comp / tx (J)",
            [
                f"{r.energy_ledger.idle_j:.0f}/{r.energy_ledger.compute_j:.0f}/{r.energy_ledger.tx_j:.0f}"
                for r in results
            ],
        ),
        (
            "Total battery consumed (J)",
            [f"{r.energy_ledger.total_j:.1f}" for r in results],
        ),
        (
            "Energy budget (J)",
            [
                f"{r.energy_ledger.budget_j:g}" if r.energy_ledger.budget_j is not None else "-"
                for r in results
            ],
        ),
        (
            "Over budget (J)",
            [f"{r.energy_ledger.over_budget_j:.1f}" for r in results],
        ),
        (
            "Peak temp (C)",
            [f"{r.thermal_ledger.peak_temp_c:.1f}" for r in results],
        ),
        (
            "Over-temp duration (s)",
            [f"{r.thermal_ledger.over_temp_s:.1f}" for r in results],
        ),
    ]
    for label, vals in rows:
        print(f"{label:<30}" + "".join(f"{v:>22}" for v in vals))

    for res in results:
        print()
        print(f"Per-task trace [{res.policy_name}]")
        print("-" * 78)
        print(
            f"{'Task':<6}{'Arr':>6}{'DDL':>6}{'Action':>17}{'Compute':>12}"
            f"{'Downlink':>12}{'SentMB':>8}  {'Outcome'}"
        )
        for rec in res.task_records:
            outcome = rec.status if rec.failure_reason is None else f"{rec.status} ({rec.failure_reason})"
            print(
                f"{rec.task_id:<6}{rec.arrival_s:>6g}{rec.deadline_s:>6g}{rec.action:>17}"
                f"{_fmt_interval(rec.compute_start_s, rec.compute_end_s):>12}"
                f"{_fmt_interval(rec.downlink_start_s, rec.downlink_end_s):>12}"
                f"{rec.tx_sent_mb:>8.1f}  {outcome}"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare A4 onboard replay policies.")
    parser.add_argument(
        "--scenario",
        type=Path,
        default=ROOT_DIR / "data" / "synthetic" / "two_window_demo.json",
        help="Path to scenario JSON file.",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=ROOT_DIR / "outputs" / "week1_demo",
        help="Directory to export summary JSON and per-task CSV logs.",
    )
    args = parser.parse_args()

    scenario = Scenario.from_json(args.scenario)
    sim = ReplaySimulator(scenario)
    policies = [
        DirectDownlinkPolicy(),
        WindowOnlyPolicy(),
        ThermalBatteryOnlyPolicy(),
        JointPolicy(),
    ]
    results = [sim.run(policy) for policy in policies]
    oracle = OfflineOraclePolicy()
    task_count = len(sim.replay_tasks)
    if task_count <= oracle.max_tasks:
        results.append(sim.run(oracle))
    else:
        print(
            f"Skipping {oracle.name}: {task_count} tasks exceed limit {oracle.max_tasks}.",
            file=sys.stderr,
        )

    _print_comparison(results)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    summary_path = args.out_dir / "summary.json"
    summary_payload = {
        "scenario_path": str(args.scenario),
        "scenario_id": scenario.scenario_id,
        "results": [r.summary_dict() for r in results],
    }
    with summary_path.open("w", encoding="utf-8") as fh:
        json.dump(summary_payload, fh, indent=2)

    for res in results:
        _write_task_csv(args.out_dir / f"tasks_{res.policy_name}.csv", res)

    print()
    print(f"Exported logs to: {args.out_dir}")


if __name__ == "__main__":
    main()
