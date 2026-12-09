"""
Closing a bench session (`session end`): what makes its folder self-contained evidence.

- data/manifest.sha256: the SHA-256 of every file under data/raw/ (sha256sum format, paths
  relative to data/raw with '/' separators, sorted), which the notebook's scripts check on every
  run and which shows a synced copy arrived whole;
- data/master_calibrations/<first 12 of SHA-256>.json: each master calibration the run logs'
  headers record, found among the candidates (the master and its backups), also when it differs
  only in line endings (a Windows checkout);
- data/line_walks/ (wavelength-axis walks, written there by speccal) is left as it is: small
  enough to commit, so it is not in the manifest;
- README.md: a skeleton in the notebook's order, listing the runs; written only if there is none,
  so closing again (after more runs) never overwrites what was written.

Closing again rewrites the manifest and adds any new master: a session can be resumed and closed
as often as needed. Nothing is committed.
"""

import glob
import hashlib
import os
import re
import shutil

from .folders import TYPED_COMMANDS_LOG_PREFIX, run_kind_of, run_time_of

MANIFEST_NAME = 'manifest.sha256'
MASTERS_FOLDER_NAME = 'master_calibrations'
MASTER_HEADER_PATTERN = re.compile(r'^#\s*master calibration:.*\(SHA-256 ([0-9a-f]{64})\)')


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as opened:
        for block in iter(lambda: opened.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def _files_under(directory):
    for root, _, file_names in os.walk(directory):
        for file_name in sorted(file_names):
            yield os.path.join(root, file_name)


def write_manifest(session_path):
    """data/manifest.sha256 for data/raw as it is now. Returns (manifest path, file count)."""
    raw_directory = os.path.join(session_path, 'data', 'raw')
    lines = []
    for path in sorted(_files_under(raw_directory)):
        relative = os.path.relpath(path, raw_directory).replace(os.sep, '/')
        lines.append(f'{file_sha256(path)}  {relative}')
    manifest_path = os.path.join(session_path, 'data', MANIFEST_NAME)
    with open(manifest_path, 'w') as manifest:
        manifest.write('\n'.join(sorted(lines, key=lambda line: line.split('  ', 1)[1])) + '\n')
    return manifest_path, len(lines)


# ---------------------------------------------------------------------------- master calibrations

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


def find_file_with_sha256(sha256, candidate_paths):
    """(path, same bytes) of the first candidate with that SHA-256, else of the first that has
    it once its line endings are changed (same bytes False), else None."""
    existing = [path for path in candidate_paths if os.path.isfile(path)]
    for path in existing:
        if file_sha256(path) == sha256:
            return path, True
    for path in existing:
        if sha256 in line_ending_variants_sha256(path):
            return path, False
    return None


def master_candidates(repository_root):
    """The master calibration and its backups, newest backup last."""
    calibration_directory = os.path.join(repository_root, 'calibration')
    return [os.path.join(calibration_directory, 'master_calibration_microsteps_32.json')] + \
        sorted(glob.glob(os.path.join(calibration_directory, 'backup', '*.json')))


def copy_recorded_masters(run_log_paths, data_directory, candidate_paths):
    """Copy each master calibration the logs record into data/master_calibrations/. Returns
    ({SHA-256: copied file name or None if not found}, lines to print)."""
    recorded = sorted({sha for sha in map(recorded_master_sha256, run_log_paths) if sha})
    destination = os.path.join(data_directory, MASTERS_FOLDER_NAME)
    copied, lines = {}, []
    for sha in recorded:
        found = find_file_with_sha256(sha, candidate_paths)
        if found is None:
            copied[sha] = None
            lines.append(f'[session] master calibration {sha[:12]}: not found in calibration/ '
                         'or its backups, not copied')
            continue
        path, same_bytes = found
        os.makedirs(destination, exist_ok=True)
        file_name = f'{sha[:12]}.json'
        shutil.copy2(path, os.path.join(destination, file_name))
        copied[sha] = file_name
        lines.append(f'[session] master calibration {sha[:12]}: {os.path.basename(path)}'
                     + ('' if same_bytes else ' (same content, other line endings)'))
    return copied, lines


# ---------------------------------------------------------------------------- README

def _frame_count(run_log_path):
    folder = os.path.splitext(run_log_path)[0]
    return sum(1 for path in _files_under(folder) if path.endswith('.npz')) \
        if os.path.isdir(folder) else 0


def readme_skeleton(session_name, run_log_paths, masters, line_walk_names=()):
    """The session README to be completed, in the notebook's order."""
    lines = [f'# {session_name}', '',
             '## What happened on the bench', '',
             '_Set-up, and what changed since the last session (the `bench:` lines of '
             '`logs/`)._', '',
             '## The question', '',
             '_What this session was taken to answer._', '',
             '## Data', '',
             'Taken as a bench session (`session start` in the application): every run log and '
             'its frames in `data/raw/` (git-ignored), checked against `data/manifest.sha256`.',
             '', '| run log | started | frames |', '|---|---|---|']
    for path in run_log_paths:
        name = os.path.basename(path)
        started = run_time_of(name)
        label = f'`{name}`' + (' (typed commands)'
                               if run_kind_of(name).startswith(TYPED_COMMANDS_LOG_PREFIX) else '')
        lines.append(f'| {label} | {started[9:11]}:{started[11:13]}:{started[13:15]} '
                     f'| {_frame_count(path)} |')
    lines += ['', 'Master calibrations the runs used (`data/master_calibrations/`): '
              + (', '.join(f'`{file_name}`' if file_name else f'{sha[:12]} (not found)'
                           for sha, file_name in masters.items()) or 'none recorded') + '.']
    if line_walk_names:
        lines += ['', 'Wavelength-axis line walks (`data/line_walks/`, committed): '
                  + ', '.join(f'`{name}`' for name in line_walk_names) + '.']
    lines += ['', '## How to run', '',
              'Each analysis is in `output/`, one folder per run of it, with the command that '
              're-runs it. A new one, from the RamanMicroscope checkout:', '', '```',
              f'python -m filter_calibration fit --session {session_name}',
              f'python -m filter_calibration fit --session {session_name} --runs <run times>',
              f'python -m wavelength_calibration fit --session {session_name}',
              '```', '',
              '## Conclusions', '', '_Each with its figure or table and the RAM-F# it feeds._',
              '', '## Next on the bench', '', '_What the next session should do._', '']
    return '\n'.join(lines)


def close_session(folder, candidate_master_paths):
    """Write the manifest, the masters and (if absent) the README of a BenchSessionFolder.
    Returns the lines to print."""
    os.makedirs(folder.raw_directory, exist_ok=True)
    run_log_paths = folder.run_log_paths()
    masters, lines = copy_recorded_masters(run_log_paths, folder.data_directory,
                                           candidate_master_paths)
    _, file_count = write_manifest(folder.path)
    lines.insert(0, f'[session] {folder.name}: {len(run_log_paths)} run logs, {file_count} raw '
                    'files in the manifest')
    line_walk_names = sorted(name for name in os.listdir(folder.line_walk_directory)
                             if name.endswith('.json')) \
        if os.path.isdir(folder.line_walk_directory) else []
    if line_walk_names:
        lines.append(f'[session] {len(line_walk_names)} line walks in data/line_walks/ '
                     '(committed with the session)')
    readme_path = os.path.join(folder.path, 'README.md')
    if os.path.exists(readme_path):
        lines.append('[session] README.md kept as it is (it exists)')
    else:
        with open(readme_path, 'w') as readme:
            readme.write(readme_skeleton(folder.name, run_log_paths, masters,
                                         line_walk_names))
        lines.append('[session] README.md skeleton written: complete it, then commit the '
                     'README, data/manifest.sha256, data/master_calibrations/, '
                     'data/line_walks/ and output/ (data/raw/ stays out of git)')
    return lines
