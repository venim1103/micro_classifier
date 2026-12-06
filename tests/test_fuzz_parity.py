"""Deterministic Python/C wire fuzzing, corruption checks, and QEMU golden sync."""

import ctypes
import json
import random
import re
import struct
from pathlib import Path

import pytest

from interface.native_verify import (
    CDecision,
    CPacketHandler,
    CState,
    CStream,
    build_native,
    native_decision,
    native_frame,
    native_state,
)
from interface.protocol import (
    CATALOGUE_VERSION,
    QUESTIONS,
    RULES_CATALOGUE_VERSION,
    RULES_MODEL_VERSION,
    RULES_QUESTIONS,
    UINT32_MAX,
    Answer,
    Decision,
    FrameDecoder,
    ProtocolError,
    State,
    Status,
    decode_decision,
    decode_state,
    encode_decision,
    encode_state,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def native_codec(tmp_path_factory):
    codec, _ = build_native(tmp_path_factory.mktemp("fuzz_native"), optimization="-O2")
    return codec


def _f32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def _random_state(rng):
    validity = rng.randint(0, 31)
    ages = []
    for bit in range(5):
        if validity & (1 << bit):
            ages.append(rng.randint(0, 1_000_000))
        else:
            ages.append(UINT32_MAX)

    def vec3(flag):
        if validity & flag:
            return tuple(_f32(rng.uniform(-10.0, 10.0)) for _ in range(3))
        return (0.0, 0.0, 0.0)

    battery = _f32(rng.uniform(0.0, 1.0)) if (validity & 8) else 0.0
    faults = rng.randint(0, 0xFFFF) if (validity & 16) else 0
    return State(
        sequence=rng.randint(0, UINT32_MAX),
        timestamp_us=rng.randint(0, UINT32_MAX),
        validity=validity,
        task_id=1,
        ages_us=tuple(ages),
        velocity_m_s=vec3(1),
        angular_velocity_rad_s=vec3(2),
        goal_m=vec3(4),
        battery_fraction=battery,
        faults=faults,
    )


def _random_probabilities(rng, count):
    # Dyadic weights (multiples of 1/64) guarantee exact binary32 normalization.
    cuts = sorted(rng.randint(0, 64) for _ in range(count - 1))
    edges = [0, *cuts, 64]
    return tuple((edges[i + 1] - edges[i]) / 64.0 for i in range(count))


def _random_decision(rng, *, index):
    status = Status.OK if (index % 5 != 0) else rng.choice(list(Status)[1:])
    if status != Status.OK:
        catalogue_version = rng.choice((CATALOGUE_VERSION, RULES_CATALOGUE_VERSION))
        model_version = 0 if catalogue_version == RULES_CATALOGUE_VERSION else rng.randint(0, 5)
        return Decision(
            sequence=rng.randint(0, UINT32_MAX),
            timestamp_us=rng.randint(0, UINT32_MAX),
            latency_us=rng.randint(0, 50_000),
            status=status,
            model_version=model_version,
            catalogue_version=catalogue_version,
            answers=(),
        )
    use_rules = (index % 2) == 0
    catalogue_version = RULES_CATALOGUE_VERSION if use_rules else CATALOGUE_VERSION
    model_version = RULES_MODEL_VERSION if use_rules else rng.randint(1, 10)
    qmap = RULES_QUESTIONS if use_rules else QUESTIONS
    answers = tuple(
        Answer(
            question_id=qid,
            probabilities=_random_probabilities(rng, len(options)),
            selected=rng.randint(0, len(options) - 1),
        )
        for qid, (_, options) in qmap.items()
    )
    return Decision(
        sequence=rng.randint(0, UINT32_MAX),
        timestamp_us=rng.randint(0, UINT32_MAX),
        latency_us=rng.randint(0, 50_000),
        status=Status.OK,
        model_version=model_version,
        catalogue_version=catalogue_version,
        answers=answers,
    )


def test_golden_vectors_synced_with_qemu_m55_runner():
    golden = json.loads((ROOT / "interface/golden_vectors.json").read_text())
    source = (ROOT / "firmware/qemu/test_m55_runner.c").read_text()
    for vector in golden["vectors"]:
        name = f"k_{vector['name']}"
        match = re.search(
            rf"static const uint8_t {re.escape(name)}\[\d+\]\s*=\s*\{{([^}}]+)\}};",
            source,
            re.DOTALL,
        )
        assert match is not None, f"missing {name} in firmware/qemu/test_m55_runner.c"
        c_bytes = bytes(int(tok, 16) for tok in re.findall(r"0x[0-9a-fA-F]{2}", match.group(1)))
        assert c_bytes == bytes.fromhex(vector["hex"]), f"{name} drifted from golden_vectors.json"


def test_seeded_python_c_state_and_decision_codec_parity(native_codec):
    rng = random.Random(20261206)
    c_state_out = CState()
    c_dec_out = CDecision()

    for _ in range(100):
        state = _random_state(rng)
        py_bytes = encode_state(state)
        c_bytes = native_frame(native_codec, native_state(state))
        assert c_bytes == py_bytes
        arr = (ctypes.c_uint8 * len(py_bytes)).from_buffer_copy(py_bytes)
        assert native_codec.mc_v0_decode_state(arr, len(py_bytes), ctypes.byref(c_state_out)) == 0
        assert decode_state(c_bytes) == state
        assert native_frame(native_codec, c_state_out) == py_bytes

    for idx in range(100):
        decision = _random_decision(rng, index=idx)
        py_bytes = encode_decision(decision)
        c_bytes = native_frame(native_codec, native_decision(decision))
        assert c_bytes == py_bytes
        arr = (ctypes.c_uint8 * len(py_bytes)).from_buffer_copy(py_bytes)
        assert (
            native_codec.mc_v0_decode_decision(arr, len(py_bytes), ctypes.byref(c_dec_out)) == 0
        )
        assert decode_decision(c_bytes) == decision
        assert native_frame(native_codec, c_dec_out) == py_bytes


def test_single_bit_flip_and_truncation_rejected_by_both_python_and_c(native_codec):
    golden = json.loads((ROOT / "interface/golden_vectors.json").read_text())
    c_state_out = CState()
    c_dec_out = CDecision()

    for vector in golden["vectors"]:
        raw = bytes.fromhex(vector["hex"])
        is_state = vector["kind"] == "state"

        # Every truncated prefix must fail in both Python and C.
        for length in range(len(raw)):
            truncated = raw[:length]
            with pytest.raises(ProtocolError):
                decode_state(truncated) if is_state else decode_decision(truncated)
            arr = (ctypes.c_uint8 * max(1, length))(*truncated)
            rc = (
                native_codec.mc_v0_decode_state(arr, length, ctypes.byref(c_state_out))
                if is_state
                else native_codec.mc_v0_decode_decision(arr, length, ctypes.byref(c_dec_out))
            )
            assert rc != 0, f"{vector['name']} length={length} unexpectedly decoded in C"

        # Flipping a bit in every single byte must fail in both Python and C.
        for offset in range(len(raw)):
            mutated = bytearray(raw)
            mutated[offset] ^= 1 << (offset % 8)
            corrupted = bytes(mutated)
            with pytest.raises(ProtocolError):
                decode_state(corrupted) if is_state else decode_decision(corrupted)
            arr = (ctypes.c_uint8 * len(corrupted)).from_buffer_copy(corrupted)
            rc = (
                native_codec.mc_v0_decode_state(arr, len(corrupted), ctypes.byref(c_state_out))
                if is_state
                else native_codec.mc_v0_decode_decision(arr, len(corrupted), ctypes.byref(c_dec_out))
            )
            assert rc != 0, f"{vector['name']} bit-flip@{offset} unexpectedly decoded in C"


@pytest.mark.parametrize("chunk_size", [1, 5, 11, 29])
def test_adversarial_stream_framing_parity_python_vs_c(native_codec, chunk_size):
    rng = random.Random(20261206 + chunk_size)
    expected = []
    wire = bytearray()

    for idx in range(20):
        # Inject noise and false "MC" headers between valid frames.
        wire.extend(rng.randbytes(rng.randint(1, 13)))
        wire.extend(b"MC" + bytes([rng.randint(0, 3), rng.randint(0, 4), rng.randint(0, 200), 0]))
        if idx % 2 == 0:
            pkt = _random_state(rng)
            frame = encode_state(pkt)
            expected.append((1, pkt.sequence))
        else:
            pkt = _random_decision(rng, index=idx)
            frame = encode_decision(pkt)
            expected.append((2, pkt.sequence))
        if idx % 3 == 0:
            # Inject a bit-flipped copy right before the valid frame.
            broken = bytearray(frame)
            broken[-1] ^= 0x01
            wire.extend(broken)
        wire.extend(frame)

    # Python FrameDecoder
    py_decoder = FrameDecoder()
    py_recovered = []
    for offset in range(0, len(wire), chunk_size):
        for pkt in py_decoder.feed(bytes(wire[offset : offset + chunk_size])):
            kind = 1 if isinstance(pkt, State) else 2
            py_recovered.append((kind, pkt.sequence))
    for pkt in py_decoder.flush():
        kind = 1 if isinstance(pkt, State) else 2
        py_recovered.append((kind, pkt.sequence))

    # C mc_v0_stream_feed / flush
    c_stream = CStream()
    native_codec.mc_v0_stream_init(ctypes.byref(c_stream))
    c_recovered = []

    @CPacketHandler
    def on_c_packet(packet_ptr, _ctx):
        pkt = packet_ptr.contents
        seq = pkt.body.state.sequence if pkt.kind == 1 else pkt.body.decision.sequence
        c_recovered.append((int(pkt.kind), int(seq)))

    for offset in range(0, len(wire), chunk_size):
        chunk = bytes(wire[offset : offset + chunk_size])
        arr = (ctypes.c_uint8 * len(chunk)).from_buffer_copy(chunk)
        assert native_codec.mc_v0_stream_feed(
            ctypes.byref(c_stream), arr, len(chunk), on_c_packet, None
        ) == 0
    assert native_codec.mc_v0_stream_flush(ctypes.byref(c_stream), on_c_packet, None) == 0

    assert py_recovered == expected
    assert c_recovered == expected
    assert c_stream.used == 0
    assert c_stream.rejected_frames >= 7
