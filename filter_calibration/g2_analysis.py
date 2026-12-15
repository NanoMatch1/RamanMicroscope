"""
A g2 pinhole session analysed: at each centre wavelength, the g2 count that points the beam
through the pinhole's centre and how far that is from the calibration in use; across the
centres, how g2 pairs with g1, and the new manual_g2 entries that follow.

Convention, as for g1: the calibration is about the 'sg' wavelength. 'sg <centre>' puts g1's
edge at the centre wavelength, to within the rounding of g1 to a whole count; the reference
wavelength of a scan is where the calibration in use puts the edge at the logged g1 count,
g1_to_wl(g1), so that rounding drops out. The light passes on the edge's long side. The block
centres (the g2 count centring each block of wavelengths, pinhole_scan.py) are fitted as a
straight line in wavelength, and its value AT the reference wavelength is the scan's g2 centre:
the g2 count that points light of the 'sg' wavelength through the pinhole. If too few blocks
are lit, the centre of all the light is used instead. The slope of that line is the g1:g2
mismatch, in g2 steps per nm.

The offset at a centre is the scan's g2 centre minus the calibration in use at the reference
wavelength, wl_to_g2(g1_to_wl(g1)).

Two proposals are made from the reference scans, and settings.proposal chooses which is
`proposed` (the one the gates judge and --apply writes); the report shows both:
- 'pairing' (the default): the aligned g2 count as a straight line in g1's count, g2 = slope *
  g1 + intercept, fitted unweighted over the centres (the window fits' uncertainties, a few
  hundredths of a step, are far below the scatter between centres, which is the drives').
  wl_to_g2 becomes slope * wl_to_g1 + intercept, with wl_to_g1 the calibration the scans were
  taken with, so the pairing holds whatever g1's wavelength calibration is; g2_to_wl is fitted to
  it over settings.inverse_fit_range_nm, at settings.inverse_order. Two matched gratings turning in mirror image pair
  linearly, and the stage 1 scans of 2026-12-09 and 2026-12-14 lie on one line to under a step
  while the master's pairing (a curve from 2025) left offsets growing from 9 to 37 steps across
  760-920 nm (RAM-F11s). It needs settings.minimum_pairing_centres centres (a line through two
  is not checked by anything); with fewer, the offset is proposed instead and the analysis says
  why (pairing_not_proposed).
- 'offset': one constant (the offsets' weighted mean) added to wl_to_g2, the proposal before
  RAM-F11s: right only when the offsets agree between centres.

The band's row is reported for each scan (rows per g2 step, and the row with g2 centred), as a
check on the frames. It is not a readout of g2's pointing: it barely moves with g2 (RAM-F11s).

The offsets are only meaningful against the g1 calibration the scan was taken with, so each
scan's g1 counts are compared with what the calibration in use gives for 'sg <centre>'.

The reference scans are those with the pinhole on stage 2's entrance port axis; the scans with
it at stage 1's exit port are a cross-check (the two should agree when the relay between the
stages is aligned), and give the correction only when there are no stage 2 scans.

Frames are loaded through `frame_loader`, so tests can hand in frames without files.
"""

from dataclasses import dataclass, field

import numpy as np

from .frame_names import G2_PINHOLE_SCAN
from .pinhole_scan import (PinholeScanSettings, centre_at_wavelength, fit_window, scan_light,
                           track_band)
from .session import load_frame

REFERENCE_PINHOLE = 'stage2'
CROSS_CHECK_PINHOLE = 'stage1'


PAIRING, OFFSET = 'pairing', 'offset'


@dataclass(frozen=True)
class G2AnalysisSettings:
    scan: PinholeScanSettings = PinholeScanSettings()
    proposal: str = PAIRING                 # which proposal is `proposed`: PAIRING or OFFSET
    minimum_pairing_centres: int = 3        # a line through two centres is not checked
    # g2_to_wl is fitted to the new wl_to_g2 over this range: the working centres (720-920 nm)
    # with the chip's +/-40 nm either side.
    inverse_fit_range_nm: tuple = (680.0, 960.0)
    # g2_to_wl's polynomial order: an order-2 inverse of the new wl_to_g2 misses by up to
    # 0.35 nm over that range, order 4 by 0.002 nm (the master's own pair: 0.035 nm).
    inverse_order: int = 4


@dataclass
class CentreScan:
    """One pinhole position, one centre wavelength: the scan and what it gives."""
    pinhole: str
    centre_nm: int
    records: list                           # session.FrameRecord, in g2 order
    frame_height: int = None
    g1_counts: list = field(default_factory=list)
    master_g1_count: float = None           # wl_to_g1(centre) of the calibration in use
    reference_wavelength_nm: float = None   # g1_to_wl(logged g1 count): the edge, per the
                                            # calibration in use
    band_track: object = None               # pinhole_scan.BandTrack
    light: object = None                    # pinhole_scan.ScanLight
    total_fit: object = None                # pinhole_scan.WindowFit, all lit columns
    block_fits: list = field(default_factory=list)      # WindowFit or None, per block
    centre_count: float = None              # g2 centring the 'sg' wavelength
    centre_uncertainty: float = None
    mismatch_steps_per_nm: float = None     # slope of the block centres against wavelength
    master_count: float = None              # wl_to_g2(reference wavelength), in use
    target_band_row: float = None           # band row (middle column) with g2 centred: a check
                                            # on the frames, not a g2 readout (RAM-F11s)
    triax_steps: int = None
    slit_width_um: float = None

    @property
    def offset_steps(self):
        if self.centre_count is None or self.master_count is None:
            return None
        return self.centre_count - self.master_count

    @property
    def rows_per_g2_step(self):
        return self.band_track.row_at_middle[0] if self.band_track is not None else None


@dataclass
class ProposedG2Offset:
    """The constant added to wl_to_g2, and the master entries it gives."""
    pinhole: str
    offset_steps: float
    offset_uncertainty: float
    spread_steps: float                     # largest minus smallest offset over the centres
    centres_nm: list
    wl_to_g2: list
    g2_to_wl: list
    method: str = OFFSET

    @property
    def changes_at_centres_steps(self):
        """How far the proposal moves g2 at each centre (the same constant at every one)."""
        return [self.offset_steps] * len(self.centres_nm)


@dataclass
class ProposedG2Pairing:
    """The aligned g2 count as a straight line in g1's count, and the master entries it gives."""
    pinhole: str
    centres_nm: list
    g1_counts: list                         # the logged g1 count of each centre's scan
    aligned_g2_counts: list                 # each scan's g2 centre
    counts_in_use: list                     # the calibration in use at each centre
    slope: float                            # g2 steps per g1 step
    intercept: float
    residuals_steps: list                   # aligned g2 minus the line, per centre
    slope_in_use: float                     # a straight line through the counts in use
    wl_to_g2: list
    g2_to_wl: list
    method: str = PAIRING

    @property
    def largest_residual_steps(self):
        return float(np.max(np.abs(self.residuals_steps)))

    @property
    def changes_at_centres_steps(self):
        """How far the proposal moves g2 at each centre: the line minus the calibration in use."""
        return [float(self.slope * g1 + self.intercept - in_use)
                for g1, in_use in zip(self.g1_counts, self.counts_in_use)]


@dataclass
class G2SessionAnalysis:
    settings: G2AnalysisSettings
    frames_found: object                    # session.FramesFound
    scans: list = field(default_factory=list)       # CentreScan
    proposed_offset: ProposedG2Offset = None
    proposed_pairing: ProposedG2Pairing = None
    pairing_not_proposed: str = None        # why the pairing was asked for but not proposed
    master: dict = field(default_factory=dict)      # the master's manual_g1 and manual_g2

    @property
    def proposed(self):
        """The proposal the gates judge and --apply writes (settings.proposal; the offset when
        the pairing cannot be fitted)."""
        if self.settings.proposal == PAIRING and self.proposed_pairing is not None:
            return self.proposed_pairing
        return self.proposed_offset

    def scans_at(self, pinhole):
        return [scan for scan in self.scans if scan.pinhole == pinhole]

    @property
    def reference_pinhole(self):
        """The pinhole position the correction comes from."""
        return REFERENCE_PINHOLE if self.scans_at(REFERENCE_PINHOLE) else CROSS_CHECK_PINHOLE


def group_scans(frames_found):
    """CentreScan per (pinhole, centre), records sorted by g2 count."""
    groups = {}
    for record in frames_found.records:
        frame_name = record.frame_name
        if frame_name.kind != G2_PINHOLE_SCAN or record.frame_path is None or \
                record.follower_count is None:
            continue
        groups.setdefault((frame_name.pinhole, frame_name.centre_nm), []).append(record)
    return [CentreScan(pinhole=pinhole, centre_nm=centre,
                       records=sorted(records, key=lambda record: record.follower_count))
            for (pinhole, centre), records in sorted(groups.items())]


def analyse_scan(scan, master, settings, frame_loader):
    """Fill one CentreScan in place."""
    frames = [frame_loader(record.frame_path) for record in scan.records]
    images = [frame.image for frame in frames]
    g2_counts = [record.follower_count for record in scan.records]
    scan.frame_height = images[0].shape[0]
    scan.g1_counts = sorted({record.edge_count for record in scan.records
                             if record.edge_count is not None})
    scan.triax_steps = scan.records[0].triax_steps
    scan.slit_width_um = scan.records[0].slit_width_um
    scan.reference_wavelength_nm = float(scan.centre_nm)
    if 'manual_g1' in master:
        scan.master_g1_count = float(np.polyval(master['manual_g1']['wl_to_g1'], scan.centre_nm))
        if len(scan.g1_counts) == 1:
            scan.reference_wavelength_nm = float(np.polyval(master['manual_g1']['g1_to_wl'],
                                                            scan.g1_counts[0]))
    if 'manual_g2' in master:
        scan.master_count = float(np.polyval(master['manual_g2']['wl_to_g2'],
                                             scan.reference_wavelength_nm))
    scan.band_track = track_band(images, g2_counts, settings.scan)
    if scan.band_track is None:
        return scan
    scan.light = scan_light(images, frames[0].wavelength_nm, g2_counts, scan.band_track,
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
    if scan.centre_count is not None:
        scan.target_band_row = scan.band_track.row(scan.centre_count)
    return scan


def _shifted_polynomial(coefficients, shift):
    """Coefficients of p(x - shift), for p given by coefficients (highest power first)."""
    return [float(value) for value in
            np.poly1d(coefficients)(np.poly1d([1.0, -shift])).coeffs]


def _measured_reference_scans(session_analysis):
    return [scan for scan in session_analysis.scans_at(session_analysis.reference_pinhole)
            if scan.offset_steps is not None]


def propose_g2_offset(session_analysis):
    """ProposedG2Offset from the reference pinhole's scans, or None."""
    master = session_analysis.master
    pinhole = session_analysis.reference_pinhole
    scans = _measured_reference_scans(session_analysis)
    if not scans or 'manual_g2' not in master:
        return None
    offsets = np.array([scan.offset_steps for scan in scans])
    weights = 1 / np.array([max(scan.centre_uncertainty or 1.0, 0.05) for scan in scans]) ** 2
    offset = float(np.sum(weights * offsets) / np.sum(weights))
    uncertainty = float(1 / np.sqrt(np.sum(weights)))
    wl_to_g2 = [float(value) for value in master['manual_g2']['wl_to_g2']]
    wl_to_g2[-1] += offset
    return ProposedG2Offset(
        pinhole=pinhole, offset_steps=offset, offset_uncertainty=uncertainty,
        spread_steps=float(np.ptp(offsets)), centres_nm=[scan.centre_nm for scan in scans],
        wl_to_g2=wl_to_g2,
        g2_to_wl=_shifted_polynomial(master['manual_g2']['g2_to_wl'], offset))


def propose_g2_pairing(session_analysis):
    """(ProposedG2Pairing or None, why not). The line needs one logged g1 count per scan and
    settings.minimum_pairing_centres centres."""
    master, settings = session_analysis.master, session_analysis.settings
    if 'manual_g1' not in master or 'manual_g2' not in master:
        return None, 'the master has no manual_g1 or manual_g2'
    scans = [scan for scan in _measured_reference_scans(session_analysis)
             if len(scan.g1_counts) == 1]
    if len(scans) < settings.minimum_pairing_centres:
        return None, (f'{len(scans)} centre{"" if len(scans) == 1 else "s"} measured, a line '
                      f'needs {settings.minimum_pairing_centres}: the constant offset is '
                      'proposed instead')
    g1_counts = np.array([scan.g1_counts[0] for scan in scans], dtype=float)
    aligned_g2 = np.array([scan.centre_count for scan in scans])
    counts_in_use = np.array([scan.master_count for scan in scans])
    slope, intercept = np.polyfit(g1_counts, aligned_g2, 1)
    wl_to_g2 = slope * np.array(master['manual_g1']['wl_to_g1'], dtype=float)
    wl_to_g2[-1] += intercept
    wavelengths = np.linspace(*settings.inverse_fit_range_nm, 50)
    g2_to_wl = np.polyfit(np.polyval(wl_to_g2, wavelengths), wavelengths, settings.inverse_order)
    return ProposedG2Pairing(
        pinhole=session_analysis.reference_pinhole, centres_nm=[scan.centre_nm for scan in scans],
        g1_counts=[int(value) for value in g1_counts],
        aligned_g2_counts=[float(value) for value in aligned_g2],
        counts_in_use=[float(value) for value in counts_in_use],
        slope=float(slope), intercept=float(intercept),
        residuals_steps=[float(value) for value in
                         aligned_g2 - (slope * g1_counts + intercept)],
        slope_in_use=float(np.polyfit(g1_counts, counts_in_use, 1)[0]),
        wl_to_g2=[float(value) for value in wl_to_g2],
        g2_to_wl=[float(value) for value in g2_to_wl]), None


def analyse_g2_session(frames_found, master_calibration, settings=G2AnalysisSettings(),
                       frame_loader=load_frame):
    """G2SessionAnalysis of a session read by session.read_session."""
    session_analysis = G2SessionAnalysis(
        settings=settings, frames_found=frames_found,
        master={key: master_calibration[key] for key in ('manual_g1', 'manual_g2')
                if key in master_calibration})
    session_analysis.scans = [analyse_scan(scan, master_calibration, settings, frame_loader)
                              for scan in group_scans(frames_found)]
    session_analysis.proposed_offset = propose_g2_offset(session_analysis)
    session_analysis.proposed_pairing, why_not = propose_g2_pairing(session_analysis)
    if settings.proposal == PAIRING:
        session_analysis.pairing_not_proposed = why_not
    return session_analysis
