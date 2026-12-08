"""
Where the frames of a run file are saved, and how the run log says so.

`runfile` saves every frame it takes into one folder of its own, beside the run log it writes and
named like it, so a log and its frames are one unit (DAILY.md: keep a run's log with its frames):

    data/runfile_logs/stage1_edge_walk_20261204_112647.txt           the run log
    data/runfile_logs/stage1_edge_walk_20261204_112647/              its frames
        s1edge_t720_g1m020/s1edge_t720_g1m020_000000.npz

The log's header names the folder (`# data folder: <log name>`), so an analysis reads the frames
of exactly that run: a name taken again on a later run, or left in an old session's folder,
cannot be mixed in. Archive a run by copying the log and the folder of the same name together,
anywhere: the analysis looks for the folder beside the log, then in the data directory it is
given, so no setting is needed. The folder is made when the first frame is saved, so a run that
takes no frames leaves none. Logs written before this existed have no such line: the analysis
searches the whole data directory for them instead, leaving out the folders of runs (names that
end in a log's date and time, `_YYYYMMDD_HHMMSS`).

Each frame also carries its own identity, in its metadata under 'run' (FRAME_IDENTITY_KEY): the
run it belongs to, the bench session, its frame name and file index, and the instrument state the
log recorded before it (motor counts, TRIAX steps, slit). The file format is unchanged (the
metadata is the JSON text it always was, with one more key). The analysis checks each frame's
identity against the log that names it, so a frame moved, renamed or copied into the wrong run is
reported instead of read as that run's.

The log format, one line per command, `<time>\t<command>\t<repr(result)>`, is written by
RunLogWriter and read back by RunStateTracker; both live here so the writer and the readers
cannot drift apart.

Shared by the writer (`Interface.run_command_file`, and the typed-commands log of a bench
session) and the readers (filter_calibration).
"""

import ast
import json
import os
import re
import time
from dataclasses import dataclass, field

import numpy as np

DATA_FOLDER_HEADER_KEY = 'data folder:'
BENCH_SESSION_HEADER_KEY = 'bench session:'
FRAME_IDENTITY_KEY = 'run'
_RUN_NAME_ENDING = re.compile(r'_\d{8}_\d{6}$')     # what Interface._run_log_path appends


def run_folder_name(run_log_path):
    """The run's frame folder name: the log's file name without .txt."""
    return os.path.splitext(os.path.basename(run_log_path))[0]


def data_folder_header_line(run_log_path):
    """The run log header line (without its leading '# ') that names the run's frame folder."""
    return f'{DATA_FOLDER_HEADER_KEY} {run_folder_name(run_log_path)}'


def run_frames_directory(run_log_path):
    """The folder `runfile` saves this run's frames in: beside the log."""
    return os.path.join(os.path.dirname(os.path.abspath(run_log_path)),
                        run_folder_name(run_log_path))


def read_data_folder(run_log_path):
    """The folder name the run log's header gives, or None for a log without the line (written
    before run folders existed, or by hand). Only the leading '#' lines are read."""
    with open(run_log_path) as run_log:
        for line in run_log:
            if not line.startswith('#'):
                return None
            header_text = line[1:].strip()
            if header_text.startswith(DATA_FOLDER_HEADER_KEY):
                return header_text[len(DATA_FOLDER_HEADER_KEY):].strip() or None
    return None


def find_run_frames_directory(run_log_path, data_directory):
    """(directory, found) for a run log whose header names a data folder, or None if it names
    none. Looks beside the log first, then in the data directory (a session folder that keeps the
    logs and the run folders apart). When neither exists, directory is the first place looked,
    for the message that says where the frames were expected."""
    folder_name = read_data_folder(run_log_path)
    if folder_name is None:
        return None
    candidates = [os.path.join(os.path.dirname(os.path.abspath(run_log_path)), folder_name),
                  os.path.join(data_directory, folder_name)]
    for candidate in candidates:
        if os.path.isdir(candidate):
            return candidate, True
    return candidates[0], False


def is_inside_run_folder(path, search_directory):
    """Whether path, found under search_directory, is in a run's frame folder (a folder named
    like a run log, `..._YYYYMMDD_HHMMSS`): what a search of the whole data directory for a log
    without a data folder line must skip, those being other runs' frames."""
    relative_directory = os.path.relpath(os.path.dirname(path), search_directory)
    return any(_RUN_NAME_ENDING.search(part) for part in relative_directory.split(os.sep))


# ---------------------------------------------------------------------------- reading a log

def parse_number(text):
    """A logged result as a number, or None (a result that is not one)."""
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def parse_motor_counts(text):
    """A logged 'allmotors' result as {motor label: count}, or {} if it is not a dict."""
    try:
        counts = ast.literal_eval(text)
    except (ValueError, SyntaxError):
        return {}
    return counts if isinstance(counts, dict) else {}


@dataclass
class RunStateTracker:
    """The instrument state a run log records, command by command: the latest 'allmotors'
    (motor counts), 'rg' (TRIAX steps) and 'ren' (entrance slit, um) results, and the name the
    latest 'filename' set. update() takes each command and its result as the log holds it (the
    repr of the result). The analysis reads a log through it, and the writer through it stamps
    each frame with the same state, so the two agree by construction."""
    motor_counts: dict = field(default_factory=dict)
    triax_steps: int = None
    slit_width_um: float = None
    pending_name: str = None

    def update(self, command, result_text):
        if command == 'allmotors':
            self.motor_counts = parse_motor_counts(result_text)
        elif command == 'rg':
            steps = parse_number(result_text)
            self.triax_steps = int(steps) if steps is not None else self.triax_steps
        elif command == 'ren':
            self.slit_width_um = parse_number(result_text)
        elif command.startswith('filename '):
            self.pending_name = command.split(maxsplit=1)[1].strip()

    def state(self):
        """{'motor_counts', 'triax_steps', 'slit_width_um'} as recorded so far."""
        return {'motor_counts': dict(self.motor_counts), 'triax_steps': self.triax_steps,
                'slit_width_um': self.slit_width_um}


# ---------------------------------------------------------------------------- writing a log

def log_time_text():
    return time.strftime('%Y-%m-%dT%H:%M:%S')


class RunLogWriter:
    """Writes one run log as the commands run, and gives each frame saved meanwhile its identity.

    The header: the lines given (run file, software, calibration), then the data folder line and
    the bench session line (if any). Each record() writes `<time>\t<command>\t<repr(result)>`
    and flushes, so a stopped run keeps its record. The frames go in frames_directory, beside the
    log and named like it (made when the first frame is saved).

    `clock` gives the time text of each line (injected so tests can fix it)."""

    def __init__(self, log_path, header_lines=(), bench_session=None, clock=log_time_text):
        self.log_path = log_path
        self.bench_session = bench_session
        self.frames_directory = run_frames_directory(log_path)
        self.tracker = RunStateTracker()
        self.clock = clock
        self._file = open(log_path, 'w')
        for line in header_lines:
            self.note(line)
        self.note(data_folder_header_line(log_path))
        if bench_session:
            self.note(f'{BENCH_SESSION_HEADER_KEY} {bench_session}')

    @property
    def run_id(self):
        return run_folder_name(self.log_path)

    def note(self, text):
        """A '# ' line (header, a warning, how the run ended)."""
        self._file.write(f'# {text}\n')
        self._file.flush()

    def record(self, command, result):
        result_text = repr(result)
        self._file.write(f'{self.clock()}\t{command}\t{result_text}\n')
        self._file.flush()
        self.tracker.update(command, result_text)

    def identity_for_frame(self, frame_name, file_index):
        """The 'run' metadata of a frame saved now (before the command that saves it is
        recorded, so the state is the one the log holds before that frame)."""
        return frame_identity(self.run_id, self.bench_session, frame_name, file_index,
                              self.tracker.state())

    def close(self):
        if not self._file.closed:
            self._file.close()

    def __enter__(self):
        return self

    def __exit__(self, *exception_info):
        self.close()


# ---------------------------------------------------------------------------- frame identity

def frame_identity(run_id, bench_session, frame_name, file_index, state_in_log):
    """What a frame says about itself (its metadata['run'])."""
    return {'run_id': run_id, 'run_log': f'{run_id}.txt', 'bench_session': bench_session,
            'frame_name': frame_name, 'file_index': int(file_index),
            'state_in_log': state_in_log}


def read_frame_identity(frame_path):
    """A saved frame's identity (metadata['run']), or None for a frame without one (saved
    outside a run, or before frames carried it). Reads the metadata only, not the image."""
    with np.load(frame_path, allow_pickle=False) as stored:
        if 'metadata' not in stored.files:
            return None
        metadata = json.loads(str(stored['metadata']))
    identity = metadata.get(FRAME_IDENTITY_KEY) if isinstance(metadata, dict) else None
    return identity if isinstance(identity, dict) else None


def identity_disagreements(identity, run_log_path, frame_name, file_index, state_in_log):
    """How a frame's identity disagrees with the log that names it ([] if it agrees): another
    run, another frame name, another file index, or another instrument state."""
    expected = frame_identity(run_folder_name(run_log_path), identity.get('bench_session'),
                              frame_name, file_index, state_in_log)
    disagreements = []
    for key, label in (('run_id', 'run'), ('frame_name', 'frame name'),
                       ('file_index', 'file index')):
        if identity.get(key) != expected[key]:
            disagreements.append(f'{label} {identity.get(key)!r}, the log says {expected[key]!r}')
    recorded_state = identity.get('state_in_log') or {}
    for key in ('motor_counts', 'triax_steps', 'slit_width_um'):
        if recorded_state.get(key) != state_in_log.get(key):
            disagreements.append(f'{key} {recorded_state.get(key)!r}, the log says '
                                 f'{state_in_log.get(key)!r}')
    return disagreements
