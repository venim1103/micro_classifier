import json
import math
from copy import deepcopy

import numpy as np
import pytest

from sim.rover import Config, RoverEnv, json_value, make_scenario, tof_directions


def test_floor_rules_ignore_floor_without_claiming_calibrated_probabilities():
    from interface.protocol import QuestionId, Status, decode_decision, encode_decision
    from sim.rules import decide

    config = Config(noise_std=0, dropout=0, latency_ticks=0)
    observation, _ = RoverEnv(config).reset()
    decision = decide(observation, config=config)
    assert decision.status == Status.OK
    assert decision.catalogue_version == 1 and decision.model_version == 0
    assert [answer.question_id for answer in decision.answers] == list(QuestionId)[:3]
    assert [answer.selected for answer in decision.answers] == [0, 1, 3]
    assert len(encode_decision(decision)) == 100
    assert decode_decision(encode_decision(decision)) == decision


@pytest.fixture
def motion_rule_observation():
    config = Config(noise_std=0, dropout=0, latency_ticks=2)
    observation, _ = RoverEnv(Config(noise_std=0, dropout=0, latency_ticks=0)).reset()
    observation.update(tick=3, time_s=0.15, tof_sample_tick=0, tof_age_s=0.15)
    observation["ego"] = np.array([0.6, 0, 4, 0], dtype=np.float32)
    observation["goal_body_m"] = observation["ego"][2:].copy()
    observation["history_valid"][-4:] = True
    observation["history_ego"][-4:] = observation["ego"]
    observation["tof_valid"][3, 3] = True
    observation["tof_m"][3, 3] = 0.53
    return config, observation


def test_motion_registered_rules_shift_old_hits_before_stopping_check(
    motion_rule_observation,
):
    from sim.rules import RuleSettings, decide

    config, observation = motion_rule_observation
    original = decide(observation, config=config)
    registered = decide(
        observation, config=config, settings=RuleSettings(register_motion=True)
    )
    assert original.status == registered.status == 0
    assert original.answers[0].selected == 0
    assert registered.answers[0].selected == 1
    assert registered.answers[2].selected == 0


@pytest.mark.parametrize("turn", [0.0, -0.1, 0.1])
def test_motion_registered_rules_match_independent_interval_composition(
    motion_rule_observation, turn
):
    from sim.rules import _registered_columns

    config, observation = motion_rule_observation
    observation["ego"][1] = turn
    observation["history_ego"][-4:] = observation["ego"]
    ranges = observation["tof_m"]
    rays = tof_directions(0, config)
    supported = observation["tof_valid"] & (ranges > 0) & (ranges < config.max_range)
    obstacles = supported & (config.tof_mount_height + ranges * rays[..., 2] > 0.03)
    columns = _registered_columns(observation, config, rays, supported, obstacles)
    angle = float(observation["ego"][1]) * 3 * config.dt
    speed = float(observation["ego"][0])
    translation = (
        np.array([speed * 3 * config.dt, 0])
        if not angle
        else speed
        / float(observation["ego"][1])
        * np.array([math.sin(angle), 1 - math.cos(angle)])
    )
    hit = float(ranges[3, 3]) * rays[3, 3, :2] - translation
    expected_distance = math.hypot(*hit)
    expected_bearing = math.atan2(hit[1], hit[0]) - angle
    column = round(
        (config.field_of_view / 2 - expected_bearing) * 7 / config.field_of_view
    )
    assert columns[column] == pytest.approx(expected_distance, abs=1e-12)
    assert np.count_nonzero(columns < config.max_range) == 1


@pytest.mark.parametrize(
    "defect",
    [
        "missing_history",
        "shape",
        "dtype",
        "mask_dtype",
        "gap",
        "current_mismatch",
        "nan",
        "speed",
        "negative_speed",
        "turn",
        "short_window",
        "clock",
        "delayed_config",
        "delayed_metadata",
    ],
)
def test_motion_registered_rules_reject_unsupported_motion(
    motion_rule_observation, defect
):
    from dataclasses import replace

    from interface.protocol import Status
    from sim.rules import RuleSettings, decide

    config, observation = motion_rule_observation
    if defect == "missing_history":
        del observation["history_ego"]
    elif defect == "shape":
        observation["history_ego"] = np.zeros((8, 3))
    elif defect == "dtype":
        observation["history_ego"] = observation["history_ego"].astype(str)
    elif defect == "mask_dtype":
        observation["history_valid"] = observation["history_valid"].astype(int)
    elif defect == "gap":
        observation["history_valid"][-2] = False
    elif defect == "current_mismatch":
        observation["history_ego"][-1, 0] = 0
    elif defect in ("nan", "speed", "negative_speed", "turn"):
        value = {"nan": float("nan"), "speed": 2, "negative_speed": -1, "turn": 2}[
            defect
        ]
        observation["history_ego"][-2, int(defect == "turn")] = value
    elif defect == "short_window":
        config = replace(config, history_ticks=2)
    elif defect == "clock":
        observation["time_s"] = 0.16
    elif defect == "delayed_config":
        config = replace(config, odometry_latency_ticks=1)
    else:
        observation.update(ego_sample_tick=2, ego_age_s=0.05)
    decision = decide(
        observation, config=config, settings=RuleSettings(register_motion=True)
    )
    assert decision.status == Status.REJECT_OUT_OF_DOMAIN and not decision.answers


def test_motion_registered_rules_reject_turns_without_current_column_support(
    motion_rule_observation,
):
    from interface.protocol import Status
    from sim.rules import RuleSettings, decide, wire_step

    config, observation = motion_rule_observation
    observation["ego"][:2] = [0, 1.5]
    observation["history_ego"][-4:] = observation["ego"]
    settings = RuleSettings(register_motion=True)
    assert decide(observation, config=config).status == Status.OK
    assert (
        decide(observation, config=config, settings=settings).status
        == Status.REJECT_OUT_OF_DOMAIN
    )
    action, *_ = wire_step(observation, config=config, settings=settings)
    np.testing.assert_array_equal(action, [0, 0])


def test_motion_registered_rules_are_detached_and_ignore_privileged_fields(
    motion_rule_observation,
):
    from sim.rules import RuleSettings, decide

    config, observation = motion_rule_observation
    before = json.dumps(observation, default=json_value, sort_keys=True)
    settings = RuleSettings(register_motion=True)
    expected = decide(observation, config=config, settings=settings)
    assert json.dumps(observation, default=json_value, sort_keys=True) == before
    observation.update(
        ground_truth={"position_m": [99, 99]},
        action=[99, 99],
        labels={"path_blocked": False},
    )
    assert decide(observation, config=config, settings=settings) == expected


@pytest.mark.parametrize("value", [None, 0, 1, "true", np.bool_(True)])
def test_motion_registered_rules_require_an_explicit_boolean(value):
    from sim.rules import RuleSettings

    with pytest.raises(ValueError):
        RuleSettings(register_motion=value)


def test_motion_registered_rules_zero_age_preserves_original_decision():
    from sim.rules import RuleSettings, decide

    config = Config(noise_std=0, dropout=0, latency_ticks=0)
    observation, _ = RoverEnv(config).reset()
    before = json.dumps(observation, default=json_value, sort_keys=True)
    assert decide(
        observation, config=config, settings=RuleSettings(register_motion=True)
    ) == decide(observation, config=config)
    assert json.dumps(observation, default=json_value, sort_keys=True) == before


@pytest.mark.parametrize(
    "defect,status",
    [
        ("missing", 2),
        ("stale", 2),
        ("column", 3),
        ("zero", 3),
        ("masked_nonzero", 3),
        ("below_floor", 3),
        ("legacy", 3),
        ("bad_age", 3),
    ],
)
def test_floor_rules_reject_unsupported_evidence(defect, status):
    from dataclasses import replace

    from sim.rules import decide

    config = Config(noise_std=0, dropout=0, latency_ticks=0)
    observation, _ = RoverEnv(config).reset()
    if defect == "missing":
        observation["tof_sample_tick"] = None
        observation["tof_valid"][:] = False
        observation["tof_m"][:] = 0
    elif defect == "stale":
        observation.update(tick=2, time_s=0.1, tof_age_s=0.1)
    elif defect == "column":
        observation["tof_valid"][:, 3] = False
        observation["tof_m"][:, 3] = 0
    elif defect == "zero":
        observation["tof_m"][:] = 0
    elif defect == "masked_nonzero":
        observation["tof_m"][0, 0] = 1
    elif defect == "below_floor":
        observation["tof_m"][-1, 0] = 1
    elif defect == "legacy":
        config = replace(config, tof_mount_height=None)
    else:
        observation["tof_age_s"] = float("nan")
    packet = decide(observation, config=config)
    assert packet.status == status and not packet.answers


def test_floor_rules_obstacle_momentum_and_privileged_fields_are_independent():
    from sim.rules import decide

    config = Config(noise_std=0, dropout=0, latency_ticks=0)
    observation, _ = RoverEnv(config).reset()
    observation["ego"][0] = 0.6
    observation["tof_valid"][3, 3] = True
    observation["tof_m"][3, 3] = 0.35
    first = decide(observation, config=config)
    assert [answer.selected for answer in first.answers][::2] == [1, 0]
    observation.update(
        ground_truth={"position_m": [99, 99]},
        action=[99, 99],
        labels={"path_blocked": False},
    )
    assert decide(observation, config=config) == first


@pytest.mark.parametrize(
    "defect", ["absent", "crc", "sequence", "timestamp", "rejected"]
)
def test_floor_rules_host_brakes_on_missing_or_invalid_decisions(defect):
    from dataclasses import replace

    from interface.protocol import Status, decode_decision, encode_decision
    from sim.rules import host_action, wire_step

    config = Config(noise_std=0, dropout=0, latency_ticks=0)
    observation, _ = RoverEnv(config).reset()
    action, state_frame, frame = wire_step(observation, config=config)
    assert action[0] > 0
    packet = decode_decision(frame)
    if defect == "absent":
        frame = None
    elif defect == "crc":
        frame = frame[:-1] + bytes([frame[-1] ^ 1])
    elif defect == "sequence":
        frame = encode_decision(replace(packet, sequence=1))
    elif defect == "timestamp":
        frame = encode_decision(replace(packet, timestamp_us=1))
    else:
        frame = encode_decision(
            replace(packet, status=Status.REJECT_STALE_INPUT, answers=())
        )
    np.testing.assert_array_equal(
        host_action(state_frame, frame, config=config), [0, 0]
    )


@pytest.fixture(scope="module")
def c1_normal_command_ledger(request):
    counts = {"mapper": 0, "state_decode": 0, "decision_decode": 0, "forbidden": 0}
    yield counts
    assert all(
        counts[key] <= 32 for key in ("mapper", "state_decode", "decision_decode")
    )
    assert counts["forbidden"] == 0
    capture = request.config.pluginmanager.getplugin("capturemanager")
    if capture is None:
        print("C1 normal-command ledger:", json.dumps(counts, sort_keys=True))
    else:
        with capture.global_and_fixture_disabled():
            print("C1 normal-command ledger:", json.dumps(counts, sort_keys=True))


@pytest.mark.parametrize("case", range(24))
def test_synthetic_c1_normal_command_maps_complete_wire_selections(
    c1_normal_command_ledger, monkeypatch, case
):
    from dataclasses import replace

    from interface.protocol import (
        QUESTIONS,
        RULES_QUESTIONS,
        Answer,
        Decision,
        State,
        Status,
        encode_decision,
        encode_state,
    )
    from sim import rules

    ledger = c1_normal_command_ledger
    sector, tier = (case // 3, case % 3 + 1) if case < 9 else (0, 3)
    selected = (int(case == 9), 3 if case == 10 else sector, 0 if case == 11 else tier)
    answers = tuple(
        Answer(
            question,
            tuple(0.25 for _ in options)
            if case == 4 and len(options) == 4
            else tuple(float(index == choice) for index in range(len(options))),
            choice,
        )
        for (question, (_, options)), choice in zip(
            RULES_QUESTIONS.items(), selected, strict=True
        )
    )
    state = State(
        sequence=22,
        timestamp_us=1100000,
        goal_m=(0.01, 0.02, 0.0) if case == 4 else (3.0, 1.0, 0.0),
    )
    decision = Decision(
        sequence=22, timestamp_us=1100000, status=Status.OK, answers=answers
    )
    if case == 13:
        decision = replace(
            decision, status=Status.REJECT_OUT_OF_DOMAIN, answers=answers[:1]
        )
    elif case == 14:
        legacy_answers = tuple(
            Answer(
                question, tuple(float(index == 0) for index in range(len(options))), 0
            )
            for question, (_, options) in QUESTIONS.items()
        )
        decision = replace(
            decision, catalogue_version=0, model_version=1, answers=legacy_answers
        )
    elif case == 16:
        decision = replace(decision, sequence=23)
    elif case == 17:
        decision = replace(decision, timestamp_us=1100001)
    elif case == 19:
        state = replace(state, ages_us=(160000, *state.ages_us[1:]))
    elif case == 20:
        state = replace(
            state,
            validity=3,
            goal_m=(0.0, 0.0, 0.0),
            ages_us=(0, 0, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF),
        )
    elif case == 21:
        state = replace(state, validity=23, faults=1, ages_us=(0, 0, 0, 0xFFFFFFFF, 0))
    state_frame, decision_frame = encode_state(state), encode_decision(decision)
    if case == 12:
        decision_frame = None
    elif case == 15:
        decision_frame = decision_frame[:-1] + bytes([decision_frame[-1] ^ 1])
    elif case == 22:
        state_frame = bytearray(state_frame)
    settings = {
        "reference_tick": 23 if case == 18 else 22,
        "synthetic_test_only": case != 23,
    }
    saved_state, saved_decision, saved_settings = (
        deepcopy(state_frame),
        deepcopy(decision_frame),
        deepcopy(settings),
    )
    for key, name in (
        ("state_decode", "decode_state"),
        ("decision_decode", "decode_decision"),
    ):
        original = getattr(rules, name)

        def counted(*args, _key=key, _original=original, **kwargs):
            ledger[_key] += 1
            assert ledger[_key] <= 32
            return _original(*args, **kwargs)

        monkeypatch.setattr(rules, name, counted)

    def forbidden(*args, **kwargs):
        ledger["forbidden"] += 1
        raise AssertionError(
            "normal mapper must not choose heuristic answers, steer by goals or actuate"
        )

    for name in (
        "host_action",
        "wire_step",
        "decide",
        "_diagnostic_episode",
        "run_diagnostics",
        "write_episode",
    ):
        monkeypatch.setattr(rules, name, forbidden)
    monkeypatch.setattr(RoverEnv, "reset", forbidden)
    monkeypatch.setattr(RoverEnv, "step", forbidden)
    monkeypatch.setattr(rules.math, "atan2", forbidden)
    monkeypatch.setattr(rules.math, "hypot", forbidden)

    def check(**changes):
        ledger["mapper"] += 1
        assert ledger["mapper"] <= 32
        return rules._map_synthetic_c1_normal_command(
            state_frame, decision_frame, **{**settings, **changes}
        )

    if case == 23:
        with pytest.raises(ValueError, match="synthetic_test_only"):
            check()
        return
    before = dict(ledger)
    result = check()
    mapped = case < 9
    assert result["fixture_command_mapped"] is mapped
    assert ledger["state_decode"] - before["state_decode"] == int(case not in (12, 22))
    assert ledger["decision_decode"] - before["decision_decode"] == int(
        case not in (12, 22)
    )
    for flag in (
        "training_approved",
        "real_input_qualified",
        "free_space_qualified",
        "numerically_certified",
        "source_qualified",
        "native_execution_qualified",
        "command_admission_qualified",
    ):
        assert result[flag] is False
    if mapped:
        assert result["status"] == "mapped_conditional_normal_fixture"
        assert result["requested_command"] == {
            "target_speed_m_s": Config().max_speed * tier / 3,
            "turn_rate_rad_s": (1.5, 0.0, -1.5)[sector],
        }
        assert (
            result["state_frame_hex"] == state_frame.hex()
            and result["decision_frame_hex"] == decision_frame.hex()
        )
        if case == 4:
            assert result["requested_command"]["turn_rate_rad_s"] == 0.0
            assert decision.answers[1].selected != max(
                range(4), key=decision.answers[1].probabilities.__getitem__
            )
            assert decision.answers[2].confidence == 0.0
        if case == 0:
            saved = deepcopy(result)
            result["requested_command"]["target_speed_m_s"] = 10.0
            result["work"]["state_decode_entries"] = 100
            assert check() == saved
    else:
        assert result["status"] == "fallback"
        assert result["requested_command"] == {
            "target_speed_m_s": 0.0,
            "turn_rate_rad_s": 0.0,
        }
        assert "state_frame_hex" not in result and "decision_frame_hex" not in result
        assert (
            result["reason"]
            == {
                9: "normal_selection_requests_braking",
                10: "normal_selection_requests_braking",
                11: "normal_selection_requests_braking",
                12: "unsupported_normal_frames",
                13: "complete_active_ok_missing",
                14: "complete_active_ok_missing",
                15: "invalid_normal_frames",
                16: "normal_decision_binding_mismatch",
                17: "normal_decision_binding_mismatch",
                18: "current_state_binding_mismatch",
                19: "stale_host_groups",
                20: "unsupported_host_groups",
                21: "unsupported_host_task_or_faults",
                22: "unsupported_normal_frames",
            }[case]
        )
    assert (
        state_frame == saved_state
        and decision_frame == saved_decision
        and settings == saved_settings
    )


@pytest.mark.parametrize(
    "settings",
    [
        {"floor_band_m": -1},
        {"floor_band_m": None},
        {"max_age_s": True},
        {"max_age_s": float("nan")},
        {"floor_band_m": 10**400},
    ],
)
def test_floor_rule_settings_reject_invalid_values(settings):
    from sim.rules import RuleSettings

    with pytest.raises(ValueError):
        RuleSettings(**settings)


def test_floor_rules_diagnostics_are_bounded_private_and_exclusive(tmp_path):
    from interface.protocol import decode_decision, decode_state
    from sim.rules import run_diagnostics

    output, report = tmp_path / "episodes", tmp_path / "report.json"
    result = run_diagnostics(output, report, config=Config(max_ticks=2))
    assert result["totals"]["episodes"] == 8
    assert result["totals"]["ticks"] == 16
    assert not result["training_approved"] and not result["task_labels"]
    assert not result["rule_quality_qualified"] and not result["calibrated"]
    for path in output.glob("*.jsonl"):
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        assert rows[0]["policy"] == "observation_only_wire_rules"
        for row in rows[1:-1]:
            state = decode_state(bytes.fromhex(row["state_frame_hex"]))
            decision = decode_decision(bytes.fromhex(row["decision_frame_hex"]))
            assert state.sequence == decision.sequence
            assert "ground_truth" not in row["observation"]
            assert "reference_comparisons" not in row
    with pytest.raises(ValueError, match="fresh"):
        run_diagnostics(output, report)


@pytest.mark.parametrize("direction", ["equal", "report_parent", "output_parent"])
def test_floor_rules_diagnostic_paths_reject_before_collection(
    tmp_path, monkeypatch, direction
):
    from sim import rules

    def unexpected(*args):
        raise AssertionError("must reject before collection")

    monkeypatch.setattr(rules, "_diagnostic_episode", unexpected)
    output, report = tmp_path / "output", tmp_path / "output"
    if direction == "report_parent":
        output = report / "nested"
    elif direction == "output_parent":
        report = output / "nested.json"
    with pytest.raises(ValueError, match="nonoverlapping"):
        rules.run_diagnostics(output, report)
    assert not (tmp_path / "output").exists()


@pytest.mark.parametrize("column", [0, 1, 6, 7])
def test_swept_rules_detect_outer_column_shoulder_obstacles(column):
    from sim.rules import decide

    config = Config(noise_std=0, dropout=0, latency_ticks=0)
    observation, _ = RoverEnv(config).reset()
    observation["ego"][0] = 0.6
    # Outer column hit at 0.35 m has |y| <= 0.14 m < radius 0.18 m -> inside swept body.
    observation["tof_valid"][3, column] = True
    observation["tof_m"][3, column] = 0.35
    decision = decide(observation, config=config)
    assert decision.status == 0
    assert decision.answers[0].selected == 1
    assert decision.answers[2].selected == 0


def test_swept_rules_account_for_current_turn_during_reaction_phase():
    from sim.rules import RuleSettings, decide

    config = Config(noise_std=0, dropout=0, latency_ticks=4)
    observation, _ = RoverEnv(Config(noise_std=0, dropout=0, latency_ticks=0)).reset()
    observation.update(tick=4, time_s=0.20, tof_sample_tick=0, tof_age_s=0.20)
    observation["ego"] = np.array([0.6, 1.5, 4.0, 0.0], dtype=np.float32)
    observation["goal_body_m"] = observation["ego"][2:].copy()
    # Obstacle in left column (col 0, +22.5 deg) at 0.50 m -> (0.462, +0.191):
    # clear when driving straight (min dist 0.232 m > 0.18 m), but swept into
    # (min dist 0.177 m < 0.18 m) when turning left at +1.5 rad/s during reaction.
    observation["tof_valid"][3, 0] = True
    observation["tof_m"][3, 0] = 0.50
    turning = decide(observation, config=config, settings=RuleSettings(max_age_s=0.25))
    observation["ego"][1] = 0.0
    straight = decide(observation, config=config, settings=RuleSettings(max_age_s=0.25))
    assert straight.status == turning.status == 0
    assert straight.answers[0].selected == 0
    assert turning.answers[0].selected == 1


def test_host_action_holds_straight_when_centre_clear_and_side_blocked():
    from interface.protocol import (
        RULES_QUESTIONS,
        Answer,
        Decision,
        State,
        Status,
        encode_decision,
        encode_state,
    )
    from sim.rules import host_action

    config = Config()
    # Goal is 35 degrees to the right (outside fov/6), but module chose centre (1) -> right blocked.
    state = State(
        sequence=10,
        timestamp_us=500000,
        goal_m=(3.0 * math.cos(-0.6), 3.0 * math.sin(-0.6), 0.0),
    )
    answers = tuple(
        Answer(
            question,
            tuple(float(index == choice) for index in range(len(options))),
            choice,
        )
        for (question, (_, options)), choice in zip(
            RULES_QUESTIONS.items(), (0, 1, 3), strict=True
        )
    )
    decision = Decision(
        sequence=10, timestamp_us=500000, status=Status.OK, answers=answers
    )
    action = host_action(encode_state(state), encode_decision(decision), config=config)
    assert action[0] == pytest.approx(config.max_speed)
    assert action[1] == 0.0


def test_historical_blindspot_points_retain_rotated_obstacle_outside_fov():
    from sim.rules import RuleSettings, _historical_blindspot_points

    config = Config(noise_std=0, dropout=0, latency_ticks=0)
    env = RoverEnv(config, make_scenario("obstacle", seed=20261020))
    obs, _ = env.reset(seed=20261020)
    for _ in range(30):
        obs, *_ = env.step((0.4, 0.0))
    for _ in range(6):
        obs, *_ = env.step((0.0, -config.max_turn_rate))
    rays = tof_directions(0, config)
    blind = _historical_blindspot_points(obs, config, rays, RuleSettings())
    assert blind.ndim == 2 and blind.shape[1] == 2
    assert len(blind) > 0
    bearings = np.arctan2(blind[:, 1], blind[:, 0])
    assert (np.abs(bearings) > config.field_of_view / 2 - 1e-6).all()


@pytest.mark.parametrize("scene", ["clear", "obstacle", "corridor", "slalom"])
@pytest.mark.parametrize("seed", [20261020, 20261021, 20261022])
def test_closed_loop_rules_complete_all_scenarios_without_collision(scene, seed):
    from sim.rules import RuleSettings, _diagnostic_episode

    _, summary = _diagnostic_episode(scene, seed, Config(), RuleSettings())
    assert summary["collision"] is False, f"{scene} seed={seed}: {summary}"
    assert summary["timeout"] is False, f"{scene} seed={seed}: {summary}"
    assert summary["success"] is True, f"{scene} seed={seed}: {summary}"
    max_false_clear = 3 if scene == "slalom" else 0
    assert summary["heuristic_false_clear_vs_reference"] <= max_false_clear, (
        f"{scene} seed={seed}: false_clear={summary['heuristic_false_clear_vs_reference']}"
    )


@pytest.mark.parametrize(
    "case,expected",
    [
        ("catalogue_mismatch", (0.0, 0.0)),
        ("stale_host_age", (0.0, 0.0)),
        ("missing_validity_bit", (0.0, 0.0)),
        ("sector_none", (0.0, 0.0)),
        ("tier_zero_pivots", (0.0, 1.5)),
        ("side_sector_speed_cap", (0.4, -1.5)),
    ],
)
def test_host_action_enforces_wire_safety_invariants(case, expected):
    from interface.protocol import (
        QUESTIONS,
        RULES_QUESTIONS,
        Answer,
        Decision,
        State,
        Status,
        encode_decision,
        encode_state,
    )
    from sim.rules import host_action

    config = Config()
    state = State(sequence=5, timestamp_us=250000, goal_m=(3.0, 0.0, 0.0))
    choices = (0, 1, 3)
    catalogue_version = 1
    model_version = 0
    question_map = RULES_QUESTIONS
    if case == "catalogue_mismatch":
        catalogue_version = 0
        model_version = 1
        question_map = QUESTIONS
        choices = (0, 1, 3, 1)
    elif case == "stale_host_age":
        state = State(
            sequence=5,
            timestamp_us=250000,
            ages_us=(200000, 0, 0, 0xFFFFFFFF, 0xFFFFFFFF),
            goal_m=(3.0, 0.0, 0.0),
        )
    elif case == "missing_validity_bit":
        state = State(
            sequence=5,
            timestamp_us=250000,
            validity=3,
            ages_us=(0, 0, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF),
            goal_m=(0.0, 0.0, 0.0),
        )
    elif case == "sector_none":
        choices = (0, 3, 3)
    elif case == "tier_zero_pivots":
        choices = (0, 0, 0)
    elif case == "side_sector_speed_cap":
        choices = (0, 2, 3)

    answers = tuple(
        Answer(
            question,
            tuple(float(index == choice) for index in range(len(options))),
            choice,
        )
        for (question, (_, options)), choice in zip(
            question_map.items(), choices, strict=True
        )
    )
    decision = Decision(
        sequence=5,
        timestamp_us=250000,
        status=Status.OK,
        model_version=model_version,
        catalogue_version=catalogue_version,
        answers=answers,
    )
    action = host_action(encode_state(state), encode_decision(decision), config=config)
    assert action[0] == pytest.approx(expected[0])
    assert action[1] == pytest.approx(expected[1])


def test_decide_ignores_back_wall_behind_close_goal():
    from sim.rules import decide

    config = Config(noise_std=0, dropout=0, latency_ticks=0)
    observation, _ = RoverEnv(config).reset()
    # Goal is 0.55 m straight ahead; wall is at 1.15 m (behind goal, inside 0.95+0.38 m lookahead).
    observation["ego"] = np.array([0.4, 0.0, 0.55, 0.0], dtype=np.float32)
    observation["goal_body_m"] = observation["ego"][2:].copy()
    observation["tof_valid"][:4, :] = True
    observation["tof_m"][:4, :] = 1.15
    decision = decide(observation, config=config)
    assert decision.status == 0
    assert decision.answers[0].selected == 0
    assert decision.answers[1].selected == 1
    assert decision.answers[2].selected >= 1


def test_blindspot_obstacle_prevents_turn_back_into_flank():
    from sim.rules import decide

    config = Config(noise_std=0, dropout=0, latency_ticks=0)
    env = RoverEnv(config, make_scenario("obstacle", seed=20261020))
    obs, _ = env.reset(seed=20261020)
    # Approach obstacle and pivot left so obstacle exits the right (-22.5 deg) FOV edge.
    for _ in range(30):
        obs, *_ = env.step((0.4, 0.0))
    for _ in range(6):
        obs, *_ = env.step((0.0, config.max_turn_rate))
    # Goal now lies to the right behind the obstacle flank; blind-spot fusion must block turning right.
    decision = decide(obs, config=config)
    assert decision.status == 0
    assert decision.answers[1].selected != 2


@pytest.mark.parametrize("scene", ["clear", "obstacle", "corridor", "slalom"])
def test_register_motion_closed_loop_fails_closed_without_collision(scene):
    from sim.rules import RuleSettings, _diagnostic_episode

    # Under non-zero latency, forward motion shifts edge columns past +-fov/2 so
    # strict 8-column support fails closed to REJECT_OUT_OF_DOMAIN with 0 collisions.
    _, delayed = _diagnostic_episode(
        scene, 20261020, Config(), RuleSettings(register_motion=True)
    )
    assert delayed["collision"] is False, f"{scene}: {delayed}"
    assert delayed["heuristic_false_clear_vs_reference"] == 0
    assert delayed["statuses"]["REJECT_OUT_OF_DOMAIN"] > 0

    # At zero latency, register_motion completes every scene with 0 collisions/timeouts.
    _, synced = _diagnostic_episode(
        scene, 20261020, Config(latency_ticks=0), RuleSettings(register_motion=True)
    )
    assert synced["collision"] is False, f"{scene} (lat=0): {synced}"
    assert synced["timeout"] is False, f"{scene} (lat=0): {synced}"
    assert synced["success"] is True, f"{scene} (lat=0): {synced}"


def test_elevated_noise_floor_band_tolerates_floor_jitter_and_rejects_cliff():
    from sim.rules import decide

    config = Config(noise_std=0.06, dropout=0, latency_ticks=0)
    obs, _ = RoverEnv(Config(noise_std=0, dropout=0, latency_ticks=0)).reset()
    # Perturb bottom-row floor cells by +/-0.16 m (~2.7 sigma): height shifts by +/-0.061 m
    # (exceeding fixed 0.03 m, within 4.5 * 0.06 * |r_z| ~= 0.103 m).
    obs["tof_m"][7, 3] += 0.16
    obs["tof_m"][7, 4] -= 0.16
    decision = decide(obs, config=config)
    assert decision.status == 0
    assert decision.answers[0].selected == 0
    assert decision.answers[1].selected == 1

    # True cliff (1.0 m range on row 7 -> height ~= -0.233 m) still rejects OOD.
    obs["tof_m"][7, 0] = 1.0
    rejected = decide(obs, config=config)
    assert rejected.status == 3 and not rejected.answers


def test_delayed_odometry_retains_blindspot_flank_protection():
    from sim.rules import decide

    config = Config(
        noise_std=0, dropout=0, latency_ticks=2, odometry_latency_ticks=2
    )
    env = RoverEnv(config, make_scenario("obstacle", seed=20261020))
    obs, _ = env.reset(seed=20261020)
    for _ in range(32):
        obs, *_ = env.step((0.4, 0.0))
    for _ in range(6):
        obs, *_ = env.step((0.0, config.max_turn_rate))
    decision = decide(obs, config=config)
    assert decision.status == 0
    assert decision.answers[1].selected != 2
