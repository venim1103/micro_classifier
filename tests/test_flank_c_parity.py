"""Host Python-vs-C11 parity tests for RoverFlankTracker and history_flank packer."""

from __future__ import annotations

import ctypes
import shutil

import numpy as np
import pytest

from export.harness_export import quantize_student, run_quantized_reference
from interface.native_verify import (
    CAnswer,
    CNNTrunkFn,
    CNNWorkspace,
    CRulesConfig,
    CRulesInput,
    CRulesMemory,
    CRulesSettings,
    build_native,
)
from interface.protocol import encode_decision, encode_state
from sim.rover import Config, RoverEnv, make_scenario, state_from_observation
from sim.rules import RuleSettings, decide, host_action
from sim.rules_stress import PROFILES_BY_NAME, SCENES
from sim.student_benchmark import compile_student_library
from train import TrainConfig, load_checkpoint
from train.rover_demo import (
    RoverFlankTracker,
    collect_rover_oracle_dataset,
    observation_to_features,
    train_and_export_rover_demo,
)

MC_V0_RULES_OK = 0
MC_V0_ERROR_ARGUMENT = 1
MC_V0_ERROR_LENGTH = 2
MC_V0_ERROR_DECISION = 6
MC_V0_FLANK_BINS = 8
MC_V0_ROVER_HISTORY_FLANK_INPUTS = 269


@pytest.fixture(scope="module")
def native_lib(tmp_path_factory):
    if shutil.which("cc") is None:
        pytest.skip("host C compiler unavailable")
    lib, _ = build_native(tmp_path_factory.mktemp("flank_c_parity"), optimization="-O2")
    return lib


def _to_c_config(config: Config) -> CRulesConfig:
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


def _to_c_settings(settings: RuleSettings) -> CRulesSettings:
    c_set = CRulesSettings()
    c_set.floor_band_m = settings.floor_band_m
    c_set.max_age_s = 0.0 if settings.max_age_s is None else settings.max_age_s
    c_set.has_max_age_s = 0 if settings.max_age_s is None else 1
    c_set.register_motion = 1 if settings.register_motion else 0
    return c_set


def _to_c_input(observation: dict) -> CRulesInput:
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


def _assert_memory_parity(py_mem, c_mem: CRulesMemory) -> None:
    assert int(c_mem.initialized) == int(bool(py_mem.initialized))
    assert int(c_mem.count) == int(py_mem.count)
    assert int(c_mem.last_tick) == int(py_mem.last_tick)
    assert int(c_mem.last_ref_tick) == int(py_mem.last_ref_tick)
    for idx in range(py_mem.count):
        assert int(c_mem.last_seen_tick[idx]) == int(py_mem.last_seen_tick[idx])
        assert abs(float(c_mem.x[idx]) - float(py_mem.x[idx])) <= 1e-9
        assert abs(float(c_mem.y[idx]) - float(py_mem.y[idx])) <= 1e-9


@pytest.mark.parametrize(
    "profile_name",
    [
        "baseline",
        "dropout_heavy",
        "latency_extreme",
        "odom_pos_error",
        "odom_delayed",
        "combined_harsh",
    ],
)
def test_flank_update_and_packer_lockstep_parity_across_stress_profiles(
    native_lib, profile_name: str
):
    profile = PROFILES_BY_NAME[profile_name]
    cfg = profile.config
    settings = profile.settings
    c_cfg = _to_c_config(cfg)
    c_set = _to_c_settings(settings)

    total_ticks = 0
    nonzero_flank_ticks = 0

    for scene in SCENES:
        env = RoverEnv(cfg, make_scenario(scene, seed=20261020))
        obs, _ = env.reset(seed=20261020)
        py_tracker_a = RoverFlankTracker()
        py_tracker_b = RoverFlankTracker()
        c_mem_a = CRulesMemory()
        c_mem_b = CRulesMemory()
        native_lib.mc_v0_rules_memory_reset(ctypes.byref(c_mem_a))
        native_lib.mc_v0_rules_memory_reset(ctypes.byref(c_mem_b))

        c_summary = np.zeros(MC_V0_FLANK_BINS, dtype=np.float32)
        c_packed = np.zeros(MC_V0_ROVER_HISTORY_FLANK_INPUTS, dtype=np.float32)

        for _ in range(180):
            if env.done:
                break
            if obs["tof_sample_tick"] is not None:
                c_in = _to_c_input(obs)

                py_summary = py_tracker_a.update(obs, cfg, settings)
                rc_flank = native_lib.mc_v0_rules_flank_update(
                    ctypes.byref(c_in),
                    ctypes.byref(c_cfg),
                    ctypes.byref(c_set),
                    ctypes.byref(c_mem_a),
                    c_summary.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
                )
                assert rc_flank == MC_V0_RULES_OK
                np.testing.assert_allclose(c_summary, py_summary, rtol=0.0, atol=1e-6)
                _assert_memory_parity(py_tracker_a.memory, c_mem_a)

                py_packed = observation_to_features(
                    obs,
                    cfg,
                    settings=settings,
                    feature_mode="history_flank",
                    flank_tracker=py_tracker_b,
                )
                rc_pack = native_lib.mc_v0_rules_pack_history_flank(
                    ctypes.byref(c_in),
                    ctypes.byref(c_cfg),
                    ctypes.byref(c_set),
                    ctypes.byref(c_mem_b),
                    c_packed.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
                    MC_V0_ROVER_HISTORY_FLANK_INPUTS,
                )
                assert rc_pack == MC_V0_RULES_OK
                np.testing.assert_allclose(c_packed, py_packed, rtol=0.0, atol=1e-6)
                _assert_memory_parity(py_tracker_b.memory, c_mem_b)

                if float(c_summary.max()) > 0.0:
                    nonzero_flank_ticks += 1
                total_ticks += 1

            raw_state = encode_state(state_from_observation(obs))
            dec_frame = encode_decision(decide(obs, config=cfg, settings=settings))
            action = host_action(raw_state, dec_frame, config=cfg, settings=settings)
            obs, _, _, _, _ = env.step(action)

    assert total_ticks > 100
    assert nonzero_flank_ticks > 0


def test_c_packed_history_flank_into_c_nn_infer_zero_lsb_parity(tmp_path):
    if shutil.which("cc") is None:
        pytest.skip("host C compiler unavailable")

    dataset = collect_rover_oracle_dataset(
        profiles=(PROFILES_BY_NAME["baseline"],),
        scenes=("clear", "obstacle", "slalom"),
        seeds=(20261201,),
        use_memory=True,
        jitter_prob=0.10,
        jitter_seed=20261212,
        feature_mode="history_flank",
    )
    out_dir = tmp_path / "rover_hf_c_pack"
    train_and_export_rover_demo(
        out_dir,
        dataset=dataset,
        model_name="rover_hf_cpack",
        model_version=1,
        feature_mode="history_flank",
        dagger_rounds=0,
        train_config=TrainConfig(epochs=8, batch_size=64, lr=1e-2, seed=20261212),
        split_seed=20261212,
    )
    folded_model, _ = load_checkpoint(out_dir / "train" / "checkpoint.pt", folded=True)
    cal_x = np.load(out_dir / "train" / "calibration_inputs.npy")
    qmodel = quantize_student(folded_model, cal_x)

    lib, c_desc, _ = compile_student_library(
        out_dir / "export", "rover_hf_cpack", tmp_path / "build"
    )
    cfg = Config()
    settings = RuleSettings()
    c_cfg = _to_c_config(cfg)
    c_set = _to_c_settings(settings)

    env = RoverEnv(cfg, make_scenario("slalom", seed=20261020))
    obs, _ = env.reset(seed=20261020)
    py_tracker = RoverFlankTracker()
    c_mem = CRulesMemory()
    lib.mc_v0_rules_memory_reset(ctypes.byref(c_mem))

    arena = np.zeros((c_desc.required_arena_bytes,), dtype=np.int8)
    features = np.zeros((c_desc.feature_count,), dtype=np.float32)
    ws = CNNWorkspace(
        arena=arena.ctypes.data_as(ctypes.POINTER(ctypes.c_int8)),
        arena_bytes=c_desc.required_arena_bytes,
        features=features.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
        feature_cap=c_desc.feature_count,
    )
    answers = (CAnswer * 3)()
    null_trunk = CNNTrunkFn()
    c_packed = np.zeros(MC_V0_ROVER_HISTORY_FLANK_INPUTS, dtype=np.float32)
    half = c_desc.required_arena_bytes // 2
    final_off = half if (c_desc.layer_count & 1) else 0
    checked = 0

    for _ in range(90):
        if env.done:
            break
        if obs["tof_sample_tick"] is None:
            obs, _, _, _, _ = env.step(np.array([0.0, 0.0], dtype=np.float64))
            continue
        py_feat = observation_to_features(
            obs,
            cfg,
            settings=settings,
            feature_mode="history_flank",
            flank_tracker=py_tracker,
        )
        c_in = _to_c_input(obs)
        assert (
            lib.mc_v0_rules_pack_history_flank(
                ctypes.byref(c_in),
                ctypes.byref(c_cfg),
                ctypes.byref(c_set),
                ctypes.byref(c_mem),
                c_packed.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
                MC_V0_ROVER_HISTORY_FLANK_INPUTS,
            )
            == MC_V0_RULES_OK
        )
        np.testing.assert_allclose(c_packed, py_feat, rtol=0.0, atol=1e-6)

        arena.fill(0)
        features.fill(0.0)
        assert (
            lib.mc_nn_infer(
                ctypes.byref(c_desc),
                null_trunk,
                None,
                c_packed.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
                c_desc.input_count,
                ctypes.byref(ws),
                answers,
                3,
            )
            == 0
        )
        py_ref = run_quantized_reference(qmodel, py_feat[None, :])
        c_final_i8 = arena[final_off : final_off + c_desc.feature_count]
        np.testing.assert_array_equal(c_final_i8, py_ref["final_trunk_i8"][0])
        for h_idx, head in enumerate(qmodel.heads):
            assert answers[h_idx].selected == int(py_ref["selected"][head.name][0])
            c_probs = np.array(
                [answers[h_idx].probabilities[k] for k in range(head.option_count)],
                dtype=np.float32,
            )
            np.testing.assert_allclose(
                c_probs, py_ref["probabilities"][head.name][0], rtol=0.0, atol=1e-6
            )
        checked += 1
        obs, _, _, _, _ = env.step(np.array([0.45, 0.35], dtype=np.float64))

    assert checked >= 20


def test_flank_c_boundary_and_fail_closed_guards(native_lib):
    cfg = Config()
    settings = RuleSettings()
    c_cfg = _to_c_config(cfg)
    c_set = _to_c_settings(settings)
    c_mem = CRulesMemory()
    native_lib.mc_v0_rules_memory_reset(ctypes.byref(c_mem))

    env = RoverEnv(cfg, make_scenario("obstacle", seed=20261020))
    obs, _ = env.reset(seed=20261020)
    c_in = _to_c_input(obs)
    c_summary = np.ones(MC_V0_FLANK_BINS, dtype=np.float32)
    c_packed = np.ones(MC_V0_ROVER_HISTORY_FLANK_INPUTS, dtype=np.float32)

    # NULL pointer checks
    assert (
        native_lib.mc_v0_rules_flank_update(
            None,
            ctypes.byref(c_cfg),
            ctypes.byref(c_set),
            ctypes.byref(c_mem),
            c_summary.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
        )
        == MC_V0_ERROR_ARGUMENT
    )
    assert (
        native_lib.mc_v0_rules_flank_update(
            ctypes.byref(c_in),
            ctypes.byref(c_cfg),
            ctypes.byref(c_set),
            None,
            c_summary.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
        )
        == MC_V0_ERROR_ARGUMENT
    )
    assert (
        native_lib.mc_v0_rules_pack_history_flank(
            ctypes.byref(c_in),
            ctypes.byref(c_cfg),
            ctypes.byref(c_set),
            ctypes.byref(c_mem),
            c_packed.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            MC_V0_ROVER_HISTORY_FLANK_INPUTS - 1,
        )
        == MC_V0_ERROR_LENGTH
    )

    # Reset tick with has_tof_sample_tick == 0 succeeds safely without underflow
    assert c_in.has_tof_sample_tick == 0
    assert (
        native_lib.mc_v0_rules_flank_update(
            ctypes.byref(c_in),
            ctypes.byref(c_cfg),
            ctypes.byref(c_set),
            ctypes.byref(c_mem),
            c_summary.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
        )
        == MC_V0_RULES_OK
    )
    np.testing.assert_array_equal(c_summary, np.zeros(MC_V0_FLANK_BINS, dtype=np.float32))
    assert c_mem.initialized == 1

    # Seed memory with points testing py == 0, |bearing| > 160 deg, and px < -0.40 hull cutoff
    native_lib.mc_v0_rules_memory_reset(ctypes.byref(c_mem))
    c_mem.initialized = 1
    c_mem.last_tick = 10
    c_mem.last_ref_tick = 10
    pts = [
        (0.50, 0.00),    # py == 0.0 -> ignored
        (-0.55, 0.05),   # |bearing| > 160 deg -> ignored
        (-0.45, 0.35),   # |bearing| ~ 142 deg (<= 160), px < -0.40 -> rear bin [2], no hull [3]
        (0.30, -0.50),   # |bearing| ~ 59 deg (<= 95), px >= -0.40 -> right-mid [5] + hull [7]
    ]
    c_mem.count = len(pts)
    for idx, (px, py) in enumerate(pts):
        c_mem.x[idx] = px
        c_mem.y[idx] = py
        c_mem.last_seen_tick[idx] = 10

    py_tracker = RoverFlankTracker()
    py_tracker.memory.initialized = True
    py_tracker.memory.last_tick = 10
    py_tracker.memory.last_ref_tick = 10
    py_tracker.memory.count = len(pts)
    for idx, (px, py) in enumerate(pts):
        py_tracker.memory.x[idx] = px
        py_tracker.memory.y[idx] = py
        py_tracker.memory.last_seen_tick[idx] = 10

    obs_stay = dict(obs)
    obs_stay["tick"] = 11
    obs_stay["time_s"] = 11 * cfg.dt
    obs_stay["tof_sample_tick"] = 10
    obs_stay["tof_age_s"] = cfg.dt
    obs_stay["ego_sample_tick"] = 11
    obs_stay["ego_age_s"] = 0.0
    c_stay = _to_c_input(obs_stay)

    py_sum = py_tracker.update(obs_stay, cfg, settings)
    assert (
        native_lib.mc_v0_rules_flank_update(
            ctypes.byref(c_stay),
            ctypes.byref(c_cfg),
            ctypes.byref(c_set),
            ctypes.byref(c_mem),
            c_summary.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
        )
        == MC_V0_RULES_OK
    )
    np.testing.assert_allclose(c_summary, py_sum, rtol=0.0, atol=1e-6)
    assert float(c_summary[2]) > 0.0
    assert float(c_summary[3]) == 0.0
    assert float(c_summary[5]) > 0.0
    assert float(c_summary[7]) > 0.0

    # Non-finite ego fails closed in packer without mutating memory or output buffer
    saved_packed = c_packed.copy()
    saved_tick = int(c_mem.last_tick)
    c_bad = _to_c_input(obs_stay)
    c_bad.tick = 12
    c_bad.ego[0] = float("nan")
    assert (
        native_lib.mc_v0_rules_pack_history_flank(
            ctypes.byref(c_bad),
            ctypes.byref(c_cfg),
            ctypes.byref(c_set),
            ctypes.byref(c_mem),
            c_packed.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            MC_V0_ROVER_HISTORY_FLANK_INPUTS,
        )
        == MC_V0_ERROR_DECISION
    )
    np.testing.assert_array_equal(c_packed, saved_packed)
    assert int(c_mem.last_tick) == saved_tick

    # ego_sample_tick > tick rejected as MC_V0_ERROR_ARGUMENT
    c_bad_tick = _to_c_input(obs_stay)
    c_bad_tick.tick = 12
    c_bad_tick.ego_sample_tick = 13
    assert (
        native_lib.mc_v0_rules_flank_update(
            ctypes.byref(c_bad_tick),
            ctypes.byref(c_cfg),
            ctypes.byref(c_set),
            ctypes.byref(c_mem),
            c_summary.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
        )
        == MC_V0_ERROR_ARGUMENT
    )
