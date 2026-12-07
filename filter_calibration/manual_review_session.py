"""
What the manual review shows a person, and how it asks them: the pieces between the analysis and
the window.

`review_session` takes a first-pass analysis (every frame fitted automatically), flags the frames
that need a look (manual_review.frames_needing_review), builds a ReviewItem for every frame with
a band signal, and hands them to a `reviewer`: any callable `reviewer(items) -> {frame file key:
ManualSelection}`. The real reviewer is the window (manual_review_window.interactive_reviewer);
tests pass a function that returns chosen selections, so the whole procedure runs headless. A
reviewer that wants to stop altogether raises ReviewCancelled.

A ReviewItem loads its frames only when asked (`load_images`): a session has dozens of frames of
about ten megabytes each, and the window needs one at a time.
"""

from dataclasses import dataclass, replace
from typing import Callable

import numpy as np

from .edge_fit import EdgeFitSettings
from .manual_review import (ManualSelectionError, ReviewSettings, expected_edges_nm,
                            frames_needing_review, median_rows_per_column, reason_as_shown,
                            rows_per_column_of)
from .session import load_frame


class ReviewCancelled(Exception):
    """The person closed the review without starting it: nothing is analysed or written."""


@dataclass(frozen=True)
class FrameImages:
    image: np.ndarray                   # (rows, columns), counts
    closed_image: np.ndarray            # the closed frame subtracted from it, or None
    wavelength_nm: np.ndarray           # per column


@dataclass
class ReviewItem:
    """One frame as the review sees it."""
    frame: object                       # analysis.FrameAnalysis, from the first pass
    reasons: tuple                      # why it was flagged; empty if it was not
    expected_edge_nm: float             # where its neighbours put the edge (None: too few)
    start_rows: tuple                   # (first, last) row to start the region from, or None
    rows_per_column: float              # the band's tilt to follow
    edge_settings: EdgeFitSettings
    load_images: Callable[[], FrameImages]

    @property
    def name(self):
        """The key a ManualSelection is filed under: the frame file's name without .npz."""
        return self.frame.record.file_key

    @property
    def flagged(self):
        return bool(self.reasons)


START_HALF_HEIGHT_ROWS = 5.0    # the region a review starts from: the band's row +- this


def _reference_band_row(frame, frames):
    """The band's row at the middle column: the frame's own, else the median of the frames at
    its centre that have a band, else of every frame that has one, else None."""
    if frame.result is not None and frame.result.band_found:
        return frame.result.band_row_at_centre
    with_band = [other for other in frames if other.result is not None and
                 other.result.band_found]
    same_centre = [other for other in with_band
                   if other.record.frame_name.centre_nm == frame.record.frame_name.centre_nm]
    rows = [other.result.band_row_at_centre for other in (same_centre or with_band)]
    return float(np.median(rows)) if rows else None


def build_review_items(session_analysis, flagged, frame_loader=load_frame,
                       review_settings=ReviewSettings()):
    """A ReviewItem for every frame of a first-pass analysis that has a band signal or a
    failure to show (not the open/closed or axis frames), in the order they were taken. With
    review_settings.show_neighbour_prediction off, no item carries the neighbours' prediction and
    the reasons shown leave out its distance (manual_review.reason_as_shown)."""
    reasons_by_key = {entry.frame.record.file_key: entry.reasons for entry in flagged}
    frames = [frame for frame in session_analysis.frames if frame.result is not None]
    session_tilt = median_rows_per_column(frames)
    expected = expected_edges_nm(frames, review_settings.maximum_distance_from_neighbours_nm)
    items = []
    for frame in frames:
        wavelength_nm = frame.result.wavelength_nm
        tilt = rows_per_column_of(frame.result, wavelength_nm) if frame.result.band_found \
            else None
        band_row = _reference_band_row(frame, frames)

        def load_images(frame=frame):
            loaded = frame_loader(frame.record.frame_path)
            closed = frame_loader(frame.closed_frame_path).image if frame.closed_frame_path \
                else None
            return FrameImages(loaded.image, closed, loaded.wavelength_nm)

        shown_reasons = tuple(reason_as_shown(reason, review_settings)
                              for reason in reasons_by_key.get(frame.record.file_key, ()))
        items.append(ReviewItem(
            frame=frame, reasons=shown_reasons,
            expected_edge_nm=expected.get(frame.record.file_key)
            if review_settings.show_neighbour_prediction else None,
            start_rows=None if band_row is None else
            (band_row - START_HALF_HEIGHT_ROWS, band_row + START_HALF_HEIGHT_ROWS),
            rows_per_column=tilt if tilt is not None else session_tilt,
            edge_settings=session_analysis.settings.edge, load_images=load_images))
    return items


def review_session(first_pass_analysis, reviewer, settings=ReviewSettings(), requested_names=(),
                   frame_loader=load_frame):
    """{frame file key: ManualSelection} the reviewer chose, each carrying why its frame was
    flagged (in full, even when the reviewer was shown them without the prediction). Raises
    ManualSelectionError if the reviewer names a frame that was not offered."""
    flagged = frames_needing_review(first_pass_analysis.frames, settings, requested_names)
    items = build_review_items(first_pass_analysis, flagged, frame_loader, settings)
    chosen = reviewer(items)
    items_by_name = {item.name: item for item in items}
    unknown = sorted(set(chosen) - set(items_by_name))
    if unknown:
        raise ManualSelectionError('the reviewer chose frames that were not offered: '
                                   + ', '.join(unknown))
    full_reasons = {entry.frame.record.file_key: entry.reasons for entry in flagged}
    return {name: replace(selection,
                          reasons=full_reasons.get(name) or ('chosen by the reviewer',))
            for name, selection in chosen.items()}
