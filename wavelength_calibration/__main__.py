"""
Command line for the wavelength axis calibration, run from the repository root.

    python -m wavelength_calibration fit --session 2026-12-09_axis-calibration
    python -m wavelength_calibration fit --session <name> --runs 141502 141730   # those walks only
    python -m wavelength_calibration fit data/calibration_line_walks/linewalk_*.json
    python -m wavelength_calibration fit <files> --curvature --triax-order 3
    python -m wavelength_calibration fit <files> --apply      # writes the master file (backed up first)
    python -m wavelength_calibration fit <files> --no-plots   # no PNG, for headless runs

`fit` re-identifies the lines from the walks' spectra, fits, runs the gate
checks, prints the report and saves it, with a plot of the fit and its
residuals beside it (a PNG of the same name) unless --no-plots is given.
With --session it takes the bench session's walks (data/line_walks/ in
raman-notebook/bench_sessions/<name>/; --runs picks walks by part of their
name) and saves the report to the session's output/wavelength_axis_fit/, with
a copy of the master calibration it started from
(<report name>_master_used.json); otherwise to data/calibration_fit_reports/. Wildcards are expanded here, so they work at the Windows
command prompt too. It only changes the master file with --apply, and refuses
to if a gate check fails. The dispersion is fitted as changing with the TRIAX position unless
--fixed-dispersion is given. See docs/calibration.md section 3.
"""

import argparse
import glob
import os
import sys

from bench_session.folders import (BenchSessionError, existing_session_folder,
                                   notebook_directory, select_by_name)

from .file_arguments import expand_file_arguments
from .fit_plots import plot_wavelength_axis_fit
from .promotion import (FitOptions, current_model_from_master, fit_and_check_line_walk_files,
                        keep_master_beside_report, new_fit_report_path, write_fit_report,
                        write_model_to_master)
from .provenance import command_line_text

REPOSITORY_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_MASTER_PATH = os.path.join(REPOSITORY_ROOT, 'calibration', 'master_calibration_microsteps_32.json')
DEFAULT_BACKUP_DIRECTORY = os.path.join(REPOSITORY_ROOT, 'calibration', 'backup')
DEFAULT_REPORT_DIRECTORY = os.path.join(REPOSITORY_ROOT, 'data', 'calibration_fit_reports')
SESSION_REPORT_FOLDER = 'wavelength_axis_fit'   # Microscope.WAVELENGTH_AXIS_FIT_REPORT_FOLDER


class InputError(Exception):
    """The line walks to fit cannot be found as asked (the reason is the message)."""


def build_argument_parser():
    parser = argparse.ArgumentParser(prog='python -m wavelength_calibration', description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    subcommands = parser.add_subparsers(dest='subcommand', required=True)
    fit_parser = subcommands.add_parser('fit', help='fit saved line walks and report')
    fit_parser.add_argument('line_walk_files', nargs='*',
                            help='line walk JSON files (or give --session)')
    fit_parser.add_argument('--session', default=None,
                            help='a bench session in raman-notebook: fit its line walks')
    fit_parser.add_argument('--runs', nargs='+', default=None,
                            help="with --session: only the walks whose names contain these "
                                 "(e.g. their times, '141502')")
    fit_parser.add_argument('--notebook', default=None,
                            help='the raman-notebook checkout (default: RAMAN_NOTEBOOK_ROOT, '
                                 'else next to this repository)')
    fit_parser.add_argument('--curvature', action='store_true', help='also fit nm_per_pixel_squared')
    fit_parser.add_argument('--triax-quadratic', action='store_true',
                            help='TRIAX wavelength quadratic in steps')
    fit_parser.add_argument('--triax-order', type=int, default=None,
                            help='order of the TRIAX polynomial in steps (the gates suggest one)')
    fit_parser.add_argument('--fixed-dispersion', action='store_true',
                            help='one nm_per_pixel for every TRIAX position (only for short walks)')
    fit_parser.add_argument('--reference-pixel', type=float, default=None,
                            help='default: keep the reference pixel of the calibration in use')
    fit_parser.add_argument('--master', default=DEFAULT_MASTER_PATH)
    fit_parser.add_argument('--backup-directory', default=DEFAULT_BACKUP_DIRECTORY)
    fit_parser.add_argument('--report-directory', default=None,
                            help="default: the session's output/wavelength_axis_fit/, else "
                                 "data/calibration_fit_reports/")
    fit_parser.add_argument('--no-plots', action='store_true',
                            help='skip the plot of the fit and its residuals (made by default), '
                                 'for headless runs')
    fit_parser.add_argument('--apply', action='store_true',
                            help='write the fitted model into the master file')
    return parser


def resolve_line_walks(arguments):
    """(line walk files, report directory) from the files given or from --session (all its
    walks, or those --runs names). Raises InputError."""
    if arguments.session:
        if arguments.line_walk_files:
            raise InputError('give line walk files or --session, not both')
        try:
            folder = existing_session_folder(notebook_directory(arguments.notebook),
                                             arguments.session)
            line_walk_files = sorted(glob.glob(
                os.path.join(folder.line_walk_directory, 'linewalk_*.json')))
            if arguments.runs:
                line_walk_files = select_by_name(line_walk_files, arguments.runs, 'line walk')
        except BenchSessionError as error:
            raise InputError(str(error)) from error
        if not line_walk_files:
            raise InputError(f'bench session {arguments.session} has no line walks in '
                             f'{folder.line_walk_directory}')
        print(f'[session] {arguments.session}: {len(line_walk_files)} line walks: '
              + ', '.join(os.path.basename(path) for path in line_walk_files))
        return line_walk_files, (arguments.report_directory or
                                 folder.report_directory(SESSION_REPORT_FOLDER))
    if arguments.runs:
        raise InputError('--runs chooses walks of a bench session: give --session too')
    line_walk_files = expand_file_arguments(arguments.line_walk_files)
    if not line_walk_files:
        raise InputError(f'No line walk files match {arguments.line_walk_files}.'
                         if arguments.line_walk_files else 'give line walk files, or --session')
    return line_walk_files, arguments.report_directory or DEFAULT_REPORT_DIRECTORY


def run_fit(arguments):
    try:
        line_walk_files, report_directory = resolve_line_walks(arguments)
    except InputError as error:
        print(error)
        return 1
    current_model = current_model_from_master(arguments.master)
    triax_order = arguments.triax_order or (2 if arguments.triax_quadratic else 1)
    outcome = fit_and_check_line_walk_files(
        line_walk_files, current_model,
        FitOptions(curvature=arguments.curvature, triax_polynomial_order=triax_order,
                   dispersion_change=not arguments.fixed_dispersion),
        reference_pixel=arguments.reference_pixel)
    report_path = new_fit_report_path(report_directory)
    if arguments.session:
        keep_master_beside_report(arguments.master, report_path)
    backup_path = None
    if arguments.apply and outcome.fit is not None and not outcome.gates_failed:
        outcome.fit.model.metadata['fit_report'] = os.path.basename(report_path)
        backup_path = write_model_to_master(outcome.fit.model, arguments.master,
                                            arguments.backup_directory)
    print(write_fit_report(report_path, outcome, line_walk_files,
                           master_path=arguments.master, backup_path=backup_path,
                           command_line=command_line_text('wavelength_calibration')), end='')
    if arguments.apply and backup_path is None:
        print("Not applied: a gate check failed (see the report above).")
    elif not arguments.apply:
        print("Not applied (use --apply to write it to the master calibration).")
    print(f"Report saved to {report_path}")
    if not arguments.no_plots and plot_wavelength_axis_fit(
            outcome, os.path.splitext(report_path)[0] + '.png',
            title=os.path.basename(report_path)):
        print(f"Plot saved to {os.path.splitext(report_path)[0] + '.png'}")
    return 0 if outcome.fit is not None else 1


def main(argument_list=None):
    arguments = build_argument_parser().parse_args(argument_list)
    if arguments.subcommand == 'fit':
        return run_fit(arguments)
    return 1


if __name__ == '__main__':
    sys.exit(main())
