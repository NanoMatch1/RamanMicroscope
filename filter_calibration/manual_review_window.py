"""
The manual review's window (matplotlib widgets; `python -m filter_calibration manual`).

Two screens, one after the other.

1. Overview: every fit of the session, a page of panels at a time (the same panels as
   edge_fits.png). Frames the gates flagged are outlined in red; click a panel to add a frame to
   the review or drop it (the line under the panels says why a frame was flagged). "Start review"
   goes on, and closing the window instead cancels the whole command.

2. One frame at a time, for each frame in the review:
   - top: the CCD image (background-subtracted, plasma), wavelength across, row up. Drag in the
     image to choose the band's rows (the white strip is read at the middle column), or type
     them. The two orange lines are what is summed: the same rows at every column, tilted as
     the band is, so what you see is what is fitted.
   - bottom: the band sum over those rows with the fit, the edge in red, and where the frame's
     neighbours put the edge (grey, dashed; not drawn with `--hide-prediction`). Drag across it to fit only those columns, or type
     the wavelengths; "Clear x range" goes back to the usual window round the first rise.
   - every change refits at once, with the same model and least squares as the automatic fit.
   "Accept" keeps the fit (it needs an edge); "Keep automatic" leaves the frame as it was (so does
   closing the window); "Stop reviewing" keeps the automatic fit of this and every later frame.

The views take a matplotlib Figure and callbacks, and know nothing of pyplot, so tests drive them
on an Agg canvas by calling their methods (set_rows, set_columns_nm, accept, ...). Only
`interactive_reviewer` opens real windows.
"""

import textwrap

import numpy as np
from matplotlib.widgets import Button, SpanSelector, TextBox

from .edge_fit import edge_model
from .manual_review import (ManualSelection, ManualSelectionError, columns_for_wavelengths,
                            fit_manual_selection)
from .manual_review_session import ReviewCancelled
from .plots import draw_edge_fit_panel

PANEL_COLUMNS, PANEL_ROWS = 5, 4
MARK_COLOUR = '#d62728'
GUIDE_COLOUR = '#ff7f0e'
AUTOMATIC_COLOUR = '#aaaaaa'
SIGNAL_COLOUR = '#1f77b4'
IMAGE_PERCENTILES = (1.0, 99.8)
NON_INTERACTIVE_BACKENDS = ('agg', 'pdf', 'svg', 'ps', 'cairo', 'template')


def _set_text_without_events(box, text):
    """Show `text` in a TextBox without it reporting a submit (which would refit again)."""
    box.eventson = False
    try:
        box.set_val(text)
    finally:
        box.eventson = True


def _number_or_none(text):
    try:
        return float(text)
    except ValueError:
        return None


# ---------------------------------------------------------------------------- the overview

class OverviewState:
    """Which frames are in the review, and which page of the overview is showing. No drawing."""

    def __init__(self, items, panels_per_page=PANEL_COLUMNS * PANEL_ROWS):
        self.items = list(items)
        self.panels_per_page = panels_per_page
        self.marked = {item.name for item in self.items if item.flagged}
        self.page = 0
        self.started = False

    @property
    def page_count(self):
        return max(1, -(-len(self.items) // self.panels_per_page))

    def items_on_page(self):
        first = self.page * self.panels_per_page
        return self.items[first:first + self.panels_per_page]

    def turn_page(self, step):
        self.page = min(max(self.page + step, 0), self.page_count - 1)

    def toggle(self, name):
        self.marked.symmetric_difference_update({name})

    def marked_items(self):
        return [item for item in self.items if item.name in self.marked]


class OverviewView:
    """The overview screen: pages of fit panels, click to mark, Prev / Next / Start review."""

    def __init__(self, figure, state, on_finished):
        self.figure, self.state, self.on_finished = figure, state, on_finished
        self.axes_items = {}
        self.message = ''
        self._widgets = []
        figure.canvas.mpl_connect('button_press_event', self._clicked)
        self.redraw()

    def redraw(self):
        figure = self.figure
        figure.clear()
        self.axes_items = {}
        grid = figure.subplots(PANEL_ROWS, PANEL_COLUMNS, squeeze=False)
        figure.subplots_adjust(left=0.04, right=0.99, top=0.90, bottom=0.14, hspace=0.55,
                               wspace=0.25)
        panel_axes = list(grid.ravel())
        for axes in panel_axes:
            axes.axis('off')
        for axes, item in zip(panel_axes, self.state.items_on_page()):
            draw_edge_fit_panel(axes, item.frame, item.name)
            self.axes_items[axes] = item
            marked = item.name in self.state.marked
            for spine in axes.spines.values():
                spine.set_edgecolor(MARK_COLOUR if marked else '#bbbbbb')
                spine.set_linewidth(3.0 if marked else 0.8)
        figure.suptitle(
            f'Every fit, page {self.state.page + 1} of {self.state.page_count}. Red outline = '
            f'in the review ({len(self.state.marked)} frames): click a panel to add or drop it.',
            fontsize=10)
        self.message_text = figure.text(0.04, 0.095, self.message, fontsize=8, va='top')
        self._widgets = [
            self._button([0.04, 0.02, 0.08, 0.04], '< Prev', lambda: self._turn(-1)),
            self._button([0.13, 0.02, 0.08, 0.04], 'Next >', lambda: self._turn(1)),
            self._button([0.78, 0.02, 0.20, 0.04], 'Start review', self.start)]
        figure.canvas.draw_idle()

    def _button(self, rectangle, label, action):
        button = Button(self.figure.add_axes(rectangle), label)
        button.on_clicked(lambda _event: action())
        return button

    def _turn(self, step):
        self.state.turn_page(step)
        self.redraw()

    def _clicked(self, event):
        item = self.axes_items.get(event.inaxes)
        if item is None:
            return
        self.state.toggle(item.name)
        reasons = '; '.join(item.reasons) if item.reasons else 'not flagged'
        self.message = f'{item.name}: {reasons}'
        self.redraw()

    def start(self):
        self.state.started = True
        self.on_finished()


# ---------------------------------------------------------------------------- one frame

ACCEPTED, KEPT, STOPPED = 'accepted', 'kept automatic', 'stopped'


class FrameReviewView:
    """One frame's screen: the image to pick rows in, the spectrum to pick columns in, the live
    fit, and the buttons. `outcome` is ACCEPTED, KEPT or STOPPED once on_finished has been
    called; `current_selection()` is the region as it stands."""

    def __init__(self, figure, item, position_text, on_finished):
        self.figure, self.item, self.on_finished = figure, item, on_finished
        self.outcome = None
        images = item.load_images()
        self.image, self.wavelength_nm = images.image, images.wavelength_nm
        self.displayed = images.image - images.closed_image \
            if images.closed_image is not None else images.image
        self.closed_image = images.closed_image
        self.row_count, self.column_count = self.image.shape
        self.middle_column = self.column_count // 2
        self.rows_per_column = item.rows_per_column
        self.start_rows = item.start_rows or (self.row_count / 2 - 5, self.row_count / 2 + 5)
        self.first_row, self.last_row = self.start_rows
        self.first_column = self.last_column = None
        self.result = None
        self.problem = ''
        self._build(position_text)
        self.refit()

    # ----- layout
    def _build(self, position_text):
        figure = self.figure
        figure.clear()
        self.image_axes = figure.add_axes([0.07, 0.56, 0.60, 0.36])
        self.spectrum_axes = figure.add_axes([0.07, 0.09, 0.60, 0.36], sharex=self.image_axes)
        self.info_axes = figure.add_axes([0.70, 0.40, 0.29, 0.52])
        self.info_axes.axis('off')
        low, high = np.percentile(self.displayed, IMAGE_PERCENTILES)
        self.image_axes.imshow(
            self.displayed, cmap='plasma', vmin=low, vmax=high, aspect='auto',
            extent=(self.wavelength_nm[0], self.wavelength_nm[-1], self.row_count - 0.5, -0.5))
        self.image_axes.set_ylabel('CCD row (pixel)')
        self.image_axes.tick_params(labelbottom=False)
        self.image_axes.set_title(f'{position_text}   {self.item.name}', fontsize=10)
        self.image_axes.axvline(self.wavelength_nm[self.middle_column], color='white',
                                linewidth=0.5, linestyle=':')
        self.guide_lines = [self.image_axes.plot([], [], color=GUIDE_COLOUR, linewidth=1.2)[0]
                            for _ in range(2)]
        self._spectrum_artists = []         # drawn afresh by _draw; the selector's patch stays
        self.row_selector = SpanSelector(
            self.image_axes, self._rows_dragged, 'vertical', interactive=True,
            drag_from_anywhere=True, props=dict(facecolor='white', alpha=0.15))
        self.row_selector.extents = (self.first_row, self.last_row)
        self.column_selector = SpanSelector(
            self.spectrum_axes, self._columns_dragged, 'horizontal', interactive=True,
            drag_from_anywhere=True, props=dict(facecolor=SIGNAL_COLOUR, alpha=0.15))
        self.info_text = self.info_axes.text(0.0, 1.0, '', va='top', fontsize=8,
                                             family='monospace')
        self.row_boxes = [self._text_box([0.78, 0.31, 0.08, 0.04], 'rows from ', self.first_row),
                          self._text_box([0.91, 0.31, 0.08, 0.04], 'to ', self.last_row)]
        self.column_boxes = [self._text_box([0.78, 0.25, 0.08, 0.04], 'fit nm from ', ''),
                             self._text_box([0.91, 0.25, 0.08, 0.04], 'to ', '')]
        for box in self.row_boxes:
            box.on_submit(self._rows_typed)
        for box in self.column_boxes:
            box.on_submit(self._columns_typed)
        self._buttons = [
            self._button([0.70, 0.17, 0.12, 0.05], 'Clear x range', self.clear_columns),
            self._button([0.84, 0.17, 0.12, 0.05], 'Reset rows', self.reset_rows),
            self._button([0.70, 0.09, 0.12, 0.06], 'Accept', self.accept),
            self._button([0.84, 0.09, 0.12, 0.06], 'Keep automatic', self.keep_automatic),
            self._button([0.70, 0.02, 0.26, 0.05], 'Stop reviewing', self.stop)]

    def _text_box(self, rectangle, label, initial):
        box = TextBox(self.figure.add_axes(rectangle), label,
                      initial='' if initial == '' else f'{initial:.1f}')
        return box

    def _button(self, rectangle, label, action):
        button = Button(self.figure.add_axes(rectangle), label)
        button.on_clicked(lambda _event: action())
        return button

    # ----- the region
    def current_selection(self):
        return ManualSelection(
            first_row=float(self.first_row), last_row=float(self.last_row),
            rows_per_column=float(self.rows_per_column), first_column=self.first_column,
            last_column=self.last_column, reasons=self.item.reasons)

    def set_rows(self, first_row, last_row):
        """Choose the band's rows at the middle column (what dragging or typing does)."""
        self.first_row, self.last_row = sorted((float(first_row), float(last_row)))
        self.row_selector.extents = (self.first_row, self.last_row)
        for box, value in zip(self.row_boxes, (self.first_row, self.last_row)):
            _set_text_without_events(box, f'{value:.1f}')
        self.refit()

    def set_columns(self, first_column, last_column):
        """Fit only these CCD columns (both inclusive)."""
        self.first_column, self.last_column = int(first_column), int(last_column)
        first_nm, last_nm = (self.wavelength_nm[self.first_column],
                             self.wavelength_nm[self.last_column])
        self.column_selector.extents = tuple(sorted((first_nm, last_nm)))
        for box, value in zip(self.column_boxes, sorted((first_nm, last_nm))):
            _set_text_without_events(box, f'{value:.2f}')
        self.refit()

    def set_columns_nm(self, first_nm, last_nm):
        """Fit only the columns between these wavelengths."""
        self.set_columns(*columns_for_wavelengths(self.wavelength_nm, first_nm, last_nm))

    def clear_columns(self):
        self.first_column = self.last_column = None
        self.column_selector.clear()
        for box in self.column_boxes:
            _set_text_without_events(box, '')
        self.refit()

    def reset_rows(self):
        self.set_rows(*self.start_rows)

    def _rows_dragged(self, first_row, last_row):
        self.set_rows(first_row, last_row)

    def _columns_dragged(self, first_nm, last_nm):
        self.set_columns_nm(first_nm, last_nm)

    def _rows_typed(self, _text):
        first, last = (_number_or_none(box.text) for box in self.row_boxes)
        if first is not None and last is not None:
            self.set_rows(first, last)

    def _columns_typed(self, _text):
        first, last = (_number_or_none(box.text) for box in self.column_boxes)
        if first is not None and last is not None:
            self.set_columns_nm(first, last)
        elif not self.column_boxes[0].text and not self.column_boxes[1].text:
            self.clear_columns()

    # ----- the fit
    def refit(self):
        self.problem = ''
        try:
            self.result = fit_manual_selection(
                self.image, self.wavelength_nm, self.closed_image, self.current_selection(),
                self.item.edge_settings)
        except ManualSelectionError as error:
            self.result, self.problem = None, str(error)
        self._draw()

    def _draw(self):
        columns = np.arange(self.column_count)
        for line, offset in zip(self.guide_lines, (self.first_row, self.last_row)):
            line.set_data(self.wavelength_nm,
                          offset + self.rows_per_column * (columns - self.middle_column))
        axes = self.spectrum_axes
        for artist in self._spectrum_artists:
            artist.remove()
        self._spectrum_artists = []
        draw = self._spectrum_artists
        automatic = self.item.frame.result
        if automatic is not None and automatic.signal is not None:
            draw += axes.plot(self.wavelength_nm, automatic.signal, color=AUTOMATIC_COLOUR,
                              linewidth=0.8, label='automatic band sum')
        result = self.result
        if result is not None and result.signal is not None:
            draw += axes.plot(self.wavelength_nm, result.signal, color=SIGNAL_COLOUR,
                              linewidth=0.9, label=f'rows {self.first_row:.1f}-'
                                                   f'{self.last_row:.1f}')
            if result.edge is not None:
                first, last = result.edge.fit_window
                pixels = np.arange(first, last, dtype=float)
                draw += axes.plot(self.wavelength_nm[first:last],
                                  edge_model(pixels, *result.edge.parameters), color='black',
                                  linewidth=1.2, label='fit')
                draw.append(axes.axvline(result.edge.edge_nm, color=MARK_COLOUR, linewidth=1.0,
                                         label='fitted edge'))
        if self.item.expected_edge_nm is not None:
            draw.append(axes.axvline(self.item.expected_edge_nm, color='#666666',
                                     linestyle='--', linewidth=1.0,
                                     label='where its neighbours put the edge'))
        axes.set_xlabel('Wavelength (nm)')
        axes.set_ylabel('Band signal (counts per column)')
        axes.set_xlim(self.wavelength_nm[0], self.wavelength_nm[-1])
        axes.relim()
        axes.autoscale_view(scalex=False)
        axes.legend(fontsize=7, loc='upper left')
        self.info_text.set_text(self.describe())
        self.figure.canvas.draw_idle()

    def describe(self):
        """The text beside the plots: why the frame is here, the automatic and the current fit."""
        item, result = self.item, self.result
        lines = [f'{item.frame.record.frame_name.kind}, centre '
                 f'{item.frame.record.frame_name.centre_nm} nm']
        if item.reasons:
            lines += ['flagged:'] + [f'  - {reason}' for reason in item.reasons]
        lines += ['', 'automatic: ' + self._edge_text(item.frame.result), '']
        if self.problem:
            lines += ['NOT USABLE: ' + self.problem]
        else:
            lines += ['now:       ' + self._edge_text(result)]
            if result is not None and result.edge is not None and \
                    item.expected_edge_nm is not None:
                lines += [f'           {result.edge.edge_nm - item.expected_edge_nm:+.2f} nm '
                          'from its neighbours']
        lines += ['', f'rows {self.first_row:.1f}-{self.last_row:.1f} at column '
                      f'{self.middle_column}, tilt {100 * self.rows_per_column:+.2f} rows per 100 '
                      'columns',
                  'fit columns: ' + ('the usual window round the first rise'
                                     if self.first_column is None else
                                     f'{self.first_column}-{self.last_column}')]
        wrapped = []
        for line in lines:
            wrapped += textwrap.wrap(line, 46, subsequent_indent='    ') or ['']
        return '\n'.join(wrapped)

    @staticmethod
    def _edge_text(result):
        if result is None or not result.band_found:
            return 'no band found'
        if result.edge is None:
            return f'no edge ({result.edge_failure})'
        return f'edge {result.edge.edge_nm:.3f} nm, width {result.edge.width_nm:.2f} nm'

    # ----- finishing
    def _finish(self, outcome):
        self.outcome = outcome
        self.on_finished(outcome)

    def accept(self):
        """Keep this fit. Refused (and said so) when the fit has no edge."""
        if self.result is None or self.result.edge is None:
            self.problem = self.problem or 'there is no edge to accept: change the region'
            self.info_text.set_text(self.describe() + '\n\nNothing to accept: no edge fitted.')
            self.figure.canvas.draw_idle()
            return
        self._finish(ACCEPTED)

    def keep_automatic(self):
        self._finish(KEPT)

    def stop(self):
        self._finish(STOPPED)


# ---------------------------------------------------------------------------- real windows

def _require_interactive_backend():
    import matplotlib
    backend = matplotlib.get_backend().lower()
    if backend in NON_INTERACTIVE_BACKENDS:
        raise RuntimeError(
            f"matplotlib's backend is '{backend}', which cannot open a window; run from a "
            'desktop session, or replay a saved choice with --overrides')


def interactive_reviewer(items):
    """The reviewer that opens the windows (see manual_review_session.review_session). Blocks
    until the person has finished; raises ReviewCancelled if they close the overview."""
    _require_interactive_backend()
    import matplotlib.pyplot as plt

    state = OverviewState(items)
    figure = plt.figure(figsize=(15, 9))
    overview = OverviewView(figure, state, on_finished=lambda: plt.close(figure))
    plt.show()
    if not state.started:
        raise ReviewCancelled('the overview was closed without starting the review')

    selections = {}
    marked = state.marked_items()
    for number, item in enumerate(marked, start=1):
        figure = plt.figure(figsize=(14, 9))
        view = FrameReviewView(figure, item, f'frame {number} of {len(marked)}',
                               on_finished=lambda _outcome, figure=figure: plt.close(figure))
        plt.show()
        if view.outcome == ACCEPTED:
            selections[item.name] = view.current_selection()
        elif view.outcome == STOPPED:
            break
    del overview
    return selections
