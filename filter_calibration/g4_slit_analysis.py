"""
The g4 slit scan of stage 2 (`python -m filter_calibration fit-g4`): where g4 points the light
best into the TRIAX at each wavelength, against where the calibration in use puts it, and whether
g4 follows g3.

What is measured. At each centre 'sm' puts g3 and g4 where the calibration in use says; then g4
alone is stepped across, with the TRIAX entrance slit narrowed so it acts as the aperture
(run_files.g4_slit_scan_lines). The light through the slit against the g4 count is a window, and
its centre is g4's best pointing. The band is found and summed, and the window fitted, exactly as
for the g2 pinhole scan (pinhole_scan.py): per block of columns, which gives the centre against
wavelength within a frame, and the centre at the scan's own wavelength.

What it tells:
- offset_steps at each centre: the measured centre minus the master's wl_to_g4 there. The same
  offset at every centre means g4's calibration is right but shifted.
- offset_trend_steps_per_100nm: how the offset changes across the centres. A trend means
  manual_g4 does not follow manual_g3 across the range (in the calibration in use their slopes
  differ by 3 %; it is not recorded whether on purpose).
- mismatch_steps_per_nm within a frame: the best g4 pointing changes with wavelength across the
  passed light, the residual dispersion g4 does not undo. Expected to be small.

Stage 2 has no periscope, so g4's pointing is not expected to move the band along the slit; the
band's track is fitted anyway and its rows per g4 step reported, which should be about zero.

Nothing is applied: the scan is a measurement for now (no `--apply`). The checks below flag a
scan that cannot be trusted.

Pure apart from loading frames through `frame_loader`.
"""

from dataclasses import dataclass, field

import numpy as np

from wavelength_calibration.calibration_checks import PASS, WARN, CheckResult

from .calibration_checks import (check_frame_identities, check_frames_on_disk,
                                 run_registered_checks)
from .frame_names import G4_SLIT_SCAN
from .pinhole_scan import (PinholeScanSettings, centre_at_wavelength, fit_window, scan_light,
                           track_band)
from .session import load_frame
from .stages import STAGE_2


@dataclass(frozen=True)
class G4SlitAnalysisSettings:
    scan: PinholeScanSettings = PinholeScanSettings()


@dataclass
class G4SlitScan:
    """One centre wavelength: the scan and what it gives."""
    centre_nm: int
    records: list                           # session.FrameRecord, in g4 order
    g3_counts: list = field(default_factory=list)
    reference_wavelength_nm: float = None   # g3_to_wl(logged g3 count): the edge, per the
                                            # calibration in use
    master_count: float = None              # wl_to_g4(reference wavelength), in use
    band_track: object = None               # pinhole_scan.BandTrack
    light: object = None                    # pinhole_scan.ScanLight
    total_fit: object = None                # pinhole_scan.WindowFit, all lit columns
    block_fits: list = field(default_factory=list)
    centre_count: float = None              # g4 at its best pointing, at the reference wavelength
    centre_uncertainty: float = None
    mismatch_steps_per_nm: float = None     # slope of the block centres against wavelength
    triax_steps: int = None
    slit_width_um: float = None

    @property
    def offset_steps(self):
        if self.centre_count is None or self.master_count is None:
            return None
        return self.centre_count - self.master_count

    @property
    def rows_per_g4_step(self):
        return self.band_track.row_at_middle[0] if self.band_track is not None else None


@dataclass
class G4SlitSessionAnalysis:
    settings: G4SlitAnalysisSettings
    frames_found: object                    # session.FramesFound
    scans: list = field(default_factory=list)       # G4SlitScan
    master: dict = field(default_factory=dict)      # the master's manual_g3 and manual_g4
    mean_offset_steps: float = None
    offset_trend_steps_per_100nm: float = None      # straight line through the centres' offsets

    @property
    def stage(self):
        return STAGE_2


def group_scans(frames_found):
    """G4SlitScan per centre, records sorted by g4 count."""
    groups = {}
    for record in frames_found.records:
        if record.frame_name.kind != G4_SLIT_SCAN or record.frame_path is None or \
                record.follower_count is None:
            continue
        groups.setdefault(record.frame_name.centre_nm, []).append(record)
    return [G4SlitScan(centre_nm=centre,
                       records=sorted(records, key=lambda record: record.follower_count))
            for centre, records in sorted(groups.items())]


def analyse_scan(scan, master, settings, frame_loader):
    """Fill one G4SlitScan in place."""
    frames = [frame_loader(record.frame_path) for record in scan.records]
    images = [frame.image for frame in frames]
    g4_counts = [record.follower_count for record in scan.records]
    scan.g3_counts = sorted({record.edge_count for record in scan.records
                             if record.edge_count is not None})
    scan.triax_steps = scan.records[0].triax_steps
    scan.slit_width_um = scan.records[0].slit_width_um
    scan.reference_wavelength_nm = float(scan.centre_nm)
    if 'manual_g3' in master and len(scan.g3_counts) == 1:
        scan.reference_wavelength_nm = float(np.polyval(master['manual_g3']['g3_to_wl'],
                                                        scan.g3_counts[0]))
    if 'manual_g4' in master:
        scan.master_count = float(np.polyval(master['manual_g4']['wl_to_g4'],
                                             scan.reference_wavelength_nm))
    scan.band_track = track_band(images, g4_counts, settings.scan)
    if scan.band_track is None:
        return scan
    scan.light = scan_light(images, frames[0].wavelength_nm, g4_counts, scan.band_track,
                            settings.scan)
    scan.total_fit = fit_window(scan.light.g2_counts, scan.light.total_light)
    scan.block_fits = [fit_window(scan.light.g2_counts, light)
                       for light in scan.light.block_light]
    at_wavelength = centre_at_wavelength(scan.light.block_wavelengths_nm, scan.block_fits,
                                         scan.reference_wavelength_nm)
    if at_wavelength is not None:
        scan.centre_count, scan.centre_uncertainty, scan.mismatch_steps_per_nm = at_wavelength
    elif scan.total_fit is not None:
        scan.centre_count = scan.total_fit.centre_count
        scan.centre_uncertainty = scan.total_fit.centre_uncertainty
    return scan


def summarise_offsets(session_analysis):
    """The mean offset over the centres and, with two or more, its straight-line trend."""
    points = [(scan.reference_wavelength_nm, scan.offset_steps)
              for scan in session_analysis.scans if scan.offset_steps is not None]
    if not points:
        return
    wavelengths, offsets = (np.array(column) for column in zip(*points))
    session_analysis.mean_offset_steps = float(np.mean(offsets))
    if len(set(wavelengths)) >= 2:
        session_analysis.offset_trend_steps_per_100nm = float(
            100.0 * np.polyfit(wavelengths, offsets, 1)[0])


def analyse_g4_slit_session(frames_found, master_calibration,
                            settings=G4SlitAnalysisSettings(), frame_loader=load_frame):
    """G4SlitSessionAnalysis of a session read by session.read_session."""
    session_analysis = G4SlitSessionAnalysis(
        settings=settings, frames_found=frames_found,
        master={key: master_calibration[key] for key in ('manual_g3', 'manual_g4')
                if key in master_calibration})
    session_analysis.scans = [analyse_scan(scan, master_calibration, settings, frame_loader)
                              for scan in group_scans(frames_found)]
    summarise_offsets(session_analysis)
    return session_analysis


# ---------------------------------------------------------------------------- checks

G4_CHECK_REGISTRY = []


@dataclass(frozen=True)
class G4CheckLimits:
    """First estimates: there is no bench scan yet."""
    minimum_frames_per_scan: int = 11
    centre_uncertainty_warn_steps: float = 0.3
    window_residual_warn: float = 0.08              # of the window's height: an uneven profile
    offset_spread_warn_steps: float = 1.0           # g4 not following g3 across the centres
    mismatch_warn_steps_across_chip: float = 1.0    # residual dispersion over the passed light
    rows_per_step_warn: float = 0.5                 # stage 2 has no periscope: about zero
    slit_warn_um: float = 100.0                     # the slit must be narrow to be the aperture


CHIP_WIDTH_NM = 79.0        # 1024 columns at 0.0774 nm


def g4_slit_check(name):
    """Register a check: function(g4_session_analysis, limits) -> CheckResult or None."""
    def register(function):
        G4_CHECK_REGISTRY.append((name, function))
        return function
    return register


def run_g4_checks(session_analysis, limits=G4CheckLimits()):
    return run_registered_checks(G4_CHECK_REGISTRY, session_analysis, limits)


@g4_slit_check('frames on disk')
def check_g4_frames_on_disk(session_analysis, limits):
    return check_frames_on_disk(session_analysis, limits)


@g4_slit_check('frames match their run logs')
def check_g4_frame_identities(session_analysis, limits):
    return check_frame_identities(session_analysis, limits)


@g4_slit_check('window found in every scan')
def check_windows(session_analysis, limits):
    if not session_analysis.scans:
        return CheckResult('window found in every scan', WARN, 'no g4 slit scan frames')
    problems = []
    for scan in session_analysis.scans:
        fit = scan.total_fit
        if len(scan.records) < limits.minimum_frames_per_scan:
            problems.append(f'{scan.centre_nm} nm: {len(scan.records)} frames')
        if fit is None or scan.centre_count is None:
            problems.append(f'{scan.centre_nm} nm: no window fitted')
            continue
        if not fit.peak_inside_scan:
            problems.append(f'{scan.centre_nm} nm: the light does not fall to half at both '
                            'ends: widen the scan')
        if fit.residual_fraction > limits.window_residual_warn:
            problems.append(f'{scan.centre_nm} nm: uneven window (residual '
                            f'{fit.residual_fraction:.2f} of its height)')
        if scan.centre_uncertainty is not None and \
                scan.centre_uncertainty > limits.centre_uncertainty_warn_steps:
            problems.append(f'{scan.centre_nm} nm: centre +/- {scan.centre_uncertainty:.2f} '
                            'steps')
    summary = f'{len(session_analysis.scans)} scans'
    if not problems:
        return CheckResult('window found in every scan', PASS, summary)
    return CheckResult('window found in every scan', WARN, summary, problems,
                       likely_causes=['the TRIAX slit is not narrow (it must clip the beam)',
                                      'the scan does not reach past both sides of the window'],
                       what_to_try=['narrow the slit to ~50 um, or plan a wider scan '
                                    '(--g4-half-range)'])


@g4_slit_check('g4 follows g3')
def check_offsets(session_analysis, limits):
    offsets = [(scan.centre_nm, scan.offset_steps) for scan in session_analysis.scans
               if scan.offset_steps is not None]
    if not offsets:
        return None
    text = ', '.join(f'{centre}: {offset:+.2f}' for centre, offset in offsets)
    spread = max(offset for _, offset in offsets) - min(offset for _, offset in offsets)
    summary = (f'g4 offset from the calibration in use {text} steps (mean '
               f'{session_analysis.mean_offset_steps:+.2f}; spread {spread:.2f})')
    if spread <= limits.offset_spread_warn_steps:
        return CheckResult('g4 follows g3', PASS, summary)
    return CheckResult(
        'g4 follows g3', WARN, summary,
        [f'trend {session_analysis.offset_trend_steps_per_100nm:+.2f} steps per 100 nm'
         if session_analysis.offset_trend_steps_per_100nm is not None else ''],
        likely_causes=['manual_g4 does not follow manual_g3 across the range (their slopes '
                       'differ)', 'residual dispersion between g3 and g4'],
        what_to_try=['compare the trend with the 3 % slope difference of the calibration in '
                     'use (docs/how_to_calibrate.md section 5)'])


@g4_slit_check('residual dispersion')
def check_mismatch(session_analysis, limits):
    values = [(scan.centre_nm, scan.mismatch_steps_per_nm) for scan in session_analysis.scans
              if scan.mismatch_steps_per_nm is not None]
    if not values:
        return None
    text = ', '.join(f'{centre}: {value:+.4f}' for centre, value in values)
    worst = max(abs(value) * CHIP_WIDTH_NM for _, value in values)
    summary = (f'best g4 pointing against wavelength within a frame: {text} steps/nm '
               f'(at most {worst:.2f} steps across the chip)')
    verdict = PASS if worst <= limits.mismatch_warn_steps_across_chip else WARN
    return CheckResult('residual dispersion', verdict, summary)


@g4_slit_check('band row against g4')
def check_band_rows(session_analysis, limits):
    rows = [(scan.centre_nm, scan.rows_per_g4_step) for scan in session_analysis.scans
            if scan.rows_per_g4_step is not None]
    if not rows:
        return None
    text = ', '.join(f'{centre}: {value:+.3f}' for centre, value in rows)
    worst = max(abs(value) for _, value in rows)
    summary = f'band rows per g4 step {text} (stage 2 has no periscope: expected about 0)'
    return CheckResult('band row against g4', PASS if worst <= limits.rows_per_step_warn
                       else WARN, summary)


@g4_slit_check('TRIAX slit narrowed')
def check_slit(session_analysis, limits):
    widths = sorted({scan.slit_width_um for scan in session_analysis.scans
                     if scan.slit_width_um is not None})
    if not widths:
        return CheckResult('TRIAX slit narrowed', WARN, "no 'ren' in the scan's run log")
    if max(widths) > limits.slit_warn_um:
        return CheckResult('TRIAX slit narrowed', WARN,
                           f'slit {widths} um: wider than {limits.slit_warn_um} um, it may not '
                           'clip the beam, and the window flattens')
    return CheckResult('TRIAX slit narrowed', PASS, f'slit {widths} um')
