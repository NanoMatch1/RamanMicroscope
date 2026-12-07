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
