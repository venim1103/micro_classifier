# Research Review: Jev-like Classifier on STM32N6

Status: Independent review of [DESIGN.md](DESIGN.md) and the repository state.
Review date: 2026-10-13. Update 2 (2026-10-14, §12) covers the robot
decision-module clarification and an external AI analysis; it corrects F1, F2,
and §7.2 in place. Update 3 (2026-10-19, §70) is a whole-repository code,
design and process review. Section 71 records the subsequent independent code
repairs; product decisions remain deferred. Update 4 (2026-12-05, §474) is a
whole-repository static code, architecture and governance review at `c9e89bd`.
Scope: feasibility, verification of design claims, landscape changes, design
gaps, alternatives, risks, and concrete next steps.

Method:

- Read DESIGN.md, README.md, and the `.devcontainer` setup.
- Re-checked hardware and compiler claims against ST Edge AI Core 4.0.1
  documentation, ST product pages, and ST example projects.
- Re-checked teacher claims against Hugging Face model cards, usage documents,
  configurations, and the published custom model source.
- Established what "Jev" is from TypeSafe's documentation, API reference, and
  customer agreement.
- Surveyed recent open "Jev-style" models, tiny-NLP research, and published
  STM32N6 measurements.
- Ran local arithmetic and an ONNX export/INT8 QDQ check inside the devcontainer.
- After the review, with your approval, implemented and measured an INT8 Vela
  2.0 9B teacher loader on the devcontainer's 12 GB GPU (F2).

Not done, and why:

- No NPU compilation: ST Edge AI Core is not installed (`/opt/st-tools` is empty).
- No board measurement: no hardware attached.
- Teachers other than the INT8 Vela 2.0 9B were not executed: Vela and Decision
  models require `trust_remote_code`, i.e. running third-party Python, which
  needs code review and your approval per release.
- The PDF (Idea0.pdf) is not in the workspace, so PDF-derived statements in the
  design could not be rechecked against their source.

Estimates in this document are labelled as estimates. Everything else is cited.


## Reading Map

Historical wording and evidence limits are preserved in topic chapters.
Read the relevant chapter and newest checkpoint, not the entire archive.

- [Checkpoints 1-41][chapter-review-00]
- [Checkpoints 42-78][chapter-review-01]
- [Checkpoints 79-102][chapter-review-02]
- [Checkpoints 103-122][chapter-review-03]
- [Checkpoints 123-146][chapter-review-04]
- [Checkpoints 147-170][chapter-review-05]
- [Checkpoints 171-180][chapter-review-06]
- [Checkpoints 181-182][chapter-review-07]
- [Checkpoints 183-220][chapter-review-08]
- [Checkpoints 221-225][chapter-review-09]
- [Checkpoints 226-230][chapter-review-10]
- [Checkpoints 231-235][chapter-review-11]
- [Checkpoints 236-240][chapter-review-12]
- [Checkpoints 241-245][chapter-review-13]
- [Checkpoints 246-250][chapter-review-14]
- [Checkpoints 251-255][chapter-review-15]
- [Checkpoints 256-260][chapter-review-16]
- [Checkpoints 261-265][chapter-review-17]
- [Checkpoints 266-270][chapter-review-18]
- [Checkpoints 271-275][chapter-review-19]
- [Checkpoints 276-280][chapter-review-20]
- [Checkpoints 281-285][chapter-review-21]
- [Checkpoints 286-290][chapter-review-22]
- [Checkpoints 291-295][chapter-review-23]
- [Checkpoints 296-300][chapter-review-24]
- [Checkpoints 301-305][chapter-review-25]
- [Checkpoints 306-310][chapter-review-26]
- [Checkpoints 311-315][chapter-review-27]
- [Checkpoints 316-320][chapter-review-28]
- [Checkpoints 321-325][chapter-review-29]
- [Checkpoints 326-330][chapter-review-30]
- [Checkpoints 331-335][chapter-review-31]
- [Checkpoints 336-340][chapter-review-32]
- [Checkpoints 341-345][chapter-review-33]
- [Checkpoints 346-350][chapter-review-34]
- [Checkpoints 351-355][chapter-review-35]
- [Checkpoints 356-360][chapter-review-36]
- [Checkpoints 361-365][chapter-review-37]
- [Checkpoints 366-370][chapter-review-38]
- [Checkpoints 371-375][chapter-review-39]
- [Checkpoints 376-380][chapter-review-40]
- [Checkpoints 381-385][chapter-review-41]
- [Checkpoints 386-390][chapter-review-42]
- [Checkpoints 391-394][chapter-review-43]
- [Checkpoints 395-396][chapter-review-44]
- [Checkpoints 397-398][chapter-review-45]
- [Checkpoints 399-400][chapter-review-46]
- [Checkpoints 401-402][chapter-review-47]
- [Checkpoints 403-407][chapter-review-48]
- [Checkpoints 408-412][chapter-review-49]
- [Checkpoints 413-417][chapter-review-50]
- [Checkpoints 418-422][chapter-review-51]
- [Checkpoints 423-427][chapter-review-52]
- [Checkpoints 428-473][chapter-review-53] (existing archive path `428-432.md` retained for link stability)

Checkpoints 474 onward remain below. The original source bibliography is linked
under Sources.
[Original cloud harness handoff (§311)][cloud-harness-handoff] preserves
restart context; the newest checkpoint identifies next bounded work.
## Recovery and Document Layout (2026-11-09)

Following the user's reported crash, the live review was a 262,527-byte exact
prefix of checkpoint `c226192`; the test file preserved a 7,223-byte local
selection-retention insertion followed by a truncated checkpoint prefix. The
source edit was complete. Preserved all five live context/source files under
`.git/recovery-20261109-PmbQpU/`, then mechanically appended only verified missing
checkpoint tails. The local source and test edits remain uncommitted; syntax
compilation passed. No interrupted experiment result or full gate is inferred.

Current read-only observations: 16 GiB available memory, no swap in use; the
current container reports zero OOM/OOM-kill events and a peak of 5,403,422,720
bytes. These counters do not cover a previous container or establish the crash
cause. Workspace storage is 21 MiB, the user cache 65 MiB, Git 132 MiB; disk has
328 GiB free. No cache, setting, security control or user file was deleted.

Lossless reorganization: the former 13,046-line design is a 111-line reading map
plus 16 topic chapters; the former 18,389-line review is a short recent-checkpoint
view plus nine numbered archives. Every original section and bibliography
definition is retained. Relative links are rebased, historical heading aliases
preserved, and pre-existing conflicting reference definitions retain Markdown's
first-definition behavior. This reduces routine context reads; it is not proof
that document size caused OOM or that crashes are fixed.

Validation: the first local-only migration dry run rejected a pre-existing
conflicting reference label without changing project documents. After preserving
all definitions, the dry run and written-layout check passed: 30 Markdown files,
no new broken local target/anchor; one existing unresolved target is unchanged.
Section allocation conservation and whitespace checks passed. No code suite was
rerun for this documentation change. Recovery snapshots, complete pre-migration
documents and the migration/check utility remain in the local recovery directory.

After the split, editor reads still showed pre-migration review text while
terminal reads showed the written layout. Validation therefore uses the on-disk
files; a stale editor buffer must not overwrite the recovered layout. This
discrepancy is recorded without claiming it explains the original interruption.

Next: verify the interrupted selection-retention increment with its original
finite fixture limits, counting the interruption rather than assuming success.
All qualification/admission flags remain false. Future checkpoints belong here
briefly, with whole older sections moved through the reading map rather than
repeated historical handoffs.

## 311. Cloud Harness Handoff and Restart Prompt (2026-11-12)

[Complete unchanged checkpoint][review-311-315-preserved-0] is preserved in the archive.

## 312. Bounded Native ToF Postprocessing Recorder Retention (2026-11-12)

[Complete unchanged checkpoint][review-311-315-preserved-1] is preserved in the archive.

## 313. Bounded Retained Native ToF Postprocessing Matching (2026-11-12)

[Complete unchanged checkpoint][review-311-315-preserved-2] is preserved in the archive.

## 314. Closed Native ToF Postprocessing Delivery Publication (2026-11-12)

[Complete unchanged checkpoint][review-311-315-preserved-3] is preserved in the archive.

## 315. Supplied-Word Native ToF Noise-Addition Discrepancies (2026-11-12)

[Complete unchanged checkpoint][review-311-315-preserved-4] is preserved in the archive.

## 316. Intact Postprocessing Checkpoint and Topic Relocation (2026-11-12)

[Complete unchanged checkpoint][review-316-320-preserved-0] is preserved in the archive.

## 317. Matched Native ToF Noise-Addition Reports (2026-11-12)

[Complete unchanged checkpoint][review-316-320-preserved-1] is preserved in the archive.

## 318. Supplied-Word Native ToF Dropout Mask Correspondence (2026-11-12)

[Complete unchanged checkpoint][review-316-320-preserved-2] is preserved in the archive.

## 319. Matched Native ToF Dropout Reports (2026-11-12)

[Complete unchanged checkpoint][review-316-320-preserved-3] is preserved in the archive.

## 320. Supplied-Word Native ToF Clip/Selection Correspondence (2026-11-12)

[Complete unchanged checkpoint][review-316-320-preserved-4] is preserved in the archive.

## 321. Matched Native ToF Clip/Selection Reports (2026-11-12)

[Complete unchanged checkpoint][review-321-325-preserved-0] is preserved in the archive.

## 322. Intact Retention and Delivery Checkpoint Archival (2026-11-12)

[Complete unchanged checkpoint][review-321-325-preserved-1] is preserved in the archive.

## 323. Supplied-Word Native ToF Selected/Storage Residuals (2026-11-12)

[Complete unchanged checkpoint][review-321-325-preserved-2] is preserved in the archive.

## 324. Matched Native ToF Selected/Storage Reports (2026-11-12)

[Complete unchanged checkpoint][review-321-325-preserved-3] is preserved in the archive.

## 325. Cold Native Goal Computation Source (2026-11-12)

[Complete unchanged checkpoint][review-321-325-preserved-4] is preserved in the archive.

## 326. Native Goal Computation Acquisition Pairing (2026-11-12)

[Complete unchanged checkpoint][review-326-330-preserved-0] is preserved in the archive.

## 327. Closed Native Goal Computation Intake (2026-11-12)

[Complete unchanged checkpoint][review-326-330-preserved-1] is preserved in the archive.

## 328. Intact Goal-Prerequisite Review Archival (2026-11-12)

[Complete unchanged checkpoint][review-326-330-preserved-2] is preserved in the archive.

## 329. Typed Bounded Native Goal Computation History (2026-11-12)

[Complete unchanged checkpoint][review-326-330-preserved-3] is preserved in the archive.

## 330. Default-Off Native Goal Recorder Retention (2026-11-12)

[Complete unchanged checkpoint][review-326-330-preserved-4] is preserved in the archive.

## 331. Exact Retained Native Goal Matching (2026-11-12)

[Complete unchanged checkpoint][review-331-335-preserved-0] is preserved in the archive.

## 332. Closed Default-Off Native Goal Delivery (2026-11-12)

[Complete unchanged checkpoint][review-331-335-preserved-1] is preserved in the archive.

## 333. Supplied-Word Native Goal Delta Discrepancies (2026-11-12)

[Complete unchanged checkpoint][review-331-335-preserved-2] is preserved in the archive.

## 334. Intact Native Goal Prerequisite Checkpoint Archival (2026-11-12)

[Complete unchanged checkpoint][review-331-335-preserved-3] is preserved in the archive.

## 335. Matched Native Goal Delta Reports WIP and Pause (2026-11-12)

[Complete unchanged checkpoint][review-331-335-preserved-4] is preserved in the archive.

## 336. Current-State Review and Native Goal Boundary Repairs (2026-11-13)

[Complete unchanged checkpoint][review-336-340-preserved-0] is preserved in the archive.

## 337. Supplied-Word Native Goal Expression Residuals (2026-11-13)

[Complete unchanged checkpoint][review-336-340-preserved-1] is preserved in the archive.

## 338. Intact Goal Ownership Checkpoint Archival (2026-11-13)

[Complete unchanged checkpoint][review-336-340-preserved-2] is preserved in the archive.

## 339. Matched Retained Native Goal Expression Reports (2026-11-13)

[Complete unchanged checkpoint][review-336-340-preserved-3] is preserved in the archive.

## 340. Supplied Native and Stored Goal-Word Correspondence (2026-11-13)

[Complete unchanged checkpoint][review-336-340-preserved-4] is preserved in the archive.

## 341. Matched Retained Goal Storage Reports (2026-11-13)

[Complete unchanged checkpoint][review-341-345-preserved-0] is preserved in the archive.

## 342. Supplied Pre-Integration Speed-Update Residuals (2026-11-13)

[Complete unchanged checkpoint][review-341-345-preserved-1] is preserved in the archive.

## 343. Supplied Target and Yaw Clipping Correspondence (2026-11-13)

[Complete unchanged checkpoint][review-341-345-preserved-2] is preserved in the archive.

## 344. Intact Goal Delivery Checkpoint Archival (2026-11-13)

[Complete unchanged checkpoint][review-341-345-preserved-3] is preserved in the archive.

## 345. Closed Current Receipt Motion-Update Reports (2026-11-13)

[Complete unchanged checkpoint][review-341-345-preserved-4] is preserved in the archive.

## 346. Supplied Captured-Interval Division Residuals (2026-11-13)

[Complete unchanged checkpoint][review-346-350-preserved-0] is preserved in the archive.

## 347. Intact Motion-Word Contract Relocation (2026-11-13)

[Complete unchanged checkpoint][review-346-350-preserved-1] is preserved in the archive.

## 348. Intact Reviewed Goal-Expression Checkpoint Archival (2026-11-13)

[Complete unchanged checkpoint][review-346-350-preserved-2] is preserved in the archive.

## 349. Closed Current Receipt Interval Reports (2026-11-13)

[Complete unchanged checkpoint][review-346-350-preserved-3] is preserved in the archive.

## 350. Supplied Unrounded Segment-Count Comparison (2026-11-13)

[Complete unchanged checkpoint][review-346-350-preserved-4] is preserved in the archive.

## 351. Closed Current Segment-Selection Reports (2026-11-13)

[Complete unchanged checkpoint][review-351-355-preserved-0] is preserved in the archive.

## 352. Native Integration Closing-Observation Repairs (2026-11-13)

[Complete unchanged checkpoint][review-351-355-preserved-1] is preserved in the archive.

## 353. Intact Motion and Goal Checkpoint Archival (2026-11-13)

[Complete unchanged checkpoint][review-351-355-preserved-2] is preserved in the archive.

## 354. Closed Live-Receipt Owned Request Joins (2026-11-13)

[Complete unchanged checkpoint][review-351-355-preserved-3] is preserved in the archive.

## 355. Checked Remaining Acceptance Blockers (2026-11-13)

[Complete unchanged checkpoint][review-351-355-preserved-4] is preserved in the archive.

## 356. Actual Intake Closing-Observation Repairs (2026-11-13)

[Complete unchanged checkpoint][review-356-360-preserved-0] is preserved in the archive.

## 357. Intact Motion Checkpoint Archival (2026-11-13)

[Complete unchanged checkpoint][review-356-360-preserved-1] is preserved in the archive.

## 358. Closed Actual Initial-Tick Setup Correspondence (2026-11-13)

[Complete unchanged checkpoint][review-356-360-preserved-2] is preserved in the archive.

## 359. Closed Initial Setup Report Consumer Metadata (2026-11-13)

[Complete unchanged checkpoint][review-356-360-preserved-3] is preserved in the archive.

## 360. Intact Source and Consumer Checkpoint Archival (2026-11-13)

[Complete unchanged checkpoint][review-356-360-preserved-4] is preserved in the archive.

## 361. Bounded Initial Source Retention (2026-11-13)

[Complete unchanged checkpoint][review-361-365-preserved-0] is preserved in the archive.

## 362. Bounded Retained Initial Source Reading (2026-11-16)

[Complete unchanged checkpoint][review-361-365-preserved-1] is preserved in the archive.

## 363. Conditional Owned Initial-Rest Startup (2026-11-16)

[Complete unchanged checkpoint][review-361-365-preserved-2] is preserved in the archive.

## 364. Intact Initial Source Checkpoint Archival (2026-11-16)

[Complete unchanged checkpoint][review-361-365-preserved-3] is preserved in the archive.

## 365. Supplied Normalization Division Residuals (2026-11-16)

[Complete unchanged checkpoint][review-361-365-preserved-4] is preserved in the archive.

## 366. Closed Current Later-Period Comparisons (2026-11-16)

[Complete unchanged checkpoint][review-366-370-preserved-0] is preserved in the archive.

## 367. Actual Consumed Normalization Divisor Retention (2026-11-16)

[Complete unchanged checkpoint][review-366-370-preserved-1] is preserved in the archive.

## 368. Intact Initial Source Checkpoint Archival (2026-11-16)

[Complete unchanged checkpoint][review-366-370-preserved-2] is preserved in the archive.

## 369. Closed Actual-Consumed Quotient Joins (2026-11-16)

[Complete unchanged checkpoint][review-366-370-preserved-3] is preserved in the archive.

## 370. Actual Heading Shift and Return Operand Retention (2026-11-16)

[Complete unchanged checkpoint][review-366-370-preserved-4] is preserved in the archive.

## 371. Supplied Heading Shift and Return Residuals (2026-11-16)

[Complete unchanged checkpoint][review-371-375-preserved-0] is preserved in the archive.

## 372. Intact Normalization Checkpoint Archival (2026-11-16)

[Complete unchanged checkpoint][review-371-375-preserved-1] is preserved in the archive.

## 373. Closed Current Heading-Offset Reports (2026-11-16)

[Complete unchanged checkpoint][review-371-375-preserved-2] is preserved in the archive.

## 374. Closed Default Native Reader Epoch Identities (2026-11-16)

[Complete unchanged checkpoint][review-371-375-preserved-3] is preserved in the archive.

## 375. Closed Owning Receipt Epoch Identities (2026-11-16)

[Complete unchanged checkpoint][review-371-375-preserved-4] is preserved in the archive.

## 376. Intact Heading and Receipt Checkpoint Archival (2026-11-16)

[Complete unchanged checkpoint][review-376-380-preserved-0] is preserved in the archive.

## 377. Closed Live Request Consumer Epochs (2026-11-16)

[Complete unchanged checkpoint][review-376-380-preserved-1] is preserved in the archive.

## 378. Supplied Heading Remainder Word Residuals (2026-11-16)

[Complete unchanged checkpoint][review-376-380-preserved-2] is preserved in the archive.

## 379. Closed Current Heading Remainder Joins (2026-11-16)

[Complete unchanged checkpoint][review-376-380-preserved-3] is preserved in the archive.

## 380. Intact Native-Word Topic Relocation (2026-11-16)

[Complete unchanged checkpoint][review-376-380-preserved-4] is preserved in the archive.

## 381. Intact Consumer and Remainder Checkpoint Archival (2026-11-16)

[Complete unchanged checkpoint][review-381-385-preserved-0] is preserved in the archive.

## 382. Fresh Remaining Evidence Blockers (2026-11-16)

[Complete unchanged checkpoint][review-381-385-preserved-1] is preserved in the archive.

## 383. Closed Current Native ToF Source Sampling (2026-11-16)

[Complete unchanged checkpoint][review-381-385-preserved-2] is preserved in the archive.

## 384. Closed Native ToF Delivery Report Work (2026-11-17)

[Complete unchanged checkpoint][review-381-385-preserved-3] is preserved in the archive.

## 385. Closed Fresh Native ToF Retention Sampling (2026-11-17)

[Complete unchanged checkpoint][review-381-385-preserved-4] is preserved in the archive.

## 386. Intact Source Pipeline Checkpoint Archival (2026-11-17)

[Complete unchanged checkpoint][review-386-390-preserved-0] is preserved in the archive.

## 387. Closed Native Goal Dynamics Sampling (2026-11-17)

[Complete unchanged checkpoint][review-386-390-preserved-1] is preserved in the archive.

## 388. Current Source Queue Evidence Blockers (2026-11-17)

[Complete unchanged checkpoint][review-386-390-preserved-2] is preserved in the archive.

## 389. Closed Composed Native And Receipt Cache Identities (2026-11-17)

[Complete unchanged checkpoint][review-386-390-preserved-3] is preserved in the archive.

## 390. Closed Live Request Receipt Cache Identity (2026-11-17)

[Complete unchanged checkpoint][review-386-390-preserved-4] is preserved in the archive.

## 391. Closed Conditional Startup Receipt Cache Identity (2026-11-17)

[Complete unchanged checkpoint][review-391-394-preserved-0] is preserved in the archive.

## 392. Intact Composed Source Checkpoint Archival (2026-11-17)

[Complete unchanged checkpoint][review-391-394-preserved-1] is preserved in the archive.

## 393. Closed Owning Intake Original And Final Sampling (2026-11-17)

[Complete unchanged checkpoint][review-391-394-preserved-2] is preserved in the archive.

## 394. Closed Post-Native Receipt And Pending Copies (2026-11-17)

[Complete unchanged checkpoint][review-391-394-preserved-3] is preserved in the archive.

## 395. Intact Owning Intake Checkpoint Archival (2026-11-17)

[Complete unchanged checkpoint][review-395-396-preserved-0] is preserved in the archive.

## 396. Closed Native-ToF Retention Owner Layouts (2026-11-17)

[Complete unchanged checkpoint][review-395-396-preserved-1] is preserved in the archive.

## 397. Intact Retention/Layout Checkpoint Archival (2026-11-17)

[Complete unchanged checkpoint][review-397-398-preserved-0] is preserved in the archive.

## 398. Closed Native-ToF Snapshot Owner Layouts (2026-11-17)

[Complete unchanged checkpoint][review-397-398-preserved-1] is preserved in the archive.

## 399. Intact Snapshot Ownership Checkpoint Archival (2026-11-17)

[Complete unchanged checkpoint][review-399-400-preserved-0] is preserved in the archive.

## 400. Fixed Native-ToF Owner Frame Extents (2026-11-17)

[Complete unchanged checkpoint][review-399-400-preserved-1] is preserved in the archive.

## 401. Intact Frame Boundary Checkpoint Archival (2026-11-17)

[Complete unchanged checkpoint][review-401-402-preserved-0] is preserved in the archive.

## 402. Codec State Prevalidation Before ToF Owner Copying (2026-11-17)

[Complete unchanged checkpoint][review-401-402-preserved-1] is preserved in the archive.

## 403. Intact State Checkpoints and Original Sources (2026-11-17)

[Complete unchanged checkpoint][review-403-407-preserved-0] is preserved in the archive.

## 404. Closed Native Goal Owner Prevalidation (2026-11-17)

[Complete unchanged checkpoint][review-403-407-preserved-1] is preserved in the archive.

## 405. Closed Current ToF Post-Observation Owners (2026-11-17)

[Complete unchanged checkpoint][review-403-407-preserved-2] is preserved in the archive.

## 406. Bounded Native Recorder Owner Poses (2026-11-17)

[Complete unchanged checkpoint][review-403-407-preserved-3] is preserved in the archive.

## 407. Owning Intake Owner Prevalidation (2026-11-17)

[Complete unchanged checkpoint][review-403-407-preserved-4] is preserved in the archive.

## 408. Intact Owner Preflight Checkpoint Archival (2026-11-17)

[Complete unchanged checkpoint][review-408-412-preserved-0] is preserved in the archive.

## 409. Closed Receipt and Integration Snapshot Owner Preflight (2026-11-17)

[Complete unchanged checkpoint][review-408-412-preserved-1] is preserved in the archive.

## 410. Closed Initial Source and Startup Owner Preflight (2026-11-17)

[Complete unchanged checkpoint][review-408-412-preserved-2] is preserved in the archive.

## 411. Closed Opted-In Request Owner Preflight (2026-11-17)

[Complete unchanged checkpoint][review-408-412-preserved-3] is preserved in the archive.

## 412. Intact Initial Source and Receipt Topic Relocation (2026-11-17)

[Complete unchanged checkpoint][review-408-412-preserved-4] is preserved in the archive.

## 413. Closed Initial Retention Owner Word Joins (2026-11-17)

[Complete unchanged checkpoint][review-413-417-preserved-0] is preserved in the archive.

## 414. Fresh Named Queue Evidence and Tool Blockers (2026-11-17)

[Complete unchanged checkpoint][review-413-417-preserved-1] is preserved in the archive.

## 415. Bounded Receipt History Prehash Validation (2026-11-17)

[Complete unchanged checkpoint][review-413-417-preserved-2] is preserved in the archive.

## 416. Closed Owning Intake History Root Hashes (2026-11-17)

[Complete unchanged checkpoint][review-413-417-preserved-3] is preserved in the archive.

## 417. Closed Post-Observation History Consumption (2026-11-17)

[Complete unchanged checkpoint][review-413-417-preserved-4] is preserved in the archive.

## 418. Intact History Checkpoints and Named Input Blockers (2026-11-17)

[Complete unchanged checkpoint][review-418-422-preserved-0] is preserved in the archive.

## 419. Closed Original Native ToF History Sampling (2026-11-18)

[Complete unchanged checkpoint][review-418-422-preserved-1] is preserved in the archive.

## 420. Closed Current ToF Original History Joins (2026-11-18)

[Complete unchanged checkpoint][review-418-422-preserved-2] is preserved in the archive.

## 421. Closed Current ToF Original Owner Contexts (2026-11-18)

[Complete unchanged checkpoint][review-418-422-preserved-3] is preserved in the archive.

## 422. Closed Current ToF History Prehash and Intact Checkpoints (2026-11-18)

[Complete unchanged checkpoint][review-418-422-preserved-4] is preserved in the archive.

## 423. Prehash Validation for Closing ToF Delivery Traces (2026-11-19)

[Complete unchanged checkpoint][review-423-427-preserved-0] is preserved in the archive.

## 424. Preflight Live ToF Histories Before Retention Staging (2026-11-19)

[Complete unchanged checkpoint][review-423-427-preserved-1] is preserved in the archive.

## 425. Preflight Retention History After Final Refresh (2026-11-19)

[Complete unchanged checkpoint][review-423-427-preserved-2] is preserved in the archive.

## 426. Preflight Delivery Base History After Final Refresh (2026-11-19)

[Complete unchanged checkpoint][review-423-427-preserved-3] is preserved in the archive.

## 427. Intact Original and Closing History Checkpoints (2026-11-19)

[Complete unchanged checkpoint][review-423-427-preserved-4] is preserved in the archive.

## 428. Preflight Native Goal Delivery History Before Owner Hashes (2026-11-19)

[Complete unchanged checkpoint][review-428-432-preserved-0] is preserved in the archive.

## 429. Preflight Goal Retention History After Final Refresh (2026-11-19)

[Complete unchanged checkpoint][review-428-432-preserved-1] is preserved in the archive.

## 430. Bind Original Goal Delivery Ownership Before Producer Work (2026-11-19)

[Complete unchanged checkpoint][review-428-432-preserved-2] is preserved in the archive.

## 431. Preflight Exact Goal Owner Tick Before Serialization (2026-11-19)

[Complete unchanged checkpoint][review-428-432-preserved-3] is preserved in the archive.

## 432. Pin Original Goal Retention Owner Objects (2026-11-19)

[Complete unchanged checkpoint][review-428-432-preserved-4] is preserved in the archive.

## 433. Preflight Raw Native Goal Words Before Dynamics Copy (2026-11-19)

[Complete unchanged checkpoint][review-433-437-preserved-0] is preserved in the archive.

## 434. Intact Closing ToF History Checkpoints (2026-11-19)

[Complete unchanged checkpoint][review-433-437-preserved-1] is preserved in the archive.

## 435. Preflight Producer Position Before Dynamics Serialization (2026-11-19)

[Complete unchanged checkpoint][review-433-437-preserved-2] is preserved in the archive.

## 436. Preflight Observation Arrays Before Dynamics Hashing (2026-11-19)

[Complete unchanged checkpoint][review-433-437-preserved-3] is preserved in the archive.

## 437. Preflight Observation Metadata Before Dynamics Hashing (2026-11-19)

[Complete unchanged checkpoint][review-433-437-preserved-4] is preserved in the archive.

## 438. Preflight Native Dynamics Scalars Before Conversion (2026-11-19)

[Complete unchanged checkpoint][review-438-442-preserved-0] is preserved in the archive.

## 439. Preflight Dynamics Config Before Observation Layout Access (2026-11-19)

[Complete unchanged checkpoint][review-438-442-preserved-1] is preserved in the archive.

## 440. Intact Native Goal Ownership Checkpoints (2026-11-19)

[Complete unchanged checkpoint][review-438-442-preserved-2] is preserved in the archive.

## 441. Preflight Cached Goal Observation Before Owner Hashing (2026-11-19)

[Complete unchanged checkpoint][review-438-442-preserved-3] is preserved in the archive.

## 442. Preflight Cached ToF Observation Before Owner Hashing (2026-11-19)

[Complete unchanged checkpoint][review-438-442-preserved-4] is preserved in the archive.

## 443. Preflight Cached Receipt Observation Before Owner Hashing (2026-11-19)

[Complete unchanged checkpoint][review-443-447-preserved-0] is preserved in the archive.

## 444. Intact Dynamics Preflight Checkpoints (2026-11-19)

[Complete unchanged checkpoint][review-443-447-preserved-1] is preserved in the archive.

## 445. Preflight Cached Integration Observation Before Owner Hashing (2026-11-19)

[Complete unchanged checkpoint][review-443-447-preserved-2] is preserved in the archive.

## 446. Preflight Owning Intake Cached Observation Before Owner Hashing (2026-11-19)

[Complete unchanged checkpoint][review-443-447-preserved-3] is preserved in the archive.

## 447. Preflight Initial Source Cached Observation Before Owner Hashing (2026-11-19)

[Complete unchanged checkpoint][review-443-447-preserved-4] is preserved in the archive.

## 448. Intact Observation Preflight Checkpoints (2026-11-19)

[Complete unchanged checkpoint][review-448-452-preserved-0] is preserved in the archive.

## 449. Preflight Initial Retention Cached Observation Before Owner Hashing (2026-11-19)

[Complete unchanged checkpoint][review-448-452-preserved-1] is preserved in the archive.

## 450. Preflight Startup Cached Observation Before Owner Hashing (2026-11-19)

[Complete unchanged checkpoint][review-448-452-preserved-2] is preserved in the archive.

## 451. Preflight Live Motion Snapshot Observations (2026-11-19)

[Complete unchanged checkpoint][review-448-452-preserved-3] is preserved in the archive.

## 452. Intact Recorder and Reader Preflight Checkpoints (2026-11-19)

[Complete unchanged checkpoint][review-448-452-preserved-4] is preserved in the archive.

## 453. Preflight Live Motion Snapshot Native Words (2026-11-19)

[Complete unchanged checkpoint][review-453-457-preserved-0] is preserved in the archive.

## 454. Preflight Detached Initial Observation Before Source Verification (2026-11-19)

[Complete unchanged checkpoint][review-453-457-preserved-1] is preserved in the archive.

## 455. Preflight Delivery Pending Cache Before Owner Hashing (2026-11-19)

[Complete unchanged checkpoint][review-453-457-preserved-2] is preserved in the archive.

## 456. Intact Initial and Motion Reader Preflight Checkpoints (2026-11-19)

[Complete unchanged checkpoint][review-453-457-preserved-3] is preserved in the archive.

## 457. Preflight ToF Acquisition Pending Cache Before Owner Hashing (2026-11-19)

[Complete unchanged checkpoint][review-453-457-preserved-4] is preserved in the archive.

## 458. Preflight Owning Intake Pending Cache Before Owner Hashing (2026-11-19)

[Complete unchanged checkpoint][review-458-462-preserved-0] is preserved in the archive.

## 459. Preflight Goal Pending Cache Before Owner Hashing (2026-11-19)

[Complete unchanged checkpoint][review-458-462-preserved-1] is preserved in the archive.

## 460. Intact Motion and ToF Cache Checkpoints (2026-11-19)

[Complete unchanged checkpoint][review-458-462-preserved-2] is preserved in the archive.

## 461. Preflight Motion Snapshot Pending Cache Before Hashing (2026-11-19)

[Complete unchanged checkpoint][review-458-462-preserved-3] is preserved in the archive.

## 462. Preflight Initial and Startup Pending Cache Before Hashing (2026-11-19)

[Complete unchanged checkpoint][review-458-462-preserved-4] is preserved in the archive.

## 463. Intact Pending Cache Checkpoints (2026-11-19)

[Complete unchanged checkpoint][review-463-465-preserved-0] is preserved in the archive.

## 464. Preflight Receipt Segment Extent Before Copying and Hashing (2026-11-19)

[Complete unchanged checkpoint][review-463-465-preserved-1] is preserved in the archive.

## 465. Preflight Integration Receipt Segment Extent (2026-11-19)

[Complete unchanged checkpoint][review-463-465-preserved-2] is preserved in the archive.

## 466. Intact Receipt Preflight Checkpoints (2026-11-19)

[Complete unchanged checkpoint][review-466-467-preserved-0] is preserved in the archive.

## 467. Preflight Owning Intake Receipt Segment Extent (2026-11-19)

[Complete unchanged checkpoint][review-466-467-preserved-1] is preserved in the archive.

## 468. Share Full Dynamics Cache Preflight (2026-11-19)

[Complete unchanged checkpoint][review-468-preserved] is preserved in the archive.

## 469. Preflight Retained Native Integration Segment Extent (2026-11-19)

[Complete unchanged checkpoint][review-469-preserved] is preserved in the archive.

## 470. Preflight Nested Receipt History Before Owner Hashing (2026-11-19)

[Complete unchanged checkpoint][review-470-preserved] is preserved in the archive.

## 471. Preflight Detached Owned Receipt Histories (2026-11-19)

[Complete unchanged checkpoint][review-471-preserved] is preserved in the archive.

## 472. Close Detached Native Integration Source Before Publication (2026-11-19)

[Complete unchanged checkpoint][review-472-preserved] is preserved in the archive.

## 473. Preflight Closing Native Arithmetic Report Extent (2026-11-19)

[Complete unchanged checkpoint][review-473-preserved] is preserved in the archive.

## 474. Whole-Repository Code, Architecture and Governance Review (2026-12-05)

Read-only static review of `main` at `c9e89bd` (164 files, clean worktree, no
open issues/PRs, no GitHub Actions workflows). No code suite, sanitizer or
compiler check was rerun; test counts/timings below are cited from §473.

**Verdict:** The protocol/C11 reference core, ONNX/QDQ probes, ST dry-run
harness and hash-locked devcontainer are solid host foundations, but since the
2026-11-05 priority reset (§144) nearly 300 checkpoints (§179-§473) accumulated
in-process dict/hash preflight guards inside `sim/diagnostics.py` and
`tests/test_sim.py` while the rules baseline, firmware, export and CI stayed
stationary. All qualification/admission flags remain false.

**Key Findings:**

- **Strategic drift and monolithic bloat (`sim/diagnostics.py`, `tests/test_sim.py`,
  `sim/rover.py`):** `sim/diagnostics.py` reached 25,722 lines (1.05 MB, 160+
  private helpers) and `tests/test_sim.py` reached 49,466 lines (1.90 MB; §473
  reports 6,677 tests in 183-238 s). `sim/rover.py` carries nine `capture_*`
  step flags and diagnostic dict-assembly hooks inside core physics/sensing
  (`RoverEnv`, `tof_directions`, `integrate`). Meanwhile `sim/rules.py` has zero
  commits since `86a4af9` (2026-11-06) and `firmware/` has zero commits since
  `c78925d` (2026-10-20).
- **Rules baseline gaps and latent bugs (`sim/rules.py`, `sim/rover.py`,
  `sim/catalogue.json`):** The 2026-10-20 diagnostic report remains at 4/8
  successes, 2 timeouts (`obstacle`, 400 ticks), 2 collisions (`slalom`) and 25
  false-clear disagreements vs the ideal reference. `host_action()`
  (`sim/rules.py:345-349`) forces zero speed whenever `|bearing| > fov/2`;
  `decide()` checks 1-D radial column minima without turning swept-footprint
  margins and uses overlapping sectors (`[0,1,2]`, `[2,3,4,5]`, `[5,6,7]`)
  diverging from `sim/catalogue.json:18` (`centre=[3,4]`); `_registered_columns()`
  requires zero odometry latency and rejects frames with any empty reprojected
  column. `sim/rover.py:2050` (`with_wire_frames`) has a latent
  `UnboundLocalError` on metadata records without an `"observation"` key.
  `sim/catalogue.json` still declares legacy `catalogue_version: 0` with `mode`.
- **Embedded C reference gaps (`firmware/`, `interface/`):** C11 codec, history,
  math and head references are heap-free with strict IEEE-754 and fast-math
  guards, but `mc_v0_assemble_decision` (`firmware/micro_classifier_assembly.c:17-19`)
  is hardcoded to legacy 4-head catalogue 0 (`answer_mask == 15`), rejects active
  catalogue 1 (`answer_mask == 7`), and performs redundant double-encode plus
  decode. `mc_v0_dense_head` (`firmware/micro_classifier_heads.c:56`) allocates
  `double partials[257]` (2,056 bytes) on the stack (tracked as I3); full
  call-chain stack remains unmeasured. `interface/golden_vectors.json` lacks a
  100-byte active catalogue-1 `OK` vector, and `firmware/` has no C rules path.
- **Export, teacher and CI gaps (`export/`, `teacher/`, `.devcontainer/`):**
  `export/m1a.py` and `export/st_compile.py` are ready for user-side ST Edge AI
  Core 4.0.1 runs; the transformer QDQ probe remains an expected numerical
  failure (`0.207 > 0.15`). `teacher/vela_int8.py` lacks `teacher/d3_int8.py`'s
  manifest hash verification, disk-headroom guard and isolated module loading
  (it mutates global `sys.path`). `teacher/label_pipeline.py:71-104` hardcodes
  the excluded `mode` question, and full-history prompt budgets (>2,048 tokens)
  remain unresolved. No `.github/workflows/` CI exists.
- **Governance and doc decay (`AGENTS.md`, `REVIEW.md`, `DESIGN.md`):**
  `AGENTS.md` grew to 939 lines with 622 lines of appended checkpoints in
  `Current Work`; `REVIEW.md` exceeded 1,000 lines with a Reading Map stopping
  at §417; `docs/review/428-432.md` holds §428-§473 (path retained for 82
  existing links); `DESIGN.md`'s top status header lagged completed host/Arm/
  export/rules artifacts.

**This Checkpoint and Next Actions:** Intact §473 archived into
`docs/review/428-432.md` with its design link rebased; `REVIEW.md` Reading Map,
`AGENTS.md` Current Work and `DESIGN.md` status header refreshed. Docs only; no
code suite rerun, no qualification/admission flags changed. Queued follow-up
steps (in bounded increments): (1) fix low-blast-radius code defects
(`with_wire_frames`, catalogue-1 assembly/golden vector, `vela_int8` safety
parity), (2) add GitHub Actions CI (`ruff`, fast `pytest`, host/Arm C build
checks), and (3) separate fast core tests/modules from heavy synthetic-audit
scaffolding (`sim/diagnostics.py`, `tests/test_sim.py`).

## 475. GitHub Actions CI and Low-Blast-Radius Defect Fixes (2026-12-05)

- **CI workflow (`07ec29e`, `.github/workflows/ci.yml`):** Added two-job GitHub
  Actions workflow using hash-locked CPU dependencies from
  `.devcontainer/requirements.lock` (`--require-hashes`) and
  `gcc-arm-none-eabi`. Initial `mcp-ci-test` run `#47533865454` passed: `ruff
  check .`, `git diff --check`, 923 non-sim tests + 1 known QDQ xfail (33.9 s),
  and 5,754 simulator tests (258.5 s).
- **`sim/rover.py` (`with_wire_frames`):** Replaced `len(frame)` in the
  metadata branch with `HEADER.size + STATE.size + CRC.size`, fixing a latent
  `UnboundLocalError` when metadata records omit `"observation"`. Added
  `test_wire_export_handles_metadata_without_observation`.
- **`teacher/vela_int8.py`:** Added `APPROVED_REVISIONS` pin enforcement and
  `(20 + 20) GiB` free-disk headroom check in `download()`, pre-import file
  existence checks before `sys.path` insertion in `release_modules()`, and
  weight shard path-traversal validation in `_weight_map()`. Added 6 unit tests
  in `tests/test_vela_int8.py`.
- **C assembly/golden vector disposition:** Left `firmware/micro_classifier_assembly.c`
  and `interface/golden_vectors.json` unchanged because `tests/test_interface.py`
  explicitly locks `mc_v0_assemble_decision` to 4-head catalogue 0 (neural
  heads) and already tests 100-byte catalogue-1 `OK` framing (`rules_decision`).
- **Verification:** GitHub Actions CI run `#47534625015` on `mcp-ci-test`
  (`e7a0a43`) passed: 929 non-sim + 5,755 sim = 6,684 passed, 1 known QDQ
  xfail, Ruff lint, `git diff --check`, and Arm Cortex-M55 compile checks.
  All qualification and admission flags remain false. Next: split fast core
  simulator/rules/navigation/labels tests out of `tests/test_sim.py` so core
  iteration runs in seconds.

## 476. Fast Core Simulator and Rules Test Split (2026-12-05)

- **Extracted fast test modules (`112232a`):** Moved all `sim/rules.py` tests
  into `tests/test_rules.py` (572 lines) and all `sim/labels.py` plus core
  `sim/rover.py` physics, ToF, rollout and wire tests into
  `tests/test_rover_core.py` (1,026 lines), removing 1,571 lines and unused
  imports from `tests/test_sim.py`. Updated `.github/workflows/ci.yml` job
  labels so fast core tests run alongside interface/C/Arm, export and teacher
  checks (`pytest --ignore=tests/test_sim.py`).
- **Failed check retained:** Initial `mcp-ci-test` CI run `#47536350572`
  (`fbeee8d`) failed Ruff lint with 4 `F401`/`F811` errors on the now-unused
  top-level `import hashlib` in `tests/test_sim.py`; `Synthetic Diagnostics &
  Audit Tests` passed (5,517 passed in 152.3 s). Removed the unused import.
- **Verification:** GitHub Actions CI run `#47537016379` on `mcp-ci-test`
  (`fddefd1`) passed both jobs: `Lint, C/Arm & Fast Core Tests` passed Ruff
  lint, `git diff --check`, Arm GCC checks and **1,167 passed + 1 known QDQ
  xfail in 38.15 s**; `Synthetic Diagnostics & Audit Tests` passed **5,517
  passed in 131.89 s** (total 6,684 passed, zero lost tests).
- **Status and Next Actions:** All four hygiene items queued in §474
  (documentation refresh, GitHub Actions CI, low-blast-radius defect fixes,
  fast core test split) are complete. All qualification and admission flags
  remain false; awaiting user direction for the next product phase.

## 477. Host CPU QDQ Session Stabilization for Mixed x86-64 CI Runners (2026-12-05)

- **Failed check retained (`#47539770189` on `main` @ `a00f9dd`):** Docs-only
  push failed `tests/test_export.py::test_qdq_export_runs_on_cpu_with_bounded_smoke_error`
  for both `height` and `width` (`0.12235817313194275 < 0.05`), while identical
  code passed `#47537016379`. Consistent with DESIGN.md §8's documented x86-64
  ONNX Runtime U8S8 saturation risk on non-VNNI runners.
- **Change (`export/m1a.py`, `tests/test_export.py`, `.github/workflows/ci.yml`):**
  Set `options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC`
  in `export/m1a.py:cpu_session` so host CPU reference evaluation keeps QDQ
  operators unfused instead of fusing into MLAS `QLinearConv`. Reused
  `cpu_session` in `tests/test_export.py:session`, added
  `test_cpu_session_keeps_qdq_unfused_to_avoid_x86_saturation`, and logged runner
  CPU ISA flags in `.github/workflows/ci.yml`. Exported ONNX QDQ graphs,
  existing `< 0.05`/`< 0.01` assertions and the known transformer QDQ xfail are
  unchanged.
- **Verification (`#47546371146` on `mcp-ci-test` @ `6594731`):** Both jobs
  passed — `Lint, C/Arm & Fast Core Tests` (`AMD EPYC 9V74`, `avx512_vnni`):
  Ruff lint, `git diff --check`, Arm GCC and **1,168 passed + 1 known QDQ
  xfail in 39.96 s**; `Synthetic Diagnostics & Audit Tests`: **5,517 passed in
  204.95 s** (total 6,685 passed). Evidence limit: run `#47546371146` executed
  on an `avx512_vnni` runner; non-VNNI runner behavior is inferred from
  disabling extended QDQ fusion, not separately measured on a non-VNNI host.
  All qualification and admission flags remain false.

## 478. Cloud Verification Workbench: C Static Analysis, Cortex-M55 QEMU & Lab (2026-12-05)

User approved extending GitHub Actions into a cloud verification workbench for
no-PC / no-hardware development:

- **Step A (`0690b21`, `.github/workflows/ci.yml`):** Added `Detect Scope` so
  pre-flight `mcp-ci-test` runs skip the ~3-minute `tests/test_sim.py` audit
  unless `sim/diagnostics.py`, `sim/rover.py`, `sim/navigation.py`,
  `tests/test_sim.py` or `.devcontainer/` change (`main` and PRs always run all
  jobs). Added `C Static Analysis & Cortex-M55 Build Audit` running GCC
  `-fanalyzer`, Clang strict C11 checks, and `python -m interface.build_audit
  --assembly-reference` (`-O0/-O2/-Os`, 30 objects, zero dynamic stack; `-Os`
  `.text`: codec 2,380 B, history 314 B, math 360 B, heads 484 B, assembly
  226 B). Initial `-Wdouble-promotion` failure on `#47554591582` (intentional
  binary64 confidence math in `firmware/micro_classifier_codec.c`) was
  diagnosed and resolved; `#47555152645` passed.
- **Step B (`fc3ae8f`, `firmware/qemu/`, `.github/workflows/ci.yml`):** Added a
  bare-metal Cortex-M55 test harness (`mps3_an547.ld`, `startup_m55.c`,
  `test_m55_runner.c`) strictly scoped to QEMU emulation testing (not STM32N657
  board firmware, memory map or NPU timing proof). Links all five `firmware/*.c`
  references with `-mcpu=cortex-m55 -mthumb -mfloat-abi=hard` at `-O2` and `-Os`
  (linked test ELF `-O2`: 12,032 B text, 296 B data, 320 B bss) and executes
  under `qemu-system-arm -M mps3-an547` semihosting. Initial `-pedantic` vector
  table cast failure (`#47555678626`) and stderr capture miss (`#47555996419`)
  were repaired; `#47556209144` passed both `-O2` and `-Os`.
- **Step C (`.github/workflows/lab.yml`):** Added opt-in `workflow_dispatch`
  Cloud Lab supporting `rules-scorecard`, `m1a-export-probes`, `c-build-audit`,
  `qemu-m55` and `full-pytest`, outputting structured Markdown tables to
  `$GITHUB_STEP_SUMMARY` and ephemeral `/tmp` artifacts without modifying git
  or promoting qualification flags.
- **Evidence limits:** QEMU `mps3-an547` verifies Cortex-M55 Thumb-2 hard-float
  instruction execution and `newlib`/`libm` linked closure; it is not STM32N657
  Neural-ART NPU compilation, cycle-accurate timing, RIF/RISAF SRAM banking, or
  physical sensor/board validation. All qualification and admission flags remain
  false.

## 479. Swept-Trajectory Rules Upgrade and Closed-Loop Regression Suite (2026-12-06)

Following the live Cloud Lab baseline scorecard (`#47556909055`: 4/8 success,
2 `slalom` collisions, 2 `obstacle` timeouts, 25 false clears), upgraded the
diagnostic observation-only heuristic in `sim/rules.py` (`aec1822`) and added
19 unit and closed-loop regression tests in `tests/test_rules.py`:

- **Changes (`sim/rules.py`, `tests/test_rules.py`):**
  - Replaced 1-D centre-column radial checks with 2D swept-trajectory clearance
    (`_sweep_polyline`, `_polyline_clear`, `_registered_points`) across all 8
    columns, accounting for current turn rate during reaction (`age + dt`),
    rover radius and `4 * noise_std` margin (zero extra margin when
    `noise_std == 0`, preserving all prior noiseless fixtures and
    `_registered_columns`).
  - Added `_historical_blindspot_points` to retain module-side history ToF
    obstacle returns that rotated outside `±22.5°` (aligned to `tof_sample_tick`
    when `register_motion=False`, current tick when `register_motion=True`).
  - Aligned `decide()`'s `centre` lookahead curve with `host_action()`'s
    goal-tracking turn, capped lookahead horizons by `goal_dist`, capped
    side-sector turning speed tiers against turning braking curves, and removed
    the `|bearing| > fov/2` stall deadlock in `host_action()`.
  - Added outer-column shoulder, turning-reaction, straight-hold, blind-spot
    history, and 12-episode closed-loop (`clear`/`obstacle`/`corridor`/`slalom`
    × seeds `20261020..20261022`) regression tests in `tests/test_rules.py`.
- **Failed checks retained (`mcp-ci-test`):**
  - `#47558574710`: 0 collisions across all 12 episodes, 6 `obstacle`/`slalom`
    timeouts (deadlock when `blocked == 0` and `tier == 0`) + 1 unit fixture
    range error.
  - `#47559444071`: 6 `obstacle`/`slalom` collisions (blind-spot flank turns
    after rotating past `±22.5°`).
  - `#47560307636`, `#47566585503`, `#47568262986`, `#47569132612`,
    `#47573357315`: iterative diagnosis of back-wall lookahead (`corridor`),
    blind-spot frame alignment, turning speed cap and `centre` curve mismatch.
  - `#47572017513`: 12/12 episodes succeeded with 0 collisions and 0 timeouts;
    3 `slalom` seeds had 1/3/1 unregistered-latency `false_clear` ticks vs the
    strict `== 0` assertion.
- **Verification:** GitHub Actions CI run `#47578494262` on `mcp-ci-test`
  (`131a773`, identical diff to `aec1822`) passed `Lint, C/Arm & Fast Core
  Tests`: Ruff lint, `git diff --check`, and **1,187 passed + 1 known QDQ
  xfail in 107.64 s**, with 12/12 closed-loop episodes succeeding (0 collisions,
  0 timeouts, 0 false clears on `clear`/`corridor`/`obstacle`, `<= 3` on
  `slalom`). Full `main` CI (including 5,517 `tests/test_sim.py`, C static
  analysis, build audit and QEMU Cortex-M55) and a fresh Cloud Lab
  `rules-scorecard` follow on push.
- **Evidence limits:** These remain quarantined synthetic simulation heuristic
  diagnostics using synthetic point-ray ToF and zero odometry error; no
  physical VL53L8CX response, calibrated probability, accepted dataset, or
  Q0-Q4 admission/qualification flag is claimed. All qualification and
  admission flags remain false. Next: Increment 2 — expand QEMU Cortex-M55,
  protocol/rules edge-case, and fuzz/parity regression tests.

## 480. Expanded Cortex-M55 QEMU, Fuzz Parity & Wire-Safety Suites (2026-12-06)

Increment 1 (`aec1822`, `773e5f0`) passed full `main` CI (`#47628284689`: all
5 jobs green — 1,187 fast core + 5,517 `tests/test_sim.py` = 6,704 passed,
C static analysis/build audit, and Cortex-M55 QEMU) and live Cloud Lab
`rules-scorecard` (`#47628307698`: **8/8 SUCCESS, 0 collisions, 0 timeouts,
4 false clears** vs 4/8 success / 2 collisions / 2 timeouts / 25 false clears
prior).

Increment 2 (`00e7267`) expands automated regression coverage across C/QEMU,
Python/C wire parity, and rules safety invariants:

- **Expanded Cortex-M55 QEMU suite (`firmware/qemu/test_m55_runner.c`,
  `.github/workflows/ci.yml`, `.github/workflows/lab.yml`):** Exercises all 5
  golden vectors bit-for-bit on emulated Cortex-M55 hard-float (`-O2` linked
  ELF: 15,976 B text, 296 B data, 6,464 B bss; `-Os`: 14,984 B text), negative
  and boundary codec rejections (NULL, short capacity, truncation, CRC, bad
  magic with valid CRC, wrong kind, NaN/out-of-range state/probabilities,
  catalogue-1 Q4 guard), prime-chunk stream framing stress with embedded false
  `"MC"` sync headers, 20-tick history wrap-around and corruption guards,
  subnormal/Inf/NaN math checks, full `256 x 5` max-dimension `mc_v0_dense_head`
  stack execution, and non-mutating `mc_v0_assemble_decision` error paths. Both
  workflows now always print QEMU output before asserting exit code 0.
- **Deterministic fuzz parity & golden sync (`tests/test_fuzz_parity.py`):**
  Verifies `firmware/qemu/test_m55_runner.c` byte arrays stay bit-exact with
  `interface/golden_vectors.json`, runs 200 seeded Python/C state and decision
  codec parity cases across catalogues 0 and 1, exhaustively checks every-length
  truncation and every-byte bit-flip rejection in both Python and C, and tests
  adversarial stream-framing parity across prime chunk sizes (`1, 5, 11, 29`).
- **Rules & host wire-safety invariants (`tests/test_rules.py`):** Added 12
  tests covering `host_action()` wire-safety invariants (catalogue mismatch,
  stale host age, missing validity bit, `sector == 3`, `tier == 0` pivot,
  side-sector speed cap), back-wall-behind-goal handling, blind-spot flank
  blocking, and `register_motion=True` closed-loop behavior (confirming
  fail-closed `REJECT_OUT_OF_DOMAIN` with 0 collisions / 0 false clears under
  `latency_ticks=2` and 4/4 completion at `latency_ticks=0`).
- **Failed check retained (`#47633865863` on `mcp-ci-test` @ `3c8621b`):**
  QEMU failed `decode_decision_bad_magic` (CRC checked before magic in
  `check_frame`), `test_seeded_python_c_state_and_decision_codec_parity` failed
  on binary64 vs binary32 float equality before f32 quantization, and
  `register_motion=True` under `latency_ticks=2` confirmed strict 8-column
  fail-closed timeouts. All three were fixed in `9c75e93` / `00e7267`.
- **Verification (`#47636439878` on `mcp-ci-test` @ `9c75e93`, identical diff
  to `00e7267`):** All 4 triggered jobs passed — `Lint, C/Arm & Fast Core
  Tests` (Ruff, `git diff --check`, **1,206 passed + 1 known QDQ xfail in
  138.56 s**), `C Static Analysis & Cortex-M55 Build Audit` (30 objects, zero
  dynamic stack), and `Cortex-M55 Linked Execution (QEMU mps3-an547)` (PASS at
  `-O2` and `-Os`). Full `main` CI (including `tests/test_sim.py`) follows on
  push.
- **Evidence limits:** QEMU emulation, synthetic fuzzing, and simulation
  diagnostics do not constitute physical STM32N6570-DK / VL53L8CX hardware
  evidence, ST Edge AI Core NPU compilation, or Q0-Q4 qualification. All
  qualification and admission flags remain false.

## 481. ISO C11 No-HAL Swept-Trajectory Rules Engine & Bit-Exact Parity (2026-12-06)

Increment 2 (`00e7267`, `27766d0`) passed full `main` CI (`#47653712671`).
Ported the swept-trajectory observation-only heuristic (`sim/rules.py`) to
strict ISO C11 no-HAL firmware reference code and verified bit-exact wire
parity on host and linked execution in QEMU Cortex-M55:

- **C11 rules implementation (`firmware/include/micro_classifier_rules.h`,
  `firmware/micro_classifier_rules.c`):**
  - Zero dynamic allocation, zero VLAs, no HAL, compile-time fast-math guard,
    and binary64 internal geometry matching `sim/rules.py`.
  - Precomputes an 8-angle `ray_lut` + pitch trig, tracks current and
    historical blind-spot obstacle cells in compact `uint64_t` bitmasks with
    precomputed relative poses, and evaluates arbitrarily long reaction +
    braking / avoidance-lookahead trajectories in bounded 32-segment batches
    to keep per-function stack low and strictly static.
  - Exposes `mc_v0_rules_config_default()`, `mc_v0_rules_settings_default()`,
    and `mc_v0_rules_decide()`, emitting catalogue-1 (`model_version=0`,
    100-byte OK / 36-byte REJECT) `mc_v0_decision` structs ready for
    `mc_v0_encode_decision()`.
- **Cortex-M55 build audit & QEMU integration (`interface/native_verify.py`,
  `firmware/qemu/test_m55_runner.c`, `.github/workflows/ci.yml`,
  `.github/workflows/lab.yml`):**
  - Added `rules` to `native_verify.SOURCES`/`HEADERS` (automatically audited
    by `interface/build_audit.py` across `-O0/-O2/-Os` for host + Cortex-M55:
    36 audited objects, 3 host runs) and exposed `CRulesConfig` /
    `CRulesSettings` / `CRulesInput` ctypes bindings.
  - Linked `firmware/micro_classifier_rules.c` into the QEMU `mps3-an547`
    Cortex-M55 hard-float test ELF and added `test_rules_engine()` covering
    clear floor (100 B wire), outer-column shoulder block, turning reaction
    sweep, `register_motion=1`, stale (36 B wire), NaN, and NULL guards.
- **Host Python-vs-C parity suite (`tests/test_rules_c_parity.py`):** Added 32
  tests verifying **100% byte-for-byte wire frame parity** between
  `sim/rules.py:decide()` and `mc_v0_rules_decide()` across default values,
  14 unit/edge defects, `register_motion=True` (`latency_ticks=0, 2`),
  invalid-argument non-mutation, and every tick of all 4 closed-loop scenes
  (`clear`, `obstacle`, `corridor`, `slalom` × seeds `20261020..20261021`),
  driving `RoverEnv` directly from C-encoded decision frames.
- **Cortex-M55 footprint & stack audit (`#47698639783`, `mcp-ci-test` @
  `6f34f5d`):**
  - `firmware/micro_classifier_rules.c`: `-O2` `.text = 8,724 B`, `.rodata = 3 B`,
    max function stack `1,032 B`, dynamic stack `none`; `-Os` `.text = 7,736 B`,
    `.rodata = 3 B`, max function stack `1,016 B`, dynamic stack `none`.
  - Linked QEMU `mps3-an547` test ELF (all 6 `firmware/*.c` + startup/runner +
    `libm`/`libc`): `-O2` `32,664 B` text / `296 B` data / `9,560 B` bss;
    `-Os` `30,712 B` text / `296 B` data / `9,560 B` bss — both `ALL CHECKS PASSED`.
- **Verification & failed run retained:**
  - `#47697646160` (`mcp-ci-test` @ `80c8167`): failed due to partial MCP
    workspace state missing the first edit batch (`micro_classifier_rules.h` /
    `CRulesConfig`).
  - `#47698639783` (`mcp-ci-test` @ `6f34f5d`): all 4 triggered jobs passed —
    `Lint, C/Arm & Fast Core Tests` (Ruff, `git diff --check`, **1,238 passed +
    1 known QDQ xfail in 252.66 s**), `C Static Analysis & Cortex-M55 Build
    Audit` (GCC `-fanalyzer`, Clang C11, 36 objects, zero dynamic stack), and
    `Cortex-M55 Linked Execution (QEMU mps3-an547)` (`-O2` and `-Os` PASS).
- **Evidence limits:** `firmware/micro_classifier_rules.c` is an unqualified
  synthetic simulation heuristic reference executed on host and QEMU
  `mps3-an547`; it is not STM32N6570-DK board firmware, physical VL53L8CX
  integration, cycle-accurate timing, or Q0-Q4 qualification. All qualification
  and admission flags remain false.

## 482. ISO C11 Host Wire-Safety Consumer (`mc_v0_rules_host_action`) & Closed-Loop Parity (2026-12-07)

Full `main` CI (`#47699818270` on `f852004`) passed across all 5 jobs. Ported
`sim/rules.py:host_action()` into `firmware/micro_classifier_rules.c` so both
the module-side rules decision engine and host-side fail-closed wire-safety
consumer exist in strict ISO C11 with no HAL or dynamic allocation:

- **C11 host wire consumer (`firmware/include/micro_classifier_rules.h`,
  `firmware/micro_classifier_rules.c`):**
  - Added `mc_v0_host_action` (`speed_m_s`, `turn_rate_rad_s`, `admitted`) and
    `mc_v0_rules_host_action()`, decoding both `state_frame` and
    `decision_frame` via `mc_v0_decode_{state,decision}()`.
  - Enforces all wire-safety gates (`status == OK`, `catalogue_version == 1`,
    `answer_mask == 7`, sequence and timestamp match, `(validity & 7) == 7`,
    and staleness against `max_age`), failing closed to braking (`0.0, 0.0,
    admitted = 0`) on `NULL` frames, corruption, rejection, or `sector == NONE`,
    while preserving side-sector speed capping, tier-0 in-place pivoting, and
    centre straight-hold when `|bearing| > fov / 6`.
- **Host parity & QEMU verification (`interface/native_verify.py`,
  `firmware/qemu/test_m55_runner.c`, `tests/test_rules_c_parity.py`):**
  - Bound `CHostAction` and `mc_v0_rules_host_action` in `interface/native_verify.py`.
  - Added `test_host_action_wire_consumer()` to `firmware/qemu/test_m55_runner.c`
    exercising a full C11 round-trip (`mc_v0_encode_state` →
    `mc_v0_rules_decide` → `mc_v0_encode_decision` → `mc_v0_rules_host_action`)
    plus side-sector cap, tier-0 pivot, centre straight-hold, and 8 fail-closed /
    non-mutation checks on emulated Cortex-M55 hard-float.
  - Upgraded `tests/test_rules_c_parity.py` closed-loop tests to drive
    `RoverEnv` directly via full C11 `decide → encode → host_action` and verify
    every tick against Python `host_action()` (`atol = 1e-12`), plus 20 new
    wire-safety and invalid-argument non-mutation parity tests.
- **Cortex-M55 footprint & stack audit (`#47709690512`, `mcp-ci-test` @
  `9cb16ec`):**
  - `firmware/micro_classifier_rules.c`: `-O2` `.text = 9,260 B` (`+536 B`),
    `.rodata = 3 B`, max function stack `1,016 B` (`-16 B`), dynamic stack
    `none`; `-Os` `.text = 8,276 B` (`+540 B`), `.rodata = 3 B`, max function
    stack `992 B` (`-24 B`), dynamic stack `none`.
  - Linked QEMU `mps3-an547` test ELF (all 6 `firmware/*.c` + startup/runner +
    `libm`/`libc`): `-O2` `35,608 B` text / `296 B` data / `12,656 B` bss;
    `-Os` `33,712 B` text / `296 B` data / `12,656 B` bss — both `ALL CHECKS PASSED`.
- **Verification (`#47709690512` on `mcp-ci-test` @ `9cb16ec`):** All 4
  triggered jobs passed — `Lint, C/Arm & Fast Core Tests` (Ruff, `git diff --check`,
  **1,258 passed + 1 known QDQ xfail in 126.38 s**), `C Static Analysis &
  Cortex-M55 Build Audit` (GCC `-fanalyzer`, Clang C11, 36 objects, zero
  dynamic stack), and `Cortex-M55 Linked Execution (QEMU mps3-an547)` (`-O2`
  and `-Os` PASS). Full `main` CI follows on push.
- **Evidence limits:** `mc_v0_rules_host_action()` is a diagnostic synthetic
  wire-consumer reference verified on host and QEMU `mps3-an547`; it is not
  board-validated actuation firmware or Q0-Q4 command-admission qualification.
  All qualification and admission flags remain false.

## 483. Python & C11 Rules Stress-Test Matrix and Exposed Edge Cases (2026-12-10)

Full `main` CI (`#47710287973` on `2bedca4`) passed all 5 jobs (**6,775 total
tests passed**: 1,258 fast core + 5,517 `tests/test_sim.py`, 1 expected QDQ
xfail, 36-object Cortex-M55 audit, and QEMU `mps3-an547` at `-O2`/`-Os`).

Added a quarantined synthetic stress-test matrix (`86bff60`) exercising both
`sim/rules.py` and `firmware/micro_classifier_rules.c` under elevated ToF
noise, cell dropout, latency, and odometry error:

- **Harness & workflow additions (`sim/rules_stress.py`,
  `tests/test_rules_stress.py`, `.github/workflows/lab.yml`):**
  - 12 stress profiles (`baseline`, `noise_elevated` `0.05 m`, `noise_extreme`
    `0.08 m`, `dropout_elevated` `15%`, `dropout_heavy` `30%`,
    `latency_elevated` `4 ticks`, `latency_extreme` `6 ticks`, `odom_pos_error`
    `0.20 m`, `odom_heading_error` `±0.15 rad`, `odom_delayed` `2 ticks`,
    `combined_moderate`, `combined_harsh`) across `clear`/`obstacle`/`corridor`/
    `slalom`, checking Python-vs-C11 wire frame and `host_action()` parity on
    every tick.
  - Added 25 pytest cases (all 12 profiles × 4 scenes, `odom_stale` fail-closed
    at `odometry_latency_ticks=4`, `tof_mount_pitch=±0.05 rad`, and strict JSON
    schema/flag checks) and opt-in Cloud Lab task `rules-stress-matrix`.
- **Failed check retained (`#48546530151` on `mcp-ci-test` @ `6632625`):**
  Failed Ruff lint (5 errors in `sim/rules_stress.py`: `RUF009`, 3× `PLR1730`,
  `ISC004`), fixed in `d688553` / `86bff60`.
- **Verification (`#48548490097` on `mcp-ci-test` @ `d688553`, identical diff
  to `86bff60`):** `Lint, C/Arm & Fast Core Tests` passed — Ruff lint,
  `git diff --check`, and **1,283 passed + 1 known QDQ xfail in 181.39 s**.
  Across **48 stress episodes (10,177 ticks)** on seed `20261020`, Python and
  C11 maintained **0 wire mismatches and 0 action mismatches**
  (`max_action_abs_err = 1.11e-16`), with `31/48` episodes succeeding, `5`
  collisions, and `12` timeouts.
- **Exposed edge cases (`seed=20261020`):**
  1. **Elevated ToF noise (`noise_elevated` `0.05 m`, `noise_extreme` `0.08 m`,
     `combined_harsh`):** `0/4` success (all `TIMEOUT`, `0` collisions; `580`,
     `1,460`, and `849` `REJECT_OUT_OF_DOMAIN` ticks respectively). Fixed
     `floor_band_m = 0.03 m` does not scale with `noise_std`, so noisy
     lower-row floor rays cross `< -0.03 m` (OOD reject) or `> +0.03 m`
     (phantom obstacles stalling even `clear`).
  2. **Delayed odometry (`odom_delayed` `2 ticks`, `combined_moderate` `1 tick`):**
     `2/4` success, **2 collisions** (`obstacle`, `slalom`). Both Python and C11
     disable `_historical_blindspot_points()` whenever
     `odometry_latency_ticks != 0` or `ego_sample_tick != tick`, re-exposing
     flank turns into obstacles rotated past `±22.5°`.
  3. **Extreme ToF latency (`latency_extreme` `6 ticks`):** `3/4` success,
     **1 collision** (`obstacle`). With `history_ticks = 8` and `latency = 6`,
     unregistered lag (`0.30 s`) plus minimal pre-`ref_slot` history starves
     blind-spot retention on close maneuvers.
  4. **Tight clearances under resilience profiles:** `dropout_elevated` (4/4,
     min clearance `0.017 m`), `dropout_heavy` (4/4, `0.005 m`),
     `latency_elevated` (4/4, `0.029 m`), `odom_pos_error` (4/4, `0.000 m`),
     and `odom_heading_error` (4/4, `0.022 m`) all succeeded with 0 collisions,
     though `dropout_heavy` and `odom_pos_error` grazed obstacles near `0 m`.
- **Evidence limits:** Stress profiles remain quarantined synthetic simulation
  diagnostics (`synthetic_only=True`); all qualification and admission flags
  remain false.

## 484. Noise-Aware Floor Band & Delayed-Odometry Blind-Spot Hardening (2026-12-10)

Full `main` CI (`#48578361491` on `dd0ade1`) passed across all 5 jobs. Addressed
the two highest-impact edge cases exposed by the stress matrix (§483) identically
in Python (`sim/rules.py`) and ISO C11 (`firmware/micro_classifier_rules.c`):

- **Per-ray noise-aware floor band (`_floor_band()` / `ray_floor_band()`):**
  - Scales the floor tolerance per ray as
    `max(settings.floor_band_m, min(0.9 * tof_mount_height, 4.5 * noise_std * |ray_z|))`
    in binary64 across both Python and C11 for below-floor OOD rejection, current
    obstacle classification, and historical blind-spot obstacle classification.
  - Preserves exact `settings.floor_band_m` behavior when `noise_std == 0`,
    eliminates spurious OOD/phantom-floor stalls under elevated ToF noise
    (`0.05–0.08 m`), and preserves strict rejection of real drop-offs/cliffs.
- **Delayed-odometry blind-spot retention (`_historical_blindspot_points()` /
  `init_blindspot_history()`):**
  - Removed the blanket bailout on `odometry_latency_ticks != 0` /
    `ego_sample_tick != tick` (retaining strict `odometry_latency_ticks == 0`
    enforcement inside `_registered_motion()` / `compute_registered_motion()`).
  - Aligns each historical motion step `s` to its lagged odometry entry
    `ego_slot = min(n - 1, s + ego_lag_ticks)` so obstacles rotated past
    `±22.5°` remain blocked on flank turns even under odometry delay.
  - Kept `floor_band=None` optional in `_historical_blindspot_points()` for
    backward compatibility with direct 4-argument callers.
- **Regression coverage (`tests/test_rules.py`,
  `firmware/qemu/test_m55_runner.c`):**
  - Added noisy-floor jitter tolerance + true-cliff OOD rejection and
    delayed-odometry flank-blocking tests in both Python (`tests/test_rules.py`)
    and Cortex-M55 QEMU (`firmware/qemu/test_m55_runner.c`, including a
    no-history control verifying `RIGHT` is chosen without blind-spot history).
- **Stress-matrix delta (`seed=20261020`, 48 episodes, Python vs C11):**
  - Overall success rose from **31/48 → 43/48**, collisions dropped **5 → 3**,
    timeouts dropped **12 → 2**, and OOD ticks dropped **3,024 → 21**, with
    **0 wire mismatches and 0 action mismatches** across all **7,913 ticks**
    (`max_action_abs_err = 1.11e-16`):
    - `noise_elevated` (`0.05 m`): `0/4 → 3/4` (OOD `580 → 0`, 0 collisions)
    - `noise_extreme` (`0.08 m`): `0/4 → 3/4` (OOD `1,460 → 0`, 0 collisions)
    - `odom_delayed` (`2 ticks`): `2/4 → 3/4` (collisions `2 → 1`)
    - `combined_moderate`: `2/4 → 4/4` (collisions `2 → 0`, OOD `119 → 0`)
    - `combined_harsh`: `0/4 → 3/4` (OOD `849 → 5`, timeouts `4 → 0`, 1 collision)
- **Cortex-M55 footprint & QEMU verification (`#48600664788` on `mcp-ci-test` @
  `20ff941`):**
  - `firmware/micro_classifier_rules.c`: `-O2` `.text = 9,332 B` (`+72 B`),
    `.rodata = 3 B`, max function stack `1,024 B` (`+8 B`), dynamic stack `none`;
    `-Os` `.text = 8,340 B` (`+64 B`), `.rodata = 3 B`, max function stack
    `992 B` (`0 B`), dynamic stack `none`.
  - Linked QEMU `mps3-an547` test ELF (all 6 `firmware/*.c` + startup/runner +
    `libm`/`libc`): `-O2` `36,496 B` text / `296 B` data / `12,656 B` bss;
    `-Os` `34,528 B` text / `296 B` data / `12,656 B` bss — both `ALL CHECKS PASSED`.
- **Failed runs retained (`mcp-ci-test`):**
  - `#48597294566` (`db12e82`): failed `test_historical_blindspot_points_retain_rotated_obstacle_outside_fov`
    (`floor_band` missing default) and QEMU synthetic fixture #7
    (`rules_delayed_odom_blindspot_blocks_flank_turn`, curved reaction path fell
    back to `clearance_radius` for all 3 sectors). Both fixed in `20ff941`.
  - `#48600664788` attempt 1 (`20ff941`): `C Static Analysis & Cortex-M55 Build
    Audit` and `Cortex-M55 Linked Execution (QEMU mps3-an547)` passed; `Lint,
    C/Arm & Fast Core Tests` hit a transient Ubuntu `apt-get` mirror miss
    (`exit 100`). Rerun attempt 2 passed all 4 triggered jobs (**1,285 passed +
    1 known QDQ xfail in 140.76 s**, Ruff and `git diff --check` clean).
- **Evidence limits:** All stress tests, parity checks, and QEMU Cortex-M55 runs
  remain quarantined synthetic simulation diagnostics; no physical VL53L8CX
  response, STM32N6570-DK board validation, or Q0-Q4 qualification is claimed.
  All qualification and admission flags remain false.

## 485. Caller-Owned Flank Obstacle Memory (`RuleMemory` / `mc_v0_rules_memory`) (2026-12-10)

Full `main` CI (`#48605456636` on `58e3060`) passed all 5 jobs after rerunning
the timed-out QEMU `apt` job (**6,802 total tests**: 1,285 fast core + 5,517
`tests/test_sim.py`, 36-object Cortex-M55 audit, QEMU `mps3-an547` PASS at
`-O2`/`-Os`). Cloud Lab 2-seed stateless stress run `#48610212324` (`96`
episodes, `15,559` ticks, `--reference-check`) achieved `82/96` successes, `10`
collisions, `4` timeouts, `125` geometric-reference false clears, and `0`
wire/action mismatches, while exposing `slalom:20261021` grazing at `0.0016 m`
with `3` false clears (`t = 69, 71, 77`). A diagnostic trace (`#48633371660`,
`dda8502`, temporary trace discarded) confirmed stateless 8-tick (`0.40 s`)
history amnesia on `obs0` after it rotated past `±22.5°`, allowing `obs1`
avoidance kicks to turn left into the forgotten flank obstacle.

Implemented an optional, caller-owned, fixed-capacity body-frame flank obstacle
memory identically in Python (`sim/rules.py`) and strict ISO C11
(`firmware/include/micro_classifier_rules.h`,
`firmware/micro_classifier_rules.c`) with zero heap allocation and zero dynamic
stack:

- **C11 & Python API (`mc_v0_rules_memory` / `RuleMemory`):**
  - Fixed capacity `MC_V0_RULES_MEMORY_CAPACITY = 32` points (`~656 B` static
    struct), TTL `MC_V0_RULES_MEMORY_TTL_TICKS = 32` (`1.6 s`), max range
    `min(max_range, 1.6 m)`, rear cutoff `x >= -0.60 m`, and `0.08 m` spatial
    deduplication with deterministic oldest-then-farthest eviction.
  - Added `mc_v0_rules_memory_reset()` and `mc_v0_rules_decide_with_memory()`
    in C11, plus `RuleMemory` and optional `memory=None` on `decide()` and
    `wire_step()` in Python. Existing stateless `mc_v0_rules_decide()` /
    `decide()` behavior is unchanged (`memory == NULL` / `None`).
  - Each `Status.OK` tick propagates retained points from `last_ref_tick` to
    `ref_tick` via `integrate_pose()` (using `history_ego` with `ego_lag_ticks`
    alignment, or single-step `ego` when history is absent), prunes expired /
    out-of-bounds / re-entered-FOV (`|bearing| <= fov/2 - 1e-6`) points so live
    ToF supersedes memory, checks retained points during swept-polyline
    evaluation, and ingests current + blind-spot obstacle points with true
    capture ticks. Rejected frames (`STALE` / `OOD`) and invalid arguments do
    not mutate memory; non-monotonic ticks reset memory cleanly.
- **Bindings, harness & workflow updates (`interface/native_verify.py`,
  `sim/rules_stress.py`, `.github/workflows/lab.yml`):**
  - Bound `CRulesMemory`, `mc_v0_rules_memory_reset`, and
    `mc_v0_rules_decide_with_memory` in `interface/native_verify.py`.
  - Added `--use-memory` / `use_memory` support to `sim/rules_stress.py` and
    Cloud Lab `rules-stress-matrix` (`default: true`).
- **Verification & 2-seed stress-matrix delta (`#48650153993` on `mcp-ci-test`
  @ `633069a`, 96 episodes, `seeds=[20261020, 20261021]`):**
  - All 4 active jobs passed: `Detect Scope`, `Lint, C/Arm & Fast Core Tests`
    (Ruff & `git diff --check` clean; **1,295 passed + 1 expected QDQ xfail in
    276.16 s**), `C Static Analysis & Cortex-M55 Build Audit` (GCC `-fanalyzer`,
    Clang C11 `-Wshadow -pedantic -Werror`, 36 objects, zero dynamic stack), and
    `Cortex-M55 Linked Execution (QEMU mps3-an547)` (`-O2` & `-Os` PASS,
    including new `test_rules_flank_memory()` covering post-8-tick retention at
    tick 12, stateless control, NaN non-mutation, and exact TTL expiry at tick
    32 vs 33).
  - **2-seed stress comparison (Stateless `#48610212324` → Flank Memory
    `#48650153993`, `15,816` ticks):**
    - Totals: **success `82/96 → 92/96`**, **collisions `10 → 1`** (`11/12`
      profiles at `0` collisions; only `latency_extreme` `obstacle:20261020`
      remains), **timeouts `4 → 3`**, **0 wire mismatches, 0 action mismatches**
      (`max_action_abs_err = 1.11e-16`), and exact Python-vs-C internal memory
      state parity on every tick (`tests/test_rules_c_parity.py`).
    - `baseline` `slalom:20261021`: `min_clr` **`0.0016 m → 0.1538 m`**,
      `false_clear` **`3 → 0`**, `ticks` **`181 → 173`**.
    - Profile gains: `baseline` `8/8` (`min_clr 0.002 → 0.147 m`),
      `noise_elevated` `6/8 → 8/8` (`0.018 → 0.185 m`), `noise_extreme`
      `6/8 → 7/8` (`0.048 → 0.198 m`), `latency_extreme` `5/8 (3C) → 7/8 (1C)`,
      `odom_pos_error` `7/8 (1C) → 8/8 (0C, 0.159 m)`, `odom_heading_error`
      `7/8 (1C) → 8/8 (0C, 0.097 m)`, `odom_delayed` `6/8 (2C) → 8/8 (0C,
      0.067 m)`, `combined_moderate` `7/8 (1C) → 8/8 (0C, 0.121 m)`,
      `combined_harsh` `6/8 (2C, 0T) → 6/8 (0C, 2T, 0.062 m)`.
- **Cortex-M55 footprint & QEMU (`#48650153993` @ `633069a`):**
  - `firmware/micro_classifier_rules.c`: `-O2` `.text = 11,644 B` (`+2,312 B`),
    `.rodata = 3 B`, max function stack `1,064 B` (`+40 B`), dynamic stack
    `none`; `-Os` `.text = 10,004 B` (`+1,664 B`), `.rodata = 3 B`, max function
    stack `1,032 B` (`+40 B`), dynamic stack `none`.
  - Linked QEMU `mps3-an547` test ELF (all 6 `firmware/*.c` + startup/runner +
    `libm`/`libc`): `-O2` `39,984 B` text / `296 B` data / `16,408 B` bss;
    `-Os` `37,264 B` text / `296 B` data / `16,408 B` bss — both `ALL CHECKS
    PASSED`.
- **Failed runs retained (`mcp-ci-test`):**
  - `#48632081632` (`6f58a98`): temporary diagnostic trace failed Ruff `I001`;
    fixed in `#48633371660` (`dda8502`, PASS) and discarded.
  - `#48648690895` (`0944946`): attempt 1 passed build audit & QEMU (`-O2`/`-Os`)
    but hit transient Ubuntu `apt` mirror miss on fast-core job; rerun attempt 2
    caught 1 Ruff `I001` blank-line error in `sim/rules.py`, fixed in `633069a`.
- **Evidence limits:** All stress tests, flank-memory parity checks, and QEMU
  Cortex-M55 runs remain quarantined synthetic simulation diagnostics; no
  physical VL53L8CX response, STM32N6570-DK board validation, or Q0-Q4
  qualification is claimed. All qualification and admission flags remain false.

## 486. Cortex-M55 Footprint & Stack Optimization (`micro_classifier_rules.c`) (2026-12-10)

Full `main` CI (`#48651874614` on `0b2a20f`) passed all 5 jobs. Added
per-function Cortex-M55 `.su` stack-usage and `arm-none-eabi-nm` symbol/section
reporting for `firmware/micro_classifier_rules.c` (`-O2` and `-Os`) to
`.github/workflows/ci.yml` and `.github/workflows/lab.yml`, and refactored
`firmware/micro_classifier_rules.c` to cut `.text` and stack usage without
changing any public API, wire output, or IEEE-754 binary64 decision parity:

- **Stack reductions:**
  - Reduced `polyline_batch` from `33` points (`536 B`) to `9` points (`152 B`,
    `8` segments/flush), cutting `384 B` from `sweep_polyline_clear` with
    identical segment-by-obstacle evaluation.
  - Sized `obstacle_ctx` history arrays (`rel_x/y/cos/sin`, `blindspot_mask`,
    `capture_slot`) to `MC_V0_RULES_HISTORY_SLOTS = 7` (slot `7` is never a
    blind-spot history or capture slot) and skipped the unused `start == ref_slot`
    trig pass.
  - Extracted `scan_current_frame()` (`MC_NOINLINE`) so `columns[8]` (`64 B`),
    `supported_mask` (`8 B`), and `reg_x/y/yaw` (`24 B`) release stack before
    subsequent phases; replaced `maneuver_turns[3]`, `maneuver_horizons[3]`,
    and `headings[3]` (`72 B`) with direct scalar branches.
  - Marked sequential phase helpers (`validate_input_and_state`,
    `scan_current_frame`, `init_blindspot_history`, `memory_prepare`,
    `memory_ingest`) and shared multi-call helpers (`integrate_pose`,
    `validate_history_ego_base`, `mask_clears_batch`,
    `batch_clears_all_obstacles`, `sweep_arc_phase`, `sweep_polyline_clear`,
    `ingest_mask_to_memory`) `MC_NOINLINE` to prevent monolithic frame merging
    and `-O2` code duplication.
- **`.text` deduplication:**
  - Replaced 4 duplicated 64-bit LSB scans with `pop_lsb_cell()`.
  - Unified 7 rigid-body 2D transforms and 4 obstacle-mask projection loops
    into `cell_to_xy()`, `transform_2d()`, `mask_clears_batch()`, and
    `ingest_mask_to_memory()`.
  - Collapsed the 4 arc-stepping loops in `sweep_polyline_clear()` into
    `sweep_arc_phase()` and unified 3 `history_ego` validators onto
    `validate_history_ego_base()` + `history_ego_bounds_ok()`.
- **Cortex-M55 footprint & stack delta (`0b2a20f` → `#48654677240` on
  `mcp-ci-test` @ `c086c79`):**
  - `firmware/micro_classifier_rules.c` (`-O2`): `.text` **`11,644 → 10,740 B`**
    (**`-904 B`**, `-7.8%`), `.rodata = 3 B`, max function stack
    **`1,064 → 736 B`** (**`-328 B`**, `-30.8%`, in
    `mc_v0_rules_decide_with_memory.part.0`), dynamic stack `none`.
  - `firmware/micro_classifier_rules.c` (`-Os`): `.text` **`10,004 → 9,660 B`**
    (**`-344 B`**, `-3.4%`), `.rodata = 3 B`, max function stack
    **`1,032 → 728 B`** (**`-304 B`**, `-29.5%`), dynamic stack `none`.
  - Deepest static call-chain stack inside `mc_v0_rules_decide_with_memory`
    (excluding `libm`): `1,384 B` (`-O2`) / `1,340 B` (`-Os`).
  - Linked QEMU `mps3-an547` test ELF (all 6 `firmware/*.c` + startup/runner +
    `libm`/`libc`): `-O2` `39,984 → 39,096 B` text (`-888 B`), `296 B` data,
    `16,408 B` bss; `-Os` `37,264 → 36,872 B` text (`-392 B`), `296 B` data,
    `16,408 B` bss — both `ALL CHECKS PASSED`.
- **Parity & CI verification (`#48654677240` on `mcp-ci-test` @ `c086c79`):**
  - All 4 active jobs passed: `Detect Scope`, `Lint, C/Arm & Fast Core Tests`
    (Ruff & `git diff --check` clean; **1,295 passed + 1 expected QDQ xfail in
    335.71 s**), `C Static Analysis & Cortex-M55 Build Audit` (GCC `-fanalyzer`,
    Clang `-std=c11 -Wshadow -pedantic -Werror`, 36 objects, `-O0/-O2/-Os`
    synthetic parity SHA-256 identical), and `Cortex-M55 Linked Execution (QEMU
    mps3-an547)` (`-O2`/`-Os`).
  - Stateless 1-seed (`48` episodes, `7,913` ticks: `43/48`) and flank-memory
    2-seed (`96` episodes, `15,816` ticks: `92/96`, `1` collision, `3`
    timeouts; `baseline slalom:20261021`: `173` ticks, `min_clr = 0.1538 m`,
    `false_clear = 0`) maintained **0 wire mismatches and 0 action mismatches**
    (`max_action_abs_err = 1.11e-16`).
- **Cancelled profiling runs retained (`mcp-ci-test` @ `d32aa59`):**
  - `#48653436939` (redundant CI run) and `#48653516304` (Cloud Lab
    `c-build-audit` stalled on throttled `apt` mirror) were cancelled in favor
    of `#48654677240`.
- **Evidence limits:** Static `.su` totals exclude external `libm` frames and
  remain compile-only/QEMU synthetic evidence; no STM32N6570-DK board fit or
  Q0-Q4 qualification is claimed. All qualification and admission flags remain
  false.

## 487. Flank-Memory TTL Extension (`32 → 64` Ticks) & Zero-Collision Stress Matrix (2026-12-11)

Full `main` CI (`#48659178759` on `33f865b`) passed all 5 jobs. A diagnostic
trace (`#48659735692` on `mcp-ci-test` @ `97c6f42`, temporary trace discarded)
of the sole remaining collision in the 96-episode 2-seed flank-memory stress
matrix (`latency_extreme` on `obstacle:20261020`) confirmed:

- Zero `RuleMemory` resets (`reset_ticks=[]`), ruling out history-window reset
  edges.
- Under `6`-tick ToF latency (`0.30–0.35 s`), slow crawling (`v = 0.00–0.25 m/s`)
  kept `obs0` `0.018–0.063 m` off the right flank (`-67°` to `-82°`) beyond the
  `32`-tick (`1.6 s`) wall-clock TTL; memory drained to `nM = 0` at `t=138`
  while `obs0` was `0.015 m` away, triggering 4 consecutive false clears and
  impact at `t=142`.
- Counterfactual `RuleSettings(register_motion=True)` + `RuleMemory` timed out
  all `8/8` `latency_extreme` episodes (`344/400` OOD ticks each) due to near
  floor cells shifting outside the `±22.5°` column support mask.

Applied minimal constant-only mitigation across Python and ISO C11:

- **TTL increase (`32 → 64` ticks / `3.2 s`):** Updated
  `MC_V0_RULES_MEMORY_TTL_TICKS` in `firmware/include/micro_classifier_rules.h`
  and `RULES_MEMORY_TTL_TICKS` in `sim/rules.py` from `32` to `64`, and bound
  the QEMU Cortex-M55 TTL boundary check in `firmware/qemu/test_m55_runner.c`
  (`test_rules_flank_memory()`) directly to `MC_V0_RULES_MEMORY_TTL_TICKS`
  (retains at tick `64`, expires at tick `65`). Geometric pruning (`nx < -0.60 m`,
  `dist >= 1.6 m`, and FOV re-entry) continues to clear passed obstacles
  immediately.
- **Verification & 2-seed stress-matrix delta (`#48669374093` on `mcp-ci-test`
  @ `4ffc8df`, 96 episodes, `seeds=[20261020, 20261021]`):**
  - All 4 active jobs passed: `Detect Scope`, `Lint, C/Arm & Fast Core Tests`
    (Ruff & `git diff --check` clean; **1,295 passed + 1 expected QDQ xfail in
    253.02 s**), `C Static Analysis & Cortex-M55 Build Audit` (GCC `-fanalyzer`,
    Clang C11 `-Wshadow -pedantic -Werror`, 36 objects, zero dynamic stack), and
    `Cortex-M55 Linked Execution (QEMU mps3-an547)` (`-O2` & `-Os` PASS).
  - **Flank-memory 2-seed matrix (`TTL=32` `#48654677240` → `TTL=64`
    `#48669374093`, `15,713` ticks):**
    - Totals: **success `92/96 → 94/96`**, **collisions `1 → 0`** (`12/12`
      profiles at `0` collisions), **timeouts `3 → 2`**, **0 wire mismatches,
      0 action mismatches** (`max_action_abs_err = 1.11e-16`).
    - `latency_extreme`: `7/8 (1C, 0T) → 8/8 (0C, 0T)` (`min_clr 0.000 → 0.036 m`).
    - `combined_harsh`: `6/8 (0C, 2T) → 7/8 (0C, 1T)` (`min_clr 0.062 → 0.245 m`;
      only `corridor:20261020` times out safely).
    - `noise_extreme`: `7/8 (0C, 1T)` (`min_clr 0.198 → 0.362 m`; `slalom` now
      `2/2`, lone conservative timeout on `corridor:20261021`).
    - `baseline slalom:20261021`: `ticks = 173`, `min_clr` **`0.1538 → 0.2706 m`**,
      `false_clear = 0`.
  - **Cortex-M55 footprint & QEMU (`#48669374093`):**
    - `firmware/micro_classifier_rules.c`: **0 B delta** at both `-O2`
      (`.text = 10,740 B`, `.rodata = 3 B`, max stack `736 B`, dynamic stack
      `none`) and `-Os` (`.text = 9,660 B`, `.rodata = 3 B`, max stack `728 B`,
      dynamic stack `none`).
    - Linked QEMU `mps3-an547` test ELF: `-O2` `39,104 B` text (`+8 B` in test
      runner) / `296 B` data / `16,408 B` bss; `-Os` `36,872 B` text (`0 B`) /
      `296 B` data / `16,408 B` bss — both `ALL CHECKS PASSED`.
- **Evidence limits:** All stress tests, parity checks, and QEMU Cortex-M55 runs
  remain quarantined synthetic simulation diagnostics; no physical VL53L8CX
  response, STM32N6570-DK board validation, or Q0-Q4 qualification is claimed.
  All qualification and admission flags remain false.

## 488. Priority Reset: Generic STM32 Cortex-M55 Classifier Harness Plan (2026-12-11)

Full `main` CI (`#48730904971` on `a3c7e56`) passed all 5 jobs (**6,812 passed,
1 expected QDQ xfail**: 1,295 fast core + 5,517 `tests/test_sim.py`, Ruff and
`git diff --check` clean, GCC `-fanalyzer`, Clang C11, 36-object Cortex-M55
build/stack audit with zero dynamic stack, and QEMU `mps3-an547` `-O2`/`-Os`
`ALL CHECKS PASSED`).

Following user clarification of the primary project objective—building a
**reusable harness to train, quantize, and run minimal typed classifier models
as drop-in STM32N657 decision modules**, with the rover serving as **Demo Task
#1**—updated the active project plan across `DESIGN.md`,
`docs/design/12-implementation-milestones.md`, `AGENTS.md`, and `README.md`:

- **Frozen baseline (`a3c7e56`):** Further rover heuristic tuning (`sim/rules.py`,
  `firmware/micro_classifier_rules.c`) and standalone synthetic arithmetic/proof
  audits (`SC18-v0`, etc.) are frozen unless they block a named harness or
  target gate. The `a3c7e56` rules + flank-memory baseline (`94/96`, `0`
  collisions, `0` wire/action mismatches) is retained as Demo Task #1's
  deterministic comparison baseline.
- **New active 4-slice harness roadmap (`DESIGN.md` §12):**
  1. **Slice 1 (`train/`):** Config-driven, MCU-friendly PyTorch student family
     (`MLP` / `Conv2D+ReLU` static trunks outputting `<= 256` features into
     typed `noul`/`choice`/`score` heads matching `MC_V0_HEAD_MAX_FEATURES` /
     `MC_V0_HEAD_MAX_OUTPUTS`), supporting hard oracle/labeled supervision and
     soft teacher distributions (CE + KL + optional Brier loss), deterministic
     splits, and validation temperature scaling.
  2. **Slice 2 (`export/`):** Dual quantized export emitting a self-contained
     static INT8 C11 weight bundle (for Cortex-M55 CPU execution) plus a
     matching static INT8 QDQ ONNX trunk (for `export/st_compile.py` /
     Neural-ART NPU upgrade).
  3. **Slice 3 (`firmware/`):** Zero-HAL, zero-heap ISO C11 Cortex-M55 INT8
     trunk executor (`micro_classifier_nn.{h,c}`) wired into
     `micro_classifier_heads.c` / `assembly.c` / `math.c` / `history.c` /
     `codec.c`, verified on host C11 and QEMU `mps3-an547` (`-O2`/`-Os`) with
     full `.su` stack and `.text` audits.
  4. **Slice 4 (Demo Task #1 & HIL):** Train, export, and evaluate a compact
     (`< 32 KiB` INT8) rover classifier through the generic harness side-by-side
     against `a3c7e56` with zero core runtime edits, plus a minimal UART/USB
     HIL module runner scaffold for STM32N6570-DK.
- **Deferred teacher-refresh watchlist (not adopted / unverified):** Noted
  newer Oct–Dec 2026 open multimodal decision models (`baselabs/elephant-1`,
  `baselabs/mammoth-1`, `perplexity-ai/pplx-decider-flash-v1.3`,
  `perplexity-ai/pplx-decider-v1.3`, `t-tech/T-Decision-1`) for future M3
  perceptual/semantic tasks only. None are downloaded, approved, or audited for
  training-data provenance / TypeSafe Jev non-contamination (`DESIGN.md` §10)
  yet; Demo Task #1 uses deterministic oracle labels without an LLM teacher.
- **Evidence limits:** Documentation/plan update only — no new code, trained
  model, ST compiler execution, or physical board measurement exists yet. All
  qualification and command-admission flags remain `false`.

## 489. Slice 1 Implemented: Config-Driven STM32 Student Family & Training Harness (`train/`) (2026-12-11)

Full `main` CI (`#48816586764` on `eb35e3a`, adding
`docs/design/14-stm32-classifier-harness-spec.md`) passed all 5 jobs.
Implemented **Slice 1** of the generic STM32 Cortex-M55 classifier harness
(`DESIGN.md` §12 / §14) in `train/` with end-to-end unit coverage in
`tests/test_train_harness.py`:

- **Declarative specs & V0 STM32 bound checking (`train/specs.py`):**
  - `HeadSpec`, `TaskSpec`, `ConvLayerSpec`, `PoolLayerSpec`,
    `LinearLayerSpec`, `StudentSpec`, and `resolve_architecture()`.
  - Enforces all §14 V0 static limits: `1..16` trunk layers, `1..8` heads,
    `1..256` final trunk features (`MC_V0_HEAD_MAX_FEATURES`), `2..5` options
    per head (`noul` strictly `2`), `<= 4,096` elements per intermediate
    tensor (`required_arena_bytes = 2 * max_tensor_elems`), `k in {1, 3}`,
    `stride in {1, 2}`, `pad in {0, 1}`, `groups in {1, in_c}`, and static
    `AvgPool2d` / `global_pool`.
- **Student family & exact folding (`train/models.py`):**
  - `MicroClassifier(nn.Module)` supporting `mlp`, `conv2d`, and dual-branch
    `conv2d_mlp` (spatial grid + flat auxiliary vector) with optional
    `input_mean`/`input_inv_std` normalization buffers and typed probability
    readout (`predict_probabilities()`).
  - Float64-exact `fold_batchnorm_conv2d()`, `fold_batchnorm_linear()`,
    `fold_student_batchnorm()`, and `fold_temperatures_into_heads()`.
- **Deterministic zero-overlap splits (`train/splits.py`):**
  - `make_split_manifest()` (sample-level or group-level `train`/`val`/`test`
    partitioning with SHA-256 digests) and `validate_split_manifest()`
    rejecting tampered digests or cross-split sample/index/group overlap.
- **Multi-head trainer, calibration & checkpoints (`train/trainer.py`):**
  - `DatasetSplit`, `LossConfig`, `TrainConfig`, and `compute_multihead_loss()`
    supporting masked hard labels (`-1` ignored; `BCEWithLogitsLoss` for
    `noul`, `CrossEntropyLoss` for `choice`/`score`) and soft teacher
    distributions (`T^2 * KL` + optional Brier score) simultaneously across
    mixed heads.
  - Per-head validation temperature calibration (`fit_head_temperatures()`,
    L-BFGS minimizing NLL with non-regression fallback to `1.0`),
    `evaluate_head_metrics()` / `evaluate_student()` (accuracy, macro-F1, NLL,
    Brier, ECE), `save_training_artifacts()` (`split_manifest.json`,
    `metrics.json`, `checkpoint.pt`), and safe `load_checkpoint(...,
    weights_only=True)`.
- **Verification (`#48824483353` on `mcp-ci-test` @ `867950b`):**
  - All active jobs passed: `Detect Scope`, `Lint, C/Arm & Fast Core Tests`
    (`ruff check .` and `git diff --check` clean; **1,300 passed, 1 expected
    QDQ xfail** in `332.75 s`).
  - `tests/test_train_harness.py` (5 test groups) verified V0 bound
    enforcement, grouped split determinism and overlap/tamper rejection,
    BatchNorm + temperature folding exactness (`< 1e-6`), hard-label MLP
    convergence with masked labels and `weights_only=True` checkpoint
    round-trip, and dual-branch `(2, 8, 8) + 4` `conv2d_mlp` convergence with
    soft teacher KL+Brier and mixed hard/soft heads.
- **Failed temporary runs retained (`mcp-ci-test`):**
  - `#48817923847` (`5eb423c`): 7 Ruff lint errors (`RUF022` in
    `train/__init__.py`, 4× `RUF046` and 2× `TRY004` in `train/splits.py`);
    fixed in `457e59d`.
  - `#48822461721` (`457e59d`): Ruff clean and `1,299/1,300` passed;
    `test_mlp_hard_label_training_convergence_and_artifacts` reached
    `val_post_calibration["mean_accuracy"] = 0.8642` vs `>= 0.88` on a
    360-sample synthetic fixture; increased synthetic fixture size to `600`
    samples (`60` epochs, `lr = 1e-2`) in `867950b` (`#48824483353`, PASS).
- **Evidence limits:** Synthetic unit fixtures only — no trained rover/task
  student, INT8 dual export (Slice 2), C11 neural trunk executor (Slice 3),
  ST Edge AI Core run, or STM32N6570-DK board measurement exists yet. All
  qualification and command-admission flags remain `false`.

## 490. Slice 2 Implemented: Dual INT8 C11 Weight Bundle & Opset-13 QDQ ONNX Exporter (`export/harness_export.py`) (2026-12-11)

Full `main` CI (`#48834072084` on `b52e935`, Slice 1) passed all 5 jobs.
Implemented **Slice 2** of the generic STM32 Cortex-M55 classifier harness
(`DESIGN.md` §12 / §14.3) in `export/harness_export.py` with unit coverage in
`tests/test_harness_export.py`:

- **Quantization & Python C11-parity reference (`export/harness_export.py`):**
  - `asymmetric_qparams()` and `quantize_student()` accept a folded
    `MicroClassifier` or `weights_only=True` `checkpoint.pt` path; calibrate
    asymmetric per-tensor signed INT8 activation scales/zero-points (exact `0.0`
    representability, `zp = -128` for ReLU outputs, unified concat-domain
    `(aux_scale, aux_zero_point)` for dual-branch `conv2d_mlp` with post-fusion
    linear layers), symmetric per-output-channel signed INT8 weights (`[-127,
    127]`, `zp = 0`), `int32` biases (`BIAS_Q_CLAMP = 2_000_000_000`), and
    `float32` per-channel effective multipliers `(in_scale * w_scale[c]) /
    out_scale`.
  - `run_quantized_reference()` mirrors §14.3 / §14.4 C11 integer arithmetic
    (`int32` Conv2D for `groups=1` and depthwise `groups=in_c`, `int32`
    AvgPool2D, `int32` Linear, round-to-nearest-even `np.rint` requantization
    with fused ReLU `q_min = out_zero_point`, single final dequantization,
    `float32` temperature-folded heads, sign-stable sigmoid/softmax, and Jev
    confidence matching `mc_v0_answer_confidence()`).
- **Dual export artifacts (`render_c11_weights`, `export_onnx_trunk`,
  `export_student_bundle`):**
  - Emits zero-HAL ISO C11 `<model>_weights.h` and `<model>_weights.c` with
    designated initializers matching `mc_nn_layer_desc`, `mc_nn_head_desc`, and
    `mc_nn_model_desc` (`ABI_VERSION = 1`).
  - Reuses `export.m1a.export_float` and `export.m1a.quantize_model` to emit
    static opset-13 float + signed INT8 QDQ ONNX trunks
    (`<model>_trunk_float.onnx`, `<model>_trunk_int8.prepared.onnx`,
    `<model>_trunk_int8.onnx`), verified with `onnx.checker.check_model(...,
    full_check=True)`.
  - Emits `<model>_golden.json` (`micro-classifier/harness-golden/1`, including
    per-layer `int8` SHA-256 digests and protocol v0 CRC32 `wire_frame_hex`
    when wire-compatible) and `<model>_manifest.json`
    (`micro-classifier/trained-trunk/1`, `untrained = False`, all
    `qualification_flags = False`, file sizes/SHA-256 digests, caller arena
    totals, and float vs. C11-INT8 vs. ORT-QDQ parity).
- **Verification (`#48842367288` on `mcp-ci-test` @ `40bcd7f`):**
  - All active jobs passed: `Detect Scope`, `Lint, C/Arm & Fast Core Tests`
    (`ruff check .` and `git diff --check` clean; **1,304 passed, 1 expected
    QDQ xfail** in `258.96 s`).
  - `tests/test_harness_export.py` verified asymmetric qparams, trained 4-head
    MLP (`catalogue_version = 0`, `model_version = 2`) dual export + protocol
    v0 CRC32 `decode_decision` round-trip, dual-branch `(2, 8, 8) + 4`
    depthwise `conv2d_mlp` (`< 32 KiB` weights, unified concat domain),
    direct-concat `conv2d_mlp`, pure 4D `conv2d` (`[1, 2, 8, 8]`), relative
    feature RMSE (`< 8%` of feature RMS and `< 0.15` absolute), per-head argmax
    agreement (`>= 90%`) and mean probability error (`< 0.05`), plus unsafe-name
    and non-empty-output guards.
- **Failed temporary run retained (`mcp-ci-test`):**
  - `#48838845822` (`fdbbf9c`): Ruff clean and `1,302/1,304` passed; two
    synthetic export tests calibrated min/max on only 32 training samples and
    checked unscaled feature RMSE (`0.1100` vs `< 0.05` on MLP; `0.1115` vs
    `< 0.08` on ORT QDQ Conv2D+MLP). Fixed in `40bcd7f` by calibrating on the
    full training split and checking scale-normalized relative RMSE + per-head
    probability/argmax parity (`#48842367288`, PASS).
- **Evidence limits:** Synthetic unit fixtures only — C11 neural trunk executor
  (Slice 3), QEMU Cortex-M55 parity execution, trained rover student (Slice 4),
  ST Edge AI Core 4.0.1 compilation, and STM32N6570-DK board measurements do
  not yet exist. All qualification and command-admission flags remain `false`.

## 491. Slice 3 Implemented: Portable C11 Cortex-M55 INT8 Trunk Executor & QEMU Parity (`firmware/micro_classifier_nn.{h,c}`) (2026-12-11)

Full `main` CI (`#48848966092` on `1cef39a`, Slice 2) passed all 5 jobs.
Implemented **Slice 3** of the generic STM32 Cortex-M55 classifier harness
(`DESIGN.md` §12 / §§14.4–14.6) across `firmware/`, `interface/native_verify.py`,
`firmware/qemu/test_m55_runner.c`, `.github/workflows/{ci,lab}.yml`, and
`tests/test_nn_c_parity.py`:

- **C11 ABI & zero-HAL INT8 trunk executor (`firmware/include/micro_classifier_nn.h`,
  `firmware/micro_classifier_nn.c`):**
  - Strict ISO C11 (`-std=c11 -Wall -Wextra -Werror -pedantic -Wshadow`), zero
    HAL, zero heap, zero mutable global state, `#error` on `__FAST_MATH__` /
    `__FINITE_MATH_ONLY__`, and IEEE-754 binary32/binary64 `_Static_assert`s.
  - Defines ABI v1 descriptors (`mc_nn_layer_desc`, `mc_nn_head_desc`,
    `mc_nn_model_desc`, `mc_nn_workspace`) with §14.4 static limits
    (`MC_NN_MAX_LAYERS=16`, `MC_NN_MAX_HEADS=8`, `MC_NN_MAX_FEATURES=256`,
    `MC_NN_MAX_TENSOR_ELEMS=4096`) and the backend-agnostic `mc_nn_trunk_fn`
    swap-in hook for ST Neural-ART (`ll_aton`) offload.
  - `mc_nn_validate_model()` enforces fail-closed ABI, `uint64_t`-safe shape
    continuity, scale/zero-point alignment across layers (including quantized
    and float auxiliary concatenation), `required_arena_bytes >= 2 * max_elems`,
    unique head `question_id`s, and finite weights/biases/scales.
  - `mc_nn_trunk_cpu()` runs ping-pong `int8_t` Conv2D (`groups=1` and
    depthwise `groups=in_c`), AvgPool2D, and Linear with exact `int32_t` MACs,
    `rint()` round-to-nearest-even requantization, fused ReLU
    (`q_min = out_zero_point`), and single final dequantization.
  - `mc_nn_infer()` dispatches `trunk_fn` (defaulting to `mc_nn_trunk_cpu`),
    validates finite features, evaluates `1..8` typed heads via
    `mc_v0_dense_head()` + `mc_v0_sigmoid()` / `mc_v0_softmax()` (with an exact
    binary64 3-option fallback for generic heads) and Jev confidence into staged
    storage before atomically updating `answers_out`.
- **Host ctypes bindings, build audit, QEMU runner & parity tests:**
  - Registered `micro_classifier_nn.{h,c}` in `interface/native_verify.py`
    (`SOURCES`/`HEADERS` + `CNN*` ctypes structs/bindings), expanding
    `interface/build_audit.py` from 36 to 42 host + Cortex-M55 objects.
  - Added `test_nn_trunk_and_infer()` to `firmware/qemu/test_m55_runner.c` and
    linked `micro_classifier_nn.c` in `.github/workflows/{ci,lab}.yml` (plus
    per-function `.su`/symbol audit reporting in `ci.yml`).
  - Added `tests/test_nn_c_parity.py` compiling Slice 2 generated
    `<model>_weights.c` under `-Werror -Wshadow -pedantic` and asserting `0`-LSB
    INT8 trunk parity and `<= 1e-6` feature/probability/confidence/CRC32-wire
    parity across MLP, dual-branch depthwise `conv2d_mlp` (with generic
    3-option head), direct-concat float aux, pure 1D-kernel `conv2d`, custom
    `CNNTrunkFn` NPU hook, atomicity guards, and `-ffast-math` rejection.
- **Verification (`#48851195556` on `mcp-ci-test` @ `3b88705`; attempt 1 hit
  Ubuntu `apt` mirror throttling on two jobs, `rerun_failed` passed 4/4):**
  - `Lint, C/Arm & Fast Core Tests`: Ruff & `git diff --check` clean; **1,309
    passed, 1 expected QDQ xfail** in `196.85 s`.
  - `C Static Analysis & Cortex-M55 Build Audit`: GCC `-fanalyzer`, Clang C11,
    42 objects (`-O0`/`-O2`/`-Os`), zero unbounded dynamic stack.
    - `firmware/micro_classifier_nn.c` at **`-O2`**: `.text = 5,096 B`,
      `.rodata = 0 B`, max stack `384 B` (`mc_nn_infer`), `run_conv2d = 152 B`,
      `mc_nn_validate_model = 96 B`, `run_avgpool2d = 72 B`,
      `mc_nn_trunk_cpu = 56 B`, `run_linear = 48 B`, dynamic stack `none`;
      deepest static call chain excl. `libm` = `2,512 B` (`384 + 2,128` in
      `mc_v0_dense_head`).
    - `firmware/micro_classifier_nn.c` at **`-Os`**: `.text = 4,552 B`,
      `.rodata = 0 B`, max stack `392 B` (`mc_nn_infer`), `run_conv2d = 128 B`,
      `mc_nn_validate_model = 96 B`, `run_avgpool2d = 64 B`,
      `mc_nn_trunk_cpu = 56 B`, `run_linear = 56 B`,
      `normalized_input_at = 8 B`, `finite_positive_f32 = 0 B`, dynamic stack
      `none`; deepest static call chain excl. `libm` = `2,528 B` (`392 + 2,136`
      in `mc_v0_dense_head`).
    - All other 6 `firmware/*.c` objects unchanged (`micro_classifier_rules.c`
      remains `10,740 B` / `736 B` at `-O2`, `9,660 B` / `728 B` at `-Os`).
  - `Cortex-M55 Linked Execution (QEMU mps3-an547)`:
    - `-O2` ELF: `46,304 B` text / `296 B` data / `16,408 B` bss — `ALL CHECKS PASSED`.
    - `-Os` ELF: `43,576 B` text / `296 B` data / `16,408 B` bss — `ALL CHECKS PASSED`.
- **Evidence limits:** Host/QEMU Cortex-M55 synthetic parity evidence only — no
  trained Demo Task #1 rover student (Slice 4), ST Edge AI Core 4.0.1
  compilation, or physical STM32N6570-DK board measurement exists yet. All
  qualification and command-admission flags remain `false`.

## 492. Slice 4a Implemented: Three-Question Catalogue 1 Student `model_version >= 1` Wire Contract (2026-12-12)

Full `main` CI (`#48899258955` on `78546cf`, Slice 3) passed all 5 jobs.
Implemented **Slice 4a** (`DESIGN.md` §14.1 compatibility gate) symmetrically
across Python, C11 firmware, exporter, and Cortex-M55 QEMU checks:

- **Symmetric wire contract update (`interface/protocol.py`,
  `firmware/micro_classifier_codec.c`):**
  - Removed the `model_version != 0` rejection on `catalogue_version == 1`
    (`MC_V0_RULES_CATALOGUE_VERSION`).
  - `(catalogue_version=1, model_version=0)` remains reserved for deterministic
    rules (`micro_classifier_rules.c` / `sim/rules.py` untouched);
    `(catalogue_version=1, model_version in 1..65535)` now encodes and decodes
    trained 3-question student modules on the existing 100-byte CRC32 frame
    (`answer_mask == 7` required on `OK`, `mode` question 4 still rejected
    atomically).
  - Existing host consumers (`sim/rules.py:host_action()`,
    `firmware/micro_classifier_rules.c:mc_v0_rules_host_action()`) require zero
    edits because they already gate on `catalogue_version == 1` and
    `answer_mask == 7`.
- **Exporter & test updates (`export/harness_export.py`,
  `tests/test_interface.py`, `tests/test_harness_export.py`,
  `firmware/qemu/test_m55_runner.c`,
  `docs/design/02-goals-boundaries-and-open-requirements.md`):**
  - Enabled 100-byte CRC32 `wire_frame_hex` golden generation for 3-question
    `catalogue_version == 1, model_version >= 1` students in
    `_maybe_encode_wire_frame()`.
  - Updated the 4 catalogue-1 contract assertions in `tests/test_interface.py`
    (explicitly user-approved) and added 100-byte `model_version == 1`
    encode/decode verification to `tests/test_harness_export.py` and
    `firmware/qemu/test_m55_runner.c`.
- **Verification (`#48902229155` on `mcp-ci-test` @ `09b1aa3`, 4/4 active jobs
  PASS):**
  - `Lint, C/Arm & Fast Core Tests`: Ruff & `git diff --check` clean; **1,313
    passed, 1 expected QDQ xfail** in `352.05 s`.
  - `C Static Analysis & Cortex-M55 Build Audit`: GCC `-fanalyzer`, Clang C11,
    42 objects (`-O0`/`-O2`/`-Os`), zero unbounded dynamic stack.
  - `Cortex-M55 Linked Execution (QEMU mps3-an547)`:
    - `-O2` ELF: `46,504 B` text / `296 B` data / `16,408 B` bss — `ALL CHECKS PASSED`.
    - `-Os` ELF: `43,752 B` text / `296 B` data / `16,408 B` bss — `ALL CHECKS PASSED`.
- **Evidence limits:** Wire-contract and synthetic export/QEMU checks only — no
  trained Demo Task #1 rover student (Slice 4b), UART/USB HIL runner (Slice 4c),
  ST Edge AI Core 4.0.1 compilation, or STM32N6570-DK board measurement exists
  yet. All qualification and command-admission flags remain `false`.

## 493. Slice 4b Implemented: Demo Task #1 Rover Student Training & Closed-Loop C11 Benchmark (`train/rover_demo.py`, `sim/student_benchmark.py`) (2026-12-12)

Full `main` CI (`#48904491669` on `e7badf3`, Slice 4a) passed all 5 jobs.
Implemented **Slice 4b** of the generic STM32 Cortex-M55 classifier harness
(`DESIGN.md` §12) with zero edits to `firmware/` or frozen `sim/rules.py`:

- **Demo Task #1 training & dual export (`train/rover_demo.py`):**
  - `rover_task_spec()`: declarative `(2, 8, 8)` ToF range/validity grid + `4`
    auxiliary ego features (`132` float32 inputs) mapped to the 3 active
    `catalogue_version == 1` heads (`path_blocked`, `clear_sector`,
    `speed_tier`).
  - `rover_student_spec()`: compact `< 16 KiB` INT8 `Conv2D+MLP` trunk
    (`Conv2D(12, 3x3)` → depthwise `Conv2D(12, 3x3, s=2)` → `Conv2D(12, 1x1)`
    → `AvgPool2D(4, 1)` preserving 4 horizontal ToF sectors + `4` aux →
    `Linear(32)`), fitting well under the `32 KiB` weight cap and `<= 2,048 B`
    ping-pong arena.
  - `observation_to_features()` and fail-closed `pre_inference_reject_status()`
    (emitting `REJECT_STALE_INPUT` / `REJECT_OUT_OF_DOMAIN` prior to neural
    execution).
  - Deterministic multi-profile/multi-seed `collect_rover_oracle_dataset()`
    using `sim/rules.py:decide()` (with `RuleMemory`, no LLM teacher),
    episode-grouped `make_split_manifest()`, `train_student()` with validation
    temperature calibration, and `export_student_bundle()` emitting C11 weights
    (`rover_demo_v1_weights.{h,c}`), static opset-13 QDQ ONNX trunk
    (`[1, 132] -> [1, 32]`), and 100-byte CRC32 catalogue-1 wire goldens.
- **Side-by-side C11 closed-loop benchmark (`sim/student_benchmark.py`):**
  - `compile_student_library()` compiles exported `<model>_weights.c` under
    `-std=c11 -Wall -Wextra -Werror -pedantic -Wshadow` against **unmodified**
    `firmware/micro_classifier_{codec,history,math,heads,assembly,rules,nn}.c`.
  - `c_student_decide_frame()` and `run_student_episode()` drive the closed-loop
    simulator through `mc_nn_infer()` → 100-byte `catalogue_version=1,
    model_version=1` wire frame → `mc_v0_rules_host_action()`, verifying per-tick
    `0`-LSB INT8 trunk parity, `<= 1e-6` probability parity, and `<= 1e-12`
    host-action parity against the Python quantized reference.
  - `benchmark_student_vs_rules()` runs identical profiles/scenes/seeds against
    the frozen `a3c7e56` C11 rules baseline with Markdown comparison reporting.
- **Verification (`#48905243946` on `mcp-ci-test` @ `20001a6`):**
  - `Detect Scope` & `Lint, C/Arm & Fast Core Tests`: **PASS** (`ruff check .`
    and `git diff --check` clean; **1,315 passed, 1 expected QDQ xfail** in
    `375.36 s`).
  - `tests/test_rover_student_demo.py` verified feature packing, stale/OOD
    rejection guards, 36-episode oracle training (`val` mean acc `>= 0.78`,
    `test` mean acc `>= 0.75`, `path_blocked` test acc `>= 0.80`), `< 16 KiB`
    INT8 weight budget (`<= 2,048 B` arena), static opset-13 QDQ ONNX and
    100-byte wire goldens, and held-out seed `20261020` closed-loop C11
    benchmark across 12 episodes (`baseline`, `noise_elevated`,
    `dropout_elevated` × 4 scenes): `0` INT8 trunk mismatches, `0` wire
    mismatches, `0` host-action mismatches, frozen rules `12/12` (`0`
    collisions), student `baseline/clear` PASS and `>= 6/12` episodes succeeded
    *(pytest `-q` captured passing stdout; exact per-profile breakdown is
    available via `python -m sim.student_benchmark` or `pytest -s`)*.
- **Evidence limits:** Synthetic simulator oracle rollouts and host C11
  execution only — no UART/USB HIL bridge (Slice 4c), ST Edge AI Core 4.0.1
  compilation, or physical STM32N6570-DK board measurement exists yet. All
  qualification and command-admission flags remain `false`.

## 494. Slice 4c Implemented: Zero-HAL Firmware HIL Runner & Host UART/USB Bridge (`firmware/micro_classifier_hil.{h,c}`, `interface/hil_bridge.py`) (2026-12-12)

Full `main` CI (`#48907934825` on `a01c8e3`, Slice 4b) passed all 5 jobs.
Implemented **Slice 4c** — completing all 4 planned slices of the generic STM32
Cortex-M55 micro-classifier harness (`DESIGN.md` §12) — across `firmware/`,
`interface/`, `firmware/qemu/test_m55_runner.c`, `.github/workflows/{ci,lab}.yml`,
and `tests/test_hil_bridge.py`:

- **Zero-HAL framed firmware HIL runner (`firmware/include/micro_classifier_hil.h`,
  `firmware/micro_classifier_hil.c`):**
  - Strict ISO C11 (`-std=c11 -Wall -Wextra -Werror -pedantic -Wshadow`), zero
    HAL, zero heap, zero mutable global state, `#error` on `__FAST_MATH__` /
    `__FINITE_MATH_ONLY__`, and IEEE-754 binary32/binary64 `_Static_assert`s.
  - `mc_hil_init()`, `mc_hil_step_state()`, `mc_hil_feed()`, and
    `mc_hil_flush()` bridge `mc_v0_stream_feed()` → caller `mc_hil_feature_fn`
    → `mc_nn_infer()` (supporting `mc_nn_trunk_fn` NPU swap-in without CPU
    arena) → `mc_v0_encode_decision()` → caller `mc_hil_tx_fn`.
  - Validates v0 wire-catalogue alignment (`catalogue_version=1` 3-head or
    `catalogue_version=0` 4-head) at init, ignores echoed `Decision` packets on
    RX, measures optional microsecond `latency_us`, and fails closed to clean
    36-byte rejection/`FAULT` frames on stale/OOD/NaN inputs or inference errors.
- **Host UART/USB bridge & C11 loopback (`interface/hil_bridge.py`,
  `interface/native_verify.py`):**
  - Registered `micro_classifier_hil.{h,c}` in `interface/native_verify.py`
    (`SOURCES`/`HEADERS` + `CHil*` ctypes structs/bindings), expanding
    `interface/build_audit.py` from 42 to 48 host + Cortex-M55 objects.
  - Added `SerialHilTransport` (`pyserial` UART/USB transport for physical
    STM32N6570-DK targets), `LoopbackC11HilTransport` (in-process zero-HAL C11
    runner with configurable UART chunking/noise injection and NPU hook),
    fail-closed `HilSession` (sequence/timestamp/CRC matching + `step_host_action()`
    braking fallback on timeout or corruption), and CLI probe (`python -m
    interface.hil_bridge`).
- **QEMU & host verification (`#48908955332` on `mcp-ci-test` @ `1bf39e3`, 4/4
  active jobs PASS):**
  - `Lint, C/Arm & Fast Core Tests`: Ruff & `git diff --check` clean; **1,320
    passed, 1 expected QDQ xfail** in `447.22 s` (5 new tests in
    `tests/test_hil_bridge.py` covering noisy/fragmented 7 B C11 loopback,
    exact `<= 1e-6` quantized parity, stale/NaN fail-closed 36 B frames, NPU
    hook swap-in, closed-loop `clear` rover episode over HIL bridge, mocked
    `pyserial` timeout/CRC failure, and `-ffast-math`/`-ffinite-math-only`
    rejection).
  - `C Static Analysis & Cortex-M55 Build Audit`: GCC `-fanalyzer`, Clang C11,
    48 objects (`-O0`/`-O2`/`-Os`), zero unbounded dynamic stack.
    - `firmware/micro_classifier_hil.c` at **`-O2`**: `.text = 800 B`,
      `.rodata = 8 B`, max stack `312 B` (`mc_hil_step_state.part.0`),
      `mc_hil_init = 32 B`, `mc_hil_feed = 16 B`, `mc_hil_step_state = 16 B`,
      `on_hil_packet = 16 B`, `mc_hil_flush = 8 B`, dynamic stack `none`.
    - `firmware/micro_classifier_hil.c` at **`-Os`**: `.text = 736 B`,
      `.rodata = 8 B`, max stack `304 B` (`mc_hil_step_state.part.0`),
      `mc_hil_init = 24 B`, `mc_hil_feed = 16 B`, `mc_hil_step_state = 16 B`,
      `mc_hil_flush = 8 B`, `on_hil_packet = 0 B`, dynamic stack `none`.
    - All other 7 `firmware/*.c` objects unchanged (`micro_classifier_nn.c`
      remains `5,096 B` / `384 B` at `-O2`, `4,552 B` / `392 B` at `-Os`;
      `micro_classifier_rules.c` remains `10,740 B` / `736 B` at `-O2`,
      `9,660 B` / `728 B` at `-Os`).
  - `Cortex-M55 Linked Execution (QEMU mps3-an547)`:
    - Added `test_hil_runner()` verifying noisy 7 B chunked UART RX, 100 B
      student `Decision` decode with `latency_us`, echoed-decision ignore, 36 B
      stale/NaN fail-closed frames, and NPU hook swap-in.
    - `-O2` ELF: `48,816 B` text / `296 B` data / `16,408 B` bss — `ALL CHECKS PASSED`.
    - `-Os` ELF: `46,000 B` text / `296 B` data / `16,408 B` bss — `ALL CHECKS PASSED`.
- **Failed temporary run retained (`mcp-ci-test`):**
  - `#48908378116` (`1817ff5`): C static analysis, 48-object Cortex-M55 build
    audit, and QEMU `mps3-an547` (`-O2`/`-Os`) all passed; `Lint, C/Arm & Fast
    Core Tests` failed on one Ruff `I001` import-wrap error in
    `tests/test_hil_bridge.py`. Fixed in `1bf39e3` (`#48908955332`, 4/4 PASS).
- **Evidence limits:** Host C11 loopback, mocked `pyserial`, and QEMU
  Cortex-M55 `mps3-an547` verification only — physical STM32N6570-DK UART/USB
  HIL timing and ST Edge AI Core 4.0.1 (`/opt/st-tools`) Neural-ART NPU
  compilation remain blocked on user hardware/licence readiness. All
  qualification and command-admission flags remain `false`.

## 495. Cloud Lab 12-Profile Demo Task #1 Student Benchmark (`#48912507239`) (2026-12-12)

Added the opt-in `student-benchmark` `workflow_dispatch` task to
`.github/workflows/lab.yml` (`c8bb659`) and executed Cloud Lab run
**`#48912507239`** on `main` (`c8bb659`, `seeds=20261020,20261021`,
`epochs=40`, `seed=20261212`):

- **Training & Dual Export (`train.rover_demo`):**
  - Exported `rover_demo_v1` with **`4,920 B` INT8 weights** (`< 32 KiB`
    budget), **`1,536 B` arena**, static opset-13 QDQ ONNX trunk, and 100-byte
    catalogue-1 student wire goldens.
  - Offline calibrated accuracies: **`val_acc = 0.988`**, **`test_acc = 0.982`**.
- **Closed-Loop C11 Benchmark (`sim.student_benchmark --profiles all`, 96 episodes):**
  - Frozen `a3c7e56` C11 rules baseline: **`94/96` successes**, **`0` collisions**,
    `2` timeouts (`noise_extreme` `corridor:20261021`, `combined_harsh`
    `corridor:20261020`).
  - Compiled C11 INT8 student (`rover_demo_v1`): **`60/96` successes**,
    **`36` collisions**, **`0` timeouts**, **`0` host-action mismatches**
    (`action_diff = 0`). Both `clear` (`24/24`) and `corridor` (`24/24`) passed
    all 12 profiles; collisions occurred on `obstacle` and `slalom` episodes.
  - Artifact uploaded: `student-benchmark-report` (`9,464 B`, artifact ID
    `16590415455`).
- **Evidence limits & analysis notes:** Synthetic simulator closed-loop
  benchmark only; all qualification and command-admission flags remain
  `false`. `[Hypothesis]` The single-frame stateless student (`1` ToF frame, no
  flank memory) trails the 64-tick `RuleMemory` baseline on `obstacle`/`slalom`
  when flank obstacles rotate outside the `±22.5°` FoV. Also note that
  `sim.student_benchmark` CLI currently runs without passing `qmodel` (`int8_diff`
  and `wire_diff` are not cross-checked against Python reference in CLI mode,
  unlike `tests/test_rover_student_demo.py`).

## 496. Demo Task #1 4-Mode Feature Ablation & Train-Only DAgger (`f16ceab`, Cloud Lab `#48948259165`) (2026-12-12)

Implemented `FEATURE_MODES` (`stateless`, `history`, `flank`, `history_flank`),
pure sensor-geometry `RoverFlankTracker`, and optional train-only
`dagger_rounds` across `train/rover_demo.py`, `sim/student_benchmark.py`,
`tests/test_rover_student_demo.py`, and `.github/workflows/lab.yml` (`f16ceab`,
zero changes to `firmware/` or `export/`), and executed the 4-mode Cloud Lab
ablation (**`#48948259165`** on `main` @ `f16ceab`, `dagger_rounds=0`,
`seeds=20261020,20261021`, `epochs=40`, `seed=20261212`):

- **4-Mode Cloud Lab Ablation (`#48948259165`, 96 episodes per mode, frozen `a3c7e56` rules `94/96`, `0` collisions):**

  | Feature Mode | Inputs | INT8 Weights (B) | Arena (B) | Val Acc | Test Acc | Student OK | Student Coll | Student T/O | Rules OK | Action Diff |
  | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
  | `stateless` | 132 | 4,920 | 1,536 | 0.988 | 0.983 | **64/96** | 32 | 0 | 94/96 | 0 |
  | `history` | 261 | 8,968 | 1,536 | 0.991 | 0.985 | **79/96** | 17 | 0 | 94/96 | 0 |
  | `flank` | 141 | 8,176 | 1,536 | 0.991 | 0.984 | **56/96** | 40 | 0 | 94/96 | 0 |
  | `history_flank` | 269 | 9,416 | 1,536 | 0.991 | 0.983 | **81/96** | 15 | 0 | 94/96 | 0 |

- **Key measurements:**
  - All 4 modes remain well within the `< 32 KiB` INT8 weight budget
    (`4,920–9,416 B`) with an identical `1,536 B` activation arena and `0`
    host-action mismatches (`action_diff = 0`) across all `96` episodes.
  - `history` (`79/96`, `17` collisions) cut collisions nearly in half versus
    `stateless` (`64/96`, `32` collisions) with no extra runtime tracker state
    beyond the observation history buffer.
  - `history_flank` (`81/96`, `15` collisions) achieved **`56/56` (`0`
    collisions)** across 7 of 12 profiles (`baseline`, `noise_elevated`,
    `noise_extreme` beating frozen rules `7/8`, `latency_elevated`,
    `odom_pos_error`, `odom_heading_error`, `odom_delayed`), with all `15`
    remaining collisions concentrated in heavy/combined stress profiles
    (`dropout_heavy`: 4, `latency_extreme`: 4, `combined_harsh`: 3,
    `dropout_elevated`: 2, `combined_moderate`: 2).
  - Artifact uploaded: `student-benchmark-report` (`38,689 B`, artifact ID
    `16606191064`).
- **Verification & retained failed temporary run:**
  - Failed `mcp-ci-test` `#48946194515` (`4648c36`): failed Ruff lint on 2
    `PLR1730` findings in `train/rover_demo.py` (`max(...)` simplification);
    fixed in `610b7e0`.
  - Passed `mcp-ci-test` `#48946509782` (`610b7e0`): Ruff & `git diff --check`
    clean; **1,325 passed, 1 expected QDQ xfail** in `291.97 s` (5 new tests
    covering all 4 modes and `history_flank` + `dagger_rounds=1` C11 `0`-LSB
    INT8/wire/action parity).
  - Full `main` CI `#48948098250` on `f16ceab` passed all 5 jobs (`origin/mcp-ci-test`
    deleted).
- **Evidence limits & analysis notes:** Synthetic closed-loop simulator
  benchmark only; all qualification and command-admission flags remain `false`.
  `[Hypothesis]` `flank` alone (`56/96`) regressed due to sparse auxiliary
  flank bins plus extra linear capacity amplifying off-trajectory covariate
  shift without temporal ToF channels; remaining `15` `history_flank`
  collisions occur under out-of-training stress regimes (`dropout_heavy`,
  `latency_extreme`, `combined_*`) and `dagger_rounds=0`. As in §495,
  `sim.student_benchmark` CLI runs with `qmodel=None` (`0`-LSB INT8 & wire
  parity for `history_flank` are actively verified in
  `tests/test_rover_student_demo.py`).

## 497. Demo Task #1 `history_flank` + Train-Only DAgger (`dagger_rounds=1`) Cloud Lab Run (`#48962800401`) (2026-12-12)

Full `main` CI (`#48961883305` on `cdabbaf`, §496 docs) passed all 5 jobs.
Executed Cloud Lab run **`#48962800401`** on `main` (`cdabbaf`,
`task=student-benchmark`, `feature_mode=history_flank`, `dagger_rounds=1`,
`seeds=20261020,20261021`, `epochs=40`, `seed=20261212`):

- **Training & Dual Export (`train.rover_demo`, `feature_mode=history_flank`, `dagger_rounds=1`):**
  - Exported `rover_demo_v1` with **`269` inputs**, **`9,416 B` INT8 weights**
    (`< 32 KiB` budget), and **`1,536 B` arena** (zero firmware/export edits).
  - Offline calibrated accuracies: **`val_acc = 0.990`**, **`test_acc = 0.987`**
    (up from `0.983` test acc at `dagger_rounds=0`).
- **Closed-Loop C11 Benchmark (`sim.student_benchmark --profiles all`, 96 held-out episodes):**

  | Model / Run | Weights (B) | Arena (B) | Val Acc | Test Acc | Success | Collisions | Timeouts | Action Diff |
  | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
  | Frozen Rules (`a3c7e56`) | — | — | — | — | **94/96** | 0 | 2 | 0 |
  | `stateless`, `dagger=0` (`#48948259165`) | 4,920 | 1,536 | 0.988 | 0.983 | **64/96** | 32 | 0 | 0 |
  | `history_flank`, `dagger=0` (`#48948259165`) | 9,416 | 1,536 | 0.991 | 0.983 | **81/96** | 15 | 0 | 0 |
  | `history_flank`, `dagger=1` (`#48962800401`) | 9,416 | 1,536 | 0.990 | 0.987 | **95/96** | 1 | 0 | 0 |

  - **11 of 12 stress profiles reached `8/8` (`0` collisions, `0` timeouts)**,
    including unseen heavy/extreme profiles (`dropout_heavy` `4/8 → 8/8`,
    `latency_extreme` `4/8 → 8/8`, `combined_harsh` `5/8 → 8/8` vs. rules `7/8`,
    and `noise_extreme` `8/8` vs. rules `7/8`).
  - Sole remaining collision: `combined_moderate` `obstacle:20261020(COLLISION)`
    (`7/8` on that profile).
  - Artifact uploaded: `student-benchmark-report` (`9,925 B`, artifact ID
    `16611868917`).
- **Evidence limits & analysis notes:** Synthetic closed-loop simulator
  benchmark only; all qualification and command-admission flags remain `false`.
  While `history_flank (dagger=1)` exceeded frozen rules on episode completion
  (`95/96` vs. `94/96`, eliminating both `corridor` timeouts), frozen rules
  retain `0` collisions vs. `1` collision. As in §§495–496,
  `sim.student_benchmark` CLI runs with `qmodel=None` (`0`-LSB INT8 & wire
  parity for `history_flank` + `dagger_rounds=1` are actively verified in
  `tests/test_rover_student_demo.py`; `action_diff = 0` was verified on every
  tick of all 96 episodes).

## 498. Demo Task #2 Non-Rover Portability Proof (`motor_health_v1`, `d8c8a38`, Main CI `#48973810482`) (2026-12-12)

Implemented **Demo Task #2** (`train/motor_health_demo.py` and
`tests/test_motor_health_demo.py`, committed at **`d8c8a38`**) with **zero
edits to `firmware/`, `export/`, or `train/` core** to demonstrate generic
harness portability outside the rover simulator:

- **Task & Student Spec (`train/motor_health_demo.py`):**
  - 1D 16-channel synthetic motor/bearing telemetry (`input_shape=(16,)`,
    `aux_dim=0`, `catalogue_version=2`, zero `sim/` or `interface/` imports)
    mapped to **4 non-rover typed heads** (question IDs `10–13`):
    `fault_present` (`noul(2)`), `fault_subsystem` (`choice(3)`),
    `severity_level` (`score(5)`), and `action_window` (`choice(4)`).
  - Pure BN-folded INT8 MLP trunk (`16 -> 32 -> 24`, `spatial_layer_count=0`),
    explicitly exercising the `MC_NN_OP_LINEAR`-only path, `nn_softmax_generic()`
    3-class branch, `nn_compute_confidence()` 5-class `score` fallback, and
    `wire_frame_hex: null` behavior for non-v0 catalogues.
  - Deterministic unit-grouped synthetic dataset generator
    (`generate_motor_health_dataset()`), `train_and_export_motor_health_demo()`,
    and CLI entrypoint (`python -m train.motor_health_demo`).
- **Footprint & Unmodified C11 Runtime Parity (`tests/test_motor_health_demo.py`):**
  - Exact exported footprint: **`3,156 B` const weights** (`< 8 KiB` cap) and
    **`64 B` activation arena**; static opset-13 float + signed INT8 QDQ ONNX
    trunk (`[1, 16] -> [1, 24]`).
  - Compiled generated `motor_health_v1_weights.c` directly against unmodified
    `firmware/*.c` (`-std=c11 -O2 -Wall -Wextra -Werror -pedantic -Wshadow`),
    verifying `mc_nn_validate_model() == 0`, **`0`-LSB INT8 trunk parity**,
    exact class selection, `<= 1e-6` probability and Jev-confidence parity
    across all 16 golden samples (including `noul` `-1.0` confidence), and
    custom `mc_nn_trunk_fn` NPU swap-in with `arena = NULL`.
- **Verification (`mcp-ci-test` `#48969002734` & `main` CI `#48973810482` on `d8c8a38`):**
  - `mcp-ci-test` `#48969002734` (`e0c2416`): Ruff & `git diff --check` clean;
    **1,328 passed, 1 expected QDQ xfail** in `465.57 s` (`origin/mcp-ci-test`
    deleted).
  - Full `main` CI **`#48973810482`** (`d8c8a38`) completed **5/5 SUCCESS**
    (**6,845 passed, 1 expected QDQ xfail** total):
    - `Lint, C/Arm & Fast Core Tests`: **1,328 passed, 1 xfailed** (`426.80 s`).
    - `Synthetic Diagnostics & Audit Tests`: **5,517 passed** (`187.51 s`).
    - `C Static Analysis & Cortex-M55 Build Audit`: GCC `-fanalyzer`, Clang C11,
      48-object `-O0/-O2/-Os` audit, `0` dynamic stack (`micro_classifier_nn.c`
      `-Os` `.text=4,552 B` / `392 B` stack; `micro_classifier_hil.c` `-Os`
      `.text=736 B` / `304 B` stack).
    - `Cortex-M55 Linked Execution (QEMU mps3-an547)`: `-O2` (`48,816 B` text)
      and `-Os` (`46,000 B` text) ELFs both **`ALL CHECKS PASSED`**.
- **Evidence limits:** Synthetic unit-grouped telemetry only; host C11 + ORT
  CPU verification at the `mc_nn_infer()` boundary (`micro_classifier_codec.c`
  remains intentionally pinned to provisional rover v0 catalogues `0`/`1`).
  All qualification and command-admission flags remain `false`.

## 499. Closed-Loop CLI `--checkpoint` Per-Tick Parity Verification (`4e330c5`, Cloud Lab `#48980245630`, Main CI `#48980198578`) (2026-12-12)

Closed the CLI parity-scope gap noted in §§495–497 by adding optional
`--checkpoint` and `--calibration-inputs` flags to `sim/student_benchmark.py`,
batching per-episode `run_quantized_reference()` verification across all
non-rejected closed-loop ticks, wiring both flags into
`.github/workflows/lab.yml` `student-benchmark`, and adding CLI parity and
negative-guard tests in `tests/test_rover_student_demo.py` (committed at
**`4e330c5`**):

- **Implementation (`sim/student_benchmark.py`, `.github/workflows/lab.yml`, `tests/test_rover_student_demo.py`):**
  - Added `load_quantized_reference()` (loading folded `checkpoint.pt` +
    `calibration_inputs.npy`), fail-closed CLI exit code `1` on any INT8/wire/action
    mismatch or `parity_checked_ticks == 0`, `parity_checked` /
    `parity_checked_ticks` JSON telemetry, `parity=verified (...)` Markdown
    headers, and `Parity Ticks` / `INT8 Diff` / `Wire Diff` columns in the
    Cloud Lab ablation summary table.
- **Cloud Lab Run `#48980245630` (`main` @ `4e330c5`, `feature_mode=history_flank`, `dagger_rounds=1`, `seeds=20261020,20261021`, `epochs=40`):**
  - Exported `rover_demo_v1`: **`269` inputs**, **`9,416 B` INT8 weights**,
    **`1,536 B` arena**, `val_acc = 0.990`, `test_acc = 0.987`.
  - Closed-loop C11 benchmark (`96` episodes across all 12 stress profiles):
    **`95/96` student** (`1` collision on `combined_moderate`
    `obstacle:20261020`, `0` timeouts, `11/12` profiles `8/8`) vs.
    **`94/96` frozen `a3c7e56` rules** (`0` collisions, `2` timeouts).
  - **Active per-tick parity across all 96 episodes:**
    - **`parity_checked_ticks = 14,573`**
    - **`int8_diff = 0`** (`0`-LSB bit-exact INT8 trunk parity vs. Python)
    - **`wire_diff = 0`** (**`max_prob_err = 0.00e+00`**)
    - **`action_diff = 0`**
  - Artifact uploaded: `student-benchmark-report` (`10,300 B`, artifact ID
    `16618648668`).
- **CI Verification & retained failed temporary run:**
  - Failed `mcp-ci-test` `#48977403013` (`654ff79`): Ruff `I001` import-wrap
    error in `sim/student_benchmark.py`; fixed in `912dcab`.
  - Passed `mcp-ci-test` `#48978111485` (`912dcab`): Ruff & `git diff --check`
    clean; **1,328 passed, 1 expected QDQ xfail** in `405.95 s`
    (`origin/mcp-ci-test` deleted).
  - Full `main` CI **`#48980198578`** (`4e330c5`) completed **5/5 SUCCESS**
    (**6,845 passed, 1 expected QDQ xfail** total):
    - `Lint, C/Arm & Fast Core Tests`: **1,328 passed, 1 xfailed** (`437.13 s`).
    - `Synthetic Diagnostics & Audit Tests`: **5,517 passed** (`178.53 s`).
    - `C Static Analysis & Cortex-M55 Build Audit`: **PASS** (GCC `-fanalyzer`,
      Clang C11, 48-object `-O0/-O2/-Os` audit, `0` dynamic stack).
    - `Cortex-M55 Linked Execution (QEMU mps3-an547)`: `-O2` (`48,816 B` text)
      and `-Os` (`46,000 B` text) ELFs both **`ALL CHECKS PASSED`**.
- **Evidence limits:** Synthetic closed-loop simulator benchmark and host/QEMU
  C11 verification only; physical STM32N6570-DK HIL timing and ST Edge AI Core
  4.0.1 (`/opt/st-tools`) NPU compilation remain blocked on user hardware and
  licence readiness. All qualification and command-admission flags remain
  `false`.

## 500. Target Board Plan Update: Pivot Initial Hardware Bring-Up to `NUCLEO-N657X0-Q` (`MB1940`) (2026-12-12)

Per user direction, updated the primary bring-up and M1b target board from
`STM32N6570-DK` to **NUCLEO-N657X0-Q** (`MB1940`), retaining `STM32N6570-DK`
only as an optional secondary target. Updated active design and onboarding docs
(`DESIGN.md`, `docs/design/02-goals-boundaries-and-open-requirements.md`,
`docs/design/08-deployment-budget-and-validation-gates.md`,
`docs/design/12-implementation-milestones.md`,
`docs/design/15-nucleo-n657x0-q-hil-quickstart.md` [renamed from
`15-stm32n6570-dk-hil-quickstart.md`], `README.md`, and `AGENTS.md`); all
historical review checkpoints (§§1–499) remain untouched.

- **Verified hardware comparison (`NUCLEO-N657X0-Q` MB1940 / UM3417 vs. `STM32N6570-DK`):**
  - **Identical MCU silicon:** `STM32N657X0H3Q` (VFBGA264), Arm Cortex-M55 with
    Helium/MVE (up to 600 MHz nominal / 800 MHz overdrive), ST Neural-ART NPU
    (up to 800 MHz nominal / 1 GHz overdrive), and **4.2 MB contiguous internal
    SRAM** with **no internal user flash**.
  - **External RAM:** `NUCLEO-N657X0-Q` has **no external PSRAM** (vs. 256-Mbit
    Hexadeca-SPI PSRAM on `STM32N6570-DK`). This enforces our internal-SRAM-only
    inference rule in hardware, and requires ensuring no ST Edge AI `.mpool` or
    CubeN6 init code maps/accesses `0x90000000` (`XSPI1` RAM).
  - **External NOR Flash:** `512-Mbit` Octo-SPI NOR flash on `XSPI2`
    (`MX25UM51245G`, vs. `1-Gbit` on DK). Standalone cold boot still requires a
    signed FSBL/app image (`STM32_SigningTool_CLI`) with `BOOT0=0, BOOT1=0`
    (`JP1`/`JP2`) and the `NUCLEO-N657X0-Q` STM32CubeProgrammer external loader.
  - **Power & Overdrive (`-Q` internal SMPS):** Nominal 600 MHz CPU / 800 MHz
    NPU (`VDDCORE ~0.8 V`) is supported directly from STLINK-V3EC USB-C (`CN10`,
    `5V_STLK`); overdrive power configuration differs from the DK's `PF4`
    external-SMPS control and must follow UM3417.
  - **Host HIL & Sensors:** Embedded `STLINK-V3EC` (`CN10`) provides a built-in
    Virtual COM Port (`/dev/ttyACM0`) directly compatible with
    `interface/hil_bridge.py` (`SerialHilTransport`), plus user USB-C (`CN8`).
    No built-in LCD, camera module, or ToF sensor; physical `VL53L8CX`
    expansion attaches later via ST Zio / ARDUINO Uno V3 or ST morpho headers
    (3.3 V logic).
- **Codebase impact:** **Zero functional changes required** in `firmware/`,
  `train/`, `export/harness_export.py`, `export/st_compile.py`, QEMU
  `mps3-an547`, or `interface/protocol.py`. Only non-functional board-name
  docstrings/captions remain in `interface/hil_bridge.py` and
  `sim/student_benchmark.py` (deferred for explicit user confirmation).
- **Evidence limits:** Documentation and planning update only; no physical
  `NUCLEO-N657X0-Q` board execution or ST Edge AI Core 4.0.1 run exists yet.
  All qualification and command-admission flags remain `false`.

## 501. Pure `history` + DAgger (`dagger_rounds=1`) Cloud Lab Run (`#48988094330`) & Final Nucleo String Cleanup (2026-12-12)

Full `main` CI **`#48987701641`** on `4a2a6c4` (§500 board pivot) completed
**5/5 SUCCESS**. Executed Cloud Lab run **`#48988094330`** on `main`
(`4a2a6c4`, `task=student-benchmark`, `feature_mode=history`,
`dagger_rounds=1`, `seeds=20261020,20261021`, `epochs=40`, `seed=20261212`)
with `--checkpoint` per-tick parity enabled to evaluate whether the zero-tracker
`history` student can match `history_flank` (`95/96`) on `NUCLEO-N657X0-Q`
without a C flank tracker:

- **Training & Dual Export (`train.rover_demo`, `feature_mode=history`, `dagger_rounds=1`):**
  - Exported `rover_demo_v1`: **`261` inputs**, **`8,968 B` INT8 weights**,
    **`1,536 B` arena**, `val_acc = 0.991`, `test_acc = 0.984`.
- **Closed-Loop C11 Benchmark (`sim.student_benchmark --profiles all --checkpoint`, 96 held-out episodes):**

  | Model / Run | Inputs | Weights (B) | Arena (B) | Val Acc | Test Acc | Success | Coll | T/O | Checked Ticks | INT8 Diff | Wire Diff | Max Prob Err | Action Diff |
  | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
  | Frozen Rules (`a3c7e56`) | — | — | — | — | — | **94/96** | 0 | 2 | — | — | 0 | — | 0 |
  | `history`, `dagger=0` (`#48948259165`) | 261 | 8,968 | 1,536 | 0.991 | 0.985 | **79/96** | 17 | 0 | unchecked | — | — | — | 0 |
  | `history`, `dagger=1` (`#48988094330`) | 261 | 8,968 | 1,536 | 0.991 | 0.984 | **85/96** | 11 | 0 | 14,118 | 0 | 0 | `0.00e+00` | 0 |
  | `history_flank`, `dagger=1` (`#48980245630`) | 269 | 9,416 | 1,536 | 0.990 | 0.987 | **95/96** | 1 | 0 | 14,573 | 0 | 0 | `0.00e+00` | 0 |

  - `5/12` stress profiles passed `8/8` (`baseline`, `noise_elevated`,
    `noise_extreme` beating rules `7/8`, `latency_elevated`,
    `odom_heading_error`).
  - Remaining `11` collisions occurred across `7` profiles:
    `dropout_elevated` (`6/8`), `dropout_heavy` (`6/8`), `latency_extreme`
    (`6/8`), `odom_pos_error` (`7/8`), `odom_delayed` (`7/8`),
    `combined_moderate` (`6/8`), and `combined_harsh` (`7/8`).
  - **Active per-tick parity across all 96 episodes:**
    **`14,118` checked ticks**, **`int8_diff = 0`**, **`wire_diff = 0`**
    (**`max_prob_err = 0.00e+00`**), **`action_diff = 0`**.
  - Artifact uploaded: `student-benchmark-report` (`10,483 B`, artifact ID
    `16623085341`).
- **`NUCLEO-N657X0-Q` engineering takeaway:**
  - Pure `history` + DAgger (`85/96`, zero extra runtime tracker state) is
    sufficient for Phase 1 `NUCLEO-N657X0-Q` STLINK-V3EC VCP / NPU bring-up
    without a physical ToF shield (`8/8` baseline).
  - For Phase 2 physical `VL53L8CX` closed-loop deployment, `history_flank` +
    DAgger (`95/96`, `1` collision) removes `10` of the `11` remaining
    collisions for only `+448 B` INT8 weights (`0 B` extra arena), justifying a
    compact zero-HAL C11 port of `RoverFlankTracker` when moving to real sensor
    closed-loop testing.
- **Cosmetic board-name cleanup:** Updated the final 4 remaining
  `STM32N6570-DK` docstrings, CLI help text, and benchmark caption in
  `interface/hil_bridge.py` and `sim/student_benchmark.py` to
  `NUCLEO-N657X0-Q / STM32N6` (zero functional or protocol changes).
- **Evidence limits:** Synthetic closed-loop simulator benchmark only; no
  physical `NUCLEO-N657X0-Q` execution or ST Edge AI Core 4.0.1 run exists yet.
  All qualification and command-admission flags remain `false`.

## 502. Zero-HAL C11 `RoverFlankTracker` & 269-Float `history_flank` Packer (`c6feed3`, PR `#1`, Main CI `#49015260819`) (2026-12-12)

Following the §501 finding that `history_flank` (`95/96`, `1` collision) beats
pure `history` (`85/96`, `11` collisions) by `10` episodes, and after updating
§15 with verified UM3417 Rev 4 `NUCLEO-N657X0-Q` details (`3f10489`, `main` CI
`#48990831415` 5/5 PASS), implemented **Option A** — a minimal zero-HAL C11
port of `RoverFlankTracker` plus a standalone 269-float feature packer — so
`NUCLEO-N657X0-Q` can run the `95/96` `history_flank` student standalone with
zero heap, zero dynamic stack, and zero edits to the frozen `a3c7e56` rules
decision logic (squash-merged via **PR `#1`** at **`c6feed3`**):

- **Firmware C11 & Bindings (`firmware/include/micro_classifier_rules.h`, `firmware/micro_classifier_rules.c`, `interface/native_verify.py`):**
  - Added `MC_V0_FLANK_BINS` (`8`), `MC_V0_ROVER_HISTORY_FLANK_INPUTS` (`269`),
    `mc_v0_rules_flank_update()`, and `mc_v0_rules_pack_history_flank()`,
    reusing caller-owned 32-point `mc_v0_rules_memory` (`656 B` static RAM) and
    existing geometry/odometry helpers (`build_ray_lut`,
    `init_blindspot_history`, `memory_prepare`, `memory_ingest`, `cell_to_xy`,
    `transform_2d`) with fail-closed argument/capacity/non-finite guards that
    never mutate `memory` or `inputs_out` on error.
  - Bound both functions in `interface/native_verify.py` (`bind_native()`).
- **Parity & Cortex-M55 Verification (`tests/test_flank_c_parity.py`, `firmware/qemu/test_m55_runner.c`):**
  - Added `tests/test_flank_c_parity.py` (`+8` tests): lockstep Python-vs-C11
    parity (`<= 1e-6` summary/feature error, `<= 1e-9` memory coordinate parity)
    across 6 stress profiles (`baseline`, `dropout_heavy`, `latency_extreme`,
    `odom_pos_error`, `odom_delayed`, `combined_harsh`), end-to-end C-packed
    269-float vector fed into compiled `mc_nn_infer()` verifying `0`-LSB INT8
    trunk and `<= 1e-6` head probability parity against Python, and
    boundary/fail-closed guards (`NULL`, short `input_cap`, `has_tof_sample_tick
    == 0`, `py == 0.0`, `|bearing| > 160°`, `px < -0.40`, `NAN` ego, invalid
    `ego_sample_tick`).
  - Added `test_rules_flank_tracker_and_packer()` to
    `firmware/qemu/test_m55_runner.c` covering tick-0 pre-ingest zeroing,
    right-front (`[4]`) -> right-mid (`[5]`) + hull (`[7]`) rotation tracking,
    269-float packing, and negative guards.
- **PR `#1` Review, Retained Failed Temporary Runs, & Main CI `#49015260819` (`c6feed3`):**
  - Automated **Codex Code Review** (`chatgpt-codex-connector[bot]`, PR `#1` on
    `5260059`) completed with **`0` findings** (`has_any_findings: false`).
  - Retained failed `mcp-ci-test` runs (test-only defects in
    `tests/test_flank_c_parity.py`, fixed before merge):
    - `#48991737417` (`af3ea1f`): `7 failed, 1,329 passed` (`profile.make_config`
      attribute typo and warmup ticks with `tof_sample_tick is None`).
    - `#48994302410` (`9706742`): `6 failed, 1,330 passed` (`decide()` requires
      keyword-only `config=` and `encode_decision()` for `host_action()`).
  - Passed `mcp-ci-test` `#48996480032` (`5260059`): Ruff & `git diff --check`
    clean; **1,336 passed, 1 expected QDQ xfail** (`338.41 s`), C audit and QEMU
    PASS (`origin/mcp-ci-test` deleted after squash merge).
  - Full `main` CI **`#49015260819`** (`c6feed3`) completed **5/5 SUCCESS**
    (**6,853 passed, 1 expected QDQ xfail** total):
    - `Lint, C/Arm & Fast Core Tests`: **1,336 passed, 1 xfailed** (`339.02 s`).
    - `Synthetic Diagnostics & Audit Tests`: **5,517 passed** (`246.24 s`).
    - `C Static Analysis & Cortex-M55 Build Audit`: GCC `-fanalyzer`, Clang
      `-Werror`, 48-object `-O0/-O2/-Os` audit clean, `0` dynamic stack;
      `firmware/micro_classifier_rules.c` (`-Os`): `.text = 11,476 B`,
      `mc_v0_rules_flank_update` `760 B` / `592 B` static stack,
      `mc_v0_rules_pack_history_flank` `712 B` / `80 B` static stack,
      `flank_accumulate` `352 B` / `56 B` static stack.
    - `Cortex-M55 Linked Execution (QEMU mps3-an547)`: `-O2` (`52,616 B` text /
      `296 B` data / `21,240 B` bss) and `-Os` (`49,424 B` text / `296 B` data /
      `21,240 B` bss) ELFs both **`ALL CHECKS PASSED`**.
- **Evidence limits:** Host C11 and QEMU `mps3-an547` verification on synthetic
  rover observations only; physical `NUCLEO-N657X0-Q` (`MB1940`) board bring-up,
  physical `VL53L8CX` capture, and ST Edge AI Core 4.0.1 (`/opt/st-tools`) NPU
  compilation remain blocked on user hardware and licence readiness. All
  qualification and command-admission flags remain `false`.

## 503. Temperature Calibration Floor (`min_temp=1.0`), Selective Abstention Helper & README Sync (2026-12-26)

Hardened Slice 1 post-hoc temperature scaling, added an opt-in selective
abstention diagnostic helper, and resolved a stale opening disclaimer in
`README.md` with zero changes to `firmware/`, `interface/`, `export/`, or
`metrics.json` schemas:

- **Temperature calibration floor & bounded optimizer (`train/trainer.py`,
  `train/rover_demo.py`, `tests/test_train_harness.py`):**
  - Raised `fit_head_temperatures()` default from `min_temp=0.05` to
    `min_temp=1.0` so separable high-accuracy heads cannot collapse `T -> 0.05`
    and over-amplify folded head weights/biases (`W_q / T_q`, `b_q / T_q`).
  - Added `TrainConfig.calibration_min_temp` (`1.0`) and
    `TrainConfig.calibration_max_temp` (`10.0`) with fail-closed validation,
    forwarded through `train_student()` and `train/rover_demo.py` DAgger rounds.
  - Seeded `_fit_single_head_temperature()` from a deterministic 65-point
    log-grid plus golden-section bracket refinement before interior L-BFGS
    polishing, preventing boundary zero-gradient stalls when `T = 1.0` lies
    outside `[min_temp, max_temp]` while preserving `val_post["mean_nll"] <=
    val_pre["mean_nll"]` when `1.0` is in bounds.
- **Opt-in selective abstention diagnostics (`train/trainer.py`,
  `train/__init__.py`, `tests/test_train_harness.py`):**
  - Added `normalized_choice_margin()` (`(p_max - 1/K) / (1 - 1/K)` in `[0, 1]`,
    distinct from codec-derived confidence) and `evaluate_head_abstention()`
    (computing coverage, abstained count, selective accuracy/error, and mean
    margin/probability on hard or soft targets).
- **Documentation consistency (`README.md`, `AGENTS.md`, `REVIEW.md`):**
  - Updated `README.md` opening paragraph (lines 9–14) to match the existing
    Slices 1–4 status table while keeping all external/hardware qualification
    boundaries explicit (`reviewed task datasets`, `ST Edge AI Core NPU
    compilation`, `qualified models`, and `physical STM32 board measurements`
    remain unestablished; all qualification flags remain `false`).

## Sources

[Complete original bibliography and reference definitions][original-review-sources].

[chapter-review-00]: docs/review/001-041.md
[chapter-review-01]: docs/review/042-078.md
[chapter-review-02]: docs/review/079-102.md
[chapter-review-03]: docs/review/103-122.md
[chapter-review-04]: docs/review/123-146.md
[chapter-review-05]: docs/review/147-170.md
[chapter-review-06]: docs/review/171-180.md
[chapter-review-07]: docs/review/181-182.md
[chapter-review-08]: docs/review/183-220.md
[chapter-review-09]: docs/review/221-225.md
[chapter-review-10]: docs/review/226-230.md
[chapter-review-11]: docs/review/231-235.md
[chapter-review-12]: docs/review/236-240.md
[chapter-review-13]: docs/review/241-245.md
[chapter-review-14]: docs/review/246-250.md
[chapter-review-15]: docs/review/251-255.md
[chapter-review-16]: docs/review/256-260.md
[chapter-review-17]: docs/review/261-265.md
[chapter-review-18]: docs/review/266-270.md
[chapter-review-19]: docs/review/271-275.md
[chapter-review-20]: docs/review/276-280.md
[chapter-review-21]: docs/review/281-285.md
[chapter-review-22]: docs/review/286-290.md
[chapter-review-23]: docs/review/291-295.md
[chapter-review-24]: docs/review/296-300.md
[chapter-review-25]: docs/review/301-305.md
[chapter-review-26]: docs/review/306-310.md
[chapter-review-27]: docs/review/311-315.md
[chapter-review-28]: docs/review/316-320.md
[chapter-review-29]: docs/review/321-325.md
[chapter-review-30]: docs/review/326-330.md
[chapter-review-31]: docs/review/331-335.md
[chapter-review-32]: docs/review/336-340.md
[chapter-review-33]: docs/review/341-345.md
[chapter-review-34]: docs/review/346-350.md
[chapter-review-35]: docs/review/351-355.md
[chapter-review-36]: docs/review/356-360.md
[chapter-review-37]: docs/review/361-365.md
[chapter-review-38]: docs/review/366-370.md
[chapter-review-39]: docs/review/371-375.md
[chapter-review-40]: docs/review/376-380.md
[chapter-review-41]: docs/review/381-385.md
[chapter-review-42]: docs/review/386-390.md
[chapter-review-43]: docs/review/391-394.md
[chapter-review-44]: docs/review/395-396.md
[chapter-review-45]: docs/review/397-398.md
[chapter-review-46]: docs/review/399-400.md
[chapter-review-47]: docs/review/401-402.md
[chapter-review-48]: docs/review/403-407.md
[chapter-review-49]: docs/review/408-412.md
[chapter-review-50]: docs/review/413-417.md
[chapter-review-51]: docs/review/418-422.md
[chapter-review-52]: docs/review/423-427.md
[chapter-review-53]: docs/review/428-432.md
[cloud-harness-handoff]: docs/review/311-315.md#311-cloud-harness-handoff-and-restart-prompt-2026-11-12
[review-311-315-preserved-0]: docs/review/311-315.md#311-cloud-harness-handoff-and-restart-prompt-2026-11-12
[review-311-315-preserved-1]: docs/review/311-315.md#312-bounded-native-tof-postprocessing-recorder-retention-2026-11-12
[review-311-315-preserved-2]: docs/review/311-315.md#313-bounded-retained-native-tof-postprocessing-matching-2026-11-12
[review-311-315-preserved-3]: docs/review/311-315.md#314-closed-native-tof-postprocessing-delivery-publication-2026-11-12
[review-311-315-preserved-4]: docs/review/311-315.md#315-supplied-word-native-tof-noise-addition-discrepancies-2026-11-12
[review-316-320-preserved-0]: docs/review/316-320.md#316-intact-postprocessing-checkpoint-and-topic-relocation-2026-11-12
[review-316-320-preserved-1]: docs/review/316-320.md#317-matched-native-tof-noise-addition-reports-2026-11-12
[review-316-320-preserved-2]: docs/review/316-320.md#318-supplied-word-native-tof-dropout-mask-correspondence-2026-11-12
[review-316-320-preserved-3]: docs/review/316-320.md#319-matched-native-tof-dropout-reports-2026-11-12
[review-316-320-preserved-4]: docs/review/316-320.md#320-supplied-word-native-tof-clipselection-correspondence-2026-11-12
[review-321-325-preserved-0]: docs/review/321-325.md#321-matched-native-tof-clipselection-reports-2026-11-12
[review-321-325-preserved-1]: docs/review/321-325.md#322-intact-retention-and-delivery-checkpoint-archival-2026-11-12
[review-321-325-preserved-2]: docs/review/321-325.md#323-supplied-word-native-tof-selectedstorage-residuals-2026-11-12
[review-321-325-preserved-3]: docs/review/321-325.md#324-matched-native-tof-selectedstorage-reports-2026-11-12
[review-321-325-preserved-4]: docs/review/321-325.md#325-cold-native-goal-computation-source-2026-11-12
[review-326-330-preserved-0]: docs/review/326-330.md#326-native-goal-computation-acquisition-pairing-2026-11-12
[review-326-330-preserved-1]: docs/review/326-330.md#327-closed-native-goal-computation-intake-2026-11-12
[review-326-330-preserved-2]: docs/review/326-330.md#328-intact-goal-prerequisite-review-archival-2026-11-12
[review-326-330-preserved-3]: docs/review/326-330.md#329-typed-bounded-native-goal-computation-history-2026-11-12
[review-326-330-preserved-4]: docs/review/326-330.md#330-default-off-native-goal-recorder-retention-2026-11-12
[review-331-335-preserved-0]: docs/review/331-335.md#331-exact-retained-native-goal-matching-2026-11-12
[review-331-335-preserved-1]: docs/review/331-335.md#332-closed-default-off-native-goal-delivery-2026-11-12
[review-331-335-preserved-2]: docs/review/331-335.md#333-supplied-word-native-goal-delta-discrepancies-2026-11-12
[review-331-335-preserved-3]: docs/review/331-335.md#334-intact-native-goal-prerequisite-checkpoint-archival-2026-11-12
[review-331-335-preserved-4]: docs/review/331-335.md#335-matched-native-goal-delta-reports-wip-and-pause-2026-11-12
[review-336-340-preserved-0]: docs/review/336-340.md#336-current-state-review-and-native-goal-boundary-repairs-2026-11-13
[review-336-340-preserved-1]: docs/review/336-340.md#337-supplied-word-native-goal-expression-residuals-2026-11-13
[review-336-340-preserved-2]: docs/review/336-340.md#338-intact-goal-ownership-checkpoint-archival-2026-11-13
[review-336-340-preserved-3]: docs/review/336-340.md#339-matched-retained-native-goal-expression-reports-2026-11-13
[review-336-340-preserved-4]: docs/review/336-340.md#340-supplied-native-and-stored-goal-word-correspondence-2026-11-13
[review-341-345-preserved-0]: docs/review/341-345.md#341-matched-retained-goal-storage-reports-2026-11-13
[review-341-345-preserved-1]: docs/review/341-345.md#342-supplied-pre-integration-speed-update-residuals-2026-11-13
[review-341-345-preserved-2]: docs/review/341-345.md#343-supplied-target-and-yaw-clipping-correspondence-2026-11-13
[review-341-345-preserved-3]: docs/review/341-345.md#344-intact-goal-delivery-checkpoint-archival-2026-11-13
[review-341-345-preserved-4]: docs/review/341-345.md#345-closed-current-receipt-motion-update-reports-2026-11-13
[review-346-350-preserved-0]: docs/review/346-350.md#346-supplied-captured-interval-division-residuals-2026-11-13
[review-346-350-preserved-1]: docs/review/346-350.md#347-intact-motion-word-contract-relocation-2026-11-13
[review-346-350-preserved-2]: docs/review/346-350.md#348-intact-reviewed-goal-expression-checkpoint-archival-2026-11-13
[review-346-350-preserved-3]: docs/review/346-350.md#349-closed-current-receipt-interval-reports-2026-11-13
[review-346-350-preserved-4]: docs/review/346-350.md#350-supplied-unrounded-segment-count-comparison-2026-11-13
[review-351-355-preserved-0]: docs/review/351-355.md#351-closed-current-segment-selection-reports-2026-11-13
[review-351-355-preserved-1]: docs/review/351-355.md#352-native-integration-closing-observation-repairs-2026-11-13
[review-351-355-preserved-2]: docs/review/351-355.md#353-intact-motion-and-goal-checkpoint-archival-2026-11-13
[review-351-355-preserved-3]: docs/review/351-355.md#354-closed-live-receipt-owned-request-joins-2026-11-13
[review-351-355-preserved-4]: docs/review/351-355.md#355-checked-remaining-acceptance-blockers-2026-11-13
[review-356-360-preserved-0]: docs/review/356-360.md#356-actual-intake-closing-observation-repairs-2026-11-13
[review-356-360-preserved-1]: docs/review/356-360.md#357-intact-motion-checkpoint-archival-2026-11-13
[review-356-360-preserved-2]: docs/review/356-360.md#358-closed-actual-initial-tick-setup-correspondence-2026-11-13
[review-356-360-preserved-3]: docs/review/356-360.md#359-closed-initial-setup-report-consumer-metadata-2026-11-13
[review-356-360-preserved-4]: docs/review/356-360.md#360-intact-source-and-consumer-checkpoint-archival-2026-11-13
[review-361-365-preserved-0]: docs/review/361-365.md#361-bounded-initial-source-retention-2026-11-13
[review-361-365-preserved-1]: docs/review/361-365.md#362-bounded-retained-initial-source-reading-2026-11-16
[review-361-365-preserved-2]: docs/review/361-365.md#363-conditional-owned-initial-rest-startup-2026-11-16
[review-361-365-preserved-3]: docs/review/361-365.md#364-intact-initial-source-checkpoint-archival-2026-11-16
[review-361-365-preserved-4]: docs/review/361-365.md#365-supplied-normalization-division-residuals-2026-11-16
[review-366-370-preserved-0]: docs/review/366-370.md#366-closed-current-later-period-comparisons-2026-11-16
[review-366-370-preserved-1]: docs/review/366-370.md#367-actual-consumed-normalization-divisor-retention-2026-11-16
[review-366-370-preserved-2]: docs/review/366-370.md#368-intact-initial-source-checkpoint-archival-2026-11-16
[review-366-370-preserved-3]: docs/review/366-370.md#369-closed-actual-consumed-quotient-joins-2026-11-16
[review-366-370-preserved-4]: docs/review/366-370.md#370-actual-heading-shift-and-return-operand-retention-2026-11-16
[review-371-375-preserved-0]: docs/review/371-375.md#371-supplied-heading-shift-and-return-residuals-2026-11-16
[review-371-375-preserved-1]: docs/review/371-375.md#372-intact-normalization-checkpoint-archival-2026-11-16
[review-371-375-preserved-2]: docs/review/371-375.md#373-closed-current-heading-offset-reports-2026-11-16
[review-371-375-preserved-3]: docs/review/371-375.md#374-closed-default-native-reader-epoch-identities-2026-11-16
[review-371-375-preserved-4]: docs/review/371-375.md#375-closed-owning-receipt-epoch-identities-2026-11-16
[review-376-380-preserved-0]: docs/review/376-380.md#376-intact-heading-and-receipt-checkpoint-archival-2026-11-16
[review-376-380-preserved-1]: docs/review/376-380.md#377-closed-live-request-consumer-epochs-2026-11-16
[review-376-380-preserved-2]: docs/review/376-380.md#378-supplied-heading-remainder-word-residuals-2026-11-16
[review-376-380-preserved-3]: docs/review/376-380.md#379-closed-current-heading-remainder-joins-2026-11-16
[review-376-380-preserved-4]: docs/review/376-380.md#380-intact-native-word-topic-relocation-2026-11-16
[review-381-385-preserved-0]: docs/review/381-385.md#381-intact-consumer-and-remainder-checkpoint-archival-2026-11-16
[review-381-385-preserved-1]: docs/review/381-385.md#382-fresh-remaining-evidence-blockers-2026-11-16
[review-381-385-preserved-2]: docs/review/381-385.md#383-closed-current-native-tof-source-sampling-2026-11-16
[review-381-385-preserved-3]: docs/review/381-385.md#384-closed-native-tof-delivery-report-work-2026-11-17
[review-381-385-preserved-4]: docs/review/381-385.md#385-closed-fresh-native-tof-retention-sampling-2026-11-17
[review-386-390-preserved-0]: docs/review/386-390.md#386-intact-source-pipeline-checkpoint-archival-2026-11-17
[review-386-390-preserved-1]: docs/review/386-390.md#387-closed-native-goal-dynamics-sampling-2026-11-17
[review-386-390-preserved-2]: docs/review/386-390.md#388-current-source-queue-evidence-blockers-2026-11-17
[review-386-390-preserved-3]: docs/review/386-390.md#389-closed-composed-native-and-receipt-cache-identities-2026-11-17
[review-386-390-preserved-4]: docs/review/386-390.md#390-closed-live-request-receipt-cache-identity-2026-11-17
[review-391-394-preserved-0]: docs/review/391-394.md#391-closed-conditional-startup-receipt-cache-identity-2026-11-17
[review-391-394-preserved-1]: docs/review/391-394.md#392-intact-composed-source-checkpoint-archival-2026-11-17
[review-391-394-preserved-2]: docs/review/391-394.md#393-closed-owning-intake-original-and-final-sampling-2026-11-17
[review-391-394-preserved-3]: docs/review/391-394.md#394-closed-post-native-receipt-and-pending-copies-2026-11-17
[review-395-396-preserved-0]: docs/review/395-396.md#395-intact-owning-intake-checkpoint-archival-2026-11-17
[review-395-396-preserved-1]: docs/review/395-396.md#396-closed-native-tof-retention-owner-layouts-2026-11-17
[review-397-398-preserved-0]: docs/review/397-398.md#397-intact-retentionlayout-checkpoint-archival-2026-11-17
[review-397-398-preserved-1]: docs/review/397-398.md#398-closed-native-tof-snapshot-owner-layouts-2026-11-17
[review-399-400-preserved-0]: docs/review/399-400.md#399-intact-snapshot-ownership-checkpoint-archival-2026-11-17
[review-399-400-preserved-1]: docs/review/399-400.md#400-fixed-native-tof-owner-frame-extents-2026-11-17
[review-401-402-preserved-0]: docs/review/401-402.md#401-intact-frame-boundary-checkpoint-archival-2026-11-17
[review-401-402-preserved-1]: docs/review/401-402.md#402-codec-state-prevalidation-before-tof-owner-copying-2026-11-17
[original-review-sources]: docs/review/sources.md#sources
[review-403-407-preserved-0]: docs/review/403-407.md#403-intact-state-checkpoints-and-original-sources-2026-11-17
[review-403-407-preserved-1]: docs/review/403-407.md#404-closed-native-goal-owner-prevalidation-2026-11-17
[review-403-407-preserved-2]: docs/review/403-407.md#405-closed-current-tof-post-observation-owners-2026-11-17
[review-403-407-preserved-3]: docs/review/403-407.md#406-bounded-native-recorder-owner-poses-2026-11-17
[review-403-407-preserved-4]: docs/review/403-407.md#407-owning-intake-owner-prevalidation-2026-11-17
[review-408-412-preserved-0]: docs/review/408-412.md#408-intact-owner-preflight-checkpoint-archival-2026-11-17
[review-408-412-preserved-1]: docs/review/408-412.md#409-closed-receipt-and-integration-snapshot-owner-preflight-2026-11-17
[review-408-412-preserved-2]: docs/review/408-412.md#410-closed-initial-source-and-startup-owner-preflight-2026-11-17
[review-408-412-preserved-3]: docs/review/408-412.md#411-closed-opted-in-request-owner-preflight-2026-11-17
[review-408-412-preserved-4]: docs/review/408-412.md#412-intact-initial-source-and-receipt-topic-relocation-2026-11-17
[review-413-417-preserved-0]: docs/review/413-417.md#413-closed-initial-retention-owner-word-joins-2026-11-17
[review-413-417-preserved-1]: docs/review/413-417.md#414-fresh-named-queue-evidence-and-tool-blockers-2026-11-17
[review-413-417-preserved-2]: docs/review/413-417.md#415-bounded-receipt-history-prehash-validation-2026-11-17
[review-413-417-preserved-3]: docs/review/413-417.md#416-closed-owning-intake-history-root-hashes-2026-11-17
[review-413-417-preserved-4]: docs/review/413-417.md#417-closed-post-observation-history-consumption-2026-11-17
[review-418-422-preserved-0]: docs/review/418-422.md#418-intact-history-checkpoints-and-named-input-blockers-2026-11-17
[review-418-422-preserved-1]: docs/review/418-422.md#419-closed-original-native-tof-history-sampling-2026-11-18
[review-418-422-preserved-2]: docs/review/418-422.md#420-closed-current-tof-original-history-joins-2026-11-18
[review-418-422-preserved-3]: docs/review/418-422.md#421-closed-current-tof-original-owner-contexts-2026-11-18
[review-418-422-preserved-4]: docs/review/418-422.md#422-closed-current-tof-history-prehash-and-intact-checkpoints-2026-11-18
[review-423-427-preserved-0]: docs/review/423-427.md#423-prehash-validation-for-closing-tof-delivery-traces-2026-11-19
[review-423-427-preserved-1]: docs/review/423-427.md#424-preflight-live-tof-histories-before-retention-staging-2026-11-19
[review-423-427-preserved-2]: docs/review/423-427.md#425-preflight-retention-history-after-final-refresh-2026-11-19
[review-423-427-preserved-3]: docs/review/423-427.md#426-preflight-delivery-base-history-after-final-refresh-2026-11-19
[review-423-427-preserved-4]: docs/review/423-427.md#427-intact-original-and-closing-history-checkpoints-2026-11-19
[review-428-432-preserved-0]: docs/review/428-432.md#428-preflight-native-goal-delivery-history-before-owner-hashes-2026-11-19
[review-428-432-preserved-1]: docs/review/428-432.md#429-preflight-goal-retention-history-after-final-refresh-2026-11-19
[review-428-432-preserved-2]: docs/review/428-432.md#430-bind-original-goal-delivery-ownership-before-producer-work-2026-11-19
[review-428-432-preserved-3]: docs/review/428-432.md#431-preflight-exact-goal-owner-tick-before-serialization-2026-11-19
[review-428-432-preserved-4]: docs/review/428-432.md#432-pin-original-goal-retention-owner-objects-2026-11-19
[review-433-437-preserved-0]: docs/review/428-432.md#433-preflight-raw-native-goal-words-before-dynamics-copy-2026-11-19
[review-433-437-preserved-1]: docs/review/428-432.md#434-intact-closing-tof-history-checkpoints-2026-11-19
[review-433-437-preserved-2]: docs/review/428-432.md#435-preflight-producer-position-before-dynamics-serialization-2026-11-19
[review-433-437-preserved-3]: docs/review/428-432.md#436-preflight-observation-arrays-before-dynamics-hashing-2026-11-19
[review-433-437-preserved-4]: docs/review/428-432.md#437-preflight-observation-metadata-before-dynamics-hashing-2026-11-19
[review-438-442-preserved-0]: docs/review/428-432.md#438-preflight-native-dynamics-scalars-before-conversion-2026-11-19
[review-438-442-preserved-1]: docs/review/428-432.md#439-preflight-dynamics-config-before-observation-layout-access-2026-11-19
[review-438-442-preserved-2]: docs/review/428-432.md#440-intact-native-goal-ownership-checkpoints-2026-11-19
[review-438-442-preserved-3]: docs/review/428-432.md#441-preflight-cached-goal-observation-before-owner-hashing-2026-11-19
[review-438-442-preserved-4]: docs/review/428-432.md#442-preflight-cached-tof-observation-before-owner-hashing-2026-11-19
[review-443-447-preserved-0]: docs/review/428-432.md#443-preflight-cached-receipt-observation-before-owner-hashing-2026-11-19
[review-443-447-preserved-1]: docs/review/428-432.md#444-intact-dynamics-preflight-checkpoints-2026-11-19
[review-443-447-preserved-2]: docs/review/428-432.md#445-preflight-cached-integration-observation-before-owner-hashing-2026-11-19
[review-443-447-preserved-3]: docs/review/428-432.md#446-preflight-owning-intake-cached-observation-before-owner-hashing-2026-11-19
[review-443-447-preserved-4]: docs/review/428-432.md#447-preflight-initial-source-cached-observation-before-owner-hashing-2026-11-19
[review-448-452-preserved-0]: docs/review/428-432.md#448-intact-observation-preflight-checkpoints-2026-11-19
[review-448-452-preserved-1]: docs/review/428-432.md#449-preflight-initial-retention-cached-observation-before-owner-hashing-2026-11-19
[review-448-452-preserved-2]: docs/review/428-432.md#450-preflight-startup-cached-observation-before-owner-hashing-2026-11-19
[review-448-452-preserved-3]: docs/review/428-432.md#451-preflight-live-motion-snapshot-observations-2026-11-19
[review-448-452-preserved-4]: docs/review/428-432.md#452-intact-recorder-and-reader-preflight-checkpoints-2026-11-19
[review-453-457-preserved-0]: docs/review/428-432.md#453-preflight-live-motion-snapshot-native-words-2026-11-19
[review-453-457-preserved-1]: docs/review/428-432.md#454-preflight-detached-initial-observation-before-source-verification-2026-11-19
[review-453-457-preserved-2]: docs/review/428-432.md#455-preflight-delivery-pending-cache-before-owner-hashing-2026-11-19
[review-453-457-preserved-3]: docs/review/428-432.md#456-intact-initial-and-motion-reader-preflight-checkpoints-2026-11-19
[review-453-457-preserved-4]: docs/review/428-432.md#457-preflight-tof-acquisition-pending-cache-before-owner-hashing-2026-11-19
[review-458-462-preserved-0]: docs/review/428-432.md#458-preflight-owning-intake-pending-cache-before-owner-hashing-2026-11-19
[review-458-462-preserved-1]: docs/review/428-432.md#459-preflight-goal-pending-cache-before-owner-hashing-2026-11-19
[review-458-462-preserved-2]: docs/review/428-432.md#460-intact-motion-and-tof-cache-checkpoints-2026-11-19
[review-458-462-preserved-3]: docs/review/428-432.md#461-preflight-motion-snapshot-pending-cache-before-hashing-2026-11-19
[review-458-462-preserved-4]: docs/review/428-432.md#462-preflight-initial-and-startup-pending-cache-before-hashing-2026-11-19
[review-463-465-preserved-0]: docs/review/428-432.md#463-intact-pending-cache-checkpoints-2026-11-19
[review-463-465-preserved-1]: docs/review/428-432.md#464-preflight-receipt-segment-extent-before-copying-and-hashing-2026-11-19
[review-463-465-preserved-2]: docs/review/428-432.md#465-preflight-integration-receipt-segment-extent-2026-11-19
[review-466-467-preserved-0]: docs/review/428-432.md#466-intact-receipt-preflight-checkpoints-2026-11-19
[review-466-467-preserved-1]: docs/review/428-432.md#467-preflight-owning-intake-receipt-segment-extent-2026-11-19
[review-468-preserved]: docs/review/428-432.md#468-share-full-dynamics-cache-preflight-2026-11-19
[review-469-preserved]: docs/review/428-432.md#469-preflight-retained-native-integration-segment-extent-2026-11-19
[review-470-preserved]: docs/review/428-432.md#470-preflight-nested-receipt-history-before-owner-hashing-2026-11-19
[review-471-preserved]: docs/review/428-432.md#471-preflight-detached-owned-receipt-histories-2026-11-19
[review-472-preserved]: docs/review/428-432.md#472-close-detached-native-integration-source-before-publication-2026-11-19
[review-473-preserved]: docs/review/428-432.md#473-preflight-closing-native-arithmetic-report-extent-2026-11-19
