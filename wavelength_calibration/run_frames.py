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

Shared by the writer (`Interface.run_command_file`) and the readers (filter_calibration).
"""

import os
import re

DATA_FOLDER_HEADER_KEY = 'data folder:'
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
