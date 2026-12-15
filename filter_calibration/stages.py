"""
The two filter stages, described once: which gratings each has, how it is moved, what the
analysis can expect of it. Every part of filter_calibration that differs between the stages reads
it from here: frame and run file names, the run files' moves, the master calibration entries, the
band-row analysis, the gate limits, the calibration history file.

Each stage is a double grating pair. The edge motor sets where the stage's cutoff edge sits; the
follower motor turns the second grating so the beam leaves the stage pointing the same way, and
moves with the edge motor at the pairing ratio of the calibration in use.

- Stage 1 (g1, g2): its edge is the laser-injection mirror's cleaved edge. A periscope after it
  turns its dispersion plane vertical, so the band's row is analysed against g1 and g2
  (band_row_tracks_pointing). It barely moves with g2 (RAM-F11s): g2's pointing is measured by
  the aperture scan (fit-g2), not the row. `sg` moves all four gratings to a wavelength.
- Stage 2 (g3, g4): its edge is its intermediate slit. It sends its light into the TRIAX in the
  plane, with no periscope, so g4's pointing is not expected to move the band along the slit.
  It has 300 grooves/mm gratings on motors geared for 1200 grooves/mm, so one step moves its edge
  about 2.1 nm (stage 1: about 0.44 nm). `sm` moves g3 and g4 only. Its calibration is taken with
  the lamp in the straight section before stage 2, bypassing stage 1, so stage 1's edge cannot
  clip it (docs/how_to_calibrate.md, section 5).

`limit_overrides` changes EdgeCheckLimits (calibration_checks.py) for a stage; stage 1 uses the
defaults, which were set on stage 1 sessions.

Pure: no imports from the rest of the package.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class StageDescription:
    number: int
    edge_motor: str                     # sets the cutoff edge
    follower_motor: str                 # turns with it, keeping the beam's pointing
    move_command: str                   # the command that puts both at a wavelength
    nominal_nm_per_step: float          # the edge's move per edge-motor step (sign included)
    band_row_tracks_pointing: bool      # analyse the band's row against the motors (stage 1)
    walk_offsets_steps: tuple           # edge walk: edge-motor offsets round each centre
    edge_free_offset_steps: int         # edge walk: the open and closed frames, either side
    single_step_half_range_steps: int   # single steps: from -this to +this
    set_up: str                         # the bench set-up the run files state
    procedure_document: str             # where the bench procedure is written
    limit_overrides: dict = field(default_factory=dict)

    @property
    def name(self):
        return f'stage{self.number}'

    @property
    def frame_prefix(self):
        return f's{self.number}'

    @property
    def edge_entry(self):
        """The master calibration group of the edge motor ('manual_g1')."""
        return f'manual_{self.edge_motor}'

    @property
    def follower_entry(self):
        return f'manual_{self.follower_motor}'

    @property
    def edge_free_threshold_steps(self):
        """An edge-walk offset at least this large is an edge-free (open or closed) frame."""
        return (2 * self.edge_free_offset_steps) // 3

    @property
    def history_file_name(self):
        return f'{self.name}_edge_calibration_history.json'


STAGE_1 = StageDescription(
    number=1, edge_motor='g1', follower_motor='g2', move_command='sg',
    nominal_nm_per_step=-0.44, band_row_tracks_pointing=True,
    walk_offsets_steps=(-20, -10, 0, 10, 20), edge_free_offset_steps=150,
    single_step_half_range_steps=20,
    set_up='Lamp at the sample, laser off, stage 2 intermediate slit removed, TRIAX slit ~500 um.',
    procedure_document='docs/stage1_edge_measurement.md')

STAGE_2 = StageDescription(
    number=2, edge_motor='g3', follower_motor='g4', move_command='sm',
    nominal_nm_per_step=2.1, band_row_tracks_pointing=False,
    walk_offsets_steps=(-4, -3, -2, -1, 0, 1, 2, 3, 4), edge_free_offset_steps=30,
    single_step_half_range_steps=6,
    set_up='Halogen lamp in the straight section before stage 2 (bypassing stage 1), aligned '
           "through the two irises on stage 2's entrance axis; stage 2 intermediate slit in; "
           'laser off; TRIAX slit ~500 um.',
    procedure_document='docs/how_to_calibrate.md, section 5',
    limit_overrides={'slope_range_nm_per_step': (1.0, 4.0),
                     # no pass line until real sessions measure the g3 drive's scatter; the
                     # fail line stays at stage 1's 0.30 nm (DECISIONS §5)
                     'fit_rms_pass_nm': None})

STAGES = {stage.number: stage for stage in (STAGE_1, STAGE_2)}


def stage_numbered(number):
    """The StageDescription for 1 or 2 (KeyError for any other)."""
    return STAGES[int(number)]
