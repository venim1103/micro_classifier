"""Host UART/USB HIL bridge and in-process C11 loopback transport (Slice 4c).

Bridges 92-byte v0 State frames to a NUCLEO-N657X0-Q / STM32N6 serial/USB
target or the compiled zero-HAL C11 `micro_classifier_hil.c` runner, returning
decoded Decision frames with strict fail-closed timeout/CRC/sequence checks.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np

from interface.native_verify import (
    CHilClockUsFn,
    CHilConfig,
    CHilFeatureFn,
    CHilRunner,
    CHilTxFn,
    CNNModelDesc,
    CNNTrunkFn,
    CNNWorkspace,
)
from interface.protocol import (
    Decision,
    FrameDecoder,
    State,
    Status,
    encode_decision,
    encode_state,
)
from sim.rover import Config
from sim.rules import RuleSettings, host_action

HIL_REPORT_SCHEMA = "micro-classifier/hil-bridge-report/1"


class HilTransport(Protocol):
    """Byte-stream transport contract for UART/USB or C11 HIL loopback."""

    def write(self, data: bytes) -> None: ...

    def read(self, max_bytes: int, timeout_s: float) -> bytes: ...

    def close(self) -> None: ...


@dataclass(frozen=True)
class HilExchangeResult:
    """Single State -> Decision HIL wire exchange result (fail-closed)."""

    state_frame: bytes
    decision_frame: bytes | None
    decision: Decision | None
    roundtrip_ms: float
    reason: str

    @property
    def ok(self) -> bool:
        return self.decision is not None and self.decision.status == Status.OK


class SerialHilTransport:
    """pyserial UART/USB transport for physical NUCLEO-N657X0-Q / STM32N6 HIL testing."""

    def __init__(
        self,
        port: str,
        *,
        baudrate: int = 115200,
        timeout_s: float = 0.05,
        serial_factory: Callable[..., Any] | None = None,
    ) -> None:
        if not isinstance(port, str) or not port.strip():
            raise ValueError("serial port must be a non-empty string")
        if type(baudrate) is not int or baudrate <= 0:
            raise ValueError("baudrate must be a positive integer")
        if serial_factory is None:
            import serial  # type: ignore[import-untyped]

            serial_factory = serial.Serial
        self._port = serial_factory(
            port=port,
            baudrate=baudrate,
            timeout=timeout_s,
            write_timeout=timeout_s,
        )

    def write(self, data: bytes) -> None:
        written = self._port.write(data)
        if hasattr(self._port, "flush"):
            self._port.flush()
        if written is not None and written != len(data):
            raise OSError(f"short serial write: {written}/{len(data)} bytes")

    def read(self, max_bytes: int, timeout_s: float) -> bytes:
        if hasattr(self._port, "timeout"):
            self._port.timeout = max(0.001, float(timeout_s))
        waiting = getattr(self._port, "in_waiting", 0)
        count = max(1, min(max_bytes, waiting)) if waiting else max_bytes
        raw = self._port.read(count)
        return bytes(raw) if raw else b""

    def close(self) -> None:
        self._port.close()


FeatureCallback = Callable[[State], tuple[Status | None, np.ndarray | None]]


class LoopbackC11HilTransport:
    """In-process zero-HAL C11 HIL transport over `firmware/micro_classifier_hil.c`."""

    def __init__(
        self,
        lib: Any,
        c_desc: CNNModelDesc,
        feature_cb: FeatureCallback,
        *,
        chunk_size: int = 16,
        noise_prefix: bytes = b"",
        clock_step_us: int = 250,
        trunk_fn: Any | None = None,
        trunk_ctx: Any = None,
    ) -> None:
        if type(chunk_size) is not int or chunk_size < 1:
            raise ValueError("chunk_size must be a positive integer")
        self._lib = lib
        self._c_desc = c_desc
        self._feature_cb = feature_cb
        self._chunk_size = chunk_size
        self._noise_prefix = bytes(noise_prefix)
        self._clock_step_us = clock_step_us
        self._clock_ticks = 0
        self._tx_queue = bytearray()
        self._closed = False

        self._arena = np.zeros((max(2, c_desc.required_arena_bytes),), dtype=np.int8)
        self._features = np.zeros((c_desc.feature_count,), dtype=np.float32)
        self._input_buf = np.zeros((c_desc.input_count,), dtype=np.float32)

        self._c_feature_cb = CHilFeatureFn(self._on_feature)
        self._c_clock_cb = CHilClockUsFn(self._on_clock)
        self._c_tx_cb = CHilTxFn(self._on_tx)
        self._c_trunk_fn = trunk_fn if trunk_fn is not None else CNNTrunkFn()

        use_cpu_arena = trunk_fn is None
        ws = CNNWorkspace(
            arena=(
                self._arena.ctypes.data_as(ctypes.POINTER(ctypes.c_int8))
                if use_cpu_arena
                else ctypes.POINTER(ctypes.c_int8)()
            ),
            arena_bytes=c_desc.required_arena_bytes if use_cpu_arena else 0,
            features=self._features.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            feature_cap=c_desc.feature_count,
        )
        self._config = CHilConfig(
            model=ctypes.pointer(self._c_desc),
            trunk_fn=self._c_trunk_fn,
            trunk_ctx=trunk_ctx,
            feature_fn=self._c_feature_cb,
            feature_ctx=None,
            clock_fn=self._c_clock_cb,
            clock_ctx=None,
            tx_fn=self._c_tx_cb,
            tx_ctx=None,
            workspace=ws,
            input_buf=self._input_buf.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            input_cap=c_desc.input_count,
        )
        self.runner = CHilRunner()
        rc = self._lib.mc_hil_init(
            ctypes.byref(self.runner), ctypes.byref(self._config)
        )
        if rc != 0:
            raise RuntimeError(f"mc_hil_init failed with rc={rc}")

    def _on_feature(self, _ctx, state_ptr, inputs_out, input_count) -> int:
        cs = state_ptr.contents
        py_state = State(
            sequence=cs.sequence,
            timestamp_us=cs.timestamp_us,
            validity=cs.validity,
            task_id=cs.task_id,
            ages_us=tuple(cs.ages_us[i] for i in range(5)),
            velocity_m_s=tuple(float(cs.velocity_m_s[i]) for i in range(3)),
            angular_velocity_rad_s=tuple(
                float(cs.angular_velocity_rad_s[i]) for i in range(3)
            ),
            goal_m=tuple(float(cs.goal_m[i]) for i in range(3)),
            battery_fraction=float(cs.battery_fraction),
            faults=cs.faults,
        )
        reject_status, feat_vec = self._feature_cb(py_state)
        if reject_status is not None and reject_status != Status.OK:
            return int(reject_status)
        if feat_vec is None:
            return int(Status.FAULT)
        arr = np.asarray(feat_vec, dtype=np.float32).ravel()
        if arr.shape != (input_count,):
            return int(Status.FAULT)
        ctypes.memmove(inputs_out, arr.ctypes.data, arr.nbytes)
        return int(Status.OK)

    def _on_clock(self, _ctx) -> int:
        val = (self._clock_ticks * self._clock_step_us) & 0xFFFFFFFF
        self._clock_ticks += 1
        return val

    def _on_tx(self, _ctx, frame_ptr, frame_len) -> int:
        raw = ctypes.string_at(frame_ptr, frame_len)
        self._tx_queue.extend(raw)
        return 0

    def write(self, data: bytes) -> None:
        if self._closed:
            raise OSError("loopback transport is closed")
        payload = self._noise_prefix + data
        for start in range(0, len(payload), self._chunk_size):
            chunk = payload[start : start + self._chunk_size]
            buf = (ctypes.c_uint8 * len(chunk))(*chunk)
            rc = self._lib.mc_hil_feed(ctypes.byref(self.runner), buf, len(chunk))
            if rc != 0:
                raise RuntimeError(f"mc_hil_feed failed with rc={rc}")

    def read(self, max_bytes: int, timeout_s: float) -> bytes:
        del timeout_s
        if self._closed or not self._tx_queue:
            return b""
        n = min(max_bytes, len(self._tx_queue))
        out = bytes(self._tx_queue[:n])
        del self._tx_queue[:n]
        return out

    def close(self) -> None:
        self._closed = True


class HilSession:
    """Fail-closed host State -> Decision HIL session over any HilTransport."""

    def __init__(self, transport: HilTransport) -> None:
        self.transport = transport
        self._decoder = FrameDecoder()

    def exchange(
        self,
        state: State,
        *,
        timeout_s: float = 0.05,
        read_chunk: int = 128,
    ) -> HilExchangeResult:
        state_frame = encode_state(state)
        t0 = time.monotonic()
        deadline = t0 + max(0.001, float(timeout_s))

        try:
            self.transport.write(state_frame)
        except OSError as exc:
            return HilExchangeResult(
                state_frame=state_frame,
                decision_frame=None,
                decision=None,
                roundtrip_ms=(time.monotonic() - t0) * 1000.0,
                reason=f"tx_error:{exc}",
            )

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                break
            try:
                chunk = self.transport.read(read_chunk, remaining)
            except OSError as exc:
                return HilExchangeResult(
                    state_frame=state_frame,
                    decision_frame=None,
                    decision=None,
                    roundtrip_ms=(time.monotonic() - t0) * 1000.0,
                    reason=f"rx_error:{exc}",
                )
            if not chunk:
                # Non-blocking loopback with no more bytes -> break immediately
                if isinstance(self.transport, LoopbackC11HilTransport):
                    break
                continue
            packets = self._decoder.feed(chunk)
            for pkt in packets:
                if (
                    isinstance(pkt, Decision)
                    and pkt.sequence == state.sequence
                    and pkt.timestamp_us == state.timestamp_us
                ):
                    dec_frame = encode_decision(pkt)
                    return HilExchangeResult(
                        state_frame=state_frame,
                        decision_frame=dec_frame,
                        decision=pkt,
                        roundtrip_ms=(time.monotonic() - t0) * 1000.0,
                        reason="ok" if pkt.status == Status.OK else Status(pkt.status).name,
                    )

        return HilExchangeResult(
            state_frame=state_frame,
            decision_frame=None,
            decision=None,
            roundtrip_ms=(time.monotonic() - t0) * 1000.0,
            reason="timeout_or_no_matching_decision",
        )

    def step_host_action(
        self,
        state: State,
        *,
        config: Config | None = None,
        settings: RuleSettings | None = None,
        timeout_s: float = 0.05,
    ) -> tuple[np.ndarray, HilExchangeResult]:
        result = self.exchange(state, timeout_s=timeout_s)
        action = host_action(
            result.state_frame,
            result.decision_frame,
            config=config,
            settings=settings,
        )
        return action, result

    def close(self) -> None:
        self.transport.close()


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Probe a NUCLEO-N657X0-Q / STM32N6 UART/USB micro-classifier target "
            "with v0 State frames."
        )
    )
    parser.add_argument("--port", required=True, help="Serial device path (e.g. /dev/ttyACM0)")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--frames", type=int, default=5)
    parser.add_argument("--timeout", type=float, default=0.1)
    args = parser.parse_args(argv)

    transport = SerialHilTransport(args.port, baudrate=args.baud, timeout_s=args.timeout)
    session = HilSession(transport)
    rows: list[dict[str, Any]] = []
    try:
        for seq in range(1, args.frames + 1):
            st = State(
                sequence=seq,
                timestamp_us=seq * 50_000,
                validity=7,
                task_id=1,
                ages_us=(0, 0, 0, 0xFFFFFFFF, 0xFFFFFFFF),
                velocity_m_s=(0.0, 0.0, 0.0),
                angular_velocity_rad_s=(0.0, 0.0, 0.0),
                goal_m=(2.0, 0.0, 0.0),
                battery_fraction=0.0,
                faults=0,
            )
            res = session.exchange(st, timeout_s=args.timeout)
            rows.append(
                {
                    "sequence": seq,
                    "ok": res.ok,
                    "reason": res.reason,
                    "roundtrip_ms": round(res.roundtrip_ms, 3),
                    "latency_us": res.decision.latency_us if res.decision else None,
                    "model_version": res.decision.model_version if res.decision else None,
                    "catalogue_version": (
                        res.decision.catalogue_version if res.decision else None
                    ),
                }
            )
    finally:
        session.close()

    report = {
        "schema": HIL_REPORT_SCHEMA,
        "port": args.port,
        "baud": args.baud,
        "frames": rows,
        "qualification_flags": {
            "training_approved": False,
            "real_input_qualified": False,
            "safety_qualified": False,
            "command_admission_qualified": False,
        },
    }
    print(json.dumps(report, indent=2))
    return 0


__all__ = [
    "HIL_REPORT_SCHEMA",
    "HilExchangeResult",
    "HilSession",
    "HilTransport",
    "LoopbackC11HilTransport",
    "SerialHilTransport",
]


if __name__ == "__main__":
    raise SystemExit(_main())
