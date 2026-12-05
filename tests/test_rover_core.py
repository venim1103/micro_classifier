import hashlib
import json
import math
from copy import deepcopy
from pathlib import Path

import numpy as np
import pytest

from sim.labels import (
    answer_coverage,
    coverage_suite,
    draft_catalogue,
    draft_labels,
    smoke_suite,
    stopping_envelope,
    validate_observation,
)
from sim.rover import (
    Config,
    RoverEnv,
    Scenario,
    ScriptedExpert,
    integrate,
    json_value,
    make_scenario,
    ray_ranges,
    rollout,
    state_from_observation,
    swept_collision,
    with_wire_frames,
    write_episode,
)


def test_draft_catalogue_matches_wire_types_options_and_review_gate():
    from interface.protocol import CATALOGUE_VERSION, QUESTIONS, QuestionId

    catalogue = draft_catalogue()
    assert catalogue["catalogue_version"] == CATALOGUE_VERSION
    assert catalogue["review_status"] == "unreviewed_draft"
    assert catalogue["allowed_use"] == "simulation_smoke_and_pipeline_tests_only"
    assert catalogue["scope_approval"]["simulation_smoke"]
    assert not catalogue["scope_approval"]["live_teacher_labeling"]
    assert not catalogue["scope_approval"]["training"]
    assert not catalogue["physical_safety_claim"]
    assert len(catalogue["questions"]) == len(QUESTIONS)
    for row in catalogue["questions"]:
        identity = QuestionId(row["id"])
        kind, options = QUESTIONS[identity]
        assert (row["name"], row["type"], row["options"]) == (
            identity.name.lower(),
            kind.name.lower(),
            list(options),
        )


def test_draft_envelope_matches_config_arithmetic_and_age_monotonicity():
    config = Config()
    assert stopping_envelope(0.6, 0.1, config) == pytest.approx(0.45)
    assert stopping_envelope(0, 0.1, config) == config.radius
    assert stopping_envelope(0.6, 0.15, config) > stopping_envelope(0.6, 0.1, config)
    assert stopping_envelope(0.3, 0.1, config) < stopping_envelope(0.6, 0.1, config)


@pytest.mark.parametrize(
    "speed,age",
    [
        (-1, 0),
        (1, 0),
        (0, -1),
        (float("nan"), 0),
        (0, float("inf")),
        (True, 0),
        (10**400, 0),
        (0, 10**400),
    ],
)
def test_draft_envelope_rejects_invalid_values(speed, age):
    with pytest.raises((TypeError, ValueError)):
        stopping_envelope(speed, age, Config())


@pytest.fixture
def draft_observation():
    config = Config(noise_std=0, dropout=0, latency_ticks=0)
    observation, _ = RoverEnv(config).reset(seed=5)
    observation["tof_m"] = np.full((8, 8), 2.0)
    observation["tof_valid"] = np.ones((8, 8), dtype=bool)
    return config, observation


def test_draft_clear_observation_is_serializable_and_unreviewed(draft_observation):
    config, observation = draft_observation
    result = draft_labels(observation, config)
    assert result["review_status"] == "unreviewed_draft"
    assert not result["training_approved"] and not result["physical_safety_claim"]
    assert result["answers"]["path_blocked"]["value"] == "false"
    assert result["answers"]["clear_sector"]["value"] == "centre"
    assert result["answers"]["speed_tier"]["value"] == "3"
    assert result["answers"]["mode"]["value"] is None
    assert result["answers"]["mode"]["reason"] == "human_review_required"
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    assert draft_labels(observation, config) == result


def test_observation_validation_does_not_read_catalogue_or_source(
    draft_observation, monkeypatch
):
    from sim import labels

    def unexpected_catalogue():
        raise AssertionError("input validation must not compute proxy labels")

    monkeypatch.setattr(labels, "draft_catalogue", unexpected_catalogue)
    config, observation = draft_observation
    ego, ranges, valid, envelope = validate_observation(observation, config)
    np.testing.assert_equal(ego, observation["ego"])
    np.testing.assert_equal(ranges, observation["tof_m"])
    np.testing.assert_equal(valid, observation["tof_valid"])
    assert envelope == config.radius


def test_draft_file_cache_preserves_ownership_and_invalidates_edits(
    draft_observation, tmp_path, monkeypatch
):
    from sim import labels

    source = tmp_path / "labels.py"
    catalogue_path = tmp_path / "catalogue.json"
    catalogue = draft_catalogue()
    source.write_bytes(b"fixture labeler source\n")
    catalogue_path.write_text(json.dumps(catalogue))
    monkeypatch.setattr(labels, "__file__", str(source))
    original_read = Path.read_bytes
    reads = []

    def read_bytes(path):
        reads.append(path)
        return original_read(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    config, observation = draft_observation
    first = draft_labels(observation, config)
    assert draft_labels(observation, config) == first
    assert reads.count(source) == reads.count(catalogue_path) == 1
    draft_catalogue()["questions"][0]["options"][0] = "modified"
    assert draft_catalogue() == catalogue
    replacement = b"replacement fixture source\n"
    source.write_bytes(replacement)
    updated = draft_labels(observation, config)
    assert updated["labeler_sha256"] == hashlib.sha256(replacement).hexdigest()
    assert updated["labeler_sha256"] != first["labeler_sha256"]
    assert reads.count(source) == 2
    catalogue["policy_id"] += "-fixture"
    catalogue_path.write_text(json.dumps(catalogue))
    assert draft_labels(observation, config)["policy_id"] == catalogue["policy_id"]
    assert reads.count(catalogue_path) == 2


@pytest.mark.parametrize(
    "offset,blocked", [(0, "true"), (-1e-6, "true"), (1e-6, "false")]
)
def test_draft_obstacle_boundary_is_inclusive(draft_observation, offset, blocked):
    config, observation = draft_observation
    observation["ego"] = np.array([0.3, 0, 4, 0])
    boundary = stopping_envelope(0.3, 0, config)
    observation["tof_m"][:, 3:5] = boundary + offset
    assert (
        draft_labels(observation, config)["answers"]["path_blocked"]["value"] == blocked
    )


@pytest.mark.parametrize("tier", [0, 1, 2, 3])
def test_draft_speed_tiers_have_config_relative_meanings(draft_observation, tier):
    config, observation = draft_observation
    boundary = stopping_envelope(config.max_speed * tier / 3, 0, config)
    observation["tof_m"][:, 3:5] = boundary + 1e-6
    assert draft_labels(observation, config)["answers"]["speed_tier"]["value"] == str(
        tier
    )


def test_draft_sector_orientation_ties_and_none_are_distinct(draft_observation):
    config, observation = draft_observation
    observation["tof_m"][:, 3:] = 1
    assert (
        draft_labels(observation, config)["answers"]["clear_sector"]["value"] == "left"
    )
    observation["tof_m"][:, 5:] = 3
    assert (
        draft_labels(observation, config)["answers"]["clear_sector"]["value"] == "right"
    )
    observation["tof_m"][:] = 0.1
    assert (
        draft_labels(observation, config)["answers"]["clear_sector"]["value"] == "none"
    )


def test_draft_partial_masks_do_not_invent_clearance(draft_observation):
    config, observation = draft_observation
    observation["tof_valid"][0, 0] = False
    observation["tof_m"][0, 0] = 0
    assert (
        draft_labels(observation, config)["answers"]["clear_sector"]["value"]
        == "centre"
    )
    observation["tof_valid"][:, 0] = False
    observation["tof_m"][:, 0] = 0
    answers = draft_labels(observation, config)["answers"]
    assert answers["clear_sector"]["value"] is None
    assert answers["path_blocked"]["value"] == "false"
    assert answers["speed_tier"]["value"] == "3"
    observation["tof_valid"][:, 3] = False
    observation["tof_m"][:, 3] = 0
    answers = draft_labels(observation, config)["answers"]
    assert answers["path_blocked"]["value"] is None
    assert answers["speed_tier"]["value"] is None


def test_draft_warmup_and_stale_samples_abstain(draft_observation):
    warmup, _ = RoverEnv().reset()
    result = draft_labels(warmup)
    assert all(answer["value"] is None for answer in result["answers"].values())
    config, observation = draft_observation
    observation["tick"] = 2
    observation["tof_age_s"] = 2 * config.dt
    result = draft_labels(observation, config)
    assert result["answers"]["path_blocked"]["reason"] == "stale_tof"


def test_draft_ignores_privileged_fields_and_never_mutates_inputs(draft_observation):
    config, observation = draft_observation
    original = deepcopy(observation)
    first = draft_labels(observation, config)
    np.testing.assert_equal(observation, original)
    observation.update(
        ground_truth={"collision": True}, expert_action=[0, 1], future=[42]
    )
    observation["history_ego"][:] = 1000
    assert draft_labels(observation, config) == first


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema", "unknown"),
        ("tick", True),
        ("tof_sample_tick", 1),
        ("tof_age_s", 0.1),
        ("ego", [float("nan"), 0, 0, 0]),
        ("ego", [1, 0, 0, 0]),
        ("tof_m", np.full((8, 8), -1)),
        ("tof_m", np.full((8, 8), float("inf"))),
        ("tof_valid", np.ones((8, 8))),
    ],
)
def test_draft_rejects_malformed_observations(draft_observation, field, value):
    config, observation = draft_observation
    observation[field] = value
    with pytest.raises(ValueError):
        draft_labels(observation, config)


def test_draft_accepts_simulator_float32_speed_limit(draft_observation):
    config, observation = draft_observation
    observation["ego"][0] = config.max_speed
    assert float(observation["ego"][0]) > config.max_speed
    assert draft_labels(observation, config)["answers"]["speed_tier"]["value"] == "3"


@pytest.mark.parametrize("tier", [1, 2, 3])
def test_draft_speed_boundary_requires_strict_clearance(draft_observation, tier):
    config, observation = draft_observation
    fraction = draft_catalogue()["rules"]["speed_fractions"][tier]
    observation["tof_m"][:, 3:5] = stopping_envelope(
        config.max_speed * fraction, 0, config
    )
    assert draft_labels(observation, config)["answers"]["speed_tier"]["value"] == str(
        tier - 1
    )


def test_draft_freshness_boundary_is_inclusive(draft_observation):
    config, observation = draft_observation
    observation["tick"] = 1
    observation["tof_age_s"] = config.dt
    assert (
        draft_labels(observation, config)["answers"]["path_blocked"]["value"] == "false"
    )


def test_draft_beyond_sensor_envelope_abstains_instead_of_claiming_blocked():
    config = Config(max_range=0.2, noise_std=0, dropout=0, latency_ticks=0)
    observation, _ = RoverEnv(config).reset()
    observation["ego"][0] = config.max_speed
    result = draft_labels(observation, config)
    for name in ("path_blocked", "clear_sector", "speed_tier"):
        assert result["answers"][name]["value"] is None
        assert result["answers"][name]["reason"] == "envelope_outside_sensor_range"


def test_draft_config_and_input_provenance_change_independently(draft_observation):
    from dataclasses import replace

    config, observation = draft_observation
    first = draft_labels(observation, config)
    changed = draft_labels(observation, replace(config, radius=0.2))
    assert changed["config_sha256"] != first["config_sha256"]
    assert changed["input_sha256"] == first["input_sha256"]
    observation["tof_m"][0, 0] = 1
    changed = draft_labels(observation, config)
    assert changed["config_sha256"] == first["config_sha256"]
    assert changed["input_sha256"] != first["input_sha256"]
    assert changed["catalogue_sha256"] == first["catalogue_sha256"]
    assert changed["labeler_sha256"] == first["labeler_sha256"]


def test_draft_rejects_nonzero_invalid_cells_and_missing_fields(draft_observation):
    config, observation = draft_observation
    observation["tof_valid"][0, 0] = False
    with pytest.raises(ValueError, match="must contain zero"):
        draft_labels(observation, config)
    del observation["tof_m"]
    with pytest.raises(ValueError, match="missing required"):
        draft_labels(observation, config)


def test_label_coverage_preserves_zero_options_and_separates_abstentions(
    draft_observation,
):
    config, observation = draft_observation
    stale = deepcopy(observation)
    stale.update(tick=4, tof_age_s=4 * config.dt)
    warmup = deepcopy(observation)
    warmup.update(tof_sample_tick=None, tof_age_s=config.dt)
    warmup["tof_valid"][:] = False
    warmup["tof_m"][:] = 0
    labels = [draft_labels(value, config) for value in (observation, stale, warmup)]
    original = deepcopy(labels)
    coverage = answer_coverage(iter(labels))
    assert coverage["path_blocked"] == {
        "option_counts": {"false": 1, "true": 0},
        "answered": 1,
        "abstained": 2,
        "abstention_counts": {"stale_tof": 1, "no_tof_sample": 1},
        "missing_options": ["true"],
        "all_options_observed": False,
    }
    assert coverage["mode"]["answered"] == 0
    assert coverage["mode"]["abstention_counts"] == {"human_review_required": 3}
    assert coverage["speed_tier"]["missing_options"] == ["0", "1", "2"]
    assert all(row["answered"] + row["abstained"] == 3 for row in coverage.values())
    assert labels == original


def test_label_coverage_empty_input_does_not_claim_coverage():
    coverage = answer_coverage([])
    for question in draft_catalogue()["questions"]:
        row = coverage[question["name"]]
        assert row["missing_options"] == question["options"]
        assert row["answered"] == row["abstained"] == 0
        assert not row["all_options_observed"]


def test_label_coverage_study_is_bounded_reproducible_and_keeps_origins_separate(
    tmp_path,
):
    import hashlib

    output = tmp_path / "coverage"
    report = coverage_suite(output, seed=17)
    replay = coverage_suite(tmp_path / "replay", seed=17)
    assert report["cases"] == replay["cases"]
    assert report["synthetic_fixtures"] == replay["synthetic_fixtures"]
    assert len(report["cases"]) == 8 <= report["episode_limit"] == 16
    assert report["episode_observation_count"] == 8 * 33
    assert report["default_config"] == Config().__dict__
    assert report["config"] == {**Config().__dict__, "max_ticks": 32}
    assert report["config_overrides"] == {"max_ticks": 32}
    for flag in (
        "training_approved",
        "live_teacher_labeling_approved",
        "physical_safety_claim",
        "representative_task_coverage_claim",
        "policy_review_passed",
    ):
        assert not report[flag]
    for case in report["cases"]:
        path = output / case["file"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == case["sha256"]
        records = [json.loads(line) for line in path.read_text().splitlines()]
        assert records[0]["diagnostic_only"] and not records[0]["training_approved"]
        assert records[0]["policy_purpose"] == "coverage_probe_not_navigation_expert"
        config = Config(**report["config"])
        labels = [
            draft_labels(row["observation"], config)
            for row in records
            if "observation" in row
        ]
        assert labels == [
            row["simulation_label"] for row in records if "observation" in row
        ]
        assert answer_coverage(labels) == case["coverage"]
        assert not case["summary"]["collision"] and case["summary"]["timeout"]
    for case in report["synthetic_fixtures"]:
        assert case["origin"] == "synthetic_current_observation_only"
        assert case["label"] == draft_labels(case["observation"], config)
    assert len(report["synthetic_fixtures"]) == 12
    for name in ("path_blocked", "clear_sector", "speed_tier"):
        assert report["synthetic_coverage"][name]["all_options_observed"]
    assert report["episode_coverage"]["mode"]["answered"] == 0
    assert report["synthetic_coverage"]["mode"]["answered"] == 0
    assert report["synthetic_coverage"]["path_blocked"]["abstention_counts"] == {
        "no_tof_sample": 1,
        "stale_tof": 1,
        "incomplete_centre_coverage": 1,
    }
    assert (
        report["synthetic_coverage"]["clear_sector"]["abstention_counts"][
            "incomplete_sector_coverage"
        ]
        == 2
    )
    assert json.loads((output / "report.json").read_text()) == report
    with pytest.raises(FileExistsError):
        coverage_suite(output)


@pytest.mark.parametrize("seed", [-1, True, 2**63])
def test_label_coverage_study_rejects_invalid_seed_before_creating_output(
    tmp_path, seed
):
    output = tmp_path / "invalid-coverage"
    with pytest.raises(ValueError, match="seed"):
        coverage_suite(output, seed=seed)
    assert not output.exists()


@pytest.mark.parametrize("coverage", [False, True])
def test_label_coverage_cli_is_opt_in_and_preserves_default_smoke(
    tmp_path, monkeypatch, capsys, coverage
):
    from sim.labels import main

    called = []

    def run(output, *, seed):
        called.append((output, seed))
        return (
            {"episode_coverage": {"probe": True}}
            if coverage
            else {"all_scenes_succeeded": True}
        )

    def forbidden(*args, **kwargs):
        pytest.fail("nonselected smoke mode must not execute")

    monkeypatch.setattr("sim.labels.coverage_suite", run if coverage else forbidden)
    monkeypatch.setattr("sim.labels.smoke_suite", forbidden if coverage else run)
    output = tmp_path / "episodes"
    report_path = tmp_path / "report.json"
    arguments = [
        "labels",
        "--output",
        str(output),
        "--report",
        str(report_path),
        "--seed",
        "23",
    ]
    if coverage:
        arguments.append("--coverage-study")
    monkeypatch.setattr("sys.argv", arguments)
    main()
    assert called == [(output, 23)]
    summary = json.loads(capsys.readouterr().out)
    assert not summary["training_approved"]
    key = "episode_coverage" if coverage else "all_scenes_succeeded"
    assert summary[key] == json.loads(report_path.read_text())[key]
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2 and len(called) == 1


def test_label_coverage_study_requires_smoke_approval_before_output(
    tmp_path, monkeypatch
):
    catalogue = draft_catalogue()
    catalogue["scope_approval"]["simulation_smoke"] = False
    monkeypatch.setattr("sim.labels.draft_catalogue", lambda: catalogue)
    output = tmp_path / "not-approved"
    with pytest.raises(ValueError, match="not approved"):
        coverage_suite(output)
    assert not output.exists()


def test_label_smoke_is_repeatable_exclusive_and_never_labels_mode(tmp_path):
    import hashlib

    config = Config(max_ticks=3)
    output = tmp_path / "smoke"
    report = smoke_suite(output, seed=7, config=config)
    replay = smoke_suite(tmp_path / "replay", seed=7, config=config)
    assert report["cases"] == replay["cases"]
    assert len(report["cases"]) == 4
    assert not report["training_approved"]
    assert not report["live_teacher_labeling_approved"]
    for row in report["cases"]:
        path = output / row["file"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == row["sha256"]
        records = [json.loads(line) for line in path.read_text().splitlines()]
        for record in records:
            if "observation" in record:
                labels = record["simulation_label"]
                assert labels == draft_labels(record["observation"], config)
                assert labels["answers"]["mode"]["value"] is None
        assert row["answer_counts"]["mode"] == {"abstain:human_review_required": 4}
    with pytest.raises(FileExistsError):
        smoke_suite(output, config=config)


@pytest.mark.parametrize("seed", [-1, True, 2**63])
def test_label_smoke_rejects_invalid_seed_before_creating_output(tmp_path, seed):
    output = tmp_path / "invalid"
    with pytest.raises(ValueError, match="seed"):
        smoke_suite(output, seed=seed)
    assert not output.exists()


def test_rays_hit_nearest_obstacle_and_wall():
    ranges = ray_ranges(
        [1, 2],
        np.array([0, math.pi / 2, math.pi]),
        ((3, 2, 0.5), (4, 2, 0.5)),
        (6, 6),
        4,
    )
    assert ranges == pytest.approx([1.5, 4, 1])


def test_parallel_and_tangent_rays_remain_finite():
    ranges = ray_ranges([1, 2], np.array([0, math.pi / 2]), ((3, 3, 1),), (6, 6), 4)
    assert ranges == pytest.approx([2, 4])
    assert np.isfinite(ranges).all()


def test_swept_collision_prevents_tunneling_and_checks_arena_boundary():
    assert swept_collision([1, 2], [5, 2], 0.2, ((3, 2, 0.1),), (6, 6))
    assert not swept_collision([1, 1], [5, 1], 0.2, ((3, 2, 0.1),), (6, 6))
    assert swept_collision([1, 1], [0.1, 1], 0.2, (), (6, 6))


@pytest.mark.parametrize(
    "case", ("ordinary", "negative", "signed_zero", "offsets_distinct")
)
def test_native_integration_consumed_heading_offsets(monkeypatch, case):
    from sim import rover

    earlier_pi = math.pi
    additions = []
    turn = -1.5 if case == "negative" else -0.0 if case == "signed_zero" else 1.5

    class TracedPi(float):
        def __radd__(self, left):
            additions.append((float(left).hex(), float(self).hex()))
            assert len(additions) <= 1
            monkeypatch.setattr(rover.math, "pi", math.nextafter(earlier_pi, math.inf))
            return left + float(self)

    if case == "offsets_distinct":
        monkeypatch.setattr(rover.math, "pi", TracedPi(earlier_pi))
    source = {}
    position, yaw = integrate([1.0, 1.0], 0.0, 0.5, turn, 0.05, source=source)
    values = source["values"]
    if case == "offsets_distinct":
        assert additions == [(values["heading_increment_rad"].hex(), earlier_pi.hex())]
    assert values["heading_shift_offset_rad"].hex() == earlier_pi.hex()
    assert values["heading_return_offset_rad"].hex() == float(math.pi).hex()
    assert (
        values["heading_shift_offset_rad"].hex()
        != values["heading_return_offset_rad"].hex()
    ) is (case == "offsets_distinct")
    assert (
        values["shifted_heading_rad"].hex()
        == float(
            values["heading_increment_rad"] + values["heading_shift_offset_rad"]
        ).hex()
    )
    assert (
        values["next_yaw_rad"].hex()
        == float(
            values["wrapped_heading_rad"] - values["heading_return_offset_rad"]
        ).hex()
    )
    assert values["next_position_m"] == tuple(map(float, position))
    assert values["next_yaw_rad"].hex() == float(yaw).hex()


@pytest.mark.parametrize(
    "case", ("ordinary", "negative", "signed_zero", "later_period_changed")
)
def test_native_integration_consumed_divisor(monkeypatch, case):
    from sim import rover

    earlier_pi = math.pi
    divisor = 2 * earlier_pi
    original_sinc = np.sinc
    arguments = []
    turn = -1.5 if case == "negative" else -0.0 if case == "signed_zero" else 1.5
    angle = turn * 0.05

    def sinc(argument):
        arguments.append(float(argument).hex())
        assert len(arguments) <= 1
        result = original_sinc(argument)
        if case == "later_period_changed":
            monkeypatch.setattr(rover.math, "pi", math.nextafter(earlier_pi, math.inf))
        return result

    monkeypatch.setattr(np, "sinc", sinc)
    source = {}
    position, yaw = integrate([1.0, 1.0], 0.0, 0.5, turn, 0.05, source=source)
    values = source["values"]
    assert arguments == [float(angle / divisor).hex()]
    assert values["sinc_divisor_rad"].hex() == divisor.hex()
    assert values["sinc_argument"].hex() == arguments[0]
    assert values["period_rad"].hex() == float(2 * math.pi).hex()
    assert (values["sinc_divisor_rad"].hex() != values["period_rad"].hex()) is (
        case == "later_period_changed"
    )
    assert values["next_position_m"] == tuple(map(float, position))
    assert values["next_yaw_rad"].hex() == float(yaw).hex()


@pytest.mark.parametrize("case", ("straight", "left", "right", "signed_zero"))
def test_native_integration_source_retains_actual_intermediates(case):
    position = np.array([1.0, 1.0])
    yaw, speed, seconds = 0.0, 0.5, 0.05
    turn = {"straight": 0.0, "left": 1.5, "right": -1.5, "signed_zero": -0.0}[case]
    angle = turn * seconds
    midpoint = yaw + angle / 2
    expected_position = np.asarray(position) + speed * seconds * np.sinc(
        angle / (2 * math.pi)
    ) * np.array([math.cos(midpoint), math.sin(midpoint)])
    expected_yaw = (yaw + angle + math.pi) % (2 * math.pi) - math.pi
    source = {}
    normal = integrate(position, yaw, speed, turn, seconds)
    captured = integrate(position, yaw, speed, turn, seconds, source=source)
    for actual in (normal, captured):
        assert tuple(float(value).hex() for value in actual[0]) == tuple(
            float(value).hex() for value in expected_position
        )
        assert float(actual[1]).hex() == float(expected_yaw).hex()
    assert source["inputs"]["position_m"] == (1.0, 1.0)
    assert source["values"]["angle_rad"].hex() == float(angle).hex()
    assert source["values"]["half_angle_rad"].hex() == float(angle / 2).hex()
    assert source["values"]["midpoint_rad"].hex() == float(midpoint).hex()
    assert source["values"]["sinc_argument"].hex() == float(angle / (2 * math.pi)).hex()
    assert (
        source["values"]["sinc_value"].hex()
        == float(np.sinc(angle / (2 * math.pi))).hex()
    )
    assert source["values"]["speed_interval_m"].hex() == float(speed * seconds).hex()
    assert (
        source["values"]["distance_m"].hex()
        == float(speed * seconds * np.sinc(angle / (2 * math.pi))).hex()
    )
    assert source["values"]["next_position_m"] == tuple(map(float, captured[0]))
    assert source["values"]["next_yaw_rad"].hex() == float(captured[1]).hex()
    assert source["fixture_permission_granted"] is False
    assert source["numerically_certified"] is False
    assert source["native_execution_qualified"] is False
    source["values"]["next_position_m"] = (99.0, 99.0)
    source["inputs"]["position_m"] = (99.0, 99.0)
    np.testing.assert_array_equal(position, [1.0, 1.0])
    np.testing.assert_array_equal(captured[0], expected_position)


def test_constant_twist_integrates_straight_and_curved_motion():
    position, yaw = integrate([1, 1], 0, 1, 0, 1)
    assert position == pytest.approx([2, 1])
    assert yaw == 0
    position, yaw = integrate([1, 1], 0, 1, math.pi / 2, 1)
    assert position == pytest.approx([1 + 2 / math.pi, 1 + 2 / math.pi])
    assert yaw == pytest.approx(math.pi / 2)


def test_reset_is_seeded_with_stable_shapes_and_no_ground_truth_leak():
    env = RoverEnv()
    first, _ = env.reset(seed=4)
    second, _ = env.reset(seed=4)
    assert first.keys() == second.keys()
    for key in first:
        np.testing.assert_equal(first[key], second[key])
    assert first["tof_m"].shape == (8, 8)
    assert first["history_tof_m"].shape == (8, 8, 8)
    assert first["history_ego"].shape == (8, 4)
    assert first["history_valid"].sum() == 1
    assert "ground_truth" not in first


def test_observation_reads_do_not_advance_or_expose_history():
    env = RoverEnv()
    observation, _ = env.reset(seed=4)
    for tick in range(env.config.history_ticks + 2):
        rng_state = deepcopy(env.rng.bit_generator.state)
        repeated = env._observation()
        assert len(env.history) == min(tick + 1, env.config.history_ticks)
        assert env.rng.bit_generator.state == rng_state
        for name, value in observation.items():
            np.testing.assert_equal(repeated[name], value)
        for value in repeated.values():
            if isinstance(value, np.ndarray):
                value[:] = 0
        detached = env._observation()
        for name, value in observation.items():
            np.testing.assert_equal(detached[name], value)
        observation, *_ = env.step((0.1, 0.1))


def test_latency_dropout_and_sensor_timestamp_are_explicit():
    env = RoverEnv(Config(noise_std=0, dropout=0, latency_ticks=2))
    observation, _ = env.reset()
    assert not observation["tof_valid"].any()
    assert observation["tof_sample_tick"] is None
    observation, *_ = env.step([0, 0])
    assert not observation["tof_valid"].any()
    observation, *_ = env.step([0, 0])
    assert observation["tof_valid"].any()
    assert not observation["tof_valid"][0].any()
    assert observation["tof_sample_tick"] == 0
    assert observation["tof_age_s"] == pytest.approx(0.1)
    dropped, _ = RoverEnv(Config(dropout=1, latency_ticks=0)).reset()
    assert not dropped["tof_valid"].any()
    assert np.isfinite(dropped["tof_m"]).all()


def test_tof_rate_delivers_pending_frames_without_a_new_capture():
    env = RoverEnv(Config(noise_std=0, dropout=0))
    observation, _ = env.reset()
    delivered = [observation["tof_sample_tick"]]
    ages = [observation["tof_age_s"]]
    for _ in range(8):
        observation, *_ = env.step((0, 0))
        delivered.append(observation["tof_sample_tick"])
        ages.append(observation["tof_age_s"])
    assert delivered == [None, None, 0, 0, 2, 3, 4, 4, 6]
    assert ages[2:] == pytest.approx([0.1, 0.15, 0.1, 0.1, 0.1, 0.15, 0.1])


def test_tof_rate_holds_measurements_without_consuming_rng():
    env = RoverEnv(Config(latency_ticks=0))
    observation, _ = env.reset(seed=42)
    before = deepcopy(env.rng.bit_generator.state)
    held, *_ = env.step((0, 0))
    assert env.rng.bit_generator.state == before
    np.testing.assert_array_equal(held["tof_m"], observation["tof_m"])
    np.testing.assert_array_equal(held["tof_valid"], observation["tof_valid"])
    assert held["tof_sample_tick"] == 0
    assert held["tof_age_s"] == pytest.approx(env.config.dt)


@pytest.mark.parametrize(
    "dt,rate,captures",
    [
        (0.05, 15, [0, 2, 3, 4, 6, 7, 8]),
        (0.05, 10, [0, 2, 4, 6, 8]),
        (0.1, 10, list(range(9))),
        (0.3, 2, [0, 2, 4, 5, 7]),
        (1.0, 15, list(range(9))),
    ],
)
def test_tof_rate_phase_and_reset_are_deterministic(dt, rate, captures):
    from sim.diagnostics import DiagnosticRoverEnv

    env = DiagnosticRoverEnv(Config(dt=dt, tof_rate_hz=rate, latency_ticks=0))
    sequences = []
    for _ in range(2):
        observation, _ = env.reset(seed=42)
        sequence = [json.dumps(observation, default=json_value, sort_keys=True)]
        for _ in range(8):
            observation, *_ = env.step((0, 0))
            sequence.append(json.dumps(observation, default=json_value, sort_keys=True))
        assert list(env.capture_trace) == captures
        sequences.append(sequence)
    assert sequences[0] == sequences[1]


def test_tof_rate_legacy_config_loading_keeps_per_tick_sampling():
    from dataclasses import asdict

    record = asdict(Config())
    assert record.pop("tof_rate_hz") == 15
    legacy = Config.from_record(record)
    assert legacy.tof_rate_hz is None
    env = RoverEnv(legacy)
    env.reset(seed=42)
    for tick in range(1, 9):
        observation, *_ = env.step((0, 0))
        expected = tick - legacy.latency_ticks
        assert observation["tof_sample_tick"] == (expected if expected >= 0 else None)
    assert Config.from_record(asdict(Config())) == Config()


@pytest.mark.parametrize("rate", [0, -1, 15.1, 20, float("inf"), float("nan"), True])
def test_tof_rate_rejects_unsupported_configuration(rate):
    with pytest.raises(ValueError):
        Config(tof_rate_hz=rate)


def test_actions_are_bounded_and_invalid_action_does_not_advance():
    env = RoverEnv()
    with pytest.raises(ValueError, match="finite"):
        env.step([float("nan"), 0])
    assert env.tick == 0
    observation, *_ = env.step([100, 100])
    assert observation["ego"][0] == pytest.approx(
        env.config.acceleration * env.config.dt
    )
    assert observation["ego"][1] == pytest.approx(env.config.max_turn_rate)


def test_goal_timeout_collision_and_reset_semantics():
    env = RoverEnv(scenario=Scenario(goal=(1.1, 3)))
    _, reward, terminated, truncated, info = env.step([0, 0])
    assert terminated and not truncated and info["success"] and reward > 0
    with pytest.raises(RuntimeError, match="reset"):
        env.step([0, 0])
    env = RoverEnv(Config(max_ticks=1))
    _, _, terminated, truncated, info = env.step([0, 0])
    assert not terminated and truncated and info["timeout"]
    env = RoverEnv(
        Config(dt=1, max_speed=5, acceleration=100), Scenario(obstacles=((3, 3, 0.2),))
    )
    _, reward, terminated, _, info = env.step([5, 0])
    assert terminated and info["collision"] and reward < 0
    assert info["ground_truth"]["position_m"] == pytest.approx([1, 3])


@pytest.mark.parametrize(
    "kwargs",
    [
        {"dt": 0},
        {"dropout": 2},
        {"latency_ticks": -1},
        {"history_ticks": 1.5},
        {"noise_std": float("nan")},
        {"dt": 10**400},
        {"max_speed": -(10**400)},
        {"noise_std": 10**400},
    ],
)
def test_invalid_simulation_configuration_is_rejected(kwargs):
    with pytest.raises(ValueError):
        Config(**kwargs)


@pytest.mark.parametrize("field", Config.__dataclass_fields__)
@pytest.mark.parametrize("value", [False, True])
def test_boolean_simulation_configuration_is_rejected(field, value):
    with pytest.raises(ValueError, match="finite"):
        Config(**{field: value})


def test_episode_logs_are_reproducible_and_never_overwritten(tmp_path):
    env = RoverEnv(Config(max_ticks=3), make_scenario("obstacle", 5))
    env.reset(seed=5)
    records, summary = rollout(env)
    duplicate, _ = rollout(env)
    assert json.dumps(records, default=json_value) == json.dumps(
        duplicate, default=json_value
    )
    assert summary["timeout"] and summary["ticks"] == 3
    path = tmp_path / "episode.jsonl"
    write_episode(path, records)
    decoded = [json.loads(line) for line in path.read_text().splitlines()]
    assert decoded[0]["schema"] == "micro-classifier/sim-episode/1"
    assert len(decoded) == 5
    with pytest.raises(FileExistsError):
        write_episode(path, records)


def test_scripted_expert_reaches_clear_goal_and_handles_missing_sensor():
    env = RoverEnv()
    observation, _ = env.reset()
    assert np.array_equal(ScriptedExpert(env)(observation), [0, 0])
    _, summary = rollout(env)
    assert summary["success"] and not summary["collision"]


@pytest.mark.parametrize("name", ["clear", "obstacle", "corridor", "slalom"])
def test_scenarios_are_seeded_valid_and_roll_out_without_nonfinite_values(name):
    scenario = make_scenario(name, 12)
    assert scenario == make_scenario(name, 12)
    env = RoverEnv(Config(max_ticks=10), scenario)
    records, _ = rollout(env)
    json.dumps(records, default=json_value, allow_nan=False)


@pytest.mark.parametrize("name", ["obstacle", "slalom"])
def test_map_expert_completes_obstacle_scenarios_without_collision(name):
    records, summary = rollout(RoverEnv(scenario=make_scenario(name, 0)))
    assert records[0]["privileged_expert"]
    assert summary["success"] and not summary["collision"]


def test_wire_export_encodes_current_host_inputs_and_unknown_health():
    from interface.protocol import UINT32_MAX, decode_state, encode_state

    records, _ = rollout(RoverEnv(Config(max_ticks=3)))
    exported = with_wire_frames(records)
    assert exported[0]["wire_contract"]["state_frame_bytes"] == 92
    assert not exported[0]["wire_contract"]["decision_frames"]
    assert exported[0]["privileged_expert"]
    for original, entry in zip(records, exported, strict=True):
        assert "state_frame_hex" not in original
        assert "decision_frame_hex" not in entry
        if "observation" not in entry:
            assert "state_frame_hex" not in entry
            continue
        frame = bytes.fromhex(entry["state_frame_hex"])
        packet = decode_state(frame)
        observation = entry["observation"]
        assert packet.sequence == observation["tick"]
        assert packet.timestamp_us == round(observation["time_s"] * 1_000_000)
        assert packet.velocity_m_s == pytest.approx((observation["ego"][0], 0, 0))
        assert packet.angular_velocity_rad_s == pytest.approx(
            (0, 0, observation["ego"][1])
        )
        assert packet.goal_m == pytest.approx((*observation["goal_body_m"], 0))
        assert packet.validity == 7
        assert packet.ages_us == (0, 0, 0, UINT32_MAX, UINT32_MAX)
        assert packet.battery_fraction == packet.faults == 0
        assert encode_state(packet) == frame


def test_wire_export_handles_metadata_without_observation():
    from interface.protocol import decode_state

    records, _ = rollout(RoverEnv(Config(max_ticks=1)))
    metadata = {key: value for key, value in records[0].items() if key != "observation"}
    exported = with_wire_frames([metadata, *records[1:]])
    assert exported[0]["wire_contract"]["state_frame_bytes"] == 92
    assert "state_frame_hex" not in exported[0]
    frame = bytes.fromhex(exported[1]["state_frame_hex"])
    assert len(frame) == 92
    decode_state(frame)


def test_wire_state_excludes_truth_action_tof_and_history():
    records, _ = rollout(RoverEnv(Config(max_ticks=2)))
    changed = deepcopy(records)
    for record in changed:
        if "observation" in record:
            record["info"]["ground_truth"] = {"unrelated": 12345}
            observation = record["observation"]
            observation["tof_m"][:] = 99
            observation["history_ego"][:] = 99
            observation["tof_age_s"] = 99
        if "action" in record:
            record["action"][:] = 99
    original = with_wire_frames(records)
    altered = with_wire_frames(changed)
    assert [entry.get("state_frame_hex") for entry in original] == [
        entry.get("state_frame_hex") for entry in altered
    ]


def test_wire_log_export_is_reproducible_and_json_round_trips(tmp_path):
    from interface.protocol import decode_state

    records, _ = rollout(RoverEnv(Config(max_ticks=3)))
    first = with_wire_frames(records)
    second = with_wire_frames(records)
    assert json.dumps(first, default=json_value) == json.dumps(
        second, default=json_value
    )
    path = tmp_path / "wire.jsonl"
    write_episode(path, first)
    decoded = [json.loads(line) for line in path.read_text().splitlines()]
    assert decoded[0]["wire_contract"]["provisional"]
    assert len([row for row in decoded if "state_frame_hex" in row]) == 4
    for row in decoded:
        if "state_frame_hex" in row:
            decode_state(bytes.fromhex(row["state_frame_hex"]))
    with pytest.raises(FileExistsError):
        write_episode(path, second)


def test_wire_counters_wrap_without_losing_observation_timing():
    from interface.protocol import UINT32_MAX

    observation, _ = RoverEnv().reset()
    observation["tick"] = UINT32_MAX + 3
    observation["time_s"] = (UINT32_MAX + 101) / 1_000_000
    packet = state_from_observation(observation)
    assert packet.sequence == 2
    assert packet.timestamp_us == 100


@pytest.mark.parametrize(
    "changes", [{"tick": -1}, {"tick": True}, {"time_s": float("nan")}, {"ego": [0, 0]}]
)
def test_wire_export_rejects_invalid_observation(changes):
    observation, _ = RoverEnv().reset()
    observation.update(changes)
    with pytest.raises(ValueError):
        state_from_observation(observation)


def test_wire_cli_exports_real_frames(tmp_path, monkeypatch, capsys):
    from sim.rover import main

    config = tmp_path / "config.json"
    config.write_text(json.dumps({"max_ticks": 3}))
    monkeypatch.setattr(
        "sys.argv",
        ["sim.rover", "--wire", "--output", str(tmp_path), "--config", str(config)],
    )
    main()
    summary = json.loads(capsys.readouterr().out)
    assert summary["ticks"] == 3 and summary["timeout"]
    rows = [json.loads(line) for line in Path(summary["path"]).read_text().splitlines()]
    assert rows[0]["wire_contract"]["protocol_version"] == 0
    assert len(bytes.fromhex(rows[0]["state_frame_hex"])) == 92
