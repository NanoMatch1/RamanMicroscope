# How to calibrate

_Checked against git c36da18 plus the stage 2 gate and g4 slit scan
(feature/calibration-repeat-and-docs), 2026-12-07. Command syntax comes from the code:
`docs/command_reference.md` (generated from the docstrings) and `python -m <package> --help`.
If either disagrees with this page, the code is right and this page is out of date._

This page says which calibrations the instrument has, in what order to do them, and the
commands for each. It is the starting point. The physics and the reasons behind each method are
in the guides it links to, so read those before changing a method.

## The calibrations, in order

Each one relies on those above it, so after a change, recalibrate from the first one the change
affects, then everything below it.

| # | Calibration | What it sets (master file group) | Run it when | State |
|---|---|---|---|---|
| 1 | Wavelength axis: TRIAX + PIXIS | `wavelength_axis` | the camera, TRIAX grating or TRIAX has moved or been swapped | ready |
| 1a | TRIAX re-zero | `wavelength_axis.triax_step_offset` | daily check; after a restart or lost TRIAX steps | ready |
| 2 | Live laser wavelength | nothing stored: read off the axis at each `sl` | automatic (`livecal` toggles it) | ready |
| 3 | Stage 1 edge: g1 (g2 follows) | `manual_g1`, `manual_g2` | after realigning stage 1, or when 1 moved the axis | in use: four bench sessions, 2026-11-18 to 2026-12-04 (RAM-F10s) |
| 3a | Daily g1 offset check | the g1 offset and g1's home | every morning, lamp on | planned (below) |
| 4 | g2 pointing | `manual_g2` offset | after realigning between the stages | by hand, from the band row against a target row (irises or a stage 2 session); gate to follow (#37) |
| 5 | Stage 2: g3/g4 | `manual_g3`, `manual_g4` | after realigning stage 2 | run files, fit and g4 slit scan ready; first bench session to come (#29) |
| 6 | Polarisation response | not yet defined | before choosing the periscope geometry | to follow |

## How every calibration package works

The wavelength axis and the stage 1 edge follow the same pattern, and the ones still to come
will follow it too:

1. **Record.** Commands or run files take the data, and every frame and motor position is
   saved along with the conditions it was taken in. With a bench session open (below), every
   run log goes into the session's `data/raw/` with its frames in the folder of the same name
   beside it; without one, into `data/runfile_logs/`. Each frame also records which run it
   belongs to and the motor counts the log holds before it, and the analysis checks that the
   two agree. Line walks go in the session's `data/line_walks/` (without a session, in
   `data/calibration_line_walks/`).
2. **Fit offline, from the saved files.** The fit command reads only those files, so anyone can
   re-run it, on any computer, and get the same answer.
3. **Gates.** Every fit runs a list of checks and prints PASS, WARN (usable, but look) or FAIL.
   Each WARN or FAIL gives its evidence, the likely causes and what to try.
4. **Report.** Each fit writes a report and plots of the fit and its residuals (always, so
   they get looked at; `--no-plots` or `noplots` only for headless runs).
   - Every report records the provenance: the software commit that ran the fit, the exact
     command line, and the SHA-256 of every input file and of the master calibration it
     started from. The command line re-runs the fit; the hashes say whether the inputs are
     still the same files. The filter calibration also writes a `results.json`.
   - Each line walk also records the software version and conditions it was taken in.
5. **Apply.** Nothing in the master calibration changes until you apply. Applying refuses if any
   gate FAILs, backs up the master file to `calibration/backup/` first, and records what it
   wrote.

Send the report folder for review before applying.

**Where the evidence goes: a bench session.** A session worth keeping is taken as a bench
session: a folder of the private `raman-notebook` (`bench_sessions/<date>_<what>/`) that the
application fills as you go, so nothing has to be found and copied afterwards. In the
application:

```
session start <what>        opens raman-notebook/bench_sessions/<today>_<what>/
...                         runfile, and anything typed (frames by hand: s1ref_*), as usual
session end                 manifest, master calibrations, README skeleton
```

- Every `runfile` writes its log and frames into the session's `data/raw/`; typed commands and
  the frames they take go into a typed-commands log there. `session` says which is open.
- Start it before the first frame of the day. Two sessions on one day need two names;
  `session start` with a name that exists resumes it (the full name for another day's).
- The session stays open through a restart of the application. Restart after every pull:
  `runfile` and `session start` warn when the code on disk is newer than the code running.
- The analysis takes the session by name (`fit --session <name>`, below) and writes its report
  into the session's `output/`, with a copy of the master calibration it started from.
  `--runs <time> <time>` takes only those runs: for two fits of one day on different runs.
- `session end` writes `data/manifest.sha256`, copies each master calibration the runs used
  into `data/master_calibrations/` and writes a README skeleton (an existing README is kept).
  It can be ended, resumed and ended again. Then complete the README and commit it with the
  manifest, the masters and `output/` (the raw frames stay out of git).

The notebook is found next to this repository, or where `RAMAN_NOTEBOOK_ROOT` says. Why it is
built this way: DECISIONS section 9.

Runs taken without a session open (in `data/runfile_logs/`) can still be copied into a session
folder afterwards:

```
python -m filter_calibration bundle data/runfile_logs/stage1_*_<YYYYMMDD>_*.txt \
    --session <YYYY-MM-DD>_<what> [--include data/s1ref_*] [--dry-run]
```

It copies the run logs and every frame they took into the folder's `data/raw/`, with a SHA-256
manifest; copies the master calibration the run logs record (matched by its SHA-256, also when
the bench PC's copy differs only in line endings); fits the session there into
`output/calibration_fit/` (never applied); and writes a README skeleton to fill in. Frames typed
by hand (`s1ref_*`, `s1laser_*`) are in no run log: add them with `--include`. It refuses a
session folder that exists, and commits nothing. A date wildcard takes every run of that day,
repeats included: name the logs one by one when a run was repeated.

## 1. Wavelength axis (TRIAX + PIXIS)

**What it does.** It gives every CCD pixel a wavelength, from the TRIAX position and the pixel
index. Everything else is measured on this axis.

**Method.** The Ar-Hg lamp's lines are walked across the chip at about 26 TRIAX positions. Lines
are identified by their pattern over the whole walk. The fit has two stages: first the CCD
terms, with a free offset for each frame, then a TRIAX polynomial through those offsets. Full
method: [calibration guide](calibration.md), section 3.

**Before you start.** Ar-Hg lamp at the TRIAX entrance slit, slit narrow (lines at most ~5 pixels
wide). Sensor below -30 C. Choose an exposure where 763.5, 811.5 and 912.3 nm stay below 65000
counts.

**Commands (in the application):**

```
acqtime <seconds>
speccal                              line walk, ~696-935 nm
                                     (speccal arhg samples=12: twice as many positions)
speccalfit curvature triaxorder=3
speccalapply curvature triaxorder=3  only if no gate failed
```

**The fitted range.** The axis is only trusted between the TRIAX positions its line walk
covered (`calibrated_triax_drive_steps` in the master); outside them the polynomial
extrapolates, badly at high order (calibration guide, section 3). Keep every walk's TRIAX
centres inside that range. `plan`'s default centres stop at 920 nm: 960 nm mid-chip lies just
past the end of the line walks so far, and the lamp gives little light there, so it is not
worth extending the walk to cover it for now. The axes fitted in December 2026 are order 5
rather than the order 3 recommended here; whether that is on purpose is an open question in
the logs.

Reports and their plots go to the session's `output/wavelength_axis_fit/`, each with a copy of
the master calibration the fit started from (`<report name>_master_used.json`); without a
session, to `data/calibration_fit_reports/`. To fit a session's walks outside the application
(`--runs <time> ...` picks some of them):

```
python -m wavelength_calibration fit --session <name> --curvature --triax-order 3
python -m wavelength_calibration fit --session <name> --curvature --triax-order 3 --apply
python -m wavelength_calibration fit data/calibration_line_walks/linewalk_*.json --curvature --triax-order 3
```

**1a. Re-zero.** `speccalzero check` measures how far the TRIAX zero has moved (about a minute)
without changing anything; use it as the daily check. `speccalzero` stores the shift, provided
every gate passes. If the frames disagree with each other, something more than the zero has
changed, and the report says to run the full calibration.

**Afterwards.** If the axis moved by more than a pixel or two, the grating calibrations were
measured against the old axis: redo 3.

## 2. Live laser wavelength

Nothing to calibrate. After each `sl`, the application takes a frame, finds the laser line and
reads its wavelength off the axis from 1. It is only as good as 1.

## 3. Stage 1 edge: g1, with g2 following

**What it does.** It sets g1 so stage 1's cutoff edge sits at the wavelength `sg` is given. g2
moves with g1 at the pairing ratio of the calibration in use.

**What it cannot change.** The edge is the cleaved edge of stage 1's laser-injection mirror.
Where the cutoff sits relative to the laser can only be changed by moving that mirror, and that
changes the alignment of everything after it. So the edge position is taken as it is: the
calibration measures where it is, it does not set it.

**The shape and the offset.** Once a calibration is set, the shape of g1 against wavelength
holds: the instrument returns to the same wavelengths reliably, and the homing switches are
reliable. What drifts is the offset, usually from an alignment change elsewhere. So the full
walk below is needed only after realigning stage 1; day to day, only the offset is checked (3a).
The g1 offset can come from either of:
- the edge itself: a few frames of the halogen edge at fixed g1 counts (3a);
- the laser: with the laser going down the microscope's optical axis and its wavelength read
  on the TRIAX axis (2), `referencegratings <laser nm>` re-references the grating motor counts
  to it. It rewrites the counts of all four gratings (g1-g4), not g1 alone.

**Method.** Halogen light through stage 1 is imaged on the CCD, with stage 2's intermediate slit
removed. g1 is stepped so the edge crosses the chip, at TRIAX centres from 720 to 920 nm, and
each frame's edge is fitted. Each centre's edges are corrected with Ar-Hg lines measured at that
centre's TRIAX position, with the slit at 50 um. A polynomial in the g1 count (order 2) is then
fitted through the corrected edges. Full method, and why the edge rather than the laser spot:
[stage 1 edge guide](stage1_edge_measurement.md), sections 1-3.

**Before you start.** 1 applied, and `speccalzero check` passing the same day. Bench set-up (lamp,
aperture cards, TRIAX slit at ~500 um, stage 2's intermediate slit out, exposure): stage 1 edge
guide, section 4 "Set-up".

**Exposure.** A short exposure is enough: 0.5-5 s, wherever the edge is clearly lit. The
edge's own statistical uncertainty is below the g1 drive's scatter from 0.1 s to 300 s, and a
longer frame does not reduce the scatter at a given wavelength. Very long frames cost time,
lamp and temperature drift, cosmic rays and camera warming. Only the dim 880-960 nm frames
need longer (RAM-F10s).

**Commands:**

```
python -m filter_calibration plan --exposure <s> --axis-exposure 15     writes the run files
```

Write every run file of a session with one `plan`, and do not edit their `st` lines by hand:
an axis reference corrects only frames at its own TRIAX position, and 0.1 nm in `st` is about 11
TRIAX steps. To reuse an existing walk's positions, `plan --triax-positions-from
data/runfiles/stage1_edge_walk.txt`. The gate check `frames without an axis reference` names
any frame left uncorrected.

Then, in the application, with the reference frames of step 0 taken by hand first (after
`session start`, so they are in the session too):

```
session start stage1-edge
runfile data/runfiles/stage1_edge_walk.txt          halogen, ~500 um
runfile data/runfiles/stage1_single_steps.txt
runfile data/runfiles/stage1_repeatability.txt
runfile data/runfiles/stage1_axis_references.txt    Ar-Hg, slit ~50 um
session end
```

Then analyse the session (its edge walk, single steps, repeatability and axis references;
the g2 pinhole scans are `fit-g2`'s):

```
python -m filter_calibration fit --session <YYYY-MM-DD>_stage1-edge
python -m filter_calibration fit --session <YYYY-MM-DD>_stage1-edge --apply
python -m filter_calibration fit --session <name> --runs 140154 131152     chosen runs only
```

The report goes into the session's `output/calibration_fit/`. Runs taken without a session:
`fit data/runfile_logs/stage1_*_<YYYYMMDD>_*.txt` (every stage 1 run of that day).

**Reading the result.** The report folder is the session's
`output/calibration_fit/stage1_edge_<time>/` (without a session,
`data/filter_calibration_reports/stage1_edge_<time>/`).
Read the gates first. The calibration plot shows each run's residuals against the fit: the walk,
single steps and repeatability should all lie on it. The full list of what the report holds is
in section 5 of the stage 1 edge guide.
- **The fit residual gate** passes at <= 0.20 nm rms, warns to 0.30 nm and fails above. The g1
  drive alone lands 0.09-0.15 nm off a straight line, in a pattern fixed in the g1 count that
  repeats from run to run (RAM-F10s), so a walk cannot scatter much less than that; one step
  is about 0.44 nm. Why the limits: DECISIONS section 5.
- **More than one single-step run** in a session (a repeat is a useful check) is fine: each run
  log is analysed, gated and plotted on its own (DECISIONS section 4).

**Frames the automatic fit gets wrong** (a second light component in the band, a dip; the
report's edge fits show them) can be fitted by hand:

```
python -m filter_calibration manual --session <name>
python -m filter_calibration manual --session <name> --overrides <report folder>/manual_selections.json
```

The window shows every fit and flags the doubtful ones; for a frame you choose the band's rows
and, if needed, the columns to fit, and it is refitted with the same model as every other frame.
- A chosen column range must reach 3 nm past the edge on both sides, or the fit is refused.
- The dashed line is where the frame's neighbours put the edge. Choose the region by what the
  frame shows, not to bring the edge onto that line: that would make the walk look better than
  it is. `--hide-prediction` hides the line.
- An edge fitted on the band's core rows alone is not the same edge as one fitted on the usual
  +-10 rows (RAM-F8): keep that in mind when a walk mixes the two.
- The choices are saved in the report folder and replay exactly with `--overrides`; the report
  lists every hand fit and a gate check WARNs on them. `--apply` works as with `fit`.

Why it is built this way: DECISIONS section 6.

**Applying** writes `manual_g1` and `manual_g2` and appends a record to
`calibration/stage1_edge_calibration_history.json`.

**Not automated yet:** the laser's pointing offset from the edge (step 3 of the guide measures
it by hand), the per-row edge fit, and correcting the edge width for the Ar line width.

### 3a. Daily g1 offset check (planned)

A few minutes each morning: lamp on, then one command that measures only the g1 offset. Planned
design:
1. Home the gratings.
2. Take the halogen edge at fixed g1 counts at a few centres (760, 800, 840 nm, about 0.5 s
   each) and compare the edges with the calibration in use.
3. If the offset has moved by more than 1 g1 step, shift the counts by it and set g1's home
   with the new offset (`calhome g1`), so that a re-home later that day lands on the
   day's calibration. Below 1 step, change nothing.
4. On a day a change is found, take one Ar-Hg frame as well: it tells a g1 offset apart from a
   TRIAX shift.

## 4. g2 pointing

**What it does.** It sets where g2 points the beam leaving stage 1: one offset in `manual_g2`.
How g2 follows g1 across wavelength is already right to under a step (RAM-F5).

**The band row reads g2's pointing.** The periscope between the stages turns stage 1's
dispersion plane vertical, so a g2 pointing error moves the band along the TRIAX slit: about 3-5
PIXIS rows per g2 step. Every stage 1 edge session measures the band's row (per frame, and its
change per g1 step, in the report). On 2026-11-18 it changed by about 0.05 rows per g1 step:
g2 follows g1 across wavelength (RAM-F5).

**But only against a target row.** The row says how far g2 is from *a* row, not which row is
right: stepping g2 towards the band's usual row only holds g2 where it was last set. The right
row, the **target row**, is where the band falls when the light leaving stage 1 is on stage 2's
entrance axis. It is measured once, with any source aligned to stage 2's entrance through the
two irises in the straight section before it (section 5, "Alignment of the lamp"), and again
whenever anything between stage 2's entrance and the CCD changes (the relay mirrors, the
periscope, the TRIAX or the camera). Two ways to measure it:
- **The g2 aperture scan.** g2 alone is scanned across the closed-down irises (or a pinhole on
  the same axis), with the lamp at the sample: `stage1_g2_pinhole_stage2.txt`, then
  `python -m filter_calibration fit-g2 --session <name>` (stage 1 edge guide, section 4 step 4). It reports g2's
  offset, the rows per g2 step and the target row (the band's row with g2 centred).
- **Any stage 2 session.** For stage 2's calibration the lamp sits before stage 2, aligned
  through the same irises, so its band row is the target row directly, with no g2 scan. Every
  stage 2 session therefore measures it for free: take the band row from the report's frame
  table (section 5) as the new target row.

With a target row and the rows per g2 step known, the band row of any edge session gives g2's
offset: (band row - target row) / rows per g2 step. A gate that does this in every edge session
is issue #37; until then g2 is set by stepping towards the target row with the full chip read
out (stage 1 edge guide, section 2, "Alignment mode").

**Set g2 with the irises first, then hold it with the row.** A row is one number, and the beam
can reach the right row with a position error cancelled by an angle error (for example after a
relay mirror moves). The two irises check position and angle together; g2 changes only the
angle. So the first time, and after realigning, set g2 on the irises (or the aperture scan);
from then on the row holds it.

## 5. Stage 2: g3/g4 (in progress, issue #29)

**What it will do.** Set g3 so stage 2's cutoff edge (its intermediate slit) sits at the
wavelength `sm` is given, with g4 pointing the beam into the TRIAX.

**Before the calibration: redefine the intermediate slit.** Stage 2's edge is its intermediate
slit, so the slit is set, with stage 2 aligned on the beam, before any stage 2 walk:
1. **A laser along the alignment path.** Use whichever laser wavelength is most visible, sent
   along the alignment path by the back-reflection method (alignment mode, stage 1 edge guide
   section 2).
2. **Through the centre of every optic.** The beam passes through the centre of stage 2's
   entrance aperture, and each optic sends it to the centre of the next:
   - g3, set to its 0th or 1st order reflection, to the first concave mirror;
   - the first concave mirror to the first folding mirror, then to the second folding mirror;
   - the second folding mirror to the second (collimating) concave mirror, then to g4;
   - g4, matched to g3 (0th or -1st order reflection), to stage 2's exit, marked with an
     aperture card.
3. **Then the slit.** With the beam aligned, insert the intermediate slit (between the two
   folding mirrors) and close it on the blue side of the spectrum until it just blocks the beam.

**Planned method.**
- **The lamp bypasses stage 1.** The halogen lamp is moved to the straight section before
  stage 2, so stage 1's edge cannot clip stage 2's. (With the lamp at the sample, and stage 1
  at the same wavelength as stage 2, the camera would see the redder of the two edges, or a
  blend of both, and the walk would be distorted.)
- **Alignment of the lamp.** Two irises in that straight section, between the mirrors, define
  stage 2's entrance axis. Set them on stage 1's output, with the laser in alignment mode
  (stage 1 edge guide, section 2: g1 turned so the laser is reflected back past the edge,
  passing deliberately on the red side and on through the set-up). Then align the lamp
  through both irises.
- **The walk.** Stage 2's intermediate slit in, TRIAX slit about 500 um, laser off. At each
  centre, `st` puts it mid-chip and `sm <centre>` sets g3 and g4 (g1 and g2 are not moved), then
  g3 is stepped through offsets. One g3 step moves stage 2's edge about 2.1 nm (stage 2 has
  300 grooves/mm gratings on stage 2's original motors), so the walk is coarser than stage
  1's. The Ar-Hg axis references are taken as in 3.
- **The g4 slit scan.** With the TRIAX entrance slit narrowed (~50 um) so it acts as the
  aperture, g4 alone is stepped across at each centre (`stage2_g4_slit_scan.txt`) and the light
  through the slit recorded. The middle of that window is g4's best pointing at that wavelength.
  `fit-g4` reports, for each centre, the best g4 against where the calibration in use puts it
  (the offset), how that offset changes across the centres (does g4 follow g3?), and how the
  best g4 changes with wavelength within one frame (residual dispersion between g3 and g4). It
  is a measurement: nothing is applied.
- **No band-row analysis.** Stage 2 sends its light into the TRIAX in-plane, with no periscope,
  so a g4 pointing error is not expected to move the band along the slit, as a g2 error does
  in stage 1. The analysis reads the stage from the frames' names and skips the row analysis for
  stage 2.
- **The target row for g2.** The lamp enters on stage 2's entrance axis, so the band row in a
  stage 2 session's frame table is the target row for g2's pointing (section 4). Record it with
  the session.
- **Gates.** Stage 2's edge width and drive scatter have not been measured, so its fit residual
  gate reports the number without a pass limit (it still fails above 0.30 nm) until the first
  sessions set one. Its other limits are stage 1's, apart from the slope range (1-4 nm per g3
  step).

**What runs already.** The run files and the analysis take stage 2 (DECISIONS section 7):

```
python -m filter_calibration plan --stage 2 --exposure <s> --axis-exposure 15
runfile data/runfiles/stage2_edge_walk.txt          lamp before stage 2, slit in, ~500 um
runfile data/runfiles/stage2_single_steps.txt
runfile data/runfiles/stage2_repeatability.txt
runfile data/runfiles/stage2_axis_references.txt    Ar-Hg, slit ~50 um
runfile data/runfiles/stage2_g4_slit_scan.txt       halogen, TRIAX slit ~50 um
python -m filter_calibration fit --session <name>
python -m filter_calibration fit-g4 --session <name>
```

With a bench session open (`session start stage2-edge` first, `session end` after), `fit`
takes the session's edge runs and `fit-g4` its slit scans. Without one, give the logs:
`fit data/runfile_logs/stage2_*_<YYYYMMDD>_*.txt`; `fit` leaves the g4 slit scan's frames out,
so a wildcard that catches its log does no harm.

The walk steps g3 from -4 to +4 round `sm <centre>` (g4 following at the master's pairing),
with open and closed frames at +/-30 steps; `fit` reads the stage from the frames' names and
reports in g3 and g4 terms (`g3_calibration.png`). On a simulated stage 2 bench it recovers the
planted g3 calibration, and `fit-g4` recovers a planted g4 offset, trend and residual
dispersion. Not yet done: a first bench session, and applying a g4 correction (once a scan shows
what it should be).

**g3 and g4 in the calibration in use.** `manual_g3` and `manual_g4` are each a straight line,
unchanged since at least July 2025: g4 turns opposite to g3, but at a slope 3 % smaller
(-0.456 against 0.470 steps/nm), so g3 + g4 drifts from 0 at 700 nm to about +3 steps at
940 nm. It is not recorded whether that difference was put in on purpose (g4 compensating
residual dispersion into the TRIAX) or is fit error. The g4 slit scan will measure it.

## 6. Polarisation response (to follow)

The response of the instrument to each polarisation. It is needed before choosing the periscope
geometry. Reading g2's pointing from the band row (4, issues #37, #38) needs the current
frame-flipping periscope; the pinhole scan in 4 works in any geometry.
