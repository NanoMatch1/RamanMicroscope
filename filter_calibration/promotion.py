"""
Write a session's proposed entries into the master calibration: only when asked, and only if no
gate check fails.

- An edge session (apply_proposed_calibration) writes its stage's edge-motor entry (stage 1:
  manual_g1, g1_to_wl and wl_to_g1) and follower entry (manual_g2, wl_to_g2 and g2_to_wl), the
  follower moved with the edge motor at the master's pairing; stage 2 likewise writes manual_g3
  and manual_g4.
- A g2 pinhole session (apply_g2_proposal) writes manual_g2 only: wl_to_g2 and g2_to_wl from
  the measured pairing line (or, with --offset-only, shifted by the measured offset).

As with the wavelength axis calibration, promotion is a separate, explicit step: the analysis
writes a report, and a person decides. The master file is backed up first
(wavelength_calibration.promotion.back_up_master).

The master file's loader reads every entry of a group as a calibration, so the record of what
was applied, when and from which report cannot live there. It goes in a history file beside it
(one per stage, StageDescription.history_file_name: calibration/stage1_edge_calibration_history.json
for stage 1 and its g2 pinhole offsets, stage2_... for stage 2): a list, appended to
on every apply, holding what kind of session it was, the report folder, the software commit,
and the old and new entries. The report folder is stored relative to the repository root: the
history is committed with the master file, the repository is public, and an absolute path names
the home directory of whoever applied it (tools/repo_guard.py rejects it).
"""

import datetime
import json
import os

from wavelength_calibration.promotion import back_up_master
from wavelength_calibration.provenance import software_version

from .report import REPOSITORY_ROOT
from .stages import STAGE_1


def apply_proposed_calibration(proposed, master_path, backup_directory, report_directory,
                               stage=STAGE_1):
    """Back up the master file, write the stage's proposed entries, append to the stage's
    history beside it. Returns {'master_path', 'backup_path', 'history_path', 'applied_at'}."""
    history_path = _history_path(master_path, stage)
    edge, follower = stage.edge_motor, stage.follower_motor
    edge_entry, follower_entry = stage.edge_entry, stage.follower_entry
    with open(master_path) as master_file:
        master = json.load(master_file)
    previous = {edge_entry: dict(master[edge_entry]),
                follower_entry: dict(master[follower_entry])}
    backup_path = back_up_master(master_path, backup_directory)
    master[edge_entry][f'{edge}_to_wl'] = list(proposed.edge_to_wl)
    master[edge_entry][f'wl_to_{edge}'] = list(proposed.wl_to_edge)
    master[follower_entry][f'wl_to_{follower}'] = list(proposed.wl_to_follower)
    master[follower_entry][f'{follower}_to_wl'] = list(proposed.follower_to_wl)
    with open(master_path, 'w') as master_file:
        json.dump(master, master_file, indent=4)

    applied_at = _append_history(history_path, {
        'kind': f'{stage.name} edge ({edge}, {follower} following)',
        'report_directory': repository_relative_path(report_directory),
        'valid_wavelength_range_nm': list(proposed.wavelength_range_nm),
        'previous': previous,
        'applied': {edge_entry: master[edge_entry], follower_entry: master[follower_entry]},
    })
    return {'master_path': master_path, 'backup_path': backup_path,
            'history_path': history_path, 'applied_at': applied_at}


def apply_g2_proposal(proposed, master_path, backup_directory, report_directory):
    """Back up the master file, write the proposed manual_g2 entries (a pairing line or a
    constant offset, g2_analysis.py), append to the history.
    Returns {'master_path', 'backup_path', 'history_path', 'applied_at'}."""
    history_path = _history_path(master_path)
    with open(master_path) as master_file:
        master = json.load(master_file)
    previous = {'manual_g2': dict(master['manual_g2'])}
    backup_path = back_up_master(master_path, backup_directory)
    master['manual_g2']['wl_to_g2'] = list(proposed.wl_to_g2)
    master['manual_g2']['g2_to_wl'] = list(proposed.g2_to_wl)
    with open(master_path, 'w') as master_file:
        json.dump(master, master_file, indent=4)
    applied_at = _append_history(history_path, {
        'kind': f'g2 pinhole ({proposed.pinhole})',
        'report_directory': repository_relative_path(report_directory),
        'method': proposed.method,
        **({'g2_offset_steps': proposed.offset_steps} if proposed.method == 'offset' else
           {'pairing': {'slope': proposed.slope, 'intercept': proposed.intercept,
                        'residuals_steps': list(proposed.residuals_steps)}}),
        'g2_change_at_centres_steps': list(proposed.changes_at_centres_steps),
        'centres_nm': list(proposed.centres_nm),
        'previous': previous,
        'applied': {'manual_g2': master['manual_g2']},
    })
    return {'master_path': master_path, 'backup_path': backup_path,
            'history_path': history_path, 'applied_at': applied_at}


def repository_relative_path(path):
    """The path relative to the repository root, as committed files must hold it; unchanged if
    it cannot be made relative (another drive on Windows)."""
    try:
        return os.path.relpath(os.path.abspath(path), REPOSITORY_ROOT)
    except ValueError:
        return path


def _history_path(master_path, stage=STAGE_1):
    return os.path.join(os.path.dirname(os.path.abspath(master_path)), stage.history_file_name)


def _append_history(history_path, entry):
    """Append one entry (with the time and software added) to the history; returns the time."""
    applied_at = datetime.datetime.now().isoformat(timespec='seconds')
    history = []
    if os.path.exists(history_path):
        with open(history_path) as history_file:
            history = json.load(history_file)
    history.append({'applied_at': applied_at, 'software': software_version(REPOSITORY_ROOT),
                    **entry})
    with open(history_path, 'w') as history_file:
        json.dump(history, history_file, indent=2)
    return applied_at
