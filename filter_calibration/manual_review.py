"""
Choosing the band's rows and the fit's columns by hand, for the frames the automatic fit gets
wrong (`python -m filter_calibration manual`, DECISIONS §6).

Which frames. frames_needing_review flags a frame when
- no band was found, or no edge could be fitted;
- the edge is wider than ReviewSettings.maximum_width_nm (2 nm; the gate's own limit is 1.5), or
  narrower than minimum_width_nm (the gate's 0.3): a width outside what the edge has ever had is
  a fit that took something else (a second light component, a dip, a spike);
- the edge lies further than maximum_distance_from_neighbours_nm from where the frame's
  neighbours put it (a robust line of edge against g1 offset through the other frames of the
  same kind and centre, after setting aside the frames that are themselves off it; their median
  when g1 did not change; expected_edges_nm): a width in range does not mean the right place, as
  when the fit locked onto a dip (RAM-F9);
- the user asked for it by name.
The review window shows every fit first and lets the user add or drop frames (a flag is a
suggestion, not a verdict: a wide edge is real when the light has a second component, RAM-F8).

Showing the prediction. By default the window shows where the neighbours put the edge while the
rows and columns are chosen. That helps find the right edge, but it also invites choosing a
region until the edge lands on the line, which pulls the hand fits onto the calibration and
makes the walk look better than it is. ReviewSettings.show_neighbour_prediction = False
(`manual --hide-prediction`) hides it: no line, no distance in the readout, and the flag reason
says only that the edge is far from its neighbours. The saved selections keep the full reasons
either way (DECISIONS §6).

What a choice is (ManualSelection). The band is described at the middle CCD column: its first and
last row, the same two rows at every other column once the band's tilt (rows per column) is
followed. The tilt matters: across the 25 nm fit window the band moves about as many rows as it
is tall, so a horizontal strip would cut it. The tilt defaults to the frame's own, or the
session's median when the frame has no band, and is stored so a choice replays exactly. The fit
columns (inclusive) are optional: without them the usual window round the first rise is used.

How it is fitted (fit_manual_selection). Exactly as the automatic path: the same closed-frame
subtraction, the same flank-row background, the same row sum and the same model and least squares
(edge_fit.edge_result_along_band). Only three things differ, each because a person chose them:
the summed height is the chosen one (the flanks move out to stay clear of it); the 2000-count
signal gate is off, since a narrower region carries less light and the person is the check;
and the first-rise search and the fit window are the chosen columns.

An edge fitted on the core rows alone is not the same edge as one fitted on the +-10 rows
the walk usually sums (RAM-F8: the second light component sits below the core), so every hand fit
is recorded in manual_selections.json and flagged by a gate check; replaying that file
(`--overrides`) gives the same result without a window.

Pure: arrays and dataclasses in, results out. The window is manual_review_window.py.
"""

import json
from dataclasses import asdict, dataclass, replace

import numpy as np
from scipy.stats import theilslopes

from wavelength_calibration.provenance import file_sha256

from .calibration_checks import EdgeCheckLimits
from .edge_fit import EdgeFitSettings, edge_result_along_band

SELECTIONS_FORMAT = 'stage1_manual_selections/1'
MINIMUM_REGION_ROWS = 1.0
MINIMUM_NEIGHBOURS_FOR_A_LINE = 3


class ManualSelectionError(Exception):
    """A manual selection that cannot be used (bad numbers, or frames that changed)."""


@dataclass(frozen=True)
class ReviewSettings:
    maximum_width_nm: float = 2.0
    minimum_width_nm: float = EdgeCheckLimits.width_range_nm[0]
    maximum_distance_from_neighbours_nm: float = 0.5
    show_neighbour_prediction: bool = True      # False: the reviewer is not shown where the
                                                # neighbours put the edge (see the docstring)


NEIGHBOUR_REASON_MARK = 'from where its neighbours put it'


def neighbour_reason(distance_nm, limit_nm):
    return f'edge is {distance_nm:+.2f} nm {NEIGHBOUR_REASON_MARK} (limit {limit_nm:g} nm)'


def reason_as_shown(reason, settings):
    """A flag reason as the reviewer sees it: with the prediction hidden, the neighbours' reason
    loses its distance (the automatic edge plus that distance would give the prediction away)."""
    if settings.show_neighbour_prediction or NEIGHBOUR_REASON_MARK not in reason:
        return reason
    return (f'edge is more than {settings.maximum_distance_from_neighbours_nm:g} nm '
            f'{NEIGHBOUR_REASON_MARK} (prediction hidden)')


@dataclass(frozen=True)
class ManualSelection:
    """Where a person says the band and the edge are in one frame."""
    first_row: float                # the band's rows at the middle column
    last_row: float
    rows_per_column: float          # the band's tilt, followed across the chip
    first_column: int = None        # the fit's columns, both inclusive (None: the usual window)
    last_column: int = None
    reasons: tuple = ()             # why the frame was flagged: recorded, not used by the fit

    def problem(self, image_shape):
        """Why this selection cannot be used on an image of this shape, or None."""
        rows, columns = image_shape
        if not self.last_row - self.first_row >= MINIMUM_REGION_ROWS:
            return f'the rows {self.first_row:.1f}-{self.last_row:.1f} are less than ' \
                   f'{MINIMUM_REGION_ROWS:.0f} row tall'
        if self.first_row < 0 or self.last_row > rows - 1:
            return f'the rows {self.first_row:.1f}-{self.last_row:.1f} are off the image ' \
                   f'(0-{rows - 1})'
        if (self.first_column is None) != (self.last_column is None):
            return 'give both ends of the fit columns, or neither'
        if self.first_column is not None and not 0 <= self.first_column < self.last_column < columns:
            return f'the fit columns {self.first_column}-{self.last_column} are not inside the ' \
                   f'chip (0-{columns - 1})'
        return None

    def to_dictionary(self):
        dictionary = asdict(self)
        dictionary['reasons'] = list(self.reasons)
        return dictionary

    @classmethod
    def from_dictionary(cls, dictionary):
        fields = {name: dictionary[name] for name in
                  ('first_row', 'last_row', 'rows_per_column', 'first_column', 'last_column')
                  if name in dictionary}
        return cls(reasons=tuple(dictionary.get('reasons', ())), **fields)


def manual_edge_settings(settings, selection):
    """The fit settings for a hand-chosen region: its height, the flanks kept clear of it (the
    gap the usual settings leave), and no signal gate."""
    half_height = (selection.last_row - selection.first_row) / 2
    gap = settings.flank_rows[0] - settings.band_half_height_rows
    flank_start = max(settings.flank_rows[0], half_height + gap)
    flank_depth = settings.flank_rows[1] - settings.flank_rows[0]
    return replace(settings, band_half_height_rows=half_height,
                   flank_rows=(flank_start, flank_start + flank_depth), minimum_edge_signal=0.0)


def fit_manual_selection(image, wavelength_nm, closed_image, selection,
                         settings=EdgeFitSettings()):
    """The frame's FrameEdgeResult with the band at the chosen rows (see the module docstring).
    Raises ManualSelectionError when the selection does not fit the image."""
    problem = selection.problem(image.shape)
    if problem is not None:
        raise ManualSelectionError(problem)
    background_removed = image - closed_image if closed_image is not None else image
    middle_column = image.shape[1] // 2
    centre_row = (selection.first_row + selection.last_row) / 2
    line = (selection.rows_per_column, centre_row - selection.rows_per_column * middle_column)
    column_range = None if selection.first_column is None else \
        (selection.first_column, selection.last_column)
    return edge_result_along_band(image, wavelength_nm, background_removed, line, closed_image,
                                  manual_edge_settings(settings, selection), column_range)


def columns_for_wavelengths(wavelength_nm, first_nm, last_nm):
    """(first, last) inclusive CCD columns of a wavelength range read off a plot, clipped to the
    chip, whichever order the axis and the two ends come in."""
    wavelength_nm = np.asarray(wavelength_nm, dtype=float)
    order = np.argsort(wavelength_nm)
    columns = np.interp(sorted((first_nm, last_nm)), wavelength_nm[order], order)
    first, last = int(round(columns.min())), int(round(columns.max()))
    return max(first, 0), min(last, len(wavelength_nm) - 1)


def rows_per_column_of(result, wavelength_nm):
    """The band's tilt in a FrameEdgeResult, in rows per CCD column (None without a band)."""
    if result is None or result.band_rows_per_nm is None:
        return None
    middle_column = len(wavelength_nm) // 2
    return float(result.band_rows_per_nm * abs(np.gradient(wavelength_nm)[middle_column]))


def median_rows_per_column(frames):
    """The session's typical band tilt (rows per column) over the frames that have a band."""
    tilts = [rows_per_column_of(frame.result, frame.result.wavelength_nm) for frame in frames
             if frame.result is not None and frame.result.band_found
             and frame.result.wavelength_nm is not None]
    tilts = [tilt for tilt in tilts if tilt is not None]
    return float(np.median(tilts)) if tilts else 0.0


def _same_group(frame, other):
    return frame.record.frame_name.kind == other.record.frame_name.kind and \
        frame.record.frame_name.centre_nm == other.record.frame_name.centre_nm


def _predicted_edge_nm(frame, others):
    """Where `others` (frames of the same kind and centre, with edges) put this frame's edge, on
    the frame's axis; None when there are too few. A robust (Theil-Sen) line of edge against g1
    offset; the median when the g1 offset does not vary (or is not part of the frame's name)."""
    if len(others) < MINIMUM_NEIGHBOURS_FOR_A_LINE:
        return None
    edges = np.array([other.edge.edge_nm for other in others])
    own_offset = frame.record.frame_name.edge_offset_steps
    offsets = [other.record.frame_name.edge_offset_steps for other in others]
    if own_offset is None or None in offsets or len(set(offsets)) < MINIMUM_NEIGHBOURS_FOR_A_LINE:
        return float(np.median(edges))
    slope, intercept, _, _ = theilslopes(edges, np.array(offsets, dtype=float))
    return float(intercept + slope * own_offset)


def expected_edges_nm(frames, limit_nm):
    """{frame file key: where its neighbours put its edge}, for every frame with an edge that has
    enough neighbours (the other frames of its kind and centre; a walk has five per centre).

    A frame that is itself wrong must not make its good neighbours look wrong, and with five
    frames one bad edge pulls even a robust line. So within each group the frame furthest from
    where the others put it is set aside, while it is further than limit_nm, and the frames left
    predict everyone: the ones set aside against the line the rest make, the rest against each
    other."""
    expected = {}
    groups = {}
    for frame in frames:
        if frame.edge is not None:
            groups.setdefault((frame.record.frame_name.kind, frame.record.frame_name.centre_nm),
                              []).append(frame)
    for group in groups.values():
        inliers = list(group)
        while len(inliers) > MINIMUM_NEIGHBOURS_FOR_A_LINE:
            distances = [(abs(frame.edge.edge_nm - _predicted_edge_nm(
                frame, [other for other in inliers if other is not frame])), index)
                for index, frame in enumerate(inliers)]
            furthest, index = max(distances)
            if furthest <= limit_nm:
                break
            del inliers[index]
        for frame in group:
            prediction = _predicted_edge_nm(frame, [other for other in inliers
                                                    if other is not frame])
            if prediction is not None:
                expected[frame.record.file_key] = prediction
    return expected


@dataclass
class FlaggedFrame:
    frame: object                   # analysis.FrameAnalysis
    reasons: tuple


def reasons_for_review(frame, expected_edge_nm, settings):
    """Why this frame should be looked at, as sentences (empty when it need not be).
    expected_edge_nm: where its neighbours put the edge, or None."""
    result = frame.result
    if result is None:
        return ()
    if not result.band_found:
        return ('no band found',)
    if frame.edge is None:
        return (f'no edge fitted: {result.edge_failure}',)
    reasons = []
    width = frame.edge.width_nm
    if width > settings.maximum_width_nm:
        reasons.append(f'edge width {width:.2f} nm is above {settings.maximum_width_nm:g} nm')
    if width < settings.minimum_width_nm:
        reasons.append(f'edge width {width:.2f} nm is below {settings.minimum_width_nm:g} nm')
    if expected_edge_nm is not None:
        distance = frame.edge.edge_nm - expected_edge_nm
        if abs(distance) > settings.maximum_distance_from_neighbours_nm:
            reasons.append(neighbour_reason(distance,
                                            settings.maximum_distance_from_neighbours_nm))
    return tuple(reasons)


def frames_needing_review(frames, settings=ReviewSettings(), requested_names=()):
    """[FlaggedFrame] in the order of `frames`: those with a reason to look (see the module
    docstring) and those asked for by name (a frame name, or a file name without .npz when the
    same name was acquired more than once)."""
    expected = expected_edges_nm(frames, settings.maximum_distance_from_neighbours_nm)
    flagged = []
    for frame in frames:
        reasons = reasons_for_review(frame, expected.get(frame.record.file_key), settings)
        if frame.result is not None and (frame.record.name in requested_names
                                         or frame.record.file_key in requested_names):
            reasons += ('asked for by name',)
        if reasons:
            flagged.append(FlaggedFrame(frame, reasons))
    return flagged


# ---------------------------------------------------------------------------- the saved choices

def selections_document(session_analysis):
    """The manual choices of an analysis as a JSON-ready dictionary, each with the frame file's
    SHA-256 (so a replay refuses frames that changed) and the automatic and manual outcomes (for
    the reader; a replay ignores them)."""
    selections = {}
    for frame in session_analysis.frames:
        if frame.manual_selection is None:
            continue
        automatic, manual = frame.automatic_result, frame.result
        selections[frame.record.file_key] = {
            **frame.manual_selection.to_dictionary(),
            'frame_sha256': file_sha256(frame.record.frame_path),
            'automatic': _outcome(automatic),
            'manual': _outcome(manual),
        }
    return {'format': SELECTIONS_FORMAT, 'selections': selections}


def _outcome(result):
    if result is None or not result.band_found:
        return {'edge_nm': None, 'width_nm': None, 'failure': 'no band found'}
    edge = result.edge
    return {'edge_nm': edge.edge_nm if edge else None,
            'width_nm': edge.width_nm if edge else None, 'failure': result.edge_failure or None}


def write_selections(path, session_analysis):
    document = selections_document(session_analysis)
    with open(path, 'w') as selections_file:
        json.dump(document, selections_file, indent=1)
    return document


def read_selections(path, frames_found):
    """{frame name: ManualSelection} from a manual_selections.json. Raises ManualSelectionError
    if the file is not one, names a frame the session does not have, or a frame file no longer
    has the SHA-256 the choice was made on."""
    with open(path) as selections_file:
        document = json.load(selections_file)
    if document.get('format') != SELECTIONS_FORMAT:
        raise ManualSelectionError(f'{path} is not a {SELECTIONS_FORMAT} file')
    paths_by_name = {record.file_key: record.frame_path for record in frames_found.records}
    selections, problems = {}, []
    for name, entry in document.get('selections', {}).items():
        if name not in paths_by_name or paths_by_name[name] is None:
            problems.append(f'{name}: not a frame of this session (or its file is missing)')
            continue
        if file_sha256(paths_by_name[name]) != entry.get('frame_sha256'):
            problems.append(f'{name}: the frame file is not the one the choice was made on '
                            '(SHA-256 differs)')
            continue
        selections[name] = ManualSelection.from_dictionary(entry)
    if problems:
        raise ManualSelectionError('cannot replay ' + path + ':\n  ' + '\n  '.join(problems))
    return selections
