"""Slice 4c tests: zero-HAL C11 HIL runner, pyserial bridge, loopback & fail-closed guards."""

import shutil
import subprocess

import numpy as np
import pytest

from export.harness_export import (
    quantize_student,
    render_c11_weights,
    run_quantized_reference,
)
from interface.hil_bridge import (
    HilSession,
    LoopbackC11HilTransport,
    SerialHilTransport,
)
from interface.native_verify import ROOT, CNNTrunkFn
from interface.protocol import State, Status, encode_decision
from sim.rover import Config, RoverEnv, make_scenario, state_from_observation
from sim.rules import RuleSettings
from sim.student_benchmark import compile_student_library
from train import (
    ConvLayerSpec,
    DatasetSplit,
    LinearLayerSpec,
    PoolLayerSpec,
    StudentSpec,
    TrainConfig,
    train_student,
)
from train.rover_demo import (
    observation_to_features,
    pre_inference_reject_status,
    rover_task_spec,
)


def _train_and_compile_tiny_rover_mlp(tmp_path):
    """Train a tiny 3-question catalogue-1 model and compile its C11 weight bundle."""
    rng = np.random.default_rng(20261212)
    task = rover_task_spec()
    student = StudentSpec.conv2d_mlp(
        spatial_layers=(
            ConvLayerSpec(4, (3, 3), (2, 2), (1, 1)),
            PoolLayerSpec(global_pool=True),
        ),
        linear_layers=(LinearLayerSpec(8),),
        has_aux=True,
        model_version=1,
    )
    n = 64
    x = rng.uniform(0.0, 1.0, size=(n, 132)).astype(np.float32)
    # Deterministic clear-path bias: blocked=0, sector=1 (centre), speed_tier=3
    split = DatasetSplit(
        inputs=x,
        hard_labels={
            "path_blocked": np.zeros(n, dtype=np.int64),
            "clear_sector": np.ones(n, dtype=np.int64),
            "speed_tier": np.full(n, 3, dtype=np.int64),
        },
    )
    res = train_student(
        task, student, split, split, config=TrainConfig(epochs=20, batch_size=32, lr=2e-2, seed=7)
    )
    qmodel = quantize_student(res.folded_model, x)
    h_txt, c_txt = render_c11_weights(qmodel, "hil_demo")
    w_dir = tmp_path / "weights"
    w_dir.mkdir()
    (w_dir / "hil_demo_weights.h").write_text(h_txt, encoding="utf-8")
    (w_dir / "hil_demo_weights.c").write_text(c_txt, encoding="utf-8")
    lib, c_desc, _ = compile_student_library(w_dir, "hil_demo", tmp_path / "build")
    return lib, c_desc, qmodel, x


def test_c11_hil_loopback_fragmented_parity_rejections_and_npu_hook(tmp_path):
    if shutil.which("cc") is None:
        pytest.skip("host C compiler unavailable")

    lib, c_desc, qmodel, cal_x = _train_and_compile_tiny_rover_mlp(tmp_path)
    sample_x = cal_x[0]
    py_ref = run_quantized_reference(qmodel, sample_x[None, :])

    mode = {"status": None, "feat": sample_x}

    def feat_cb(_state: State):
        return mode["status"], mode["feat"]

    transport = LoopbackC11HilTransport(
        lib,
        c_desc,
        feat_cb,
        chunk_size=7,
        noise_prefix=b"\xaa\x55\x00\xff",
        clock_step_us=420,
    )
    session = HilSession(transport)

    # 1. Normal fragmented + noisy 92 B State -> 100 B Decision exact parity
    st1 = State(sequence=10, timestamp_us=500_000, goal_m=(2.5, 0.0, 0.0))
    res1 = session.exchange(st1)
    assert res1.ok is True
    assert res1.decision is not None
    assert res1.decision_frame is not None
    assert len(res1.decision_frame) == 100
    assert res1.decision.catalogue_version == 1
    assert res1.decision.model_version == 1
    assert res1.decision.sequence == 10
    assert res1.decision.timestamp_us == 500_000
    assert res1.decision.latency_us == 420
    for h_idx, head in enumerate(qmodel.heads):
        ans = res1.decision.answers[h_idx]
        assert ans.selected == int(py_ref["selected"][head.name][0])
        np.testing.assert_allclose(
            ans.probabilities, py_ref["probabilities"][head.name][0], rtol=0.0, atol=1e-6
        )

    # Echoed Decision frame on RX must not trigger a reply
    before_frames = transport.runner.frames_processed
    transport.write(encode_decision(res1.decision))
    assert transport.runner.frames_processed == before_frames
    assert transport.read(128, 0.01) == b""

    # 2. Stale input rejection -> 36-byte REJECT_STALE_INPUT + braking host_action
    mode["status"] = Status.REJECT_STALE_INPUT
    st2 = State(sequence=11, timestamp_us=550_000, goal_m=(2.5, 0.0, 0.0))
    action2, res2 = session.step_host_action(st2)
    assert res2.ok is False
    assert res2.decision is not None
    assert res2.decision.status == Status.REJECT_STALE_INPUT
    assert res2.decision_frame is not None and len(res2.decision_frame) == 36
    np.testing.assert_array_equal(action2, np.zeros(2))

    # 3. NaN feature vector -> fail-closed 36-byte FAULT + braking host_action
    nan_x = sample_x.copy()
    nan_x[5] = np.float32("nan")
    mode["status"] = None
    mode["feat"] = nan_x
    st3 = State(sequence=12, timestamp_us=600_000, goal_m=(2.5, 0.0, 0.0))
    action3, res3 = session.step_host_action(st3)
    assert res3.ok is False
    assert res3.decision is not None
    assert res3.decision.status == Status.FAULT
    assert res3.decision_frame is not None and len(res3.decision_frame) == 36
    np.testing.assert_array_equal(action3, np.zeros(2))
    assert transport.runner.frames_processed == 3
    assert transport.runner.frames_ok == 1
    assert transport.runner.frames_rejected == 2
    session.close()

    # 4. NPU swap-in hook through HIL runner without CPU arena
    npu_calls = 0

    @CNNTrunkFn
    def fake_npu(_ctx, _in, _in_cnt, _ws, feat_out, feat_cap):
        nonlocal npu_calls
        npu_calls += 1
        for i in range(min(feat_cap, c_desc.feature_count)):
            feat_out[i] = 0.25
        return 0

    mode["status"] = None
    mode["feat"] = sample_x
    npu_transport = LoopbackC11HilTransport(
        lib, c_desc, feat_cb, chunk_size=13, trunk_fn=fake_npu
    )
    npu_session = HilSession(npu_transport)
    npu_res = npu_session.exchange(st1)
    assert npu_res.ok is True
    assert npu_calls == 1
    assert npu_res.decision_frame is not None and len(npu_res.decision_frame) == 100
    npu_session.close()


def test_closed_loop_rover_clear_episode_over_hil_bridge(tmp_path):
    if shutil.which("cc") is None:
        pytest.skip("host C compiler unavailable")

    lib, c_desc, _qmodel, _cal_x = _train_and_compile_tiny_rover_mlp(tmp_path)
    cfg = Config()
    settings = RuleSettings()
    env = RoverEnv(cfg, make_scenario("clear", seed=20261020))
    obs, info = env.reset(seed=20261020)

    latest_obs: dict[str, object] = {"obs": obs}

    def feat_cb(state: State):
        cur_obs = dict(latest_obs["obs"])  # type: ignore[arg-type]
        cur_obs["ego"] = np.array(
            [state.velocity_m_s[0], state.angular_velocity_rad_s[2], *state.goal_m[:2]],
            dtype=np.float32,
        )
        cur_obs["goal_body_m"] = cur_obs["ego"][2:].copy()
        rej = pre_inference_reject_status(cur_obs, state, cfg, settings)
        if rej is not None:
            return rej, None
        return None, observation_to_features(cur_obs, cfg)

    transport = LoopbackC11HilTransport(lib, c_desc, feat_cb, chunk_size=19)
    session = HilSession(transport)

    ok_ticks = 0
    stale_ticks = 0
    while not env.done:
        latest_obs["obs"] = obs
        st = state_from_observation(obs)
        action, res = session.step_host_action(st, config=cfg, settings=settings)
        assert res.decision is not None
        if res.decision.status == Status.OK:
            ok_ticks += 1
        elif res.decision.status == Status.REJECT_STALE_INPUT:
            stale_ticks += 1
        obs, _, _, _, info = env.step(action)

    session.close()
    assert info["success"] is True
    assert info["collision"] is False
    assert ok_ticks > 20
    assert stale_ticks >= cfg.latency_ticks
    assert transport.runner.tx_errors == 0


def test_hil_session_fail_closed_on_timeout_corrupt_crc_and_serial_mock():
    class _FakeSerialPort:
        def __init__(self, **_kwargs):
            self.written = bytearray()
            self.rx_chunks: list[bytes] = []
            self.closed = False
            self.timeout = 0.05
            self.in_waiting = 0

        def write(self, data: bytes) -> int:
            self.written.extend(data)
            return len(data)

        def flush(self) -> None:
            pass

        def read(self, size: int) -> bytes:
            del size
            if not self.rx_chunks:
                return b""
            return self.rx_chunks.pop(0)

        def close(self) -> None:
            self.closed = True

    port = _FakeSerialPort()
    transport = SerialHilTransport(
        "/dev/ttyFAKE0", baudrate=115200, timeout_s=0.01, serial_factory=lambda **kw: port
    )
    session = HilSession(transport)

    # Corrupt bytes + timeout -> fail-closed None decision and [0.0, 0.0] braking
    port.rx_chunks = [b"MC\x00\x02" + b"\xff" * 40]
    st = State(sequence=1, timestamp_us=50_000, goal_m=(2.0, 0.0, 0.0))
    action, res = session.step_host_action(st, timeout_s=0.01)
    assert res.ok is False
    assert res.decision is None
    assert res.reason == "timeout_or_no_matching_decision"
    assert len(port.written) == 92
    np.testing.assert_array_equal(action, np.zeros(2))

    session.close()
    assert port.closed is True

    with pytest.raises(ValueError, match="port"):
        SerialHilTransport("", baudrate=115200, serial_factory=lambda **kw: port)


@pytest.mark.parametrize("flag", ["-ffast-math", "-ffinite-math-only"])
def test_hil_c_rejects_unsafe_math_flags(tmp_path, flag):
    if shutil.which("cc") is None:
        pytest.skip("host C compiler unavailable")
    obj = tmp_path / "hil.o"
    result = subprocess.run(
        [
            "cc",
            "-std=c11",
            "-O2",
            flag,
            "-I",
            str(ROOT / "firmware/include"),
            "-c",
            str(ROOT / "firmware/micro_classifier_hil.c"),
            "-o",
            str(obj),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "fast math is unsupported" in result.stderr
