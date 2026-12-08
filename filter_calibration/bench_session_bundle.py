"""
Bundling a calibration session into a bench session folder of the raman-notebook
(`python -m filter_calibration bundle`).

A session worth keeping becomes a folder `bench_sessions/<YYYY-MM-DD>_<what>/` in the private
raman-notebook repository, built to that repository's conventions (its bench_sessions/README.md):

    data/raw/                       the run logs, and every frame they acquired (git-ignored)
        <run log>.txt
        <run log>/...               a run's own frame folder (runs from 2026-12-04 on)
        <frame name>/<file>.npz     frames of older runs, at their path under the data directory
    data/manifest.sha256            SHA-256 of every raw file (sha256sum format), committed
    data/master_calibration_at_session.json
                                    the master calibration the runs used: the file whose SHA-256
                                    the run logs' headers record, from calibration/ or its backups
    data/run_logs.txt               the run logs of the session's fit, one per line
    output/calibration_fit/stage1_edge_<time>/
                                    the fit (`python -m filter_calibration fit`, run on the
                                    bundled copy, never applied), with console.txt
    README.md                       a skeleton in the conventions' order, to be written

Which frames: everything `read_session` finds for the logs, so the copy is exactly what the fit
reads. A log with a run folder has the whole folder copied. A log without one (before 2026-12-04)
has each of its frames copied from the path it was found at; frames whose names are not stage 1
names are not found that way, and frames typed by hand (`s1ref_*`, `s1laser_*`) are not in any
log: pass those with --include.

Nothing is overwritten: an existing session folder is refused. Nothing is committed either:
committing the README, manifest and outputs to the notebook is a person's step.

The notebook is found by --notebook, else RAMAN_NOTEBOOK_ROOT, else the raman-notebook checkout
next to this repository. The package runs without it (CI, other users): only this command needs
it.

`plan_bundle` decides what goes where (pure: paths in, (source, destination) pairs out);
`write_bundle` does the copying.
"""

import glob
import hashlib
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, field

from wavelength_calibration.run_frames import read_data_folder

from .report import REPOSITORY_ROOT

SESSION_NAME_PATTERN = re.compile(r'^\d{4}-\d{2}-\d{2}_[a-z0-9][a-z0-9-]*$')
MASTER_HEADER_PATTERN = re.compile(r'^#\s*master calibration:.*\(SHA-256 ([0-9a-f]{64})\)')
MASTER_COPY_NAME = 'master_calibration_at_session.json'
RUN_LOG_LIST_NAME = 'run_logs.txt'
MANIFEST_NAME = 'manifest.sha256'
MASTER_CALIBRATION_PATH = os.path.join(REPOSITORY_ROOT, 'calibration',
                                       'master_calibration_microsteps_32.json')
MASTER_BACKUP_DIRECTORY = os.path.join(REPOSITORY_ROOT, 'calibration', 'backup')


class BundleError(Exception):
    """A bundle that cannot be made as asked (the reason is the message)."""


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as opened:
        for block in iter(lambda: opened.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def notebook_directory(given=None, environment=os.environ):
    """The raman-notebook checkout: `given`, else RAMAN_NOTEBOOK_ROOT, else next to this
    repository. Raises BundleError if it has no bench_sessions/ folder."""
    directory = given or environment.get('RAMAN_NOTEBOOK_ROOT') or \
        os.path.join(os.path.dirname(REPOSITORY_ROOT), 'raman-notebook')
    directory = os.path.abspath(os.path.expanduser(directory))
    if not os.path.isdir(os.path.join(directory, 'bench_sessions')):
        raise BundleError(f'no raman-notebook with a bench_sessions/ folder at {directory}: '
                          'pass --notebook or set RAMAN_NOTEBOOK_ROOT')
    return directory


def session_folder_for(notebook, session_name):
    """bench_sessions/<session_name>; refuses a malformed name or a folder that exists."""
    if not SESSION_NAME_PATTERN.match(session_name):
        raise BundleError(f"session name '{session_name}' is not <YYYY-MM-DD>_<what> (lower "
                          'case, digits and hyphens after the date)')
    folder = os.path.join(notebook, 'bench_sessions', session_name)
    if os.path.exists(folder):
        raise BundleError(f'{folder} exists already: nothing is overwritten')
    return folder


# ---------------------------------------------------------------------------- the master in use

def line_ending_variants_sha256(path):
    """{SHA-256 of the file as it is, with LF line endings, with CRLF line endings}: a git
    checkout on Windows has CRLF where this one has LF, so the same calibration hashes
    differently on the bench PC."""
    with open(path, 'rb') as opened:
        data = opened.read()
    as_lf = data.replace(b'\r\n', b'\n')
    return {hashlib.sha256(variant).hexdigest() for variant in
            (data, as_lf, as_lf.replace(b'\n', b'\r\n'))}


def recorded_master_sha256(run_log_path):
    """The master calibration SHA-256 the run log's header records, or None."""
    with open(run_log_path) as run_log:
        for line in run_log:
            if not line.startswith('#'):
                return None
            match = MASTER_HEADER_PATTERN.match(line.strip())
            if match:
                return match.group(1)
    return None


@dataclass
class MasterChoice:
    path: str                       # the file copied into the session
    sha256: str
    matches_the_logs: bool          # the logs record this file's SHA-256
    recorded: dict = field(default_factory=dict)    # {run log name: recorded SHA-256 or None}
    note: str = ''


def choose_master(run_log_paths, given_master=None, candidate_paths=None):
    """The master calibration the runs used. The logs' headers record its SHA-256; the file with
    that hash, or with that hash once its line endings are changed (line_ending_variants_sha256),
    is looked for among candidate_paths (default: the master and its backups). When the
    logs record more than one, the most common is taken and the note says so. given_master is
    used as it is (and the note says whether it matches)."""
    recorded = {os.path.basename(path): recorded_master_sha256(path) for path in run_log_paths}
    hashes = Counter(sha for sha in recorded.values() if sha is not None)
    notes = []
    if len(hashes) > 1:
        notes.append('the run logs record different master calibrations: '
                     + ', '.join(f'{sha[:12]} ({count} logs)' for sha, count in
                                 hashes.most_common()))
    wanted = hashes.most_common(1)[0][0] if hashes else None
    if given_master is not None:
        sha = file_sha256(given_master)
        if wanted is not None and sha != wanted:
            notes.append(f'--master was given and is not the file the logs record '
                         f'({wanted[:12]})')
        return MasterChoice(given_master, sha, sha == wanted, recorded, '; '.join(notes))
    if candidate_paths is None:
        candidate_paths = [MASTER_CALIBRATION_PATH] + sorted(
            glob.glob(os.path.join(MASTER_BACKUP_DIRECTORY, '*.json')))
    if wanted is not None:
        for path in candidate_paths:
            if os.path.isfile(path) and file_sha256(path) == wanted:
                return MasterChoice(path, wanted, True, recorded, '; '.join(notes))
        for path in candidate_paths:
            if os.path.isfile(path) and wanted in line_ending_variants_sha256(path):
                notes.append('the recorded SHA-256 matches this file with its line endings '
                             'changed (a Windows checkout): same content')
                return MasterChoice(path, file_sha256(path), True, recorded, '; '.join(notes))
        notes.append(f'no file in calibration/ or its backups has the recorded SHA-256 '
                     f'{wanted[:12]}: the current master was copied instead')
    else:
        notes.append('the run logs record no master calibration: the current master was copied')
    sha = file_sha256(MASTER_CALIBRATION_PATH)
    return MasterChoice(MASTER_CALIBRATION_PATH, sha, False, recorded, '; '.join(notes))


# ---------------------------------------------------------------------------- what is copied

@dataclass
class BundlePlan:
    copies: list                    # [(source path, destination relative to data/raw)]
    run_log_names: list             # the logs, as named in data/raw
    missing_frames: list            # acquired by the logs, but not found
    unrecognised_names: list        # acquired, not stage 1 names: not found by name (--include)


def _files_under(directory):
    for root, _, file_names in os.walk(directory):
        for file_name in sorted(file_names):
            yield os.path.join(root, file_name)


def plan_bundle(found, data_directory, include_paths=()):
    """BundlePlan for a session read by session.read_session from data_directory: the run logs,
    each run folder whole, the frames of logs without one at their path under data_directory,
    and include_paths (a folder under its own name, a file under its name). Raises BundleError
    when two different files would land on one destination."""
    copies = {}

    def add(source, destination):
        destination = destination.replace(os.sep, '/')
        if destination in copies and os.path.abspath(copies[destination]) != \
                os.path.abspath(source):
            raise BundleError(f'{source} and {copies[destination]} would both be '
                              f'data/raw/{destination}')
        copies[destination] = source

    for log_path in found.run_log_paths:
        add(log_path, os.path.basename(log_path))
    copied_run_folders = set()
    for record in found.records:
        if record.frame_path is None:
            continue
        folder_name = read_data_folder(record.run_log_path)
        if folder_name is None:
            relative = os.path.relpath(record.frame_path, data_directory)
            if relative.startswith(os.pardir):
                raise BundleError(f'{record.frame_path} is not under the data directory '
                                  f'{data_directory}')
            add(record.frame_path, relative)
            continue
        run_folder = os.path.dirname(os.path.dirname(record.frame_path))
        if os.path.basename(run_folder) != folder_name or run_folder in copied_run_folders:
            continue
        copied_run_folders.add(run_folder)
        for path in _files_under(run_folder):
            add(path, os.path.join(folder_name, os.path.relpath(path, run_folder)))
    for include in include_paths:
        if os.path.isdir(include):
            base = os.path.basename(os.path.normpath(include))
            for path in _files_under(include):
                add(path, os.path.join(base, os.path.relpath(path, include)))
        elif os.path.isfile(include):
            add(include, os.path.basename(include))
        else:
            raise BundleError(f'--include {include}: no such file or folder')
    return BundlePlan(
        copies=sorted((source, destination) for destination, source in copies.items()),
        run_log_names=[os.path.basename(path) for path in found.run_log_paths],
        missing_frames=list(found.missing_frames),
        unrecognised_names=list(found.unrecognised_names))


# ---------------------------------------------------------------------------- writing it

def write_manifest(session_folder):
    """data/manifest.sha256 for data/raw as it is now: '<sha256>  <path>', paths relative to
    data/raw with '/' separators, sorted (the notebook's check_manifest reads it)."""
    raw_directory = os.path.join(session_folder, 'data', 'raw')
    lines = []
    for path in sorted(_files_under(raw_directory)):
        relative = os.path.relpath(path, raw_directory).replace(os.sep, '/')
        lines.append(f'{file_sha256(path)}  {relative}')
    manifest_path = os.path.join(session_folder, 'data', MANIFEST_NAME)
    with open(manifest_path, 'w') as manifest:
        manifest.write('\n'.join(sorted(lines, key=lambda line: line.split('  ', 1)[1])) + '\n')
    return manifest_path, len(lines)


def readme_skeleton(session_name, plan, master_choice, fit_report_name):
    """The session README to be written, in the order the notebook's conventions ask for."""
    master_line = (f'`data/{MASTER_COPY_NAME}`: SHA-256 {master_choice.sha256[:12]}, '
                   + ('the file the run logs record' if master_choice.matches_the_logs else
                      'NOT confirmed as the one the run logs record') + '.')
    lines = [
        f'# {session_name}', '',
        '## What happened on the bench', '',
        '_Set-up, and what changed since the last session._', '',
        '## The question', '',
        '_What this session was taken to answer._', '',
        '## Data', '',
        f'Bundled by `python -m filter_calibration bundle`: {len(plan.copies)} raw files in '
        '`data/raw/` (git-ignored), checked against `data/manifest.sha256` on every run.', '',
        'Run logs (`data/run_logs.txt`):', '']
    lines += [f'- `{name}`' for name in plan.run_log_names]
    lines += ['', master_line]
    if master_choice.note:
        lines += ['', f'Note on the master calibration: {master_choice.note}.']
    if plan.missing_frames:
        lines += ['', 'Acquired but not found when bundled: '
                  + ', '.join(f'`{name}`' for name in plan.missing_frames) + '.']
    if plan.unrecognised_names:
        lines += ['', 'Acquired under names the stage 1 analysis does not read (not bundled '
                  'unless passed with --include): '
                  + ', '.join(f'`{name}`' for name in sorted(set(plan.unrecognised_names)))
                  + '.']
    lines += ['', '## How to run', '',
              (f'The calibration fit is in `output/calibration_fit/{fit_report_name}/`; to run '
               'it again:' if fit_report_name else
               'The calibration fit was not run when the session was bundled; to run it:'),
              '', '```',
              '<RamanMicroscope>/.venv/bin/python -m filter_calibration fit '
              'data/raw/<each run log> --data-directory data/raw '
              f'--master data/{MASTER_COPY_NAME} --report-directory output/calibration_fit',
              '```', '',
              'Stages of analysis, if any, follow `../README.md` (run_analysis.py, '
              'analysis_settings.py, stage_NN_<name>.py).', '',
              '## Conclusions', '', '_Each with its figure or table and the RAM-F# it feeds._',
              '', '## Next on the bench', '', '_What the next session should do._', '']
    return '\n'.join(lines)


def run_fit(session_folder, run_log_names, no_plots=False, python=sys.executable):
    """`python -m filter_calibration fit` on the bundled copy, into output/calibration_fit/, as a
    separate process so its report records a fit command that re-runs as it is. Returns
    (exit status, report folder name or None)."""
    raw_directory = os.path.join(session_folder, 'data', 'raw')
    report_parent = os.path.join(session_folder, 'output', 'calibration_fit')
    os.makedirs(report_parent, exist_ok=True)
    before = set(os.listdir(report_parent))
    command = [python, '-m', 'filter_calibration', 'fit',
               *[os.path.join(raw_directory, name) for name in run_log_names],
               '--data-directory', raw_directory,
               '--master', os.path.join(session_folder, 'data', MASTER_COPY_NAME),
               '--report-directory', report_parent] + (['--no-plots'] if no_plots else [])
    completed = subprocess.run(command, cwd=REPOSITORY_ROOT, capture_output=True, text=True)
    new_folders = sorted(set(os.listdir(report_parent)) - before)
    if not new_folders:
        return completed.returncode, None, completed.stdout + completed.stderr
    report_folder = os.path.join(report_parent, new_folders[-1])
    with open(os.path.join(report_folder, 'console.txt'), 'w') as console:
        console.write(completed.stdout + completed.stderr)
    return completed.returncode, new_folders[-1], ''


def write_bundle(session_folder, plan, master_choice, fit=True, no_plots=False):
    """Copy the plan into session_folder (which must not exist), write the manifest, the master
    copy, the run log list, the fit and the README. Returns the lines to print."""
    raw_directory = os.path.join(session_folder, 'data', 'raw')
    os.makedirs(raw_directory)
    for source, destination in plan.copies:
        target = os.path.join(raw_directory, *destination.split('/'))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(source, target)
    shutil.copy2(master_choice.path, os.path.join(session_folder, 'data', MASTER_COPY_NAME))
    with open(os.path.join(session_folder, 'data', RUN_LOG_LIST_NAME), 'w') as run_log_list:
        run_log_list.write('\n'.join(plan.run_log_names) + '\n')
    _, file_count = write_manifest(session_folder)
    lines = [f'[bundle] {file_count} raw files copied into {raw_directory}; manifest written',
             f'[bundle] master calibration: {os.path.basename(master_choice.path)} '
             f'({master_choice.sha256[:12]}, '
             + ('as the run logs record)' if master_choice.matches_the_logs else
                'NOT confirmed by the run logs)')]
    if master_choice.note:
        lines.append(f'[bundle] note: {master_choice.note}')
    if plan.missing_frames:
        lines.append(f'[bundle] acquired but not found: {", ".join(plan.missing_frames)}')
    report_name = None
    if fit:
        status, report_name, failure_text = run_fit(session_folder, plan.run_log_names,
                                                    no_plots)
        lines.append(f'[bundle] fit: exit status {status}, report '
                     f'output/calibration_fit/{report_name}' if report_name else
                     f'[bundle] fit wrote no report (exit status {status}):\n{failure_text}')
    with open(os.path.join(session_folder, 'README.md'), 'w') as readme:
        readme.write(readme_skeleton(os.path.basename(session_folder), plan, master_choice,
                                     report_name))
    lines.append(f'[bundle] {session_folder}: write its README, then commit the README, '
                 'data/manifest.sha256, data/run_logs.txt, the master copy and output/ '
                 '(data/raw/ stays out of git)')
    return lines
