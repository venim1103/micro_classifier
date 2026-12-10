"""Pytest stress-test matrix exercising Python sim/rules.py and C11 firmware rules."""

import json

import pytest

from interface.native_verify import build_native
from sim.rover import Config
from sim.rules import RuleSettings
from sim.rules_stress import (
    PROFILES_BY_NAME,
    SCENES,
    STRESS_PROFILES,
    StressProfile,
    format_markdown_table,
    run_stress_episode,
    run_stress_matrix,
)


@pytest.fixture(scope="module")
def native_stress_codec(tmp_path_factory):
    codec, _ = build_native(
        tmp_path_factory.mktemp("rules_stress_native"), optimization="-O2"
    )
    return codec


@pytest.fixture(scope="module")
def stress_matrix_report(native_stress_codec):
    return run_stress_matrix(
        profiles=STRESS_PROFILES,
        scenes=SCENES,
        seeds=(20261020,),
        check_reference=False,
        codec=native_stress_codec,
    )


@pytest.mark.parametrize(
    "profile_name",
    [profile.name for profile in STRESS_PROFILES],
)
def test_stress_profile_python_and_c11_maintain_exact_wire_and_action_parity(
    stress_matrix_report, profile_name
):
    episodes = [
        ep
        for ep in stress_matrix_report["episodes"]
        if ep["profile"] == profile_name
    ]
    assert len(episodes) == len(SCENES)
    for result in episodes:
        scene = result["scene"]
        assert result["wire_mismatches"] == 0, (
            f"{profile_name}/{scene}: wire mismatch {result['first_mismatch']}"
        )
        assert result["action_mismatches"] == 0, (
            f"{profile_name}/{scene}: action mismatch {result['first_mismatch']}"
        )
        assert result["max_action_abs_err"] <= 1e-12
        assert result["ticks"] > 0


@pytest.mark.parametrize("scene", SCENES)
def test_stale_odometry_fails_closed_with_python_c11_parity(
    native_stress_codec, scene
):
    # Odometry delayed by 4 ticks (0.20 s) exceeds default max_age (0.15 s)
    # once tick >= 4, so both Python and C11 must reject stale input and brake.
    profile = StressProfile(
        name="odom_stale",
        description="Odometry latency exceeding max_age_s",
        config=Config(latency_ticks=2, odometry_latency_ticks=4),
        settings=RuleSettings(),
    )
    result = run_stress_episode(native_stress_codec, profile, scene, 20261020)
    assert result["wire_mismatches"] == 0, result["first_mismatch"]
    assert result["action_mismatches"] == 0, result["first_mismatch"]
    assert result["collision"] is False
    assert result["statuses"]["REJECT_STALE_INPUT"] > 0


@pytest.mark.parametrize("pitch", [-0.05, 0.05])
@pytest.mark.parametrize("scene", SCENES)
def test_perturbed_mount_pitch_python_c11_parity(native_stress_codec, pitch, scene):
    profile = StressProfile(
        name=f"pitch_{pitch:+.2f}",
        description="Perturbed ToF mount pitch",
        config=Config(tof_mount_pitch=pitch),
        settings=RuleSettings(),
    )
    result = run_stress_episode(native_stress_codec, profile, scene, 20261020)
    assert result["wire_mismatches"] == 0, result["first_mismatch"]
    assert result["action_mismatches"] == 0, result["first_mismatch"]
    assert result["max_action_abs_err"] <= 1e-12


def test_stress_matrix_report_schema_and_diagnostic_ledger(
    stress_matrix_report, capsys
):
    report = stress_matrix_report
    assert report["schema"] == "micro-classifier/rules-stress-matrix/1"
    assert report["scope"]["synthetic_only"] is True
    assert report["scope"]["c11_parity_checked"] is True
    for flag in (
        "training_approved",
        "real_input_qualified",
        "safety_qualified",
        "command_admission_qualified",
    ):
        assert report["scope"][flag] is False

    assert report["totals"]["wire_mismatches"] == 0
    assert report["totals"]["action_mismatches"] == 0
    assert report["totals"]["episodes"] == len(STRESS_PROFILES) * len(SCENES)
    # Verify strict JSON serialization (no NaN/Inf)
    json.dumps(report, allow_nan=False)

    table = format_markdown_table(report)
    assert "| `baseline` |" in table
    assert "| `combined_harsh` |" in table
    with capsys.disabled():
        print("\n" + table)


def test_stress_matrix_with_flank_memory_parity_and_baseline_slalom_gain(
    native_stress_codec, capsys
):
    report = run_stress_matrix(
        profiles=STRESS_PROFILES,
        scenes=SCENES,
        seeds=(20261020, 20261021),
        check_reference=False,
        use_memory=True,
        codec=native_stress_codec,
    )
    assert report["scope"]["use_memory"] is True
    assert report["totals"]["wire_mismatches"] == 0
    assert report["totals"]["action_mismatches"] == 0
    assert report["totals"]["max_action_abs_err"] <= 1e-12

    baseline_ref = run_stress_episode(
        native_stress_codec,
        PROFILES_BY_NAME["baseline"],
        "slalom",
        20261021,
        check_reference=True,
        use_memory=True,
    )
    assert baseline_ref["wire_mismatches"] == 0
    assert baseline_ref["action_mismatches"] == 0
    assert baseline_ref["success"] is True
    assert baseline_ref["collision"] is False
    assert baseline_ref["min_clearance_m"] > 0.01

    table = format_markdown_table(report)
    with capsys.disabled():
        print("\n" + table)
        print(
            "baseline slalom:20261021 (flank_memory=on): "
            f"ticks={baseline_ref['ticks']} "
            f"min_clr={baseline_ref['min_clearance_m']:.4f} "
            f"false_clear={baseline_ref['heuristic_false_clear_vs_reference']}"
        )
