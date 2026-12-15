"""
Session names, where a session's folders are, and which of its run logs an analysis takes.

A session is named `<YYYY-MM-DD>_<what>` (lower case, digits and hyphens after the date), the
date being the day it was started. Two sessions on one day need two different <what>s; starting
a session that exists already resumes it.
"""

import datetime
import os
import re
from dataclasses import dataclass

SESSION_NAME_PATTERN = re.compile(r'^\d{4}-\d{2}-\d{2}_[a-z0-9][a-z0-9-]*$')
TYPED_COMMANDS_LOG_PREFIX = 'typed_commands'
RUN_TIME_ENDING = re.compile(r'_\d{8}_\d{6}$')     # what a run log's name ends in
REPOSITORY_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class BenchSessionError(Exception):
    """A session that cannot be opened, found or read as asked (the reason is the message)."""


def notebook_directory(given=None, environment=os.environ):
    """The raman-notebook checkout: `given`, else RAMAN_NOTEBOOK_ROOT, else next to this
    repository. Raises BenchSessionError if it has no bench_sessions/ folder."""
    directory = given or environment.get('RAMAN_NOTEBOOK_ROOT') or \
        os.path.join(os.path.dirname(REPOSITORY_ROOT), 'raman-notebook')
    directory = os.path.abspath(os.path.expanduser(directory))
    if not os.path.isdir(os.path.join(directory, 'bench_sessions')):
        raise BenchSessionError(f'no raman-notebook with a bench_sessions/ folder at '
                                f'{directory}: pass --notebook or set RAMAN_NOTEBOOK_ROOT')
    return directory


def session_name(words, today=None):
    """The session name for what was typed after 'session start': a full name
    (2026-12-08_g1-g2) as it is, otherwise today's date and the words joined by hyphens
    ('g1 g2 attempt' -> 2026-12-08_g1-g2-attempt). Raises BenchSessionError if the result is
    not a valid name."""
    text = '-'.join(word.strip().lower() for word in words if word.strip())
    if not text:
        raise BenchSessionError("say what the session is for, e.g. 'session start g1-g2'")
    name = text if SESSION_NAME_PATTERN.match(text) else \
        f'{(today or datetime.date.today()).isoformat()}_{text}'
    if not SESSION_NAME_PATTERN.match(name):
        raise BenchSessionError(f"'{name}' is not a session name: <YYYY-MM-DD>_<what>, with "
                                'only lower-case letters, digits and hyphens in <what>')
    return name


@dataclass(frozen=True)
class BenchSessionFolder:
    """One session's folder in the notebook, and the places inside it."""
    name: str
    path: str

    @property
    def raw_directory(self):
        return os.path.join(self.path, 'data', 'raw')

    @property
    def data_directory(self):
        return os.path.join(self.path, 'data')

    @property
    def output_directory(self):
        return os.path.join(self.path, 'output')

    @property
    def line_walk_directory(self):
        """data/line_walks/: the wavelength-axis line walks (speccal). Unlike data/raw/ they
        are committed: each walk is one JSON of about 0.5 MB holding every spectrum its fit
        reads, so the axis fit re-runs from the notebook alone."""
        return os.path.join(self.data_directory, 'line_walks')

    def report_directory(self, analysis):
        """output/<analysis>/: where one analysis writes its reports ('calibration_fit',
        'wavelength_axis_fit', ...)."""
        return os.path.join(self.output_directory, analysis)

    def exists(self):
        return os.path.isdir(self.path)

    def run_log_paths(self):
        """Every run log in data/raw/ (typed-commands logs included), oldest first."""
        if not os.path.isdir(self.raw_directory):
            return []
        names = [name for name in os.listdir(self.raw_directory) if name.endswith('.txt')
                 and RUN_TIME_ENDING.search(name[:-len('.txt')])]
        return [os.path.join(self.raw_directory, name)
                for name in sorted(names, key=run_time_of)]


def run_time_of(log_name):
    """The YYYYMMDD_HHMMSS a run log's name ends in (sorts runs by when they started)."""
    stem = os.path.splitext(os.path.basename(log_name))[0]
    match = RUN_TIME_ENDING.search(stem)
    return match.group(0)[1:] if match else ''


def run_kind_of(log_name):
    """The run file a log was written from: its name without the time ('stage1_edge_walk')."""
    stem = os.path.splitext(os.path.basename(log_name))[0]
    return RUN_TIME_ENDING.sub('', stem)


def session_folder(notebook, name):
    """BenchSessionFolder for a session name in a notebook (whether or not it exists)."""
    if not SESSION_NAME_PATTERN.match(name):
        raise BenchSessionError(f"session name '{name}' is not <YYYY-MM-DD>_<what> (lower "
                                'case, digits and hyphens after the date)')
    return BenchSessionFolder(name, os.path.join(notebook, 'bench_sessions', name))


def existing_session_folder(notebook, name):
    """As session_folder, for a session that must exist already."""
    folder = session_folder(notebook, name)
    if not folder.exists():
        raise BenchSessionError(f'no bench session {name} in {notebook}')
    return folder


def select_run_logs(log_paths, run_kinds=None, run_ids=None):
    """The run logs an analysis takes, oldest first.

    run_ids (`--runs`): each one picks every log whose name contains it ('140154',
    'edge_walk_20261208_140154', 'typed_commands'), and nothing else is taken. Each must match
    at least one log, so a mistyped ID is an error, not a silently smaller session.
    Otherwise run_kinds: the logs written from those run files (run_kind_of), typed-commands
    logs never among them; None takes every log but the typed-commands ones."""
    log_paths = list(log_paths)
    if run_ids:
        return select_by_name(log_paths, run_ids, 'run log')
    return [path for path in log_paths
            if not run_kind_of(path).startswith(TYPED_COMMANDS_LOG_PREFIX)
            and (run_kinds is None or run_kind_of(path) in run_kinds)]


def select_by_name(paths, name_parts, kind='file'):
    """The paths whose file name contains any of name_parts (`--runs`), in their given order.
    Each part must match at least one path, so a mistyped ID is an error (BenchSessionError
    naming what there is), not a silently smaller selection."""
    paths = list(paths)
    chosen = []
    for name_part in name_parts:
        matches = [path for path in paths if name_part in os.path.basename(path)]
        if not matches:
            raise BenchSessionError(
                f"--runs {name_part}: no {kind} of the session matches; there are "
                + (', '.join(os.path.basename(path) for path in paths) or 'none'))
        chosen += [path for path in matches if path not in chosen]
    return [path for path in paths if path in chosen]
