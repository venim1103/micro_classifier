# micro_classifier

A reusable training-to-firmware harness for minimal typed decision modules
targeting the STM32N657 (starting on the Cortex-M55 CPU, with an upgrade path
to the Neural-ART NPU). It explores Jev-like typed answers (`noul`, `choice`,
`score`) and probability distributions over a binary wire contract, using a
ground rover pilot as its first demonstration task and baseline harness.

**This is research tooling, not deployed robot firmware.** The simulator,
provisional protocol, portable C11 references (including a deterministic rover
baseline and zero-HAL INT8 trunk/HIL scaffold), config-driven student training
harness (`train/`), and host export/teacher tooling work on synthetic demos and
QEMU `mps3-an547`; reviewed task datasets, ST Edge AI Core NPU compilation,
qualified models, and physical STM32 board measurements do not yet exist.

## The Rover Pilot

The active catalogue contains three questions:

| Question | Type | Ordered options |
| --- | --- | --- |
| `path_blocked` | `noul` | false, true |
| `clear_sector` | `choice` | left, centre, right, none |
| `speed_tier` | `score` | 0, 1, 2, 3 |

`mode` is excluded and remains unlabeled. The [provisional contract][protocol]
uses catalogue 1, model version 0 (no trained model), and requires all three
answers for `OK`. Host state frames are 92 bytes; complete active-catalogue
decision frames are 100 bytes. Legacy four-question frames remain compatibility
fixtures, not the active pilot. ToF and history are module-side inputs, not
part of the host state frame. CRC detects corruption, not authentication.

Rejection, fault, missing or late decisions are not usable recommendations.
One-hot diagnostic outputs and codec-derived confidence are not calibrated
correctness probabilities or proof of clearance.

## Architecture and Ownership

```mermaid
flowchart LR
    subgraph Diagnostic["Implemented: diagnostic simulation on the host"]
        Sim["Python rover simulator"] --> Obs["Sensor and ego history"]
        Obs --> Rules["Diagnostic Python rules"]
        Rules --> Wire["Python wire codec"]
        Wire --> Control["Simulated host controller"]
        Control --> Sim
    end
    subgraph Planned["Planned: board deployment, not implemented"]
        Sensors["On-module perception"] --> Module["STM32N657 decision module"]
        Host["Robot controller"] -->|"ego state"| Module
        Module -->|"recommendations only"| Host
        Host --> Actuation["Actuation and independent fail-safes"]
    end
```

The host-tested C libraries are separate references, not linked board firmware
or a hidden C implementation of the Python simulation loop. The experimental
C1 input/wire path is fixture-only and emits rejection/fault diagnostics, not
usable `OK` decisions; it is not the normal sensor profile or a maneuver executor.

The robot's own controller retains actuation, inner loops, interlocks and
fail-safes. Module output or silence must never cut a drone's motors in flight.
An on-device feature must actually run on the module; host simulation and
teacher inference do not establish on-device capability.

## What Exists

| Area | Implemented | Not Established |
| --- | --- | --- |
| [Rover simulator][rover] | Seeded CPU dynamics, synthetic 8x8 point-ray ToF, noise/dropout/delay, masked history and wire export. | A VL53L8CX emulator, physical error bounds or representative task quality. |
| [Diagnostic rules][rules] | Observation-based heuristic and simulated wire/control loop, with retained failure and ambiguity cases. | Qualified clearance, calibrated confidence or safe closed-loop performance. |
| [Coverage and navigation studies][diagnostics] | Conditional synthetic C1 experiments and an [ideal-geometry reference][navigation]. Unknown evidence abstains. | Qualified input sources, physical coverage or a complete admitted baseline; identical-input counterexamples remain. |
| [Protocol][protocol] and [C references][firmware] | Python/C codecs, CRC, stream recovery and 100-byte catalogue-1 student frames (`model_version >= 1`); C state history, decision math, artificial heads, zero-HAL INT8 trunk executor (`micro_classifier_nn.{h,c}`), framed HIL runner (`micro_classifier_hil.{h,c}`), `pyserial`/loopback bridge ([`hil_bridge.py`][hil-bridge]) and QEMU `mps3-an547` checks (`-O2`/`-Os`). | Physical NUCLEO-N657X0-Q UART/USB execution, measured board timing/stack under full load, or production firmware integration. |
| [Review and evaluation tooling][teacher-tools] | Blank observation-only review packets, fake-teacher cache tests, synthetic metrics and declared split-overlap checks. | Reviewed task labels, accepted dataset/families, locked task splits or qualified models. |
| [Teacher tools][teacher-tools] | Pinned Decision 3.0 and Vela loaders, numerical/resource validators and exact prompt drafts. | Live-labeling or task-quality clearance. Cached assets need restoration/verification; full-history prompt budgets remain unresolved. |
| [Export preparation][export-tools] | Config-driven student training (`train/`), dual INT8 C11 weight bundle + static opset-13 QDQ ONNX exporter (`export/harness_export.py`), M1a probes and dry-run ST compile planning (`export/st_compile.py`). | Actual ST Edge AI Core 4.0.1 compilation (`stedgeai` / `ll_aton`), NPU epoch/cycle measurements or qualified transformer QDQ probes. |
| Student, demo tasks and HIL bring-up | Demo Task #1 rover student + feature ablation/DAgger (`train/rover_demo.py`, `sim/student_benchmark.py` with `--checkpoint` per-tick `0`-LSB parity, `lab.yml` `student-benchmark`), Demo Task #2 non-rover portability (`train/motor_health_demo.py`), and §15 NUCLEO-N657X0-Q bring-up quickstart ([§15][hil-quickstart]). | On-module Neural-ART NPU inference, physical NUCLEO-N657X0-Q board validation, task/safety qualification or any `true` qualification/admission flag. |

Slices 1–4 of the generic STM32 Cortex-M55 classifier harness and [§15][hil-quickstart]
bring-up guidance are implemented on `main` (verified on host C11, Cortex-M55
QEMU `mps3-an547`, and synthetic Cloud Lab runs). User-supplied ST Edge AI
Core 4.0.1 (`/opt/st-tools`) and physical **NUCLEO-N657X0-Q** (`MB1940`) board
readiness remain external gates for Neural-ART NPU compilation and on-silicon
HIL measurements; all qualification and command-admission flags remain `false`.
See [the milestones][milestones] and [§15][hil-quickstart].

## Development

Use the [development-container guide][container-guide] for CPU/CUDA profiles,
the Python environment, hash-locked dependencies, certificate trust and
user-supplied licensed tools. The default test suite uses synthetic fixtures
and requires neither model downloads nor a GPU. Repository verification is:

```sh
python -m pytest -q
ruff check .
git diff --check
```

Native sanitizer and Arm checks have their own tool prerequisites. Follow the
[workflow][workflow] for focused checks, changed-file formatting and current
execution limits before running commands. Model inference, new collection,
training and hardware access are separately scoped, not default test actions.
Prior bounded experiments do not authorize repeating them. Reports and logs
are not automatically accepted labels or datasets.

## Documentation

- [Design and contracts][design]: architecture, question meanings, interfaces,
  evidence requirements and milestone gates; detailed APIs are in the linked
  source and headers.
- [Review and evidence][review]: decisions, commands, measurements, failed
  checks, provenance and current handoffs. Historical results retain their limits.
- [Environment setup][container-guide]: reusable container, dependency and tool
  setup instructions.
- [Contributor workflow][workflow]: scope, verification, commits and approvals.

## Licensing

Repository code is licensed under [Apache-2.0][license]. External model weights,
release code, datasets and ST tools retain their own licences and access terms.
The repository licence does not establish third-party training-data provenance
or commercial-use clearance. Hosted Jev outputs are not a permitted training
or label source; see [the design's licensing boundaries][design] and the
[provenance review][review] before teacher or dataset work.

[protocol]: interface/protocol.py
[hil-bridge]: interface/hil_bridge.py
[rover]: sim/rover.py
[rules]: sim/rules.py
[diagnostics]: sim/diagnostics.py
[navigation]: sim/navigation.py
[firmware]: firmware/
[teacher-tools]: teacher/
[export-tools]: export/
[milestones]: docs/design/12-implementation-milestones.md#12-implementation-milestones
[hil-quickstart]: docs/design/15-nucleo-n657x0-q-hil-quickstart.md
[design]: DESIGN.md
[review]: REVIEW.md
[container-guide]: .devcontainer/README.md
[workflow]: AGENTS.md
[license]: LICENSE
