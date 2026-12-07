"""
The report of a g4 slit scan session (stage 2): where g4 points best at each centre, against
the calibration in use.

Each analysis writes a folder, data/filter_calibration_reports/stage2_g4_<time>/, holding
- report.txt: the checks, the offsets and their trend, every scan (window, residual dispersion,
  band rows per g4 step) and every frame's light;
- results.json: the same numbers;
- g4_slit_scan.png: the light against g4 at each centre with its window, and the offsets against
  wavelength;
and the same provenance as the edge report (report.provenance).
"""

import json
import os

import numpy as np
from matplotlib.figure import Figure

from wavelength_calibration.calibration_checks import format_check_report

from .pinhole_scan import window_model
from .report import _optional, _plain


def scan_rows(session_analysis):
    rows = []
    for scan in session_analysis.scans:
        fit = scan.total_fit
        rows.append({
            'centre_nm': scan.centre_nm, 'frames': len(scan.records),
            'g3_counts': scan.g3_counts, 'reference_wavelength_nm': scan.reference_wavelength_nm,
            'centre_count': scan.centre_count, 'centre_uncertainty': scan.centre_uncertainty,
            'master_count': scan.master_count, 'offset_steps': scan.offset_steps,
            'window_width_steps': fit.width_steps if fit else None,
            'window_sigma_steps': fit.sigma_steps if fit else None,
            'window_residual_fraction': fit.residual_fraction if fit else None,
            'mismatch_steps_per_nm': scan.mismatch_steps_per_nm,
            'rows_per_g4_step': scan.rows_per_g4_step,
            'triax_steps': scan.triax_steps, 'slit_width_um': scan.slit_width_um,
        })
    return rows


def frame_rows(session_analysis):
    rows = []
    for scan in session_analysis.scans:
        light = scan.light.total_light if scan.light is not None else [None] * len(scan.records)
        for record, frame_light in zip(scan.records, light):
            rows.append({'name': record.name, 'g3_count': record.edge_count,
                         'g4_count': record.follower_count, 'frame_path': record.frame_path,
                         'light': None if frame_light is None else float(frame_light)})
    return rows


def results_dictionary(session_analysis, check_results, provenance_record):
    return {
        'format': 'stage2_g4_slit_scan/1',
        'provenance': provenance_record,
        'gate_checks': [_plain(result) for result in check_results],
        'mean_offset_steps': session_analysis.mean_offset_steps,
        'offset_trend_steps_per_100nm': session_analysis.offset_trend_steps_per_100nm,
        'master_entries_in_use': _plain(session_analysis.master),
        'scans': scan_rows(session_analysis),
        'frames': frame_rows(session_analysis),
    }


def report_lines(session_analysis, check_results, provenance_record):
    software = provenance_record['software']
    lines = ['Stage 2 g4 slit scan, filter_calibration (a measurement: nothing to apply)',
             f"analysed {provenance_record['analysed_at']}, software {software['commit']} "
             f"({software['branch']}, uncommitted changes: {software['uncommitted_changes']})",
             f"command: {provenance_record['command_line']}",
             f"run logs: {', '.join(provenance_record['run_logs'])}", '']
    lines += format_check_report(check_results) + ['']
    lines += [f'mean g4 offset from the calibration in use: '
              f'{_optional(session_analysis.mean_offset_steps, "+.2f")} steps; trend '
              f'{_optional(session_analysis.offset_trend_steps_per_100nm, "+.2f")} steps per '
              '100 nm', '',
              'centre  frames  g3     wavelength  g4 best          g4 in use  offset   '
              'window w/sigma  disp. steps/nm  rows/g4 step  slit um']
    for row in scan_rows(session_analysis):
        best = (f"{row['centre_count']:.2f} +/- {row['centre_uncertainty']:.2f}"
                if row['centre_count'] is not None else '-')
        window = (f"{row['window_width_steps']:.1f}/{row['window_sigma_steps']:.1f}"
                  if row['window_width_steps'] is not None else '-')
        lines.append(
            f"{row['centre_nm']:6d}  {row['frames']:6d}  {row['g3_counts']!s:6s} "
            f"{_optional(row['reference_wavelength_nm'], '.2f'):>10s}  {best:>15s}  "
            f"{_optional(row['master_count'], '.2f'):>9s}  "
            f"{_optional(row['offset_steps'], '+.2f'):>6s}  {window:>14s}  "
            f"{_optional(row['mismatch_steps_per_nm'], '+.4f'):>14s}  "
            f"{_optional(row['rows_per_g4_step'], '+.3f'):>12s}  "
            f"{_optional(row['slit_width_um'], '.0f'):>7s}")
    lines += ['', 'frames: name, g3, g4, light']
    for row in frame_rows(session_analysis):
        lines.append(f"  {row['name']:28s} {_optional(row['g3_count'], 'd'):>5s} "
                     f"{_optional(row['g4_count'], 'd'):>5s} {_optional(row['light'], '.4g'):>10s}")
    return lines


def write_g4_report(directory, session_analysis, check_results, provenance_record):
    text = '\n'.join(report_lines(session_analysis, check_results, provenance_record)) + '\n'
    with open(os.path.join(directory, 'report.txt'), 'w') as report_file:
        report_file.write(text)
    with open(os.path.join(directory, 'results.json'), 'w') as results_file:
        json.dump(results_dictionary(session_analysis, check_results, provenance_record),
                  results_file, indent=1)
    return text


def plot_g4_slit_scan(session_analysis, path):
    """Light against g4 at each centre with its window, and the offsets against wavelength."""
    scans = [scan for scan in session_analysis.scans if scan.light is not None]
    if not scans:
        return False
    figure = Figure(figsize=(12, 4.5))
    light_axes, offset_axes = figure.subplots(1, 2)
    for scan in scans:
        counts, light = scan.light.g2_counts, scan.light.total_light
        line, = light_axes.plot(counts, light / max(light.max(), 1e-9), 'o', markersize=4,
                                label=f'{scan.centre_nm} nm')
        if scan.total_fit is not None:
            dense = np.linspace(counts.min(), counts.max(), 200)
            light_axes.plot(dense, window_model(dense, *scan.total_fit.parameters)
                            / max(light.max(), 1e-9), color=line.get_color(), linewidth=1.0)
        if scan.master_count is not None:
            light_axes.axvline(scan.master_count, color=line.get_color(), linestyle=':',
                               linewidth=0.8)
    light_axes.set_xlabel('g4 count (dotted: where the calibration in use puts it)')
    light_axes.set_ylabel('light through the narrowed TRIAX slit (of its peak)')
    light_axes.set_title('(a) g4 alone across the slit', fontsize=10)
    light_axes.legend(frameon=False, fontsize=8)
    with_offsets = [scan for scan in scans if scan.offset_steps is not None]
    if with_offsets:
        offset_axes.errorbar([scan.reference_wavelength_nm for scan in with_offsets],
                             [scan.offset_steps for scan in with_offsets],
                             yerr=[scan.centre_uncertainty or 0 for scan in with_offsets],
                             fmt='o-')
    offset_axes.axhline(0, color='black', linewidth=0.8)
    offset_axes.set_xlabel('wavelength (nm)')
    offset_axes.set_ylabel('best g4 minus g4 in use (steps)')
    offset_axes.set_title('(b) flat: g4 follows g3; a slope: their calibrations differ',
                          fontsize=10)
    for axes in (light_axes, offset_axes):
        axes.grid(color='#e5e5e5', linewidth=0.6)
    figure.tight_layout()
    figure.savefig(path, dpi=80)
    return True
