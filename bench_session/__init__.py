"""
Bench sessions: everything a session on the bench produces goes straight into one folder of the
private raman-notebook, as it is taken, so nothing has to be found and copied afterwards.

In the application:

    session start g1-g2          opens raman-notebook/bench_sessions/<today>_g1-g2/
    runfile data/runfiles/stage1_edge_walk.txt
                                 the run log and its frames go into the session's data/raw/
    filename s1ref_lamp
    acquire                      typed commands and their frames go there too, in a
                                 typed-commands log of their own
    session end                  writes the checksum manifest, the master calibrations the runs
                                 used, and a README skeleton

Then, from a terminal, the analysis takes the session by name and writes its report into the
session's output/:

    python -m filter_calibration fit --session 2026-12-08_g1-g2
    python -m filter_calibration fit --session 2026-12-08_g1-g2 --runs 140154 131152

The folder (raman-notebook's bench_sessions/README.md conventions):

    bench_sessions/<YYYY-MM-DD>_<what>/
        data/raw/                       git-ignored; moved between machines by file sync
            <run>_<YYYYMMDD_HHMMSS>.txt     each run log, with its frames in the folder of the
            <run>_<YYYYMMDD_HHMMSS>/        same name (wavelength_calibration/run_frames.py)
            typed_commands_<...>.txt        typed commands while the session was open, and
            typed_commands_<...>/           their frames
        data/manifest.sha256            SHA-256 of every raw file (written by `session end`)
        data/master_calibrations/       each master calibration the run logs record
        output/calibration_fit/ ...     each fit's report folder (`--session`)
        README.md                       the skeleton `session end` writes, to be completed

Modules:
- folders.py: session names, where the notebook and a session's folders are, which run logs
  an analysis takes (`--runs`);
- open_session.py: the record of the open session, so it survives a restart of the application;
- closing.py: the manifest, the master calibrations, the README skeleton.

No hardware and no application here: the application (interface_run_me.py) and the analysis
(filter_calibration) both use it.
"""
