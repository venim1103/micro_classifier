"""Host Python-vs-C parity tests for firmware/micro_classifier_rules.c."""

import ctypes
import math
from dataclasses import replace

import numpy as np
import pytest

from interface.native_verify import (
    CDecision,
    CHostAction,
    CRulesConfig,
    CRulesInput,
    CRulesMemory,
    CRulesSettings,
    build_native,
    native_frame,
)
from interface.protocol import (
    QUESTIONS,
    RULES_QUESTIONS,
    Answer,
    Decision,
    State,
    Status,
    decode_decision,
    encode_decision,
    encode_state,
)
from sim.rover import Config, RoverEnv, make_scenario, state_from_observation
from sim.rules import RuleMemory, RuleSettings, decide, host_action


@pytest.fixture(scope="module")
def native_rules(tmp_path_factory):
    codec, _ = build_native(tmp_path_factory.mktemp("rules_c_parity"), optimization="-O2")
    return codec


def _to_c_config(config):
    c_cfg = CRulesConfig()
    c_cfg.dt = config.dt
    c_cfg.radius = config.radius
    c_cfg.max_speed = config.max_speed
    c_cfg.acceleration = config.acceleration
    c_cfg.max_turn_rate = config.max_turn_rate
    c_cfg.field_of_view = config.field_of_view
    c_cfg.max_range = config.max_range
    c_cfg.noise_std = config.noise_std
    c_cfg.tof_mount_height = 0.0 if config.tof_mount_height is None else config.tof_mount_height
    c_cfg.tof_mount_pitch = config.tof_mount_pitch
    c_cfg.latency_ticks = config.latency_ticks
    c_cfg.odometry_latency_ticks = config.odometry_latency_ticks
    c_cfg.history_ticks = config.history_ticks
    c_cfg.has_tof_mount_height = 0 if config.tof_mount_height is None else 1
    return c_cfg


def _to_c_settings(settings):
    c_set = CRulesSettings()
    c_set.floor_band_m = settings.floor_band_m
    c_set.max_age_s = 0.0 if settings.max_age_s is None else settings.max_age_s
    c_set.has_max_age_s = 0 if settings.max_age_s is None else 1
    c_set.register_motion = 1 if settings.register_motion else 0
    return c_set


def _to_c_input(observation):
    c_in = CRulesInput()
    c_in.tick = int(observation["tick"])
    c_in.time_s = float(observation["time_s"])
    sample_tick = observation["tof_sample_tick"]
    c_in.has_tof_sample_tick = 0 if sample_tick is None else 1
    c_in.tof_sample_tick = 0 if sample_tick is None else int(sample_tick)
    c_in.tof_age_s = float(observation["tof_age_s"])
    c_in.ego_sample_tick = int(observation.get("ego_sample_tick", observation["tick"]))
    c_in.ego_age_s = float(observation.get("ego_age_s", 0.0))

    ego = np.asarray(observation["ego"], dtype=np.float32)
    for k in range(4):
        c_in.ego[k] = float(ego[k])
    goal = np.asarray(observation["goal_body_m"], dtype=np.float32)
    for k in range(2):
        c_in.goal_body_m[k] = float(goal[k])

    tof_m = np.asarray(observation["tof_m"], dtype=np.float32).reshape(64)
    tof_v = np.asarray(observation["tof_valid"], dtype=np.uint8).reshape(64)
    for cell in range(64):
        c_in.tof_m[cell] = float(tof_m[cell])
        c_in.tof_valid[cell] = int(tof_v[cell])

    if all(
        key in observation
        for key in ("history_ego", "history_tof_m", "history_tof_valid", "history_valid")
    ):
        h_ego = np.asarray(observation["history_ego"], dtype=np.float32)
        h_tof = np.asarray(observation["history_tof_m"], dtype=np.float32)
        h_tof_v = np.asarray(observation["history_tof_valid"], dtype=np.uint8)
        h_valid = np.asarray(observation["history_valid"], dtype=np.uint8)
        count = len(h_valid)
        c_in.has_history = 1
        c_in.history_count = count
        for slot in range(min(count, 8)):
            c_in.history_valid[slot] = int(h_valid[slot])
            for k in range(4):
                c_in.history_ego[slot][k] = float(h_ego[slot, k])
            flat_m = h_tof[slot].reshape(64)
            flat_v = h_tof_v[slot].reshape(64)
            for cell in range(64):
                c_in.history_tof_m[slot][cell] = float(flat_m[cell])
                c_in.history_tof_valid[slot][cell] = int(flat_v[cell])
    return c_in


def _c_decide_frame(codec, observation, config, settings):
    c_in = _to_c_input(observation)
    c_cfg = _to_c_config(config)
    c_set = _to_c_settings(settings)
    c_dec = CDecision()
    rc = codec.mc_v0_rules_decide(
        ctypes.byref(c_in),
        ctypes.byref(c_cfg),
        ctypes.byref(c_set),
        ctypes.byref(c_dec),
    )
    assert rc == 0
    return native_frame(codec, c_dec)


def _c_host_action(codec, state_frame, decision_frame, config, settings):
    c_cfg = _to_c_config(config)
    c_set = _to_c_settings(settings)
    c_act = CHostAction()
    if state_frame is None:
        s_buf = None
        s_len = 0
    else:
        s_buf = (ctypes.c_uint8 * max(1, len(state_frame)))(*state_frame)
        s_len = len(state_frame)
    if decision_frame is None:
        d_buf = None
        d_len = 0
    else:
        d_buf = (ctypes.c_uint8 * max(1, len(decision_frame)))(*decision_frame)
        d_len = len(decision_frame)
    rc = codec.mc_v0_rules_host_action(
        s_buf,
        s_len,
        d_buf,
        d_len,
        ctypes.byref(c_cfg),
        ctypes.byref(c_set),
        ctypes.byref(c_act),
    )
    assert rc == 0
    return np.array([c_act.speed_m_s, c_act.turn_rate_rad_s]), int(c_act.admitted)


def test_c_rules_defaults_match_python(native_rules):
    c_cfg = CRulesConfig()
    c_set = CRulesSettings()
    native_rules.mc_v0_rules_config_default(ctypes.byref(c_cfg))
    native_rules.mc_v0_rules_settings_default(ctypes.byref(c_set))
    py_cfg = Config()
    py_set = RuleSettings()
    assert c_cfg.dt == pytest.approx(py_cfg.dt)
    assert c_cfg.radius == pytest.approx(py_cfg.radius)
    assert c_cfg.max_speed == pytest.approx(py_cfg.max_speed)
    assert c_cfg.acceleration == pytest.approx(py_cfg.acceleration)
    assert c_cfg.max_turn_rate == pytest.approx(py_cfg.max_turn_rate)
    assert c_cfg.field_of_view == pytest.approx(py_cfg.field_of_view)
    assert c_cfg.max_range == pytest.approx(py_cfg.max_range)
    assert c_cfg.noise_std == pytest.approx(py_cfg.noise_std)
    assert c_cfg.tof_mount_height == pytest.approx(py_cfg.tof_mount_height)
    assert c_cfg.tof_mount_pitch == pytest.approx(py_cfg.tof_mount_pitch)
    assert c_cfg.latency_ticks == py_cfg.latency_ticks
    assert c_cfg.odometry_latency_ticks == py_cfg.odometry_latency_ticks
    assert c_cfg.history_ticks == py_cfg.history_ticks
    assert c_cfg.has_tof_mount_height == 1
    assert c_set.floor_band_m == pytest.approx(py_set.floor_band_m)
    assert c_set.has_max_age_s == 0
    assert c_set.register_motion == 0


@pytest.mark.parametrize(
    "defect",
    [
        "clear",
        "missing_sample",
        "stale",
        "missing_column",
        "zero_ranges",
        "masked_nonzero",
        "below_floor",
        "legacy_mount",
        "nan_age",
        "shoulder_col0",
        "shoulder_col7",
        "back_wall_behind_goal",
        "pitched_mount",
        "turning_reaction",
    ],
)
def test_c_rules_unit_edge_cases_match_python_bit_for_bit(native_rules, defect):
    config = Config(noise_std=0, dropout=0, latency_ticks=0)
    settings = RuleSettings()
    observation, _ = RoverEnv(config).reset()
    if defect == "missing_sample":
        observation["tof_sample_tick"] = None
        observation["tof_valid"][:] = False
        observation["tof_m"][:] = 0
    elif defect == "stale":
        observation.update(tick=2, time_s=0.1, tof_age_s=0.1, ego_sample_tick=2, ego_age_s=0.0)
    elif defect == "missing_column":
        observation["tof_valid"][:, 3] = False
        observation["tof_m"][:, 3] = 0
    elif defect == "zero_ranges":
        observation["tof_m"][:] = 0
    elif defect == "masked_nonzero":
        observation["tof_m"][0, 0] = 1.0
    elif defect == "below_floor":
        observation["tof_m"][-1, 0] = 1.0
    elif defect == "legacy_mount":
        config = replace(config, tof_mount_height=None)
    elif defect == "nan_age":
        observation["tof_age_s"] = float("nan")
    elif defect == "shoulder_col0":
        observation["ego"][0] = 0.6
        observation["tof_valid"][3, 0] = True
        observation["tof_m"][3, 0] = 0.35
    elif defect == "shoulder_col7":
        observation["ego"][0] = 0.6
        observation["tof_valid"][3, 7] = True
        observation["tof_m"][3, 7] = 0.35
    elif defect == "back_wall_behind_goal":
        observation["ego"] = np.array([0.4, 0.0, 0.55, 0.0], dtype=np.float32)
        observation["goal_body_m"] = observation["ego"][2:].copy()
        observation["tof_valid"][:4, :] = True
        observation["tof_m"][:4, :] = 1.15
    elif defect == "pitched_mount":
        config = Config(noise_std=0, dropout=0, latency_ticks=0, tof_mount_pitch=-0.05)
        observation, _ = RoverEnv(config).reset()
    elif defect == "turning_reaction":
        config = Config(noise_std=0, dropout=0, latency_ticks=4)
        settings = RuleSettings(max_age_s=0.25)
        observation.update(
            tick=4, time_s=0.20, tof_sample_tick=0, tof_age_s=0.20, ego_sample_tick=4, ego_age_s=0.0
        )
        observation["ego"] = np.array([0.6, 1.5, 4.0, 0.0], dtype=np.float32)
        observation["goal_body_m"] = observation["ego"][2:].copy()
        observation["tof_valid"][3, 0] = True
        observation["tof_m"][3, 0] = 0.50

    py_frame = encode_decision(decide(observation, config=config, settings=settings))
    c_frame = _c_decide_frame(native_rules, observation, config, settings)
    assert c_frame == py_frame


@pytest.mark.parametrize("scene", ["clear", "obstacle", "corridor", "slalom"])
@pytest.mark.parametrize("seed", [20261020, 20261021])
def test_c_rules_closed_loop_matches_python_wire_frame_every_tick(native_rules, scene, seed):
    config = Config()
    settings = RuleSettings()
    env = RoverEnv(config, make_scenario(scene, seed=seed))
    observation, _ = env.reset(seed=seed)
    done = False
    ticks = 0
    while not done:
        state_frame = encode_state(state_from_observation(observation))
        py_dec = decide(observation, config=config, settings=settings)
        py_frame = encode_decision(py_dec)
        c_frame = _c_decide_frame(native_rules, observation, config, settings)
        assert c_frame == py_frame, (
            f"{scene} seed={seed} tick={ticks}: "
            f"py={decode_decision(py_frame)} c={decode_decision(c_frame)}"
        )
        # Drive the simulator directly using C decide -> C encode -> C host_action!
        py_action = host_action(state_frame, py_frame, config=config, settings=settings)
        c_action, _ = _c_host_action(native_rules, state_frame, c_frame, config, settings)
        np.testing.assert_allclose(c_action, py_action, rtol=0.0, atol=1e-12)
        observation, _, terminated, truncated, info = env.step(c_action)
        done = terminated or truncated
        ticks += 1
    assert info["collision"] is False
    assert info["timeout"] is False
    assert info["success"] is True


@pytest.mark.parametrize("scene", ["clear", "obstacle", "corridor", "slalom"])
@pytest.mark.parametrize("latency_ticks", [0, 2])
def test_c_rules_register_motion_matches_python_every_tick(native_rules, scene, latency_ticks):
    config = Config(latency_ticks=latency_ticks)
    settings = RuleSettings(register_motion=True)
    env = RoverEnv(config, make_scenario(scene, seed=20261020))
    observation, _ = env.reset(seed=20261020)
    done = False
    ticks = 0
    while not done:
        state_frame = encode_state(state_from_observation(observation))
        py_frame = encode_decision(decide(observation, config=config, settings=settings))
        c_frame = _c_decide_frame(native_rules, observation, config, settings)
        assert c_frame == py_frame, f"{scene} lat={latency_ticks} tick={ticks}"
        py_action = host_action(state_frame, py_frame, config=config, settings=settings)
        c_action, _ = _c_host_action(native_rules, state_frame, c_frame, config, settings)
        np.testing.assert_allclose(c_action, py_action, rtol=0.0, atol=1e-12)
        observation, _, terminated, truncated, info = env.step(c_action)
        done = terminated or truncated
        ticks += 1
    assert info["collision"] is False
    if latency_ticks == 0:
        assert info["success"] is True


@pytest.mark.parametrize(
    "case,expect_admitted",
    [
        ("none_decision", 0),
        ("none_state", 0),
        ("corrupted_crc", 0),
        ("truncated_decision", 0),
        ("catalogue_mismatch", 0),
        ("sequence_mismatch", 0),
        ("timestamp_mismatch", 0),
        ("stale_host_age", 0),
        ("missing_validity_bit", 0),
        ("status_stale", 0),
        ("status_fault", 0),
        ("sector_none", 0),
        ("tier_zero_pivots", 1),
        ("blocked_pivots", 1),
        ("side_sector_left_cap", 1),
        ("side_sector_right_cap", 1),
        ("centre_proportional_turn", 1),
        ("centre_straight_hold", 1),
        ("goal_dist_caps_speed", 1),
    ],
)
def test_c_host_action_wire_safety_parity_with_python(native_rules, case, expect_admitted):
    config = Config()
    settings = RuleSettings()
    state = State(sequence=7, timestamp_us=350000, goal_m=(3.0, 0.0, 0.0))
    choices = (0, 1, 3)
    status = Status.OK
    catalogue_version = 1
    model_version = 0
    qmap = RULES_QUESTIONS
    dec_seq = 7
    dec_ts = 350000

    if case == "catalogue_mismatch":
        catalogue_version = 0
        model_version = 1
        qmap = QUESTIONS
        choices = (0, 1, 3, 1)
    elif case == "sequence_mismatch":
        dec_seq = 8
    elif case == "timestamp_mismatch":
        dec_ts = 350001
    elif case == "stale_host_age":
        state = State(
            sequence=7,
            timestamp_us=350000,
            ages_us=(0, 200000, 0, 0xFFFFFFFF, 0xFFFFFFFF),
            goal_m=(3.0, 0.0, 0.0),
        )
    elif case == "missing_validity_bit":
        state = State(
            sequence=7,
            timestamp_us=350000,
            validity=5,
            ages_us=(0, 0xFFFFFFFF, 0, 0xFFFFFFFF, 0xFFFFFFFF),
            goal_m=(3.0, 0.0, 0.0),
        )
    elif case == "status_stale":
        status = Status.REJECT_STALE_INPUT
    elif case == "status_fault":
        status = Status.FAULT
    elif case == "sector_none":
        choices = (0, 3, 3)
    elif case == "tier_zero_pivots":
        choices = (0, 0, 0)
    elif case == "blocked_pivots":
        choices = (1, 2, 3)
    elif case == "side_sector_left_cap":
        choices = (0, 0, 3)
    elif case == "side_sector_right_cap":
        choices = (0, 2, 3)
    elif case == "centre_proportional_turn":
        state = State(
            sequence=7,
            timestamp_us=350000,
            goal_m=(3.0 * math.cos(0.1), 3.0 * math.sin(0.1), 0.0),
        )
    elif case == "centre_straight_hold":
        state = State(
            sequence=7,
            timestamp_us=350000,
            goal_m=(3.0 * math.cos(-0.6), 3.0 * math.sin(-0.6), 0.0),
        )
    elif case == "goal_dist_caps_speed":
        state = State(sequence=7, timestamp_us=350000, goal_m=(0.15, 0.0, 0.0))

    state_frame = None if case == "none_state" else encode_state(state)
    if case == "none_decision":
        decision_frame = None
    else:
        answers = (
            ()
            if status != Status.OK
            else tuple(
                Answer(
                    question,
                    tuple(float(index == choice) for index in range(len(options))),
                    choice,
                )
                for (question, (_, options)), choice in zip(
                    qmap.items(), choices, strict=True
                )
            )
        )
        decision = Decision(
            sequence=dec_seq,
            timestamp_us=dec_ts,
            status=status,
            model_version=model_version,
            catalogue_version=catalogue_version,
            answers=answers,
        )
        decision_frame = encode_decision(decision)
        if case == "corrupted_crc":
            mut = bytearray(decision_frame)
            mut[-1] ^= 0x01
            decision_frame = bytes(mut)
        elif case == "truncated_decision":
            decision_frame = decision_frame[:-5]

    py_action = host_action(state_frame, decision_frame, config=config, settings=settings)
    c_action, admitted = _c_host_action(
        native_rules, state_frame, decision_frame, config, settings
    )
    assert admitted == expect_admitted
    np.testing.assert_allclose(c_action, py_action, rtol=0.0, atol=1e-12)


def test_c_host_action_rejects_invalid_arguments_without_mutating_output(native_rules):
    c_cfg = _to_c_config(Config())
    c_set = _to_c_settings(RuleSettings())
    sentinel = CHostAction(speed_m_s=1.25, turn_rate_rad_s=-0.75, admitted=1)

    bad_cfg = _to_c_config(Config())
    bad_cfg.max_speed = 0.0
    assert (
        native_rules.mc_v0_rules_host_action(
            None, 0, None, 0, ctypes.byref(bad_cfg), ctypes.byref(c_set), ctypes.byref(sentinel)
        )
        != 0
    )
    assert (sentinel.speed_m_s, sentinel.turn_rate_rad_s, sentinel.admitted) == (1.25, -0.75, 1)

    bad_set = _to_c_settings(RuleSettings())
    bad_set.floor_band_m = float("nan")
    assert (
        native_rules.mc_v0_rules_host_action(
            None, 0, None, 0, ctypes.byref(c_cfg), ctypes.byref(bad_set), ctypes.byref(sentinel)
        )
        != 0
    )
    assert (sentinel.speed_m_s, sentinel.turn_rate_rad_s, sentinel.admitted) == (1.25, -0.75, 1)

    assert (
        native_rules.mc_v0_rules_host_action(
            None, 0, None, 0, ctypes.byref(c_cfg), ctypes.byref(c_set), None
        )
        != 0
    )


def test_c_rules_rejects_invalid_arguments_without_mutating_output(native_rules):
    c_cfg = CRulesConfig()
    c_set = CRulesSettings()
    native_rules.mc_v0_rules_config_default(ctypes.byref(c_cfg))
    native_rules.mc_v0_rules_settings_default(ctypes.byref(c_set))
    c_in = CRulesInput()
    c_dec = CDecision()
    c_dec.sequence = 0xDEADBEEF

    assert (
        native_rules.mc_v0_rules_decide(None, ctypes.byref(c_cfg), ctypes.byref(c_set), ctypes.byref(c_dec))
        != 0
    )
    assert c_dec.sequence == 0xDEADBEEF

    bad_cfg = _to_c_config(Config())
    bad_cfg.acceleration = 0.0
    assert (
        native_rules.mc_v0_rules_decide(
            ctypes.byref(c_in), ctypes.byref(bad_cfg), ctypes.byref(c_set), ctypes.byref(c_dec)
        )
        != 0
    )
    assert c_dec.sequence == 0xDEADBEEF

    bad_set = _to_c_settings(RuleSettings())
    bad_set.register_motion = 2
    assert (
        native_rules.mc_v0_rules_decide(
            ctypes.byref(c_in), ctypes.byref(c_cfg), ctypes.byref(bad_set), ctypes.byref(c_dec)
        )
        != 0
    )
    assert c_dec.sequence == 0xDEADBEEF


@pytest.mark.parametrize("scene", ["clear", "obstacle", "corridor", "slalom"])
@pytest.mark.parametrize("seed", [20261020, 20261021])
def test_c_rules_flank_memory_closed_loop_matches_python_every_tick(
    native_rules, scene, seed
):
    config = Config()
    settings = RuleSettings()
    env = RoverEnv(config, make_scenario(scene, seed=seed))
    observation, _ = env.reset(seed=seed)

    py_mem = RuleMemory()
    c_mem = CRulesMemory()
    native_rules.mc_v0_rules_memory_reset(ctypes.byref(c_mem))

    done = False
    ticks = 0
    while not done:
        state_frame = encode_state(state_from_observation(observation))
        py_dec = decide(observation, config=config, settings=settings, memory=py_mem)
        py_frame = encode_decision(py_dec)

        c_in = _to_c_input(observation)
        c_cfg = _to_c_config(config)
        c_set = _to_c_settings(settings)
        c_dec = CDecision()
        rc = native_rules.mc_v0_rules_decide_with_memory(
            ctypes.byref(c_in),
            ctypes.byref(c_cfg),
            ctypes.byref(c_set),
            ctypes.byref(c_mem),
            ctypes.byref(c_dec),
        )
        assert rc == 0
        c_frame = native_frame(native_rules, c_dec)

        assert c_frame == py_frame, (
            f"{scene} seed={seed} tick={ticks}: "
            f"py={decode_decision(py_frame)} c={decode_decision(c_frame)}"
        )
        assert int(c_mem.initialized) == int(py_mem.initialized)
        assert int(c_mem.count) == py_mem.count
        assert int(c_mem.last_tick) == py_mem.last_tick
        assert int(c_mem.last_ref_tick) == py_mem.last_ref_tick
        for idx in range(py_mem.count):
            assert int(c_mem.last_seen_tick[idx]) == py_mem.last_seen_tick[idx]
            assert c_mem.x[idx] == pytest.approx(py_mem.x[idx], rel=0.0, abs=1e-12)
            assert c_mem.y[idx] == pytest.approx(py_mem.y[idx], rel=0.0, abs=1e-12)

        py_action = host_action(state_frame, py_frame, config=config, settings=settings)
        c_action, _ = _c_host_action(
            native_rules, state_frame, c_frame, config, settings
        )
        np.testing.assert_allclose(c_action, py_action, rtol=0.0, atol=1e-12)
        observation, _, terminated, truncated, info = env.step(c_action)
        done = terminated or truncated
        ticks += 1

    assert info["collision"] is False
    assert info["timeout"] is False
    assert info["success"] is True


def test_c_rules_memory_non_mutation_on_reject_and_reset_on_nonmonotonic_tick(
    native_rules,
):
    config = Config(noise_std=0, dropout=0, latency_ticks=0)
    settings = RuleSettings()
    obs, _ = RoverEnv(config, make_scenario("obstacle", seed=20261020)).reset(
        seed=20261020
    )
    obs["tof_valid"][3, 7] = True
    obs["tof_m"][3, 7] = 0.35

    py_mem = RuleMemory()
    c_mem = CRulesMemory()
    native_rules.mc_v0_rules_memory_reset(ctypes.byref(c_mem))

    py_dec = decide(obs, config=config, settings=settings, memory=py_mem)
    c_in = _to_c_input(obs)
    c_cfg = _to_c_config(config)
    c_set = _to_c_settings(settings)
    c_dec = CDecision()
    assert (
        native_rules.mc_v0_rules_decide_with_memory(
            ctypes.byref(c_in),
            ctypes.byref(c_cfg),
            ctypes.byref(c_set),
            ctypes.byref(c_mem),
            ctypes.byref(c_dec),
        )
        == 0
    )
    assert py_dec.status == Status.OK
    assert py_mem.count > 0
    assert int(c_mem.count) == py_mem.count
    saved_count = py_mem.count

    # Rejected (NaN) frame must leave both Python and C memories untouched.
    bad_obs = dict(obs)
    bad_obs["tick"] = 1
    bad_obs["time_s"] = 0.05
    bad_obs["tof_sample_tick"] = 1
    bad_obs["ego"] = obs["ego"].copy()
    bad_obs["ego"][0] = np.float32("nan")
    bad_dec = decide(bad_obs, config=config, settings=settings, memory=py_mem)
    assert bad_dec.status == Status.REJECT_OUT_OF_DOMAIN
    c_bad_in = _to_c_input(bad_obs)
    assert (
        native_rules.mc_v0_rules_decide_with_memory(
            ctypes.byref(c_bad_in),
            ctypes.byref(c_cfg),
            ctypes.byref(c_set),
            ctypes.byref(c_mem),
            ctypes.byref(c_dec),
        )
        == 0
    )
    assert c_dec.status == Status.REJECT_OUT_OF_DOMAIN
    assert py_mem.count == saved_count and py_mem.last_tick == 0
    assert int(c_mem.count) == saved_count and int(c_mem.last_tick) == 0

    # Non-monotonic tick (tick == 0 again) resets memory before evaluating.
    clean_obs, _ = RoverEnv(config, make_scenario("clear", seed=20261020)).reset(
        seed=20261020
    )
    py_frame = encode_decision(
        decide(clean_obs, config=config, settings=settings, memory=py_mem)
    )
    c_clean_in = _to_c_input(clean_obs)
    assert (
        native_rules.mc_v0_rules_decide_with_memory(
            ctypes.byref(c_clean_in),
            ctypes.byref(c_cfg),
            ctypes.byref(c_set),
            ctypes.byref(c_mem),
            ctypes.byref(c_dec),
        )
        == 0
    )
    assert native_frame(native_rules, c_dec) == py_frame
    assert py_mem.count == 0 and int(c_mem.count) == 0

    # Type check on Python decide(..., memory=...)
    with pytest.raises(TypeError, match="RuleMemory"):
        decide(clean_obs, config=config, settings=settings, memory="invalid")
