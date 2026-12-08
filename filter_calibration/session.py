"""
A stage 1 edge session read back from disk: which frame was taken where.

A saved frame records neither the grating counts nor the TRIAX steps, so they come from the run
logs that `runfile` writes (data/runfile_logs/): each line is 'time<TAB>command<TAB>result', and
the analysis reads
- 'allmotors' (a dict of motor counts) before each frame,
- 'rg' (the TRIAX's steps) and 'ren' (the entrance slit width in um), the latest before it,
- 'filename <name>' then 'acquire': one frame of that name.
The frame's kind and nominal position come from its name (frame_names.py).

Where a log's frames are:
- a log whose header names a data folder (`# data folder: <log name>`, written by `runfile`,
  wavelength_calibration/run_frames.py) has them in that folder only, found beside the log or in
  the data directory. Nothing else is searched, so no other run's frame of the same name can be
  taken. A named folder that cannot be found is reported (FramesFound.missing_run_folders) and
  its frames count as missing.
- a log without that line (an older session) has them under the whole data directory by name,
  wherever they sit (data/<name>/<name>_000000.npz, or grouped further in a copied session), the
  folders of runs excepted.
Each acquire of a name takes the next index, so the k-th acquire of a name in a folder, across the
logs read (in time order), is <name>_00000k. If a folder holds more indices than these logs
acquired, older frames of the same name are present: the newest indices are taken and
FramesFound says so.

Frames that carry their identity (metadata['run'], run_frames.py) are checked against the log
that names them: run, frame name, file index and the instrument state the log records before
them. Any disagreement is listed in FramesFound.identity_disagreements (the gate check
`frames match their run logs` reports it); frames without an identity (older ones) are counted,
not judged.
"""

import glob
import json
import os
from dataclasses import dataclass, field

import numpy as np

from wavelength_calibration.run_frames import (RunStateTracker, find_run_frames_directory,
                                               identity_disagreements, is_inside_run_folder,
                                               read_frame_identity)

from .frame_names import parse_frame_name
from .stages import STAGES


@dataclass(frozen=True)
class FrameRecord:
    """One acquired frame: its name's meaning, the instrument state the log gives, its file."""
    frame_name: object              # FrameName
    index: int                      # n-th acquire of this name in the logs (the file's index)
    motor_counts: dict              # 'allmotors' before the frame ({} if none)
    triax_steps: int                # latest 'rg' before the frame (None if none)
    slit_width_um: float            # latest 'ren' before the frame (None if none)
    acquired_at: str                # time of the 'acquire' line
    run_log_path: str
    frame_path: str = None          # None if the file was not found

    @property
    def name(self):
        return self.frame_name.name

    @property
    def file_key(self):
        """The frame file's name without .npz (unique even when a name was acquired twice), or
        None if the file was not found. How a manual choice names its frame."""
        return os.path.basename(self.frame_path)[:-len('.npz')] if self.frame_path else None

    @property
    def stage(self):
        """The filter stage the frame belongs to (stages.py)."""
        return STAGES[self.frame_name.stage]

    @property
    def edge_count(self):
        """The stage's edge motor count before the frame (g1 or g3)."""
        return self.motor_counts.get(self.stage.edge_motor)

    @property
    def follower_count(self):
        """The stage's follower motor count before the frame (g2 or g4)."""
        return self.motor_counts.get(self.stage.follower_motor)


@dataclass
class FramesFound:
    """What reading the logs found: the frames, and anything that did not line up."""
    records: list = field(default_factory=list)
    missing_frames: list = field(default_factory=list)      # acquired, but no file
    older_frames_present: list = field(default_factory=list)  # names with extra indices on disk
    unrecognised_names: list = field(default_factory=list)  # acquired, but not a stage 1 name
    missing_run_folders: list = field(default_factory=list)  # named by a log, but not found
    run_log_paths: list = field(default_factory=list)
    frames_with_identity: int = 0                           # frames whose metadata says whose
    identity_disagreements: list = field(default_factory=list)  # [(frame file, [what differs])]


def read_run_log(path):
    """[(time, command, result text)] for every command line of a run log."""
    entries = []
    with open(path) as run_log:
        for line in run_log:
            if line.startswith('#') or not line.strip():
                continue
            fields = line.rstrip('\n').split('\t')
            if len(fields) >= 2:
                entries.append((fields[0], fields[1], fields[2] if len(fields) > 2 else ''))
    return entries


def _frame_files_by_name(search_directory, skip_run_folders=False):
    """{frame name: sorted list of its .npz paths} for every frame under the directory.
    skip_run_folders: leave out the frames in a run's own folder (run_frames.py)."""
    files = {}
    for path in glob.glob(os.path.join(search_directory, '**', '*.npz'), recursive=True):
        if skip_run_folders and is_inside_run_folder(path, search_directory):
            continue
        stem = os.path.basename(path)[:-4]
        name, separator, index_text = stem.rpartition('_')
        if separator and index_text.isdigit():
            files.setdefault(name, []).append(path)
    return {name: sorted(paths) for name, paths in files.items()}


def _frame_search_directory(run_log_path, data_directory, found):
    """(directory its frames are searched in, whether the folders of runs are skipped there) for
    a run log: the run folder its header names, else the whole data directory."""
    located = find_run_frames_directory(run_log_path, data_directory)
    if located is None:
        return data_directory, True
    directory, exists = located
    if not exists and directory not in found.missing_run_folders:
        found.missing_run_folders.append(directory)
    return directory, False


def read_session(run_log_paths, data_directory, identity_reader=read_frame_identity):
    """FramesFound for these run logs (any order: they are read in time order).
    identity_reader(frame path) -> the frame's identity dict or None (injected for tests)."""
    found = FramesFound(run_log_paths=list(run_log_paths))
    acquisitions = []
    for path in run_log_paths:
        search_directory, skips_run_folders = _frame_search_directory(path, data_directory, found)
        tracker = RunStateTracker()
        for time, command, result in read_run_log(path):
            if command == 'acquire' and tracker.pending_name is not None:
                acquisitions.append((time, tracker.pending_name, dict(tracker.motor_counts),
                                     tracker.triax_steps, tracker.slit_width_um, path,
                                     search_directory, skips_run_folders))
            else:
                tracker.update(command, result)
    acquisitions.sort(key=lambda acquisition: acquisition[0])

    files_by_directory = {}
    for acquisition in acquisitions:
        search_directory, skips_run_folders = acquisition[6], acquisition[7]
        if search_directory in files_by_directory:
            continue
        files_by_directory[search_directory] = \
            _frame_files_by_name(search_directory, skips_run_folders) \
            if os.path.isdir(search_directory) else {}
    acquires_per_name = {}
    for acquisition in acquisitions:
        key = (acquisition[6], acquisition[1])
        acquires_per_name[key] = acquires_per_name.get(key, 0) + 1
    for (search_directory, name), count in acquires_per_name.items():
        has_older_frames = len(files_by_directory[search_directory].get(name, [])) > count
        if has_older_frames and name not in found.older_frames_present:
            found.older_frames_present.append(name)

    seen_per_name = {}
    for (time, name, motor_counts, triax_steps, slit_width_um, path, search_directory,
         _skips_run_folders) in acquisitions:
        frame_name = parse_frame_name(name)
        if frame_name is None:
            found.unrecognised_names.append(name)
            continue
        key = (search_directory, name)
        occurrence = seen_per_name.get(key, 0)
        seen_per_name[key] = occurrence + 1
        name_files = files_by_directory[search_directory].get(name, [])
        first_index = max(len(name_files) - acquires_per_name[key], 0)
        file_position = first_index + occurrence
        frame_path = name_files[file_position] if file_position < len(name_files) else None
        if frame_path is None:
            found.missing_frames.append(name)
        found.records.append(FrameRecord(
            frame_name=frame_name, index=file_position, motor_counts=motor_counts,
            triax_steps=triax_steps, slit_width_um=slit_width_um, acquired_at=time,
            run_log_path=path, frame_path=frame_path))
    _check_frame_identities(found, identity_reader)
    return found


def _check_frame_identities(found, identity_reader):
    """Compare each found frame's identity with its log (see the module docstring)."""
    for record in found.records:
        if record.frame_path is None:
            continue
        identity = identity_reader(record.frame_path)
        if identity is None:
            continue
        found.frames_with_identity += 1
        state_in_log = {'motor_counts': record.motor_counts, 'triax_steps': record.triax_steps,
                        'slit_width_um': record.slit_width_um}
        disagreements = identity_disagreements(identity, record.run_log_path, record.name,
                                               record.index, state_in_log)
        if disagreements:
            found.identity_disagreements.append((record.file_key, disagreements))


@dataclass
class Frame:
    """A loaded frame."""
    image: np.ndarray               # (rows, columns), counts
    wavelength_nm: np.ndarray       # per column, the axis saved with the frame
    metadata: dict
    path: str = None                # the file it was loaded from


def load_frame(path):
    with np.load(path, allow_pickle=False) as stored:
        metadata = json.loads(str(stored['metadata'])) if 'metadata' in stored.files else {}
        return Frame(image=stored['image'].astype(float),
                     wavelength_nm=np.asarray(stored['wavelength'], dtype=float),
                     metadata=metadata, path=path)
