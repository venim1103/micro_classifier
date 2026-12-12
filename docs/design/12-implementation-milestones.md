## 12. Implementation Milestones

### Active Priority Order: Generic STM32 Cortex-M55 Classifier Harness (2026-12-11)

Following user direction ([REVIEW.md §488][harness-pivot-review]), the primary
product goal is a **reusable training-to-firmware harness for minimal typed
decision modules running on the STM32N657** (starting directly on the
Cortex-M55 CPU with a clean upgrade path to the Neural-ART NPU). The ground
rover is **Demo Task #1** used to exercise and benchmark the harness, not an
end in itself.

With the portable ISO C11 rules + flank-memory baseline verified at `a3c7e56`
(bit-exact Python/C11 wire parity, Cortex-M55 QEMU `mps3-an547` execution at
`-O2`/`-Os`, and zero collisions across the 2-seed synthetic stress matrix),
further rover-heuristic tuning and standalone simulator-proof packages are
**frozen** unless they block a named harness or target gate. All existing
safety, qualification, and command-admission flags remain `false`, and host
controller safety ownership is unchanged.

**Active execution order (4 slices):**

1. **Slice 1 — Config-Driven Student Family & Training Harness (`train/`):**
   Define a reusable, STM32-friendly PyTorch student family (`MLP` and
   `Conv2D + ReLU + AvgPool + Linear` static trunks outputting `<= 256`
   features into typed `noul`/`choice`/`score` heads matching
   `MC_V0_HEAD_MAX_FEATURES` and `MC_V0_HEAD_MAX_OUTPUTS`). Support both hard
   ground-truth/oracle labels and soft teacher probability distributions
   (cross-entropy, KL divergence, optional Brier loss), deterministic
   train/val/test split manifests, post-hoc per-head temperature scaling, and
   accuracy/macro-F1/NLL/Brier/ECE reporting.
2. **Slice 2 — Dual Quantized Export (`export/`):**
   Export trained models into (a) a self-contained static INT8 C11 weight
   bundle (`const` arrays/descriptors) for direct Cortex-M55 CPU execution, and
   (b) a matching static INT8 QDQ ONNX trunk compatible with
   `export/st_compile.py` for later Neural-ART NPU compilation (lifting the
   untrained-only gate only under explicit trained-model schema checks).
3. **Slice 3 — Portable C11 Cortex-M55 Trunk Executor & Module Orchestrator (`firmware/`):**
   Add a zero-HAL, zero-heap ISO C11 quantized trunk executor
   (`firmware/micro_classifier_nn.{h,c}`) feeding directly into the existing
   `micro_classifier_heads.c`, `micro_classifier_assembly.c`,
   `micro_classifier_math.c`, `micro_classifier_history.c`, and
   `micro_classifier_codec.c` runtime. Verify PyTorch-vs-INT8-vs-host-C11-vs-QEMU
   `mps3-an547` (`-O2`/`-Os`) parity, static stack bounds (`.su`), and `.text`/RAM
   budgets with a clean swap-in boundary for ST's Neural-ART `ll_aton` runtime.
4. **Slice 4 — End-to-End Proof on Demo Task #1 (Rover) & STM32 HIL Readiness:**
   Train, quantize, export, and evaluate a compact (`< 32 KiB` INT8) 3-question
   rover classifier through the generic harness side-by-side against the frozen
   `a3c7e56` rules baseline, demonstrating that swapping task weights requires
   zero core C11 runtime edits. Prepare a minimal UART/USB hardware-in-the-loop
   (HIL) bridge so a PC host simulator can drive the compiled STM32N657 module
   before physical rover assembly.

**Parallel & deferred tracks (explicitly gated):**

- **Hardware & ST toolchain (M1a/M1b, user-side):** Installing ST Edge AI Core
  4.0.1 (`/opt/st-tools`) and bringing up a **NUCLEO-N657X0-Q** (`MB1940`)
  board unblock real Neural-ART NPU compilation and on-silicon HIL/timing
  measurements, but no longer block Cortex-M55 CPU training, INT8 export, C11
  inference, or QEMU verification.
- **Teacher distillation (M3, deferred until semantic/vision tasks require a teacher):**
  Demo Task #1 uses deterministic simulator oracle labels (`sim/navigation.py`),
  not LLM teachers. When adding perceptual/semantic/camera questions, retain
  existing pinned `d3-mini`/`d3-flash` loaders and audit newer Oct–Dec 2026
  open candidates (`baselabs/elephant-1`, `baselabs/mammoth-1`,
  `perplexity-ai/pplx-decider-flash-v1.3`, `perplexity-ai/pplx-decider-v1.3`,
  `t-tech/T-Decision-1`) for training-data provenance and TypeSafe Jev
  non-contamination (§10) before any download or labeling use.
- **Frozen audits:** Keep SC18-v0 and further synthetic arithmetic/certificate
  audits frozen; retain all prior records, limits, and verdicts untouched.

---

### Prior Priority Order (2026-11-05, Superseded by 2026-12-11 Harness Reset)

The user requested a priority reset after reviewing progress against the original
milestones. The next product deliverable is a **qualified simulation rules baseline**
for the existing three-question rover pilot, not another isolated arithmetic or
runtime-identity package. [Review §144][priority-reset-review] records the decision,
the deferred audit authorization and unchanged evidence limits. M0-M6 below remain
the roadmap; host tooling completion is not task-quality or deployment completion.

Current planning checkpoint: the [baseline admission brief (§145)][baseline-admission-review]
is prepared in §7 and its separately approved conditional input/wire/rejection
increment is complete ([§146][c1-wire-rejection-review]). It emits no usable `OK`
recommendation; source qualification and startup/actual command/fallback admission
remain decisions, not completed runtime gates. D4's prospective evaluation stays
separate and unapproved. No runtime profile, threshold or source verdict is adopted;
the four-position fixture verification scope is spent, not renewed by this status.

The source/startup/command contract in §7 is adopted as requirements only
([preparation §151][source-command-admission-review], adoption §152): five evidence
obligations, an explicit simulation guard boundary and candidate startup/map/
fallback/work limits. That requirements adoption alone satisfies no evidence
and authorizes no implementation/run scope.
The separately approved isolated discrete motion core is implemented and its
sixteen fixed controls pass ([§153][admission-motion-core-review]): three of four
positions used, 54 producer/35 reference entries total, zero new-family C1/source/
runtime queries. The one default-root renewal is spent. This supplies conditional
ideal motion enclosures only, not native arithmetic/registration or S1-S5
qualification. The additive path-cell kernel and twelve fixed controls are
complete (§155). The discrete-path/wall adapter and exact actual-wire/source-
word interval boundary now pass 24 and 16 fixed controls respectively (§156).
The actual-frame motion bridge (§157), complete-history registration bound
(§158), registered-prefix cylinder consumer (§159) and optional discrete-path
point margins (§160) each pass sixteen controls. Their current-frame command/
point-margin composition (§161) now passes sixteen controls; the required
new-source root gate passed 2,417 tests plus the known xfail/71 warnings. The
test-only startup/domain follow-up (§162) adds four controls and passes its root,
2,421 plus the same known xfail/71 warnings, with all production bytes unchanged.
Prior spent standalone scopes remain spent. Isolated owned initial-body/setup
content is now implemented (§163), sixteen controls/root 2,437 plus known
xfail/71 warnings, all earlier nodes exact. Conditional initial-rest startup
composition (§164) now passes sixteen controls/root 2,453 plus the same xfail/71
warnings, all earlier nodes exact. Isolated normal-command mapping (§165) passes
24 controls/root 2,477 plus the same xfail/71 warnings. The derived-command/source-
motion join (§166) passes 24 controls/root 2,501 plus the same xfail/71 warnings;
all prior nodes and mapper bytes unchanged. Conditional normal-request content
(§167) passes sixteen controls/root 2,517 plus the same xfail/71 warnings; all prior
nodes exact, identifiers/source/uniqueness still unqualified. Conditional exact
request matching/nominal-expiry rejection (§168) passes sixteen/root 2,533 plus
the same xfail/71 warnings, all earlier nodes/mapper unchanged. Current source/
frame/motion request recheck (§169) passes sixteen/root 2,549 plus the same xfail/
71 warnings. Current matched request/path-margin composition (§170) passes
sixteen/root 2,565 plus the same xfail/71 warnings, all earlier nodes/mapper exact;
declared request/C1 capture-content check (§171) passes sixteen/root 2,581 plus
the same xfail/71 warnings, prior nodes/mapper exact. Owned capture/current-request
path composition (§172) passes sixteen/root 2,597 plus the same xfail/71 warnings,
prior nodes/mapper exact. Isolated straight capture/reference-pose correspondence
(§173) passes sixteen/root 2,613 plus the same xfail/71 warnings, prior nodes/mapper
exact. Opt-in owned capture/request/straight-pose join (§174) passes sixteen/root
2,629 plus the same xfail/71 warnings; defaults/83 other source nodes/320 old tests/
mapper unchanged. The admission dependency map is complete (§176). Recorder-owned
latest-event request preparation (§177) passes eight controls/root 2,637; actual
current-owner retained-request rechecking (§178) passes sixteen/root 2,653, both
with the same known xfail/71 warnings and all four positions spent. S2 owned event
ID/cadence/delivery rejection (§179) passes sixteen new and 24 adjacent controls;
root 2,669 plus the same known xfail/71 warnings. Three of four positions used;
unused fourth is not follow-on scope. Next independently supported source/coverage/
setup/error/timing evidence and then guard/executor dependencies, not the old loop
or a matching-hash permit;
retain complete motion/error/profile and actual source/native/pose/range/clock/
request/expiry/executor/task-quality qualification gates.
Geometry stays offline, never command selection.
These conditional prerequisites
admit no full guard, normal profile, usable trial or new study episodes.

1. **Baseline admission brief first (F21/M2; Tasks 6/9).** Prepare one concrete
  candidate and reviewable acceptance/evaluation checklist from existing evidence.
  Retain the coverage-first direction: propose the sensing/input/retention profile
  needed for the maneuver questions, rather than assuming the original single view
  observes hidden obstacles. C1 may inform the proposal but is not an adopted or
  buildable hardware profile. For each question, map required coverage, return,
  motion/registration, body/domain and goal evidence to an answer or explicit unknown.
  List unresolved premises with the specific decision/evidence needed to close them.
  Propose a scenario matrix covering clear/obstacle/corridor/slalom, missing/occluded
  returns, floor/height, turning/delay/staleness and the existing ambiguity cases.
  State proposed coverage, false-clear, collision/timeout and grouping criteria;
  useful answered coverage matters, so always rejecting is not task-quality success.
  Exit: one candidate, a three-question evidence/unknown table, a bounded evaluation
  proposal and an explicit approval/blocker list. No new profile or threshold is
  adopted by preparing the brief, and no new logs/episodes are required to write it.
2. **Approved simulation implementation and evaluation (F21/M2).** After the brief's
  required decisions and exact code/test/run scope are approved, implement the
  smallest complete rule-to-wire-to-host-control slice using existing interfaces.
  Preserve negative baselines and ambiguity regressions; do not tune against a run
  or count synthetic fixture success as representative quality. First verify the
  approved evidence/rejection behaviour, then perform separately bounded closed-loop
  evaluation against prospectively agreed criteria. Quarantined logs are not an
  accepted cohort; new episode/data/split work needs its own scope. Exit: documented
  useful task performance and failure/coverage evidence on the agreed simulation
  domain, not physical qualification or an unconditional clearance guarantee.
3. **Hardware/toolchain readiness in parallel (M1a/M1b; Tasks 14/15).** User-side
  licensed ST tool installation and DK/ToF procurement unblock real compilation and
  physical sensor/board work. Plan approved rover-relevant compiler probes and later
  sensor/board measurements; do not fabricate timing, power, memory fit or fidelity
  from host objects. Installation, purchases and hardware/data access stay separately
  authorized user-side actions. No large labeling job precedes deployment feasibility.
4. **Native and board integration after the relevant gates (Tasks 13/15; M5).**
  Reuse the codec/history/math tooling, but implement and verify the actual approved
  decision path before calling it module firmware. A Python wire loop is not on-device
  inference. Host actuation/interlocks/fail-safes remain independent; linked target,
  timing/memory/transport and arena evidence are distinct gates requiring approval.
5. **Learning only for a justified question (Tasks 10-12; M3/M4), then expansion.**
  Keep learned prediction/camera questions, teacher labeling and distillation deferred
  until the task needs them and reviewed evidence/data/splits plus deployment gates
  are ready. Restore/verify teacher assets only under an approved scope. The current
  deterministic question bundle is not a reason by itself to train a student; a
  second embodiment remains M6, not an active dependency of the rover baseline.

Freeze further general arithmetic/certificate/trusted-runtime audits as the default
next work, including the unstarted SC18-v0 process. Retain their results, failures,
guards and unresolved verdicts. Reopen a specific issue only when it blocks a named
baseline/deployment acceptance gate, with a discriminating check and bounded scope;
required numerical/source evidence is not waived by this scheduling decision.
The user-approved SC18-v0 scope remains recorded and unspent, but deferred; it needs
an explicit priority-reactivation decision before execution, and scope changes need
approval. No audit outcome is adopted as a correctness or consumer claim.

This decision changes priorities and the next planning deliverable only. It approves
no runtime/default/input/target change, new fixture/run budget, collection/labels/
dataset/split, metric/risk policy, training/dependency/download or hardware action.
Preserve the current catalogue, host safety ownership, quarantine, abstention and
all existing qualification gates. Review the baseline brief before expanding scope.


### Validated Improvement Queue (2026-11-05)

The user requested validating the imported architectural review and adding
supported improvements to the plan. [Review §148][architectural-improvement-review]
records source/report/primary-source checks, corrections and evidence gaps.
The following planning items are accepted without replacing the active priority
order above. They are not implemented or qualified, and provide no new code,
fixture/run, collection, model/dependency or hardware authorization.

| Item | Priority / Trigger | Exit Condition Before Adoption |
| --- | --- | --- |
| I1: Sensor response and coverage qualification | Active F21/M2 input/source admission, alongside the baseline's startup/actual-command decisions. | Independently supported zone/return/status/error, mounting/timing and swept-region coverage contract; retain normal-cylinder, slender, masked/occluded and delayed aliases and explicit unknowns. A footprint/frustum model is a candidate, not guaranteed detection or a selected 5.6-degree zone. |
| I2: Public documentation clarity | Complete (documentation only, 2026-11-06); independent of source/command admission. | The [public introduction][public-doc-readme] provides a labelled architecture diagram, maturity matrix, safety/licensing boundaries and links to the existing detailed documents and APIs. REVIEW.md §150 records verification and historical README recovery. No baseline, deployment or execution gate is cleared. |
| I3: Caller-owned head scratch | Native/board integration only if the selected deployment uses this head or a named memory gate requires it. | Explicit ownership/capacity/non-overlap and unchanged atomic-output contract; retain the existing partial-sum reference and cancellation/parity controls. Measure current hard-float callee and complete-call-chain/interrupt stack plus caller RAM. Moving storage is not total-RAM reduction; no less-than-128-byte target or RTOS-fit claim is adopted. |
| I4: Qualified target-specific optimization | Actual deployed-path profiling/numerical gates justify a separate fp32/fixed-point/MVE candidate. | Keep the high-precision reference; establish justified error, decision/confidence/wire/rejection parity and measured target cost with applicable host/sanitizer/Arm/linked-board gates. Native double is supported; neither mandatory fp32 nor removal of all `libm` dependencies is a requirement. Preserve the known QDQ xfail and existing bounds. |
| I5: Exact prompt representation improvements | Deferred until a justified learned question needs teacher work and the assets/use scope are approved. | Compare any whole-frame-reference draft with existing exact row interning; reconstruct every original field/type/mask/age and identity, and measure complete requests at the unchanged 2,048-token ceiling after approved asset restoration/verification. Integer units require a separately qualified source/schema/precision contract, not rounding existing float inputs. No 70% saving or budget/quality success is assumed. |

The current conditional C1 input/wire adapter still always rejects; it is not
a qualified baseline. Unknown outside supported sensing/motion/return evidence
remains an admission rule for the existing geometric question meanings, not a
redefinition of `clear_sector` or a narrower task chosen to hide blind spots.
Sensor response details and current deployed stack/latency are still evidence
gaps. The old soft-float build tables remain historical (§70 F22/§71), not
current M55 sizing measurements. See §7/12's original baseline and deployment
gates before implementation. Do not reopen general arithmetic audits, restore
teachers or collect episodes merely because these improvements are now queued.


### Historical Milestone Context Through §143

Recorded checkpoint (2026-11-05, REVIEW.md §143): the active
three-question rules contract resolves F19, not M2 task quality. The remaining
critical step is F21 sensor/scene evidence qualification before data collection,
then a qualified closed-loop rules baseline. Privileged simulator truth is permitted in principle
for future geometric/predictive labels, never as student input. Observation-only
human review remains for semantic/real-world data; all existing logs stay
quarantined. This does not approve collection, label import, splits, training,
Gaussian risk budgets or a sensor/hardware safety claim. Fictional mounting and
opt-in ego-error assumptions are now approved for implementation/tests (§7,
REVIEW.md §74), not representative data or physical qualification. ST tool install,
teacher provenance request and board procurement remain user-side actions.
The nominal 15 Hz acquisition/variable-age portion of F21 is now implemented
(§7, REVIEW.md §73), followed by synthetic floor/height returns and opt-in ego
errors/delay (§74). Remaining gates are reviewed scene coverage, sensor fidelity
and a qualified floor-aware rules baseline, not more reference-math tooling.
The first heuristic wire baseline is now measured (§7, REVIEW.md §75): four
successes, two collisions, two timeouts and 25 clear/blocked reference mismatches.
It remains unqualified; further collection or evidence-policy changes need review.
The registered candidate also remains unqualified (§76). Full-input aliases
demonstrate normal cylinders hidden from turning sweeps even with ideal inputs.
Following the user's coverage-first choice, the C1 prototype and controlled
synthetic qualification now include continuous-center exclusion, ideal occlusion
checks, an optional straight capsule and an explicit two-phase curved tube
(§7; REVIEW.md §§78-84). These are conditional fixture results, not an adopted
runtime sensor/input profile or task-quality clearance. Independent domain/
return/error evidence, required numerical qualification and representative task
quality remain open. Do not collect task diagnostics or integrate the prototype
merely because its synthetic checks pass.
The one-segment allowance and outer-versus-inner evidence checks are complete
(§7; REVIEW.md §85). The user then approved a separate staged positive-witness/
question-level synthetic package (§86). Both stages now pass (§87): conditional
occupied-return witnesses and conservative three-question candidate admission.
The bounded package is complete, not a qualified runtime question baseline.
The approved object envelope, no-collection/runtime boundaries and physical/
numerical/task-quality gates remain unchanged.
A design-only C1 input/evidence proposal is now prepared (§7; REVIEW.md §88).
It recommends a module-local latest-batch/relative-frame boundary, identifies
missing registration/domain/body evidence and specifies a separate bounded
synthetic compatibility package. That package was separately approved and is
now complete (§89), with conservative source-scale and arena-axis preservation.
No runtime profile, evidence source, collection or integration is qualified or
adopted by either the design draft or its synthetic compatibility checks.
The design-only simulation-first source plan is now prepared (§7; REVIEW.md
§90). It separates candidate input from private truth, proposes exact payload/
event binding and invalidation, and limits any next audit to source consistency,
not task decisions. The subsequently approved audit package is now complete
in `04492d7` / `d483d14` (§91): 32 cases, 31 audit calls, three reused scenes
and zero audit coordinator queries. It checks declared records, not producer authority or live
input qualification. The proposed producer-owned synthetic recorder is not
approved by the audit's completion. The separately approved private recorder is
now complete in `76aa712` (§92), with 16 cases, three reused scenes and zero
decision queries. Its owned event/binding records are fixture provenance, not
physical or dynamics qualification. The separately approved tests-only conditional
composition is now complete in `0c3de54` (§93): 16 cases, four reused scenes,
eight coordinator calls and at most six motions per call. Source and existing
tests remain unchanged; oracle-assisted fixture admission is not runtime policy.
The separately approved design-only motion-source contract is now prepared
(§7; REVIEW.md §94): a proposed bounded constant-twist owner, interval-ending
host semantics, independent arithmetic evidence and distinct motion/wire
verdicts. It is not adopted as a normal input contract. A four-scene/16-case,
zero-query private prototype was separately approved and is now complete in
`fe21517` (§95). It owns bounded events and provides independent zero-heading
straight reference bounds; curves/rotated headings and changed wire/goal values
remain unresolved. No normal profile/runtime adoption or source qualification
follows. The separately approved design-only curved/rotated reference contract
is now prepared (§96): exact rational integral/tail, distinct clocks and circular
heading conventions, separate implementation-error evidence and conservative
three-way comparison. It is not adopted as a normal input or producer-error
contract. The separately approved reference-only helper is complete in
`1bb89fe` (§97), with 16 cases, four reused scenes and zero question queries.
It encloses mathematical references only; old motion/source verdicts and all
qualification flags remain unchanged. The separately approved design-only
primitive-error evidence plan is now prepared (§98), with ten proposed operation
rows, supported-domain/evidence identity requirements, accumulated-error and
goal-only normalization rules. It adopts no allowance and qualifies no primitive.
The separately approved ten-row read-only implementation identity/source audit
is complete (§99): current project/wrapper/native identities and specific gaps,
not uniform primitive-error guarantees or producer qualification. The separately
approved same-row primary-source review is complete (§100), identifying scalar,
wrapper/dispatch semantics and accuracy-policy limits without numerical runs
or source-package acquisition. Matching-build/FP/domain and uniform-error
qualification still remain. The separately approved documentation-only protocol
preparation is complete (§101): worksheet fields, Q0-Q5 gates and ten proof/stop
rows, accounting/invalidation and proposed acceptance controls. No gate was
adopted or executed and no primitive allowance was justified. The separately
approved CPython P1-P3/P7 correspondence dossier is complete (§102): exact public
applied source/build metadata and float-slot text agreement, but no installed
source-to-executable, specialization/compiled-path or FP/error qualification.
Packaging sysconfig flag rewriting and differing build/runtime glibc package
versions are explicit evidence limits. Next proposed, not approved: same-row
static source/executable path inspection, five named entries/64 KiB extraction
cap, no numerical/producer run, acquisition, environment change, proof/code/bound
adoption, collection or integration. That separately approved static package is
now complete (§103): named API mappings and source specialization alternatives,
not bound float/generated/live paths or numerical qualification. Next proposed,
not approved: a design-only controlled-arithmetic alternative for the same four
rows in the private synthetic producer, with compatibility/cost/proof/stop checks;
no implementation, adoption, numeric/fixture run, acquisition or integration.
That separately approved design-only proposal is now prepared (§104): explicit
word/RN64/remainder semantics, four traces, compatibility/tradeoffs and proof/
cost/stop checks. Its separately approved isolated prototype is now complete
(§105): exact word/RN64 operations and four traces with independent literal
fixtures, rejection and atomic stops. This is not producer adoption/parity,
numerical qualification or owner/runtime integration. Its separately approved
design-only dossier is now prepared (§106): eleven conditional correctness,
work/trusted-base/stop obligations, four-row closure and a paper acceptance
sequence. Its separately approved bounded local trusted-base review is now
complete (§107): Fraction rational paths and integer-header boundaries, not
native/build/live/work qualification. Its separately approved paper review is
complete (§108): eight conditional D0/R1-R5/O0/T0 derivations, including canonical
pairs and raw-residue representability under the declared profile, not accepted
proof or qualification. Its separately approved twelve-case scalar/trace
comparison is complete (§109): exact word/sign/correction agreement, not
all-domain/native/work qualification or runtime integration. Its separately
approved design-only owner contract is prepared (§110): word ingress/four-cell
consumers, distinct lane/event/clock/seal identity and staged-publication/work
gates, not adoption or qualification. Its separately approved private candidate
and bounded tests are complete (§111): eight reused cases/four scenes, sixteen
constructor attempt positions, 112 published events per complete invocation;
all old module AST nodes and qualification flags remain unchanged. Binding is
not independent motion/source/wire evidence. Its separately approved design-only
audit contract is prepared (§112): eight boundaries/eight future gates, four
anchor/content cases, noncircular trace and bounded event/codec/history checks;
native motion/relative transforms and source authority remain unresolved.
No auditor or numerical/fixture run occurred in that design-only scope. The
separately approved private auditor/tests are complete (§113): eight reused
cases/four scenes, eight constructors/64 published events and 32 auditor attempts
per complete invocation. Independent declared trace/event/codec/capture/copy
relations are checked without producer arithmetic or native replay; source
authority/native motion/goal/relative transforms remain unresolved. All old
module ASTs/defaults/flags/verdicts stay unchanged. The separately approved
design-only native gap/exit plan is prepared (§114): eight NF0-NF7 consumer rows,
four distinct evidence claims and six paper exit checks, not numerical/native
qualification. The separately approved design-only NF1 sinc contract and paper
feasibility argument are prepared (§115): exact stored-word target, signed zero,
real-pi Machin brackets, even-series remainder, conditional domain/work/width
derivations and isolated boundary. Its separately approved private helper/tests
are complete (§116) under the 32/8-term, 65,536-bit, twelve-position/24-attempt
limits. All old module ASTs/flags/verdicts remain unchanged; mathematical
enclosure is not installed-sinc accuracy or motion/source qualification. The
2,137-pass source gate plus known xfail is recorded, not task-quality evidence.
The separately approved design-only conditional review is prepared (§117):
ten SR0-SR9 obligations, decoder/interval/series derivations and a paper ledger,
not accepted proof or resource/native qualification. Stable global bindings,
counter coverage, ordinary-return publication and W0/TB0 remain explicit limits.
No source/test/run/flag/verdict change. The separately approved design-only
NF1 native-error bridge contract is prepared (§118): nine NB0-NB8 obligations,
recorded wrapper order, branch-specific symbolic error decomposition, conservative
comparison rules and six paper acceptance checks. No installed path/FP/error
evidence or allowance is refreshed/adopted. The separately approved read-only
five-row installed-path dossier is complete (§119), with a conservative 35,758
inspected text bytes within the 65,536-byte cap. File identities/source routes
are refreshed only as stated; selected loops/IFUNC, full build/FP contract and
uniform errors remain unqualified. No target import, native comparison, source/
test or verdict change. The separately approved design-only closure-route brief
is prepared (§120): native-error qualification versus a separate partial
mathematical RN64 candidate, with whole-cell/parity rules, cap/reuse limits and
eight decision gates. Recommend candidate design work only; neither route,
replacement, error/work allowance nor total completion is adopted. The subsequent
interval-to-word certificate/work preparation was separately approved and is
complete (§121): exact-cell search/verification, guarded work ledger, separate
interval/word claims and ten
acceptance obligations, with no route/proof/allowance adoption or source/test run.
The separately approved private prototype/tests are complete (§122): 28 cases,
24 word/17 enclosure/32 direct-cell/38 total-cell entries per complete new-entry
matrix, unchanged old ASTs and a fresh 2,165-pass gate plus known xfail. No
proof/allowance, native/source/work or consumer promotion.
The separately approved paper review is complete (§123): ten CW obligations,
conditional search/guard/publication arguments, attempted-work ledger and
trusted-base limits; no proof/error/work allowance or qualification acceptance.
The separately approved design-only certificate verification/trusted-base plan
is complete (§124): four distinct claims, exact pure-cell boundary, independent
checking/work/publication argument and nine proposed gates. No checker, proof,
allowance or qualification is adopted. Next proposed, not approved: isolated
private pure-cell checker/tests, sixteen reused positions/at most 32 checker
attempts per complete focused invocation and normal source gates, not binding/
target/live/native/consumer work or promotion. New tests call no word/enclosure/
producer-cell; unchanged default regressions need explicit gate approval.
That separately approved isolated checker/tests package is complete (§125):
eight-field content verification, sixteen reused positions/32 attempts per matrix,
independent cell reconstruction, fresh diagnostic reports and old AST/cap
preservation. Fresh gate: 2,181 plus known xfail/71 warnings; no proof/allowance
or V-bind/V-target/V-live/native/work/consumer qualification. Next proposed, not
approved: design-only conditional checker correctness/publication/work review,
not new imports/fixtures/runs/source changes/acquisition/integration or promotion.
The separately approved checker paper review is complete (§126): ten conditional
obligations, decoder/whole-cell/snapshot/guard/publication arguments and attempted-
work/trusted-base limits. No proof/allowance/VC/CT/resource or consumer acceptance.
Next proposed, not approved: design-only V-bind evidence/interface contract for
separately captured candidate and complete enclosure records, not capture/checker/
imports/runs/source edits/native inspection/acquisition/integration or promotion.
The separately approved V-bind contract preparation is complete (§127): separate
expected q/full candidate/full enclosure profiles, signed-zero/branch/interval/
work-copy correspondence, guarded verification/publication and nine proposed
evidence gates. Matching records are not target/live/resource truth; no capture,
checker, run, proof/allowance or VC5/CT4/consumer acceptance. Next proposed, not
approved: design-only capture/evidence/attempt-budget protocol, not acquisition/
imports/new fixtures/runs/source edits/implementation/integration or promotion.
The separately approved capture/budget protocol is prepared (§128): twelve slots,
12/24/12/24/32 entry ceilings per invocation, complete owned pools, companion-direct
origin and nonrefundable failure accounting; at most five verification/repair
invocations. User follow-up approves the next private fixture/checker/sixteen-control
package and normal source gates within those limits, not integration or promotion.
The bounded source package is complete (§129): isolated declared-binding checker,
owned twelve-slot companion capture and sixteen controls; old ASTs/caps preserved.
Gate 2,197 plus known xfail/71 warnings; five invocations exhausted, no further
capture/checker run. Declared correspondence is not V-target/V-live/resource or
consumer qualification; conditional guard/snapshot/work review remains a prerequisite.
That same-checker conditional review and concrete claim decision brief are now
prepared (§130): ten BR0-BR9 obligations and the logical ledger, with unchanged
source/tests and no new run. No correspondence/proof/trusted-base/resource or
consumer claim is accepted; next is the explicit claim/premise/evidence decision.
The separately approved design-only exact-content composition contract is prepared
(§131): J0-J7/CJ0-CJ7, typed joins, explicit no-cell zero path, fixed sixteen-control
map and unaccepted five-invocation prototype/affected-gate proposal. Source/tests
unchanged, no run or claim adoption; implementation and renewed gates need approval.
The separately approved private prototype/affected gates are complete (§132):
fixed sixteen controls, typed joins and no-cell zero branch; old ASTs/caps intact.
Gate 2,213 plus known xfail/71 warnings; five new invocations spent. Same-helper
conditional review/decision preparation continues without imports/new runs or
claim adoption; broader source/runtime/resource/consumer evidence remains blocked.
That conditional composition review and concrete isolation-versus-narrow-claim
brief are now prepared (§133): CO0-CO9, distinct ledgers and explicit missing
premise/target/live/resource/consumer decisions. No source/run/claim adoption;
§132's tested gate and exhausted execution budget remain unchanged.
The separately approved design-only target-inclusion content contract is prepared
(§134): independent same-q/stage reconstruction, TV0-TV9/TI0-TI7, explicit zero
branch and fixed sixteen-control/five-invocation future proposal. No checker/run/
integration/proof/claim adoption; prototype and affected gates remain unapproved.
The separately approved private target-content prototype is complete (§135):
independent full-stage reconstruction, fixed sixteen controls and unchanged old
ASTs/caps. Gate 2,229 plus known xfail/71 warnings; four of five positions used.
No target/native/source/work/consumer claim adoption or target-to-cell integration;
same-helper conditional review/decision preparation continues without new runs.
That conditional target-content review and concrete decision brief are prepared
(§136): TC0-TC9, exact phase/branch ledgers and explicit shared-premise/evidence
limits. Source/tests and the §135 gate are unchanged; no new run or claim adoption.
Retain isolation; claim acceptance or a next design-only join contract needs decision.
The separately approved design-only typed target-to-cell join contract is prepared
(§137): TJ0-TJ9/JI0-JI7, retained full stages/root/certificate, distinct limits,
zero/no-cell separation and fixed future JX controls/order/budget proposal. No
checker/import/run/claim adoption; prototype and affected gate renewal unapproved.
The separately approved private typed join and affected gates are complete (§138):
fixed sixteen JX controls, independent ownership/limits and exact full joins.
Gate 2,245 plus known xfail/71 warnings; four of five positions used, fifth unused.
Legacy pre-body reservation accounting repaired without old AST/cap changes;
same-helper conditional review/decision preparation continues without new runs.
That same-helper conditional join review and concrete decision brief are prepared
(§139): JO0-JO9, exact zero/series path ledgers, full target-to-cell implication and
explicit upstream/shared premises. Source/tests and §138 gate remain unchanged;
no imports/runs/claims. Retain isolation; only explicit claim/evidence or separately
approved next design-only scope decisions remain, not automatic integration.
The separately approved design-only premise/evidence worksheet is prepared (§140):
five upstream families and JO0-JO9 mapped to candidate evidence, proposed acceptance/
stop/invalidation conditions and explicit undecided verdicts. No imports/runs/source
refresh or adoption. Only named premise/evidence/claim or separately authorized
concrete evidence-direction decisions remain; isolation and source gate unchanged.
The separately approved U4 identity audit is complete (§141): one failed metaclass
probe plus one separately approved corrective process; four checker/Fraction
bindings and source/code-object metadata recorded, no checker or fixture calls.
Process-local observations do not close U4; all fifteen verdicts undecided, no
claim adoption or source-gate renewal. Further evidence/import work needs decision.
The separately approved compile-only comparison is complete (§142): one process,
one whole-module compilation and four historical code-digest comparisons, all
unequal. Source/version/filename/first-line metadata agree; cause and semantic
correspondence remain unresolved. No project import/execution or retry; approval
spent. All verdicts/gates unchanged; disambiguation requires a new explicit scope.
The separately approved design-only disambiguation protocol is prepared (§143):
SC18-v0 eighteen fields/typed constants, proposed one-process import/compile and
guarded node/byte/attempt/report limits. No representation/budget adoption or
execution; all historical mismatches and undecided verdicts remain. Future runner
and bounded execution still require explicit review/approval; isolation retained.
All broader gates stay unchanged.

| Milestone | Deliverable | Exit condition |
| --- | --- | --- |
| M0: Scope | Module role and first frame (rover proposed), interface contract v0, sensor set, question bundle with a label source per question, simulator, rejection policy, confidence semantics, licensing gate, European-sourcing definition, board | Open product decisions resolved for the pilot; control tasks decomposed into atomic questions |
| M1a: Compile-only proof, no board | ST Edge AI Core installed; minimal CNN/MLP export, INT8 QDQ, and NPU generation for both 1-D layouts, pooling and Gather placements, and one transformer block | Reports record epochs, software fallback, pool usage, and estimated cycles |
| M1b: Board proof | NUCLEO-N657X0-Q (`MB1940`, internal-SRAM-only, no external PSRAM) CPU HIL + NPU validation, golden vectors, timing at nominal clocks (and overdrive if configured per UM3417), signed cold boot from XSPI2 Octo-SPI NOR flash | Mapping and complete memory fit proven; target output comparison recorded |
| M2: Task-quality proof | Reviewed evaluation set, representative simulated and real pilot data, deterministic and supervised baselines | Bounded task has measurable value against simpler alternatives |
| M3: Distillation proof | Teacher bake-off on reviewed robot states (d3-flash in INT8 and d3-mini in BF16 on the 12 GB GPU; d3 in INT8 on two RTX 3090s when available), genuine cached teacher distributions, controlled student comparison, one closed-loop data round in simulation | Teacher supervision improves the chosen task or has a documented reason to retain it |
| M4: Quantized validation | PTQ/QAT decision, target parity, calibration, locked test, closed-loop scenario suite | Agreed quality, rejection, memory, timing, and energy gates met |
| M5: Host integration | Rover host integration over the interface contract, boot loading, fail-safe mapping, arena tests | Cold boot, interface robustness, and closed-loop arena gates verified |
| M6: Second embodiment | Mini-drone profile on an established flight stack (PX4 offboard or equivalent), or more tasks or bounded runtime-option scoring | Each profile or capability independently meets the same gates |

Use an untrained model and synthetic tensors only for export, mapping, and
timing smoke tests in M1a and M1b; they say nothing about classification
accuracy. Do not commit to a large labeling job before this deployment proof.

### M1a Host Preparation (Measured 2026-10-15)

Task 14's script preparation can proceed without ST tools. [Host tooling][m1a-script]
exports nine untrained CPU probes, not a student: temporal Conv in
`[1,96,128,1]`/`[1,96,1,128]` layouts, matching average-pooling variants, an
MLP over 32 synthetic values, 2x8x8 ToF and 3x64x64 camera probes, embedding
Gather before the height Conv, and one PyTorch transformer block (width 32,
four heads, eight positions). These are compiler experiments, not frozen
architecture/input profiles. Equivalent layouts share weights and logical
data. Pool/Gather outside the graph is for eventual M55 preprocessing, not
a hidden deployed host encoder.

All models are CPU-resident, eval-only and gradients disabled. ONNX checker
and fixed positive input/output shapes gate opset 13 exports; the transformer
uses opset 17. The legacy exporter is intentionally selected for compatibility
and emits deprecation warnings. Signed INT8 QDQ uses symmetric per-channel
weights and asymmetric activations on Conv/Gemm/MatMul; other operators may
stay floating point. This is not a fully integer transformer claim. Standard
ONNX shape inference avoids an ORT symbolic-Reshape assertion.

The [real report][m1a-report] uses weight seed 0, 16 synthetic calibration
samples at seed 1 and eight evaluation samples at seed 2. These are not
representative calibration, reviewed labels or locked task splits. Software
versions, source/array/artifact hashes, shapes and operators are preserved.
All 27 ONNX artifacts were hash-verified under ignored
`export/artifacts/m1a-cpu-20261015/`. Report SHA-256:
`5b5b37e51c92e7ea26de7f75a6a10d094753ad9c46925f26f47f047071207804`.
Maximum float ONNX versus PyTorch difference was 4.77e-7.

| Probe | Parameters | QDQ vs Float Max Abs Error | RMSE |
| --- | --- | --- | --- |
| temporal height / width | 10,440 each | 0.059484 | 0.001650 |
| height / width plus pool | 10,440 each | 0.001655 | 0.000309 |
| state MLP | 2,368 | 0.071372 | 0.007670 |
| ToF | 10,872 | 0.001434 | 0.000364 |
| camera | 11,088 | 0.001964 | 0.000372 |
| Gather inside | 35,016 | 0.018142 | 0.003246 |
| transformer | 8,544 | **0.206992** | 0.010153 |

The 0.15 maximum-error diagnostic is a test-only plumbing bound, **not an
approved task-quality threshold**. The transformer exceeds it; no INT8
numerical qualification follows. Another seeded fixture also failed at
0.264466 with three calibration samples and 0.245311 with 16. Stop this tuning
path for now: retain the expected numerical failure rather than increasing
the bound. Float export and QDQ execution do succeed.

Verification: 133 repository tests passed plus one explicit transformer
expected failure; Ruff lint/changed-file formatting and editor diagnostics
passed. No new dependencies, downloads, training or GPU job. Actual ST
generation, epoch/fallback/pool/cycle reports and full memory fit are blocked
on the absent pinned ST toolchain; M1a is **not passed**. No target parity,
latency, energy, firmware or board validation follows from host export.

#### ST Compile Runner Preparation (2026-10-15)

[The runner][st-compile-script] consumes the host manifest. Read-only planning
checks schema, safe unique case names and all artifact hashes. Execution is
opt-in, rechecks plan/input identity, requires an exact ST release and fresh
output root, and records executable SHA-256 and `--version`/`--tools-version`
logs. This hashes the executable, **not the complete vendor installation**.
It does not download tools, accept licences or assume unknown versions work.

Commands follow the [ST 4.0.1 CLI][st-cli-401] and [compiler primer][st-npu-primer-401]:
`stedgeai generate --model <QDQ> --target stm32n6 --st-neural-art
profile-internal-memories-only--default`, with separate output/workspace paths
and verbosity 2. QDQ never goes directly to `atonn`. Vendor internal-only pools
are not our final SRAM/linker partition. No validation, loader, flashing or
board command is used; generated probe code is not firmware integration.

Case failures preserve logs and allow other cases to proceed; interruption
stops the matrix. A POSIX process-group timeout prevents orphaned compiler
descendants. Raw files are retained and hashed; symlinks are recorded without
following them. A zero exit also requires the documented generation report
and C-info JSON. Success is only `generated_reports_pending_review`, with M1a,
board and metric-review flags false. Actual epoch/fallback/pool/cycle fields
must be reviewed from real reports; no parser fabricates them. Custom profile/
CSV instrumentation waits for the supplied release and its actual output.

Verification: a real nine-case CLI dry plan invoked no ST process and created
no compiler output. Eighteen mocked runner tests cover tampering, reuse,
version rejection, launch failure, missing reports, nonzero exits, timeouts,
interruption and matrix continuation. The full suite has 151 passes plus
the known transformer expected failure; lint/format and editor checks pass.
Mocks are not vendor compatibility or compilation evidence. ST tools and
Task 14's actual M1a exit remain blocked.

**Updated 2026-12-12 (REVIEW.md §500):** Start M1b on the
[NUCLEO-N657X0-Q][st-nucleo] (`MB1940`, `STM32N657X0H3Q`). It uses the same
`STM32N657X0H3Q` silicon (Cortex-M55 + Neural-ART NPU + 4.2 MB contiguous
SRAM) as the Discovery Kit, includes 512-Mbit Octo-SPI NOR flash on XSPI2 for
cold boot, and has **no external PSRAM**, matching the internal-memory-only
inference constraint by construction. Note that ST's legacy standalone DK
validation applications (`Projects/STM32N6570-DK/Applications/`) assume the
[STM32N6570-DK][st-dk] BSP and external RAM unless disabled, so on the Nucleo
board start with our zero-HAL C11 HIL runner (§15) over STLINK-V3EC VCP and
pair it with `stedgeai` `profile-internal-memories-only--default` (ensuring no
`.mpool` entry targets absent `0x90000000` PSRAM) or ST's NUCLEO-N657X0-Q
STM32Cube AI Studio validation flow. The [STM32N6570-DK][st-dk] remains an
optional secondary target if on-board LCD/camera/PSRAM evaluation is needed
later.

Stop or revisit the design if a simpler rules-based model already solves the
task, the small student cannot meet reviewed task quality, or required CPU
fallback makes the agreed latency/memory budget unattainable. Move to a larger
target or revise the capability requirement explicitly rather than relabel an
off-device dependency as microcontroller inference.

[harness-pivot-review]: ../../REVIEW.md#488-priority-reset-generic-stm32-cortex-m55-classifier-harness-plan-2026-12-11
[baseline-admission-review]: ../../REVIEW.md
[c1-wire-rejection-review]: ../../REVIEW.md
[source-command-admission-review]: ../../REVIEW.md
[admission-motion-core-review]: ../../REVIEW.md
[priority-reset-review]: ../../REVIEW.md
[architectural-improvement-review]: ../../REVIEW.md
[public-doc-readme]: ../../README.md
[m1a-script]: ../../export/m1a.py
[m1a-report]: ../../export/reports/m1a-cpu-20261015.json
[st-compile-script]: ../../export/st_compile.py
[st-cli-401]: https://dev.st.com/edge-ai-docs/st-edge-ai-core/4.0.1/en/docs/user-manual/core-cli.html
[st-npu-primer-401]: https://dev.st.com/edge-ai-docs/st-edge-ai-core/4.0.1/en/docs/user-manual/core-neural-art-compiler.html
[st-nucleo]: https://www.st.com/en/evaluation-tools/nucleo-n657x0-q.html
[st-dk]: https://www.st.com/en/evaluation-tools/stm32n6570-dk.html
