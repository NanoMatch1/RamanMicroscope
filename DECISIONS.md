# Design decisions -- RamanMicroscope

Why the code is the way it is: each non-obvious choice, the reasoning, and the alternatives that
were tried or rejected. Read the relevant section **before** changing related code, and add or
amend an entry **as part of** the change. The evidence behind an entry is a finding in the private
Raman notebook, cited by ID (`RAM-F#`); the results themselves stay there, not here.

Sections are numbered so code, commits and PRs can cite them ("DECISIONS §1"). Rationale only:
progress notes belong in the changelog and git history.

---

## §1 The stage 1 edge model and its fit stay fixed: a step of free height and slope, least squares

**Decision:** `filter_calibration/edge_fit.py` fits one model, a cumulative-normal step whose
plateau may slope, plus a flat baseline (`edge_model`), by ordinary least squares over a window
around the edge. Every frame of every session is fitted with the same model and the same loss.

**Why:** the g1 calibration is built from these edges, and an edge's position is only comparable
between frames and sessions if "edge" means the same thing in each: the midpoint of the same
model, fitted the same way. The model describes the physics of a cutoff seen through a slit
(a blurred step on a sloping spectrum), and the g1 calibration was made with it (RAM-F5).

**Rejected alternative:** a robust fit (soft-L1 loss, columns off the fit clipped, and a choice
between flat, red-sloped and two-sloped models per frame by BIC), written to cope with frames the
fit had failed on. It made the fit cope with a defect in the data instead of exposing it, moved
the edges of clean sessions, fitted one wide edge through two-component edges, and let the
meaning of "edge" change frame by frame within one walk (RAM-F9). The failure it addressed was
fixed in the first guess instead (§2), and the defect in the data was flagged for the bench.

**Changing it:** a new model or loss needs a known-answer test on simulated frames, and a
comparison on the earlier sessions' frames showing their edges do not move (the fit version
comparison in the notebook's 2026-11-25 session), recorded as a finding before it is merged.

**Where:** `filter_calibration/edge_fit.py` (`edge_model`, `attempt_edge_fit`).

## §2 The fit starts from the first rise of the band, not the steepest

**Decision:** the starting point of the edge fit is the bluest place where the band signal rises
by at least `first_rise_fraction` of its largest rise, measured with medians over
`step_window_nm` (`first_rise_pixel`).

**Why:** the cutoff edge is the first rise coming from the blue. Any feature further red that is
steeper than the edge (the recovery after a narrow dip, such as a shadow fixed to a CCD column)
would otherwise take the fit, which then reports that feature as the edge or fails (RAM-F9).
Medians ignore features narrower than half the window.

**Rejected alternative:** the steepest rise of the signal smoothed over a few columns, the
original guess. It is right on clean frames and wrong whenever anything red of the edge is
steeper (RAM-F9).

**Where:** `filter_calibration/edge_fit.py` (`rise_scores`, `first_rise_pixel`).

## §3 A run file's frames go in a folder of their own, named after its run log

**Decision:** `runfile` saves every frame it takes into `data/runfile_logs/<run log name>/`,
beside the log (`<name>/<name>_000000.npz` inside it), and the run log's header names that folder
(`# data folder: <run log name>`). The analysis reads a log's frames from that
folder only. The folder is made when the first frame is saved. Typed commands outside a run
file still save into `data/<name>/`. The naming lives in `wavelength_calibration/run_frames.py`,
shared by the writer and the readers.

**Why:** frame names say where a frame was taken, not when, and the stage 1 run files are run
many times, so the same names recur on every session. Under one `data/<name>/` a re-run adds
index 1, 2, ...; moved into archive folders (`s1-26Nov/...`) and searched recursively, the same
name appears in several places. The analysis could only guess which file was this log's frame
(the highest index in the sorted path), and a wrong guess gives a plausible edge from the wrong
session with no warning. A run's log and frames named alike make "which frames belong to this
log" a lookup, not a guess, and archiving a run is moving two things with the same name. The
folder is named by the executor at run time, from the log it is about to write, because the run
file is written once by `plan` and run many times: a name fixed at plan time would collide on
the second run.

**Rejected alternatives:** (1) A folder name written into the run file by the generator: a re-run
lands in the same folder, and `filename` cannot carry a path (`save_spectrum` builds
`<filename>/<filename>_<index>.npz` from it). (2) Keeping the layout and telling frames apart by
file modification time against the log's acquire time: copying or unzipping an archive changes
the times.

**Compatibility:** a log without the header line (every run before 2026-12-04) has its frames
searched for by name under the whole data directory, run folders left out, exactly as before.
A run folder that is named but cannot be found is reported by the `frames on disk` gate
(FAIL), not replaced by a search of the data directory, which would bring the ambiguity back.

**Where:** `wavelength_calibration/run_frames.py`; `interface_run_me.py`
(`Interface.run_command_file`); `acquisitioncontrol/acqcontrol.py` (`frame_directory`);
`filter_calibration/session.py` (`read_session`).

## §4 Single-step runs are analysed one run log at a time

**Decision:** `single_step_statistics` groups the single-step frames by the run log they were
acquired under and analyses each group on its own: its own way-up line, step sizes, backlash and
offset from the walk. The report, the gate and the plot show every run; the gate warns if any
run does.

**Why:** every single-step run writes the same frame names (`s1step_t800_nNN_...`), so two runs
in one session cannot be told apart by name. Pooled and sorted by sequence number, their frames
interleave: a run 0.3 nm off the other reads as a drive jumping back and forth every step, and
the slope, step sizes, residual and backlash are all wrong (2026-12-04 session, RAM-F10s). A
second run is a sensible repeatability check, so the analysis must allow it.

**Rejected alternatives:** splitting runs where the sequence number drops back (works for
complete runs, but a run stopped and restarted under the same log would be cut wrongly, and the
run log is already the unit the bench works in); keeping one single-step run per session as a
procedure rule (it hides a useful check, and nothing would stop a second run being pooled).

**Where:** `filter_calibration/analysis.py` (`single_step_statistics`, `SingleStepStatistics`),
`calibration_checks.py` (`check_single_steps`, `check_between_runs`), `report.py`, `plots.py`
(`plot_steps_and_repeatability`).

## §5 The g1 fit residual passes up to 0.20 nm rms and fails only above 0.30 nm

**Decision:** the gate on the stage 1 calibration fit's residual (`EdgeCheckLimits`,
`fit_rms_pass_nm`, `fit_rms_warn_nm`) passes at <= 0.20 nm rms, warns from 0.20 to 0.30 nm and
fails above 0.30 nm. It used to pass at <= 0.15 nm.

**Why:** the walk's scatter has a floor set by the g1 drive, not by the edge measurement. In
single-step runs g1 lands 0.09-0.15 nm rms off a straight line, in a pattern fixed in the g1
count that repeats run to run and day to day, while the edge's own statistical uncertainty is
far smaller (RAM-F10s). A walk at that floor scatters by about 0.15 nm, so a pass at 0.15 nm
failed good calibrations by chance: 2026-12-04 (0.160 nm) warned although nothing was wrong
with it. 0.20 nm sits above the floor with room for the edge and the axis reference; 0.30 nm
(two-thirds of one 0.44 nm step) still fails a walk where something really moved.

**Earlier sessions, re-read against the new limits** (latest reports in the notebook):
2026-11-18 0.136 nm PASS (unchanged); 2026-11-23 0.240 nm WARN (unchanged); 2026-11-25
0.700 nm FAIL (unchanged); 2026-12-04 0.160 nm WARN -> PASS. Only the gate's verdict changes;
no fit or number moves.

**Rejected alternatives:** keeping 0.15 nm (it gates on the drive's fixed pattern, which no
re-take can remove); a pass at 0.30 nm (no warning band left before a fail).

**Where:** `filter_calibration/calibration_checks.py` (`EdgeCheckLimits`,
`check_fit_residual`); test `test_fit_residual_gate_passes_to_0_20_nm_and_fails_above_0_30_nm`.

## §6 Frames the automatic edge fit gets wrong can be fitted by hand, with the same model

**Decision:** `python -m filter_calibration manual` shows every fit of a session, flags the frames
that look wrong (no band or edge, a width outside 0.3-2 nm, an edge more than 0.5 nm from where
the frame's neighbours put it) and lets a person choose, for any frame, the band's rows and the
columns to fit. The chosen region is fitted with the model and least squares of §1, unchanged.
Every choice is saved with its frame's SHA-256 in `manual_selections.json` and replays exactly
(`--overrides`), the automatic result is kept beside it, and a gate check WARNs on every
session with hand fits. `--apply` is allowed with hand fits.

**Why:** the automatic fit can lock onto the wrong thing in a few frames: a second light
component summed with the band (RAM-F8), a dip (RAM-F9). Changing the model to absorb them was
tried and rejected (§1: a double-tanh model describes two lights, not one edge). A person who
can see the frame can choose the rows of the core light or the columns clear of a dip, and the
fit stays the one every other frame gets.

**Guards on the freedom it gives:**
- A chosen column range must reach at least 3 nm past the fitted edge on both sides
  (`EdgeFitSettings.minimum_chosen_margin_nm`), or the fit is refused: the baseline, plateau
  height and plateau slope are free, and a range cut close to the edge lets a few columns of the
  rise set them, and the edge with them.
- The window shows by default where the neighbours put the edge, which helps find the right
  edge. It also invites choosing a region until the edge lands on that line, which pulls hand
  fits onto the calibration and makes the walk residual look better than it is.
  `--hide-prediction` (`ReviewSettings.show_neighbour_prediction`) hides it. The default stays
  "shown" because the tool is in use at the bench as written; it is to be reviewed once hand
  fits have been used on real sessions.
- To keep in mind with any hand fit: an edge fitted on the core rows alone is not the same edge
  as one fitted on the +-10 rows the walk usually sums (RAM-F8), and a frame too faint for the
  automatic fit (the 2000-count floor is off for hand fits) counts fully in the unweighted g1
  polynomial.

**Rejected alternatives:** changing the edge model or its loss to cope with these frames (§1,
§2, RAM-F9); dropping such frames from the walk (it loses a centre's information, and silently).

**Where:** `filter_calibration/manual_review.py` (flags, `ManualSelection`, `ReviewSettings`,
replay), `manual_review_session.py`, `manual_review_window.py`, `edge_fit.py`
(`attempt_edge_fit`'s column range, `edge_result_along_band`), `calibration_checks.py`
(`check_manual_fits`).

## §7 Both filter stages use one calibration package, each stage described once

**Decision:** `filter_calibration/stages.py` describes each stage: its edge and follower motors
(g1, g2; g3, g4), the command that moves it (`sg`; `sm`, which moves g3 and g4 only), its nominal
nm per step (about -0.44; about +2.1), whether the band's row on the CCD tracks the follower's
pointing (yes for stage 1, through the periscope; no for stage 2, which enters the TRIAX in the
plane), its walk offsets and set-up text, and gate limit overrides. Frame names carry the stage
(`s1...`, `s2...`); the run files, analysis, gates, report, plots and apply read everything that
differs from the description. A session's stage comes from its frames' names, and a session
mixing both is refused. `results.json` and the report name the motors as the stage does
(`g1_count` for stage 1, `g3_count` for stage 2).

**Why:** stage 2 is calibrated the same way as stage 1 (an edge walk against its own motor, axis
references, single steps, repeatability), so a second package would duplicate the edge fit, the
axis correction and the gates, and the two would drift apart. The differences are a handful of
facts about the hardware; written once, adding or changing a stage is one edit.

**Checked:** after the change, stage 1's run files are byte-identical, and the four bench
sessions (2026-11-18 to 12-04) give identical results.json (provenance aside) and reports.

**Rejected alternatives:** a copy of the package for stage 2 (duplication); a single toggle for
"stage 2" (the differences are several facts, not one switch); renaming results.json's keys to
generic names (would break the notebook's readers for no gain).

**Where:** `filter_calibration/stages.py`; read by `frame_names.py`, `session.py`
(`FrameRecord.edge_count`), `run_files.py`, `analysis.py` (`stage_of_session`), `calibration_checks.py`
(`limits_for_stage`), `report.py` (`stage_named_keys`), `plots.py`, `promotion.py`.

## §8 Stage 2: no pass line on the fit residual yet; g4 measured by a slit scan, not applied

**Decision:** stage 2's fit residual gate has no pass line (`fit_rms_pass_nm` None in
`stages.STAGE_2.limit_overrides`): it reports the number, and still fails above stage 1's
0.30 nm. g4 is measured by a slit scan (`plan --stage 2` writes `stage2_g4_slit_scan.txt`;
`fit-g4` analyses it): g4 alone across the narrowed TRIAX slit at several centres, the window's
centre being g4's best pointing. It reports the offset from the calibration in use at each
centre, its trend across the centres (does g4 follow g3?) and the best g4's change with
wavelength within a frame (residual dispersion). Nothing is applied from it yet.

**Why:** a pass line is set from the drive's measured scatter (§5 did that for g1, RAM-F10s), and
the g3 drive has not been measured; at about 2.1 nm per step its floor may differ from g1's. g4's
calibration in use differs from g3's slope by 3 %, and whether that was deliberate (compensating
dispersion into the TRIAX) is not recorded; a correction should follow a measurement, not be
assumed. The slit scan reuses the g2 pinhole scan's band tracking and window fit
(`pinhole_scan.py`), with the TRIAX slit as the aperture.

**Rejected alternatives:** stage 1's 0.20 nm pass line for stage 2 (set on another drive);
applying a g4 offset from the first scan (a trend would need a slope change, not an offset, and
which one is right is what the scan is to show); tracking g4 by the band row (stage 2 has no
periscope, so the band does not move with g4: the scan reports its rows per g4 step as a check).

**Where:** `filter_calibration/stages.py`, `calibration_checks.py` (`check_fit_residual`),
`g4_slit_analysis.py`, `g4_slit_report.py`, `run_files.py` (`g4_slit_scan_lines`),
`frame_names.py` (`G4_SLIT_SCAN`).

## §9 A bench session is filled as it is taken; frames carry their own identity

**Decision:** `session start <what>` in the application opens a folder of the private
raman-notebook (`bench_sessions/<date>_<what>/`), and until `session end` every run log, every
run's frames and every typed command (with the frames it takes) are written into its
`data/raw/`. The analysis takes the session by name (`fit`, `manual`, `fit-g2`, `fit-g4
--session <name>`), chooses the runs it needs by their run file (edge runs, pinhole scans, slit
scans; `--runs` picks by run time instead) and writes its report into the session's `output/`
with a copy of the master calibration it started from. `session end` writes the manifest, the
master calibrations the logs record and a README skeleton. The open session is recorded on disk
and resumed when the application restarts. Every frame saved in a run or a session also carries
its identity in its metadata (`'run'`: run, bench session, frame name, file index, and the motor
counts, TRIAX steps and slit the log holds before it); the analysis compares it with the log
that names the frame, and the gate `frames match their run logs` fails on any disagreement.
`runfile` and `session start` warn when the checkout on disk is at another commit than the code
running.

**Why:** on 2026-12-08 a session's frames were found in the old shared layout (`data/<frame
name>/`), most likely saved by an application started before the run-folder code (§3's run
folders, 2026-12-07) was pulled; nothing said so. Two runs of the same run file then shared frame
names, a later copy step had to tell them apart by hand, and the date wildcard of `fit` and
`bundle` (`stage1_*_<date>_*.txt`) took both. Copying each session into the notebook afterwards
also meant finding frames on the bench PC and moving them by remote desktop, and the fit in the
notebook was a re-run, not the fit that was applied. Writing into the session as it is taken
removes the copy step; selecting runs by name and time removes the wildcard; an identity in the
frame makes a misplaced frame detectable wherever it ends up; the code warning catches the
cause seen on 2026-12-08.

**Checked:** the identity check adds no report line for frames without an identity, and the
three sessions with raw data on hand (2026-11-23, 11-25, 12-04) give identical `results.json`
(provenance aside) and `report.txt` before and after the change. The file format is unchanged:
the identity is one more key in the metadata JSON every frame already holds.

**Rejected alternatives:** a run ID in every frame's file name (breaks every reader of
`<name>_<index>.npz`, and the run folder already makes paths unique; the identity travels with
the file instead); keeping `bundle` as the only route (the copy step and the wildcard are what
failed); sessions in a data folder outside the notebook (a pointer to keep in step, and one more
place to explain); including the typed-commands log in `fit` by default (it would add frames
the fit never read before: name it with `--runs`); refusing to run with stale code (a warning in
the log and the result is enough, and a bench run should not be blocked by a version check).

**Where:** `bench_session/` (folders, open-session record, closing),
`wavelength_calibration/run_frames.py` (`RunLogWriter`, `RunStateTracker`, frame identity),
`interface_run_me.py` (`session`, `run_typed_command`, `runfile`),
`acquisitioncontrol/acqcontrol.py` (`frame_identity_provider`), `filter_calibration/session.py`,
`calibration_checks.py` (`check_frame_identities`), `__main__.py` (`--session`, `--runs`).

**The wavelength axis (2026-12-09):** `speccal` saves its walks into the open session's
`data/line_walks/`, and `speccalfit`, `speccalapply`, `speccalzero` and `speccalexport` their
reports into `output/wavelength_axis_fit/`, a fit's report beside a copy of the master it started
from (`<report name>_master_used.json`); `python -m wavelength_calibration fit --session <name>
[--runs ...]` fits the session's walks offline. Without a session they write to `data/` as before.
The walks are committed, not put in the git-ignored `data/raw/`: a walk is one JSON of about
0.5 MB holding every spectrum its fit reads, so the axis fit re-runs from the notebook without
waiting for the raw data to arrive (rejected: `data/raw/line_walks/`, which keeps the evidence
off the notebook until the raw data is synced). The master copy is per report, not one
`master_calibration_used.json` per folder as in `filter_calibration`, because axis reports share
one folder and an apply changes the master between two of them. (`Microscope.line_walk_directory`,
`calibration_fit_report_directory`; `wavelength_calibration/__main__.py`.)

## §10 fit-g2 proposes g2's pairing with g1 as a straight line in counts, not one offset

**Decision:** `fit-g2` fits the aligned g2 count (the scan's window centre) against g1's logged
count over the stage 2 entrance scans, as a straight line, unweighted: g2 = slope * g1 +
intercept. The proposal it applies is wl_to_g2 = slope * wl_to_g1 + intercept (wl_to_g1 the
calibration the scans were checked against), with g2_to_wl fitted to it over 680-960 nm (order 4: an order-2 inverse missed by 0.35 nm). The line
needs three or more centres; with fewer, the constant offset is proposed and the report says why.
A new gate, `pairing line fit`, warns when the line misses a centre by more than 1 step and fails
above 2 (so `--apply` refuses). The constant offset (the proposal before) is still computed and
shown beside the line; `--offset-only` makes it the proposal. The gate `offsets agree between
centres` still warns when the offsets from the pairing in use differ, so a wrong pairing in use
is always seen. The band's row is still measured and reported, as a check on the frames, but is
no longer described as a readout of g2.

**Why:** the stage 1 pinhole scans of 2026-12-09 and 2026-12-14 put the aligned g2 on one
straight line in g1's count, -1.019 steps per step, to under 0.7 steps over 760-920 nm on both
days, while the pairing in use (a curve fitted in 2025, carried along unchanged by every g1
apply since) gave offsets of +9 to +37 steps across the same range (RAM-F11s). A constant offset
leaves the ends off by half that spread, so applying it would have made 760 and 880-920 nm worse.
Two matched gratings turning in mirror image pair linearly in angle, and the counts are linear in
angle, so a line is the physical model; it is fitted in counts, not wavelength, so it holds
whatever g1's wavelength calibration later becomes (a g1 apply carries g2 along at this pairing).
The same scans show the band's row moves only about 0.1 rows per g2 step, so the band-row reading
of g2 (RAM-F5, issue #37) was dropped from the docs.

**Checked:** known-answer tests on the simulated bench: a planted straight pairing that differs
from the master's is recovered (slope within 0.003, intercept within 0.3 steps), applied, and a
rescan with the new master finds the g2 that `sg` sets centring the beam at every centre (within
the counts' rounding); a planted curved pairing fails
the line gate and leaves the master alone; with two centres the offset is proposed. The constant-
offset tests run with `--offset-only` and give the same results as before. On the real sessions
the window centres are not changed by this, only what is proposed from them: run on the two
sessions' fit-g2 results (raw frames on the bench PC), `propose_g2_pairing` gives -1.0185 and
-1.0210 steps per step, each with residuals under 0.6 steps (RAM-F11s, its analysis folder).

**Rejected alternatives:** keeping the constant offset as the default (the code-style rule for a
toggle whose default reproduces the old result) because the old result is known to be wrong
whenever the offsets disagree, and a plain `fit-g2 --apply` would write it; a correction that
adds a line in g1 to the old curve (it keeps the old curve's bend, which the scans do not show);
a quadratic pairing (no evidence of curvature, and with three or four centres it would fit
noise); refusing `--apply` on any warning (the other fit commands refuse only on a failure).

**Where:** `filter_calibration/g2_analysis.py` (`propose_g2_pairing`, `ProposedG2Pairing`,
`G2AnalysisSettings.proposal`), `g2_checks.py` (`check_pairing_line`, `check_offsets_agree`,
`check_offset_size`), `g2_report.py`, `g2_plots.py`, `promotion.py` (`apply_g2_proposal`),
`__main__.py` (`--offset-only`).
