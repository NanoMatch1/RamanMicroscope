"""
Command line for the stage 1 calibrations (g1 against the edge, then g2 through a pinhole), run
from the repository root.

    python -m filter_calibration plan --exposure 15 --axis-exposure 15
        writes the run files to data/runfiles/ (see run_files.py): the edge session's four, and
        the two g2 pinhole scans. Every file aims the TRIAX at a centre with the same 'st' value
    python -m filter_calibration plan --triax-positions-from data/runfiles/stage1_edge_walk.txt
        the same, with the 'st' values copied from that edge walk (which this run replaces), for
        a walk whose positions were kept or edited by hand
    python -m filter_calibration plan --stage 2 --exposure 1 --axis-exposure 15
        the same for stage 2 (g3, g4 following, 'sm'; files stage2_*.txt, no pinhole scans). The
        stage of a session is read from its frames' names, so fit, manual and bundle need no
        option for it
    python -m filter_calibration fit data/runfile_logs/stage1_*_20261201_*.txt
        analyses the edge session those run logs recorded (here, every stage 1 run of
        2026-12-01): report, results.json and plots in
        data/filter_calibration_reports/stage1_edge_<time>/
    python -m filter_calibration fit <logs> --apply
        also writes the proposed g1 and g2 entries into the master calibration (backed up first),
        and refuses if a gate check fails
    python -m filter_calibration fit-g2 data/runfile_logs/stage1_g2_pinhole_*_20261202_*.txt
        analyses g2 pinhole scans (taken after the g1 calibration was applied): the g2 offset,
        in data/filter_calibration_reports/stage1_g2_<time>/; --apply writes it to manual_g2

    python -m filter_calibration manual data/runfile_logs/stage1_*_20261201_*.txt
        the same analysis, but first shows every fit in a window and lets you choose the band's
        rows and the fit's columns by hand for the frames that need it: those with no band or no
        edge, an edge wider than --width-limit-nm (2) or narrower than --minimum-width-nm, or
        far from where the frame's neighbours put it; add a frame with --review <name> (repeatable). The
        choices are written to manual_selections.json in the report folder, the report lists
        them and a gate check warns about them.
    python -m filter_calibration manual <logs> --overrides <report folder>/manual_selections.json
        replays those choices with no window (refuses frames that changed since). Takes `fit`'s
        options too, including --apply. The window shows where each frame's neighbours put the
        edge while you choose; --hide-prediction hides it (manual_review.py says why).

    python -m filter_calibration fit-g4 data/runfile_logs/stage2_g4_slit_scan_*.txt
        stage 2: where g4 points best through the narrowed TRIAX slit at each centre, against the
        calibration in use, and whether g4 follows g3 (g4_slit_analysis.py); a report in
        data/filter_calibration_reports/stage2_g4_<time>/, nothing to apply
    python -m filter_calibration bundle data/runfile_logs/stage1_*_20261201_*.txt \
            --session 2026-12-01_stage1-edge-<what> [--include data/s1ref_*]
        copies the session (run logs, their frames, the master calibration the logs record) into
        a new raman-notebook bench session folder, with a checksum manifest and a README
        skeleton, and fits it there (bench_session_bundle.py). Commits nothing.

`fit`, `manual` and `fit-g2` save their plots unless --no-plots is given (for headless runs). They expand
wildcards themselves (the Windows command prompt does not). Each run's frames are in the folder its
log's header names (`# data folder: <log name>`: the folder of that name beside the log, in
data/runfile_logs/, then under --data-directory, so a log archived with its folder needs no
option); a log from before that line existed has its frames searched for by name under the whole
--data-directory instead. Pass every run log of the session,
and only that session's: the walk gives the
calibration, the axis references correct it, and the single steps and the repeatability run
are checked against it. Re-running the command in a report gives the same result from the same
files; results.json records each file's SHA-256.
"""

import argparse
import json
import os
import sys

from wavelength_calibration.calibration_checks import any_failed
from wavelength_calibration.file_arguments import expand_file_arguments
from wavelength_calibration.provenance import command_line_text

from .analysis import AnalysisSettings, analyse_session
from .bench_session_bundle import (BundleError, choose_master, notebook_directory, plan_bundle,
                                   session_folder_for, write_bundle)
from .calibration_checks import run_edge_checks
from .g2_analysis import analyse_g2_session
from .g2_checks import run_g2_checks
from .g2_plots import save_g2_plots
from .g2_report import write_g2_report
from .g4_slit_analysis import analyse_g4_slit_session, run_g4_checks
from .g4_slit_report import plot_g4_slit_scan, write_g4_report
from .manual_review import (ManualSelectionError, ReviewSettings, frames_needing_review,
                            read_selections)
from .manual_review_session import ReviewCancelled, review_session
from .plots import save_all_plots
from .promotion import apply_g2_offset, apply_proposed_calibration
from .report import REPOSITORY_ROOT, new_report_directory, provenance, write_report
from .run_files import (DEFAULT_G2_CENTRES_NM, DEFAULT_G4_CENTRES_NM, DEFAULT_OUTPUT_DIRECTORY,
                        DEFAULT_TRIAX_CENTRES_NM, G2_SCAN_HALF_RANGE_STEPS, G2_SCAN_STEP,
                        G4_SCAN_HALF_RANGE_STEPS, REPEATABILITY_CYCLES, write_all_run_files)
from .session import read_session
from .stages import STAGES

DEFAULT_DATA_DIRECTORY = os.path.join(REPOSITORY_ROOT, 'data')
DEFAULT_MASTER_PATH = os.path.join(REPOSITORY_ROOT, 'calibration',
                                   'master_calibration_microsteps_32.json')
DEFAULT_BACKUP_DIRECTORY = os.path.join(REPOSITORY_ROOT, 'calibration', 'backup')
DEFAULT_REPORT_DIRECTORY = os.path.join(REPOSITORY_ROOT, 'data', 'filter_calibration_reports')


def add_edge_session_arguments(parser):
    """The arguments of the commands that analyse an edge session (fit and manual)."""
    parser.add_argument('run_logs', nargs='+')
    parser.add_argument('--data-directory', default=DEFAULT_DATA_DIRECTORY)
    parser.add_argument('--order', type=int, default=2, help='calibration polynomial order')
    parser.add_argument('--master', default=DEFAULT_MASTER_PATH)
    parser.add_argument('--backup-directory', default=DEFAULT_BACKUP_DIRECTORY)
    parser.add_argument('--report-directory', default=DEFAULT_REPORT_DIRECTORY)
    parser.add_argument('--no-plots', action='store_true',
                        help='skip the plots (they are made by default), for headless runs')
    parser.add_argument('--apply', action='store_true',
                        help='write the proposed g1/g2 entries into the master calibration')


def build_argument_parser():
    parser = argparse.ArgumentParser(prog='python -m filter_calibration', description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    subcommands = parser.add_subparsers(dest='subcommand', required=True)

    plan = subcommands.add_parser('plan', help='write the run files')
    plan.add_argument('--centres', type=int, nargs='+', default=DEFAULT_TRIAX_CENTRES_NM,
                      help='TRIAX centre wavelengths for the edge walk and axis references, nm')
    plan.add_argument('--single-step-centre', type=int, default=800)
    plan.add_argument('--repeatability-centre', type=int, default=800)
    plan.add_argument('--repeatability-cycles', type=int, default=REPEATABILITY_CYCLES,
                      help='5 frames each, plus a start frame')
    plan.add_argument('--exposure', type=float, default=None,
                      help="halogen frames' exposure in seconds ('acqtime' at the top)")
    plan.add_argument('--axis-exposure', type=float, default=None,
                      help="Ar-Hg frames' exposure in seconds")
    plan.add_argument('--g2-centres', type=int, nargs='+', default=DEFAULT_G2_CENTRES_NM,
                      help='centre wavelengths of the g2 pinhole scans, nm')
    plan.add_argument('--g2-half-range', type=int, default=G2_SCAN_HALF_RANGE_STEPS,
                      help='g2 pinhole scans run from -this to +this g2 steps around sg')
    plan.add_argument('--g2-step', type=int, default=G2_SCAN_STEP)
    plan.add_argument('--g2-exposure', type=float, default=None,
                      help="g2 pinhole frames' exposure in seconds (the pinhole passes less "
                           'light than the edge walk gets)')
    plan.add_argument('--output-directory', default=DEFAULT_OUTPUT_DIRECTORY)
    plan.add_argument('--g4-centres', type=int, nargs='+', default=DEFAULT_G4_CENTRES_NM,
                      help='stage 2: centres of the g4 slit scan')
    plan.add_argument('--g4-half-range', type=int, default=G4_SCAN_HALF_RANGE_STEPS,
                      help='stage 2: the g4 slit scan runs from -this to +this g4 steps')
    plan.add_argument('--g4-exposure', type=float, default=None,
                      help="stage 2: g4 slit scan frames' exposure in seconds (the narrowed "
                           'slit passes less light)')
    plan.add_argument('--stage', type=int, choices=sorted(STAGES), default=1,
                      help='the filter stage: 1 (g1, g2 following, sg) or 2 (g3, g4 following, '
                           'sm; the lamp before stage 2, docs/how_to_calibrate.md section 5)')
    plan.add_argument('--triax-positions-from', metavar='stage1_edge_walk.txt', default=None,
                      help="copy each centre's 'st' wavelength from this edge walk run file into "
                           'every run file (default: all computed from the chip placement, '
                           'which already agree)')

    fit = subcommands.add_parser('fit', help='analyse a session from its run logs')
    add_edge_session_arguments(fit)

    manual = subcommands.add_parser(
        'manual', help='as fit, after choosing the band and the fit range by hand for the '
                       'frames that need it')
    add_edge_session_arguments(manual)
    default_review = ReviewSettings()
    manual.add_argument('--width-limit-nm', type=float, default=default_review.maximum_width_nm,
                        help='review frames whose edge is wider than this')
    manual.add_argument('--minimum-width-nm', type=float, default=default_review.minimum_width_nm,
                        help='review frames whose edge is narrower than this')
    manual.add_argument('--neighbour-limit-nm', type=float,
                        default=default_review.maximum_distance_from_neighbours_nm,
                        help="review frames whose edge is further than this from where the "
                             "frame's neighbours put it")
    manual.add_argument('--hide-prediction', action='store_true',
                        help="do not show where the frame's neighbours put the edge while "
                             'choosing (shown by default; see manual_review.py)')
    manual.add_argument('--review', action='append', default=[], metavar='FRAME',
                        help='also review this frame (a frame name, or the file name without '
                             '.npz); give the option again for more frames')
    manual.add_argument('--overrides', metavar='manual_selections.json',
                        help='replay the choices in this file instead of opening the window')

    bundle = subcommands.add_parser(
        'bundle', help='copy a session into a raman-notebook bench session folder and fit it')
    bundle.add_argument('run_logs', nargs='+')
    bundle.add_argument('--session', required=True, metavar='YYYY-MM-DD_what',
                        help='the bench session folder to make (it must not exist)')
    bundle.add_argument('--data-directory', default=DEFAULT_DATA_DIRECTORY)
    bundle.add_argument('--notebook', default=None,
                        help='the raman-notebook checkout (default: RAMAN_NOTEBOOK_ROOT, else '
                             'next to this repository)')
    bundle.add_argument('--master', default=None,
                        help='the master calibration to copy (default: the file whose SHA-256 '
                             'the run logs record, from calibration/ or its backups)')
    bundle.add_argument('--include', action='append', default=[], metavar='PATH',
                        help='also copy this file or folder into data/raw (frames typed by hand, '
                             'such as data/s1ref_*); repeatable, wildcards allowed')
    bundle.add_argument('--no-fit', action='store_true', help='copy only, do not fit')
    bundle.add_argument('--no-plots', action='store_true', help="the fit's plots are skipped")
    bundle.add_argument('--dry-run', action='store_true',
                        help='say what would be copied, and write nothing')

    fit_g2 = subcommands.add_parser('fit-g2', help='analyse g2 pinhole scans from their run logs')
    fit_g2.add_argument('run_logs', nargs='+')
    for option, default in (('--data-directory', DEFAULT_DATA_DIRECTORY),
                            ('--master', DEFAULT_MASTER_PATH),
                            ('--backup-directory', DEFAULT_BACKUP_DIRECTORY),
                            ('--report-directory', DEFAULT_REPORT_DIRECTORY)):
        fit_g2.add_argument(option, default=default)
    fit_g2.add_argument('--no-plots', action='store_true',
                        help='skip the plot (made by default), for headless runs')
    fit_g2.add_argument('--apply', action='store_true',
                        help='write the g2 offset into manual_g2 of the master calibration')

    fit_g4 = subcommands.add_parser(
        'fit-g4', help='analyse stage 2 g4 slit scans from their run logs (a measurement: '
                       'nothing to apply)')
    fit_g4.add_argument('run_logs', nargs='+')
    for option, default in (('--data-directory', DEFAULT_DATA_DIRECTORY),
                            ('--master', DEFAULT_MASTER_PATH),
                            ('--report-directory', DEFAULT_REPORT_DIRECTORY)):
        fit_g4.add_argument(option, default=default)
    fit_g4.add_argument('--no-plots', action='store_true',
                        help='skip the plot (made by default), for headless runs')
    return parser


def run_plan(arguments):
    write_all_run_files(arguments.output_directory, arguments.centres,
                        arguments.single_step_centre, arguments.repeatability_centre,
                        arguments.repeatability_cycles, arguments.exposure,
                        arguments.axis_exposure, g2_centres_nm=arguments.g2_centres,
                        g2_half_range_steps=arguments.g2_half_range, g2_step=arguments.g2_step,
                        g2_exposure_seconds=arguments.g2_exposure,
                        triax_positions_from=arguments.triax_positions_from,
                        stage=STAGES[arguments.stage], g4_centres_nm=arguments.g4_centres,
                        g4_half_range_steps=arguments.g4_half_range,
                        g4_exposure_seconds=arguments.g4_exposure)
    return 0


def fit_and_report(arguments, choose_manual_selections=None):
    """The edge session analysis shared by `fit` and `manual`: read the session, fit every frame
    (those named by choose_manual_selections(found, master, settings) -> {frame file key:
    ManualSelection} by hand), run the gates, write the report, optionally apply."""
    run_logs = expand_file_arguments(arguments.run_logs)
    if not run_logs:
        print(f'No run logs match {arguments.run_logs}.')
        return 1
    found = read_session(run_logs, arguments.data_directory)
    with open(arguments.master) as master_file:
        master = json.load(master_file)
    settings = AnalysisSettings(calibration_order=arguments.order)
    manual_selections = choose_manual_selections(found, master, settings) \
        if choose_manual_selections is not None else {}
    session_analysis = analyse_session(found, master, settings,
                                       manual_selections=manual_selections)
    check_results = run_edge_checks(session_analysis)
    report_directory = new_report_directory(arguments.report_directory)
    provenance_record = provenance(session_analysis, command_line_text('filter_calibration'), arguments.master)
    applied = None
    if arguments.apply:
        if any_failed(check_results) or session_analysis.proposed is None:
            print('Not applied: a gate check failed or there is no calibration to apply.')
        else:
            applied = apply_proposed_calibration(session_analysis.proposed, arguments.master,
                                                 arguments.backup_directory, report_directory,
                                                 session_analysis.stage)
    print(write_report(report_directory, session_analysis, check_results, provenance_record,
                       applied), end='')
    if not arguments.no_plots:
        for path in save_all_plots(session_analysis, report_directory):
            print(f'Plot: {path}')
    if not arguments.apply:
        print('Not applied (use --apply to write it to the master calibration).')
    print(f'Report: {report_directory}')
    if manual_selections:
        print(f'Fitted by hand: {len(manual_selections)} frames; replay with --overrides '
              f'{os.path.join(report_directory, "manual_selections.json")}')
    return 0 if session_analysis.calibration is not None else 1


def run_fit(arguments):
    return fit_and_report(arguments)


def run_manual(arguments, reviewer=None):
    """fit, after the frames that need it were fitted by hand. `reviewer` (default: the window,
    manual_review_window.interactive_reviewer) chooses the selections; --overrides replays a
    saved file instead and opens nothing."""
    review_settings = ReviewSettings(
        maximum_width_nm=arguments.width_limit_nm, minimum_width_nm=arguments.minimum_width_nm,
        maximum_distance_from_neighbours_nm=arguments.neighbour_limit_nm,
        show_neighbour_prediction=not arguments.hide_prediction)

    def choose_selections(found, master, settings):
        if arguments.overrides:
            selections = read_selections(arguments.overrides, found)
            print(f'[manual_review] replaying {len(selections)} choices from '
                  f'{arguments.overrides}')
            return selections
        first_pass = analyse_session(found, master, settings)
        flagged = frames_needing_review(first_pass.frames, review_settings, arguments.review)
        print(f'[manual_review] {len(flagged)} of {len(first_pass.frames)} frames flagged '
              f'(no band or edge, width outside {review_settings.minimum_width_nm:g}-'
              f'{review_settings.maximum_width_nm:g} nm, more than '
              f'{review_settings.maximum_distance_from_neighbours_nm:g} nm from the '
              'neighbours); starting the review')
        chooser = reviewer
        if chooser is None:
            from .manual_review_window import interactive_reviewer as chooser
        selections = review_session(first_pass, chooser, review_settings, arguments.review)
        print(f'[manual_review] {len(selections)} frames fitted by hand')
        return selections

    try:
        return fit_and_report(arguments, choose_selections)
    except ReviewCancelled as cancelled:
        print(f'Review cancelled ({cancelled}): nothing was analysed or written.')
        return 1
    except ManualSelectionError as error:
        print(f'Manual selection error: {error}')
        return 2


def run_fit_g2(arguments):
    run_logs = expand_file_arguments(arguments.run_logs)
    if not run_logs:
        print(f'No run logs match {arguments.run_logs}.')
        return 1
    found = read_session(run_logs, arguments.data_directory)
    with open(arguments.master) as master_file:
        master = json.load(master_file)
    session_analysis = analyse_g2_session(found, master)
    check_results = run_g2_checks(session_analysis)
    report_directory = new_report_directory(arguments.report_directory, prefix='stage1_g2')
    provenance_record = provenance(session_analysis, command_line_text('filter_calibration'), arguments.master)
    applied = None
    if arguments.apply:
        if any_failed(check_results) or session_analysis.proposed is None:
            print('Not applied: a gate check failed or there is no offset to apply.')
        else:
            applied = apply_g2_offset(session_analysis.proposed, arguments.master,
                                      arguments.backup_directory, report_directory)
    print(write_g2_report(report_directory, session_analysis, check_results, provenance_record,
                          applied), end='')
    if not arguments.no_plots:
        for path in save_g2_plots(session_analysis, report_directory):
            print(f'Plot: {path}')
    if not arguments.apply:
        print('Not applied (use --apply to write it to the master calibration).')
    print(f'Report: {report_directory}')
    return 0 if session_analysis.proposed is not None else 1


def run_fit_g4(arguments):
    """Analyse stage 2 g4 slit scans (g4_slit_analysis.py): report only."""
    run_logs = expand_file_arguments(arguments.run_logs)
    if not run_logs:
        print(f'No run logs match {arguments.run_logs}.')
        return 1
    found = read_session(run_logs, arguments.data_directory)
    with open(arguments.master) as master_file:
        master = json.load(master_file)
    session_analysis = analyse_g4_slit_session(found, master)
    check_results = run_g4_checks(session_analysis)
    report_directory = new_report_directory(arguments.report_directory, prefix='stage2_g4')
    provenance_record = provenance(session_analysis, command_line_text('filter_calibration'),
                                   arguments.master)
    print(write_g4_report(report_directory, session_analysis, check_results,
                          provenance_record), end='')
    if not arguments.no_plots:
        path = os.path.join(report_directory, 'g4_slit_scan.png')
        if plot_g4_slit_scan(session_analysis, path):
            print(f'Plot: {path}')
    print(f'Report: {report_directory}')
    return 0 if session_analysis.mean_offset_steps is not None else 1


def run_bundle(arguments):
    """Copy a session into a raman-notebook bench session folder and fit it there
    (bench_session_bundle.py)."""
    run_logs = expand_file_arguments(arguments.run_logs)
    if not run_logs:
        print(f'No run logs match {arguments.run_logs}.')
        return 1
    includes = expand_file_arguments(arguments.include) if arguments.include else []
    try:
        notebook = notebook_directory(arguments.notebook)
        session_folder = session_folder_for(notebook, arguments.session)
        found = read_session(run_logs, arguments.data_directory)
        plan = plan_bundle(found, arguments.data_directory, includes)
        master_choice = choose_master(run_logs, arguments.master)
    except BundleError as error:
        print(f'Not bundled: {error}')
        return 1
    if arguments.dry_run:
        for source, destination in plan.copies:
            print(f'{source} -> data/raw/{destination}')
        print(f'[bundle] dry run: {len(plan.copies)} files would go to {session_folder}; master '
              f'{master_choice.path}' + (f' ({master_choice.note})' if master_choice.note else ''))
        return 0
    for line in write_bundle(session_folder, plan, master_choice, fit=not arguments.no_fit,
                             no_plots=arguments.no_plots):
        print(line)
    return 0


SUBCOMMANDS = {'plan': run_plan, 'fit': run_fit, 'manual': run_manual, 'fit-g2': run_fit_g2,
               'fit-g4': run_fit_g4, 'bundle': run_bundle}


def main(argument_list=None, reviewer=None):
    """Run a subcommand. `reviewer` replaces the review window of `manual` (tests pass a
    function that returns selections)."""
    arguments = build_argument_parser().parse_args(argument_list)
    if arguments.subcommand == 'manual':
        return run_manual(arguments, reviewer)
    return SUBCOMMANDS[arguments.subcommand](arguments)


if __name__ == '__main__':
    sys.exit(main())
