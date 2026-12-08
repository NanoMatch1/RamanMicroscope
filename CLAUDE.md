# CLAUDE.md - Guidelines for the RamanMicroscope Project

## Working rules (read first)
- **Daily routine.** Start and end each working day with `DAILY.md` in the private
  `raman-notebook` repository (cloned next to this one): pull both repositories, read the other
  person's log in `logs/`, log bench changes as they happen, push at the end of the day.
- **Diagnose before you model.** When an analysis or fit that has worked before fails on new
  data, find out what changed in the data or on the bench first (the frames themselves, the
  `bench:` lines in `raman-notebook/logs/`, the session's conditions). A failure on data where the
  method used to work usually means the data changed: report that instead of changing the method
  to absorb it.
- **Changing a model, a fit or an analysis default** needs, in the same PR: a known-answer test
  on simulated data; a comparison on earlier sessions' real frames showing their results do not
  move (or by how much, and why that is right); and an entry in `DECISIONS.md`, citing the
  finding behind it. Read `DECISIONS.md` before touching code it covers.
- **Every bench session is a bench session.** Calibrations, tests and diagnostics alike are taken
  between `session start <what>` and `session end` (DECISIONS §9), so their data, logs and
  reports land in one raman-notebook folder. New code must fit that format: a command or tool
  that saves data or a report writes into the open session (`Interface.bench_session`:
  `raw_directory` for data, `output_directory` for reports) and falls back to `data/` only when
  none is open; frames are saved through `AcquisitionControl.save_spectrum` so they carry their
  identity; an offline analysis takes `--session <name>` (and `--runs`) as `filter_calibration`
  does (`bench_session/folders.py`), and copies the master calibration it used into its report.
  Test it through a session in the headless suite.
- **Branches.** Follow `docs/git_workflow.md`. Work on your own branch and reach shared branches
  by pull request; never commit to a branch someone else is working on (branch off it and open a
  PR into it). Pull before branching and before pushing.

## Running Commands
- Run the interface: `python interface_run_me.py`
- Run the data viewer: `python data_viewer_run_me.py`
- Calibration: `python calibration.py`, `python calibration_manual.py`, or `python calibration_auto.py`

## Testing
Test what you changed locally; CI tests everything on push (`docs/git_workflow.md` rule 4):
- While working, run only the suite for the code you changed (`-k` for single tests while
  iterating). Do not run all six locally in a session unless CI cannot run or the test machinery
  itself changed (about 14 minutes on the Pi).
- Push to your branch; CI runs all six suites on Python 3.11 and 3.12 (about 6 minutes).
  Follow it with `gh run watch` and report CI's counts (`gh run view <id> --log`, the
  "passed" lines). **A change is complete when CI is green**; a red run is fixed first.
- Unit (Arduino protocol): `python -m pytest test_controller_simulated.py -q`
- Unit (wavelength axis calibration): `python -m pytest test_wavelength_calibration.py -q`
- Unit (stage 1 edge / g1 calibration, sessions played on a simulated bench):
  `python -m pytest test_filter_calibration.py -q`
- Unit (PIXIS camera: acquire vs run, frame freshness, averaging, temperature gate):
  `python -m pytest test_pixis_camera.py -q` (RealHardware on `SimulatedPicamDevice`)
- Full headless workflow: `python -m pytest test_headless_simulation.py -q`
  (also runs standalone without pytest: `python test_headless_simulation.py`)
- Repository safety checks: `python -m pytest test_repo_guard.py -q`
  (`tools/repo_guard.py`, the pre-commit hook in `.githooks/` and the CI
  `repo-guard` job: no personal emails/paths/share links, data files (bar small
  examples in `docs/demo_data/`) or personal commit identities in a public repo)
- Everything: `python -m pytest test_controller_simulated.py test_headless_simulation.py test_repo_guard.py test_wavelength_calibration.py test_pixis_camera.py test_filter_calibration.py -q`

The headless suite drives the whole application in simulate mode through
the real command handler, with stdin replaced by an empty stream so any
interactive prompt fails fast instead of hanging. Never add a bare
`input()` to library code — see MODERNIZATION.md 2.1.

## Code Style Guidelines
- **Language**: Python 3.x
- **Formatting**: 4-space indentation, max line length 100 characters
- **Imports**: Group standard library, third-party, and local imports in that order
- **Naming**:
  - Classes: PascalCase (e.g., `PIXISCamera`, `TigerLaser`, `Microscope`)
  - Functions/variables: snake_case (e.g., `get_laser_motor_positions`)
  - Constants: UPPERCASE (e.g., `RAMAN_MODE_STEPS`, `STEP_MAX`)
- **Documentation**: Use docstrings for all functions and classes. A command's docstring is its
  user documentation: `docs/command_reference.md` is generated from the docstrings by
  `tools/build_command_reference.py` (re-run it after changing a command or its docstring; a
  headless test fails when it is out of date). Never edit that file by hand.
- **Error Handling**: Use try/except blocks for hardware interactions, log errors
- **Types**: Consider adding type hints to function signatures
- **Simulation**: Use `@simulate` decorator for hardware-free testing

## Repository Structure
- Root contains main modules and entry points
- `microscope.py` holds the `Microscope` orchestration class — the functional
  core of the system. (Was `instruments_old.py`; renamed because the name
  wrongly implied it was legacy.)
- `/instruments/` hardware classes: `lasers/` (Tiger), `spectrometers/` (TRIAX)
- `/pixisspec/` Princeton Instruments PIXIS camera interface (replaced the
  Tucsen camera and its `/instruments/cameras/` tree)
- `/acquisitioncontrol/` acquisition orchestration and the PyQt5 GUI
- `/calibration/` stores calibration data files; `master_calibration_microsteps_32.json`
  is the only one loaded at runtime
- `/wavelength_calibration/` TRIAX + PIXIS wavelength axis model, line walk and fit
  (pure, simulator-tested) — see `docs/calibration.md`
- `/filter_calibration/` the tunable filter's stage 1 calibration: g1 against the cutoff edge,
  then g2's pointing through a pinhole; run files, analysis, gates, report with provenance,
  apply (`python -m filter_calibration plan | fit | fit-g2`; pure, simulator-tested) — see
  `docs/how_to_calibrate.md`
- `/bench_session/` bench sessions: the raman-notebook folder a session is written into as it
  is taken (`session start/end` in the application, `fit --session`), the open-session record
  and closing (manifest, masters, README) — see DECISIONS §9
- `/explorations/` one-off analyses kept so notebook findings (RAM-F#) can be re-run (data not
  in git)
- Findings (RAM-F#) and analyses of bench sessions (calibration, alignment, diagnostic data) live
  in the private `raman-notebook` repository, cloned next to this one
  (`bench_sessions/<date>_<what>/`), not here; they import this repo's code. Read its `README.md`
  rules before writing there. Nothing from it is copied here: cite finding IDs only. "lab-notebook
  RAM-F#" in older text means the same finding, from before the notebook was split out
- `/tools/` standalone diagnostic and calibration scripts, not imported by
  the application — see `tools/README.md`
- `/arduino_mega_develop/` controller firmware — the ground truth for the
  motor command protocol
- `MODERNIZATION.md` tracks known technical debt and standards work
- `CHANGELOG.md` tracks functionally significant changes
- `DECISIONS.md` records why non-obvious design choices were made, and what was rejected

## Arduino Communication Architecture
- **Motor Label Translation**:
  - `Microscope.action_groups` organizes motors by functional groups (laser_wavelength, monochromator_wavelength, polarization)
  - Maps human-readable labels ('l1', 'g1', etc.) to Arduino motor IDs ('1X', '2Y', etc.)
  - Creates a flattened `motor_map` for direct lookup of any motor by label

- **MotionControl Integration**:
  - `MotionControl` class receives `motor_map` at initialization
  - Handles translation between human-readable labels and Arduino motor IDs
  - Functions like `get_laser_motor_positions()` pass specific action groups to MotionControl
  - Motor movement is initiated by `MotionControl.move_motors`, which accepts a dictionary of motor labels and steps regardless of action group, enabling any combination of motors to be moved in a single command

- **Arduino Motor ID Format**:
  - Motor IDs follow format: [module number][motor letter]
  - Module numbers (1-4) correspond to motor controller groups
  - Motor letters (A, X, Y, Z) identify specific motors within groups

## Compatibility & Development
- **Current Working Architecture**: The current version is the working architecture with no backward compatibility requirements
- **Recent Improvements**: Modern communication protocol with Arduino featuring envelope formats (o...o, g...g, c...c, s...s)
- **Dictionary-based Positions**: Motor positions stored as dictionaries mapping motor labels to positions, rather than fixed-length lists

## Error Handling Requirements
- **Robust Operation**: Code should continue running despite minor issues
- **Clear Error Reporting**: Errors must be caught and reported with detailed information including:
  - Function or class where error occurred
  - Descriptive messages to aid debugging
  - Current state information when relevant
- **Future Error Logging**: Consider implementing a dedicated error logging and reporting class to monitor errors and their occurrences
- **Validation Patterns**: Implement thorough validation for commands, positions, and responses with appropriate feedback