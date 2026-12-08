"""
The run files for calibrating a filter stage's edge motor against its cutoff edge, for the
`runfile` command. Every writer takes the stage (stages.py); the text below describes stage 1
(g1, g2 following, 'sg', files stage1_*.txt). Stage 2's files (stage2_*.txt) are the same with
g3, g4 following, 'sm' (which moves g3 and g4 only) and the stage's own offsets and set-up; the
g2 pinhole scans are stage 1's only; stage 2 has a g4 slit scan instead (stage2_g4_slit_scan.txt:
g4 alone through the narrowed TRIAX slit, g4_slit_scan_lines).

What is measured: the stage 1 edge (the laser-injection mirror's cleaved edge) seen on the CCD
through a broadband lamp spectrum, as g1 turns. The edge position against g1 steps calibrates g1;
the edge width against wavelength measures how sharp the cutoff is across the range (the
collimating lens's chromatic focus shift is expected to broaden it away from one wavelength).

g2 follows every g1 move. The edge is set by g1 alone, but g1 turned on its own also turns the
beam leaving stage 1: on 2026-11-17, g1 moved alone dimmed the light many times over within 20
steps and lost it entirely at 150. So each g1 move is paired with the g2 move that keeps the
pair matched, at the ratio the master calibration gives at that centre (d g2 / d g1 at fixed
wavelength, about -1). Stage 2's intermediate slit must be out, or its edge hides stage 1's.

The TRIAX entrance slit is wide (about 500 um). The filtered light reaches the slit as a spot
narrower than 200 um, so a wide slit passes all of it and neither moves nor blurs the edge,
while a 50 um slit clips the spot by an amount that changes with wavelength (lab-notebook
RAM-F5). The Ar-Hg axis references are the exception: they are taken at about 50 um, because
at 500 um the lamp lights a different part of the slit from the filtered light (RAM-F6).

The edge session's four run files, written to data/runfiles/ (per machine, not tracked):
- stage1_edge_walk.txt: at each centre wavelength, the TRIAX put so that wavelength lands mid-chip
  ('st' alone puts it on spectrometer_target_pixel, near the short-wavelength end, and the
  edge would leave the chip) and 'sg' to it, then frames at g1 offsets around it (default -20
  to +20 in 10s, about +/-9 nm), each approached from below, plus one frame with g1 at +150
  steps and one at -150 (edge-free frames, one each side: open and closed, whichever way the
  edge moves). g2 follows g1 throughout.
- stage1_single_steps.txt: at one centre, g1 in single steps over -20..+20 from below, then
  back down five single steps (step uniformity, sub-step precision, backlash), with g2
  following.
- stage1_repeatability.txt: at one centre, frames after returning to it in different ways,
  interleaved in cycles: nothing moved, the TRIAX alone away below and above and back, and the
  gratings alone ('sg') away below and above and back. Only one thing moves before each frame,
  so a change in the edge reading says which one does not return to the same place: the TRIAX
  (the frame's wavelength axis) or the gratings (the edge). Interleaving puts any slow drift
  of lamp or temperature into every kind of frame alike, and the still frames measure it. On
  2026-11-18 three visits to 800 nm read the edge at 803.07, 803.47 and 803.76 nm (RAM-F5).
- stage1_axis_references.txt: the Ar-Hg lamp in place of the halogen, slit at about 50 um, one
  frame at each centre's TRIAX position. The TRIAX's wavelength axis is off by a different
  amount at each position (up to about +/-0.13 nm, RAM-F3), and its zero can move between
  sessions (RAM-F1), so the analysis corrects each centre's edges with the argon lines in that
  centre's own frame. The TRIAX repeats a position to about 0.003 nm when it is reached the same
  way, which 'st' always does (from below).
And, for a later step with a pinhole in the beam (two files, one per pinhole position):
- stage1_g2_pinhole_stage2.txt (pinhole on stage 2's entrance port axis, the reference) and
  stage1_g2_pinhole_stage1.txt (pinhole at stage 1's exit port, a one-off cross-check): at each
  g2 centre, 'sg' there, then g2 alone in single steps across the pinhole (default -25..+25,
  from below), one frame per step. g1 stays where 'sg' put it, so the edge sits at the centre
  wavelength and the light passes on the long side of it. The CCD is the detector: the light
  through the pinhole against the g2 count is a window whose centre is where g2 points the beam
  through the pinhole's centre (pinhole_scan.py). g2 turns the beam about 0.6 mrad per step, so
  the beam crosses a 1 mm pinhole half a metre away in a few steps; the halogen beam is wider
  than that, and the scan traces its profile. The band also moves along the slit with g2 (about
  3-5 rows per step on 2026-11-18), so the frames must read the whole sensor (no camera ROI).
Frame names follow frame_names.py. 'allmotors' before each frame puts the grating positions into
the run log, 'rg' the TRIAX steps and 'ren' the slit width.

One TRIAX position per centre, in every file. Every file aims the TRIAX at a centre with the same
'st' wavelength, because the analysis applies an axis reference only to frames within a few TRIAX
steps of it (analysis.TRIAX_MATCH_TOLERANCE_STEPS): 0.1 nm is 11-12 steps, so files that differ by
it leave the edges uncorrected without a message. Every writer asks one object,
`chip_placement.st_wavelength_for_chip_centre(centre)`, for it: the ChipPlacement (computed from
the config and the master calibration) or CopiedTriaxPositions (the values of an existing edge
walk, `plan --triax-positions-from`, so a walk whose positions were kept or edited by hand sets
them for all the others).

The 'st' value is computed from the calibration in use, with no offset of its own: run every file
of a session from one `plan`, so they agree. The TRIAX positions of different sessions are not
meant to match (each session's axis references correct its own). The `frames without an axis
reference` gate check reports any edge frame whose TRIAX position no axis reference matched.

Bench set-up, the reasoning, and the steps by hand around these files (reference frames, the
laser-excited run): docs/stage1_edge_measurement.md. The analysis: `python -m filter_calibration
fit` (filter_calibration/__main__.py).
"""

import json
import os
from dataclasses import dataclass

import numpy as np

from .frame_names import (PINHOLE_POSITIONS, START_VISIT, STILL_VISIT, axis_reference_name,
                          edge_walk_name, g2_pinhole_scan_name, g4_slit_scan_name,
                          gratings_visit, repeatability_name, single_step_name, triax_visit)
from .stages import STAGE_1, STAGE_2, STAGES

REPOSITORY_DIRECTORY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUTPUT_DIRECTORY = os.path.join(REPOSITORY_DIRECTORY, 'data', 'runfiles')
# Inside the wavelength axis's fitted TRIAX range: 960 nm mid-chip lies just past the end of the
# line walks, and the lamp gives little light there (RAM-F10s), so it is not a default centre.
DEFAULT_TRIAX_CENTRES_NM = (720, 760, 800, 840, 880, 920)
CHIP_CENTRE_PIXEL = 512             # PIXIS 1024 columns
MICROSCOPE_CONFIG_PATH = os.path.join(REPOSITORY_DIRECTORY, 'microscope_config.json')
MASTER_CALIBRATION_PATH = os.path.join(REPOSITORY_DIRECTORY, 'calibration',
                                       'master_calibration_microsteps_32.json')
APPROACH_STEPS = 10                 # every frame position is reached by a positive move
SINGLE_STEP_REVERSE_STEPS = 5
REPEATABILITY_AWAY_CENTRES_NM = (720, 920)    # the ends of the edge walk: one below, one above
REPEATABILITY_CYCLES = 3
DEFAULT_G2_CENTRES_NM = (760, 840, 920)
G2_SCAN_HALF_RANGE_STEPS = 25
G2_SCAN_STEP = 1
DEFAULT_G4_CENTRES_NM = (760, 800, 840)
G4_SCAN_HALF_RANGE_STEPS = 10
G4_SCAN_STEP = 1
G4_SLIT_SET_UP = 'As the stage 2 edge walk (halogen lamp before stage 2, through the irises; ' \
                 'stage 2 intermediate slit in; laser off), with the TRIAX entrance slit ' \
                 'narrowed to ~50 um (set by hand first: men moves it by a relative amount).'
G4_MOVES_ALONE = 'g3 stays where sm puts it; g4 alone moves.'
PINHOLE_SET_UP = 'As the edge walk (halogen lamp, laser off, stage 2 intermediate slit out, ' \
                 'TRIAX slit ~500 um), plus a ~1 mm pinhole {position}; camera reading the ' \
                 'whole sensor (no ROI).'
ARGON_SET_UP = 'Ar-Hg lamp in place of the halogen, laser off, TRIAX slit ~50 um (set by hand ' \
               'first: men moves it by a relative amount).'

EDGE_RUN_KINDS = ('edge_walk', 'single_steps', 'repeatability', 'axis_references')


def run_file_names(stage=STAGE_1):
    """{kind: run file name} for a stage ('stage1_edge_walk.txt', ...); the g2 pinhole scans
    are stage 1's only."""
    names = {kind: f'{stage.name}_{kind}.txt' for kind in EDGE_RUN_KINDS}
    if stage is STAGE_1:
        names.update({f'g2_pinhole_{pinhole}': f'stage1_g2_pinhole_{pinhole}.txt'
                      for pinhole in PINHOLE_POSITIONS})
    if stage is STAGE_2:
        names['g4_slit_scan'] = 'stage2_g4_slit_scan.txt'
    return names


RUN_FILE_NAMES = run_file_names(STAGE_1)


def frame_lines(file_name):
    """Record the motor positions, name the file, take the frame."""
    return ['allmotors', f'filename {file_name}', 'acquire']


G2_MOVES_ALONE = 'g1 stays where sg puts it; g2 alone moves.'


def follower_follows_text(stage):
    return (f'{stage.follower_motor} follows every {stage.edge_motor} move (ratio from the master '
            'calibration).')


def header_lines(title, exposure_seconds, set_up=None, motion=None, stage=STAGE_1):
    """Comment lines, the exposure if given, and 'ren' so the run log records the slit width.
    set_up and motion default to the stage's set-up and its follower following."""
    lines = [f'# {title}',
             '# Written by python -m filter_calibration plan; procedure in '
             f'{stage.procedure_document}.',
             f'# {set_up if set_up is not None else stage.set_up}',
             f'# {motion if motion is not None else follower_follows_text(stage)}']
    if exposure_seconds is not None:
        lines += [f'acqtime {exposure_seconds}', 'nframe 1']
    return lines + ['ren']


@dataclass(frozen=True)
class ChipPlacement:
    """Where 'st' puts a wavelength on the chip, to aim the TRIAX so another lands mid-chip."""
    target_pixel: float         # spectrometer_target_pixel: where 'st' puts the wavelength
    nm_per_pixel: float         # wavelength increases with pixel

    def st_wavelength_for_chip_centre(self, centre_nm):
        return centre_nm - (CHIP_CENTRE_PIXEL - self.target_pixel) * self.nm_per_pixel


class CopiedTriaxPositions:
    """The 'st' wavelength each centre had in an existing edge walk run file, for every run file
    to aim the TRIAX at, in place of a ChipPlacement (same method, so the writers take either).

    A centre the file does not list falls back to `fallback_placement` and is recorded in
    `fallback_centres_nm`, for the plan's report."""

    def __init__(self, st_wavelength_by_centre_nm, fallback_placement):
        self.st_wavelength_by_centre_nm = dict(st_wavelength_by_centre_nm)
        self.fallback_placement = fallback_placement
        self.fallback_centres_nm = []

    def st_wavelength_for_chip_centre(self, centre_nm):
        if centre_nm in self.st_wavelength_by_centre_nm:
            return self.st_wavelength_by_centre_nm[centre_nm]
        if centre_nm not in self.fallback_centres_nm:
            self.fallback_centres_nm.append(centre_nm)
        return self.fallback_placement.st_wavelength_for_chip_centre(centre_nm)


def read_triax_positions(run_file_lines):
    """{centre nm: st wavelength} from the lines of an edge walk run file: each 'st <nm>' that is
    directly followed by a stage's move ('sg <centre>' or 'sm <centre>': the walk's
    'centre_lines'; the repeatability file's away-and-back 'st' pairs have none and are not
    read). Comments and blank lines are
    skipped. A centre listed twice with different values is an error."""
    commands = [line.strip() for line in run_file_lines
                if line.strip() and not line.strip().startswith('#')]
    positions = {}
    for command, next_command in zip(commands, commands[1:]):
        command_parts, next_parts = command.split(), next_command.split()
        move_commands = {stage.move_command for stage in STAGES.values()}
        if command_parts[0] != 'st' or len(command_parts) != 2 or \
                next_parts[0] not in move_commands or len(next_parts) != 2:
            continue
        centre_nm, st_nm = int(float(next_parts[1])), float(command_parts[1])
        if positions.setdefault(centre_nm, st_nm) != st_nm:
            raise ValueError(f"centre {centre_nm} nm has two 'st' values in the file: "
                             f'{positions[centre_nm]} and {st_nm}')
    return positions


def chip_placement_from_files(config_path=MICROSCOPE_CONFIG_PATH,
                              calibration_path=MASTER_CALIBRATION_PATH):
    """The ChipPlacement this machine's config and master calibration give."""
    with open(config_path) as file:
        target_pixel = json.load(file).get('spectrometer_target_pixel', 100)
    with open(calibration_path) as file:
        nm_per_pixel = json.load(file)['wavelength_axis']['nm_per_pixel']
    return ChipPlacement(float(target_pixel), float(nm_per_pixel))


@dataclass(frozen=True)
class GratingPair:
    """How a stage's follower motor follows its edge motor so the pair stays matched:
    follower offset = round(ratio * edge offset)."""
    follower_steps_per_edge_step: float
    stage: object = STAGE_1

    def follower_offset(self, edge_offset):
        return round(self.follower_steps_per_edge_step * edge_offset)

    def move_lines(self, edge_from, edge_to):
        """Jog lines taking the edge motor from one offset to another, with the follower
        following (the edge motor first, so the edge position is reached the same way; no
        follower line when it does not move)."""
        lines = [f'{self.stage.edge_motor} {edge_to - edge_from}']
        follower_move = self.follower_offset(edge_to) - self.follower_offset(edge_from)
        if follower_move:
            lines.append(f'{self.stage.follower_motor} {follower_move}')
        return lines


def follower_steps_per_edge_step(calibration, wavelength_nm, stage=STAGE_1):
    """d follower / d edge motor at a fixed wavelength (d g2 / d g1 for stage 1), from a master
    calibration's wl_to_<edge> and wl_to_<follower>."""
    edge, follower = stage.edge_motor, stage.follower_motor
    edge_steps_per_nm = np.polyval(np.polyder(calibration[stage.edge_entry][f'wl_to_{edge}']),
                                   wavelength_nm)
    follower_steps_per_nm = np.polyval(
        np.polyder(calibration[stage.follower_entry][f'wl_to_{follower}']), wavelength_nm)
    return float(follower_steps_per_nm / edge_steps_per_nm)


def grating_pair_from_calibration(centre_nm, calibration_path=MASTER_CALIBRATION_PATH,
                                  stage=STAGE_1):
    """The GratingPair at one wavelength, from the master calibration."""
    with open(calibration_path) as file:
        calibration = json.load(file)
    return GratingPair(follower_steps_per_edge_step(calibration, centre_nm, stage), stage)


def centre_lines(centre_nm, chip_placement, stage=STAGE_1):
    """Put the centre wavelength mid-chip and the stage's gratings at it ('sg' moves all four,
    'sm' stage 2's); log the TRIAX steps."""
    return [f'st {chip_placement.st_wavelength_for_chip_centre(centre_nm):.1f}',
            f'{stage.move_command} {centre_nm}', 'rg']


def _pair_of_stage(pair, stage):
    if pair.stage is not stage:
        raise ValueError(f'a {pair.stage.name} GratingPair given for {stage.name} run files')
    return pair


def edge_walk_lines(triax_centres_nm, chip_placement, grating_pair_at,
                    edge_offsets_steps=None, exposure_seconds=None, stage=STAGE_1):
    """Run file lines for the edge walk: at each centre, frames at each edge-motor offset
    (ascending, each reached from below; default the stage's walk_offsets_steps), then one
    edge-free frame each side. grating_pair_at(centre_nm) gives the GratingPair by which the
    follower follows the edge motor at that centre."""
    edge, follower = stage.edge_motor, stage.follower_motor
    offsets = sorted(edge_offsets_steps if edge_offsets_steps is not None
                     else stage.walk_offsets_steps)
    lines = header_lines(f'Stage {stage.number} edge walk: {edge} offsets at each TRIAX centre',
                         exposure_seconds, stage=stage)
    for centre_nm in triax_centres_nm:
        pair = _pair_of_stage(grating_pair_at(centre_nm), stage)
        lines += ['', f'# Centre {centre_nm} nm ({follower} follows at '
                      f'{pair.follower_steps_per_edge_step:.3f} steps per {edge} step)']
        lines += centre_lines(centre_nm, chip_placement, stage)
        lines += pair.move_lines(0, offsets[0] - APPROACH_STEPS)
        lines += pair.move_lines(offsets[0] - APPROACH_STEPS, offsets[0])
        position = offsets[0]
        for offset in offsets:
            if offset != position:
                lines += pair.move_lines(position, offset)
                position = offset
            lines += frame_lines(edge_walk_name(centre_nm, offset, stage))
        for edge_free_offset in (stage.edge_free_offset_steps, -stage.edge_free_offset_steps):
            lines += pair.move_lines(position, edge_free_offset)
            position = edge_free_offset
            lines += frame_lines(edge_walk_name(centre_nm, edge_free_offset, stage))
    return lines


def single_step_lines(centre_nm, chip_placement, grating_pair, half_range_steps=None,
                      reverse_steps=SINGLE_STEP_REVERSE_STEPS, exposure_seconds=None,
                      stage=STAGE_1):
    """Run file lines for single edge-motor steps over -half_range..+half_range from below
    (default the stage's single_step_half_range_steps), then reverse_steps single steps back
    down, with the follower following by grating_pair. Names carry a sequence number, since the
    way back revisits positions."""
    edge, follower = stage.edge_motor, stage.follower_motor
    grating_pair = _pair_of_stage(grating_pair, stage)
    if half_range_steps is None:
        half_range_steps = stage.single_step_half_range_steps
    lines = header_lines(f'Stage {stage.number} single {edge} steps at {centre_nm} nm, then back '
                         'down', exposure_seconds, stage=stage)
    lines += ['', f'# {follower} follows at {grating_pair.follower_steps_per_edge_step:.3f} '
                  f'steps per {edge} step']
    lines += centre_lines(centre_nm, chip_placement, stage)
    lines += grating_pair.move_lines(0, -half_range_steps - APPROACH_STEPS)
    lines += grating_pair.move_lines(-half_range_steps - APPROACH_STEPS, -half_range_steps)
    position = -half_range_steps
    moves = [1] * (2 * half_range_steps) + [-1] * reverse_steps
    sequence = 0
    lines += frame_lines(single_step_name(centre_nm, sequence, position, stage))
    for move in moves:
        lines += grating_pair.move_lines(position, position + move)
        position += move
        sequence += 1
        lines += frame_lines(single_step_name(centre_nm, sequence, position, stage))
    return lines


def repeatability_lines(centre_nm, chip_placement, away_centres_nm=REPEATABILITY_AWAY_CENTRES_NM,
                        cycles=REPEATABILITY_CYCLES, exposure_seconds=None, stage=STAGE_1):
    """Run file lines for returning to one centre in different ways, one thing moved per frame.

    A start frame, then in each cycle: a frame with nothing moved; for each away centre, the
    TRIAX alone there and back, then a frame; for each away centre, the stage's gratings alone
    (its move command, 'sg' or 'sm') there and back, then a frame. The gratings stay where that
    move puts them (no offsets), so it alone sets them. 'rg' after each TRIAX return logs its
    steps."""
    move = stage.move_command
    centre_st_nm = chip_placement.st_wavelength_for_chip_centre(centre_nm)
    lines = header_lines(f'Stage {stage.number} edge repeatability at {centre_nm} nm: one thing '
                         'moved per frame', exposure_seconds, stage=stage)
    lines += ['', '# Start'] + centre_lines(centre_nm, chip_placement, stage)
    lines += frame_lines(repeatability_name(centre_nm, 0, START_VISIT, stage))
    for cycle in range(1, cycles + 1):
        lines += ['', f'# Cycle {cycle}']
        lines += frame_lines(repeatability_name(centre_nm, cycle, STILL_VISIT, stage))
        for away_nm in away_centres_nm:
            lines += [f'st {chip_placement.st_wavelength_for_chip_centre(away_nm):.1f}',
                      f'st {centre_st_nm:.1f}', 'rg']
            lines += frame_lines(repeatability_name(centre_nm, cycle, triax_visit(away_nm),
                                                    stage))
        for away_nm in away_centres_nm:
            lines += [f'{move} {away_nm}', f'{move} {centre_nm}']
            lines += frame_lines(repeatability_name(centre_nm, cycle, gratings_visit(away_nm),
                                                    stage))
    return lines


def axis_reference_lines(triax_centres_nm, chip_placement, exposure_seconds=None, stage=STAGE_1):
    """Run file lines for one Ar-Hg frame at each centre's TRIAX position (the gratings do not
    matter: the lamp light reaches the TRIAX without passing the edge, RAM-F5)."""
    lines = header_lines('Ar-Hg axis references at each centre\'s TRIAX position',
                         exposure_seconds, set_up=ARGON_SET_UP, stage=stage)
    for centre_nm in triax_centres_nm:
        lines += ['', f'# Centre {centre_nm} nm',
                  f'st {chip_placement.st_wavelength_for_chip_centre(centre_nm):.1f}', 'rg']
        lines += frame_lines(axis_reference_name(centre_nm, stage))
    return lines


def g2_pinhole_scan_lines(pinhole, centres_nm, chip_placement,
                          half_range_steps=G2_SCAN_HALF_RANGE_STEPS, step=G2_SCAN_STEP,
                          exposure_seconds=None):
    """Run file lines for the g2 pinhole scan: at each centre, 'sg' there, then g2 alone from
    -half_range to +half_range in steps of `step`, each position reached from below, one frame
    at each. Ends with 'sg' at the last centre, so g2 is left matched to g1."""
    lines = header_lines(f'Stage 1 g2 pinhole scan, pinhole {PINHOLE_POSITIONS[pinhole]}',
                         exposure_seconds,
                         set_up=PINHOLE_SET_UP.format(position=PINHOLE_POSITIONS[pinhole]),
                         motion=G2_MOVES_ALONE)
    offsets = list(range(-half_range_steps, half_range_steps + 1, step))
    for centre_nm in centres_nm:
        lines += ['', f'# Centre {centre_nm} nm'] + centre_lines(centre_nm, chip_placement)
        lines += [f'g2 {offsets[0] - APPROACH_STEPS}', f'g2 {APPROACH_STEPS}']
        position = offsets[0]
        for offset in offsets:
            if offset != position:
                lines.append(f'g2 {offset - position}')
                position = offset
            lines += frame_lines(g2_pinhole_scan_name(pinhole, centre_nm, offset))
    if centres_nm:
        lines += ['', '# Leave g2 matched to g1', f'sg {centres_nm[-1]}']
    return lines


def g4_slit_scan_lines(centres_nm, chip_placement, half_range_steps=G4_SCAN_HALF_RANGE_STEPS,
                       step=G4_SCAN_STEP, exposure_seconds=None):
    """Run file lines for the g4 slit scan (stage 2): at each centre, 'sm' there, then g4 alone
    from -half_range to +half_range in steps of `step`, each position reached from below, one
    frame at each, with the TRIAX slit narrowed so it acts as the aperture: the light through it
    against the g4 count is a window whose centre is g4's best pointing at that wavelength
    (g4_slit_analysis.py). Ends with 'sm' at the last centre, so g4 is left matched to g3."""
    lines = header_lines('Stage 2 g4 slit scan: g4 alone through the narrowed TRIAX slit',
                         exposure_seconds, set_up=G4_SLIT_SET_UP, motion=G4_MOVES_ALONE,
                         stage=STAGE_2)
    offsets = list(range(-half_range_steps, half_range_steps + 1, step))
    for centre_nm in centres_nm:
        lines += ['', f'# Centre {centre_nm} nm'] + centre_lines(centre_nm, chip_placement,
                                                                   STAGE_2)
        lines += [f'g4 {offsets[0] - APPROACH_STEPS}', f'g4 {APPROACH_STEPS}']
        position = offsets[0]
        for offset in offsets:
            if offset != position:
                lines.append(f'g4 {offset - position}')
                position = offset
            lines += frame_lines(g4_slit_scan_name(centre_nm, offset))
    if centres_nm:
        lines += ['', '# Leave g4 matched to g3', f'sm {centres_nm[-1]}']
    return lines


def write_run_file(lines, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as run_file:
        run_file.write('\n'.join(lines) + '\n')
    frames = sum(line == 'acquire' for line in lines)
    print(f'Wrote {path} ({frames} frames)')


def write_all_run_files(output_directory, centres_nm, single_step_centre_nm,
                        repeatability_centre_nm, repeatability_cycles, exposure_seconds,
                        axis_exposure_seconds, chip_placement=None,
                        grating_pair_at=grating_pair_from_calibration,
                        g2_centres_nm=DEFAULT_G2_CENTRES_NM,
                        g2_half_range_steps=G2_SCAN_HALF_RANGE_STEPS, g2_step=G2_SCAN_STEP,
                        g2_exposure_seconds=None, triax_positions_from=None, stage=STAGE_1,
                        g4_centres_nm=DEFAULT_G4_CENTRES_NM,
                        g4_half_range_steps=G4_SCAN_HALF_RANGE_STEPS, g4_exposure_seconds=None):
    """Write every run file of a stage (run_file_names(stage)); returns {kind: path}.
    grating_pair_at(centre_nm, stage) gives the follower's pairing; the g2 pinhole scans are
    written for stage 1 only, the g4 slit scan for stage 2 only.

    triax_positions_from: path of an edge walk run file whose 'st' values every file copies (see
    the module docstring). It is read whole before anything is written, so it may be the walk
    this call is about to replace."""
    chip_placement = chip_placement or chip_placement_from_files()
    if triax_positions_from is not None:
        with open(triax_positions_from) as walk_file:
            copied_positions = read_triax_positions(walk_file.read().splitlines())
        chip_placement = CopiedTriaxPositions(copied_positions, chip_placement)
    pair_at = lambda centre_nm: grating_pair_at(centre_nm, stage=stage)    # noqa: E731
    run_file_lines = {
        'edge_walk': edge_walk_lines(centres_nm, chip_placement, pair_at,
                                     exposure_seconds=exposure_seconds, stage=stage),
        'single_steps': single_step_lines(single_step_centre_nm, chip_placement,
                                          pair_at(single_step_centre_nm),
                                          exposure_seconds=exposure_seconds, stage=stage),
        'repeatability': repeatability_lines(repeatability_centre_nm, chip_placement,
                                             cycles=repeatability_cycles,
                                             exposure_seconds=exposure_seconds, stage=stage),
        'axis_references': axis_reference_lines(centres_nm, chip_placement,
                                                exposure_seconds=axis_exposure_seconds,
                                                stage=stage),
    }
    if stage is STAGE_1:
        for pinhole in PINHOLE_POSITIONS:
            run_file_lines[f'g2_pinhole_{pinhole}'] = g2_pinhole_scan_lines(
                pinhole, g2_centres_nm, chip_placement, g2_half_range_steps, g2_step,
                exposure_seconds=g2_exposure_seconds)
    if stage is STAGE_2:
        run_file_lines['g4_slit_scan'] = g4_slit_scan_lines(
            g4_centres_nm, chip_placement, g4_half_range_steps,
            exposure_seconds=g4_exposure_seconds)
    names = run_file_names(stage)
    paths = {}
    for kind, lines in run_file_lines.items():
        paths[kind] = os.path.join(output_directory, names[kind])
        write_run_file(lines, paths[kind])
    if triax_positions_from is not None:
        copied_text = ', '.join(f'{centre} nm -> st {st_nm:.1f}' for centre, st_nm
                                in sorted(chip_placement.st_wavelength_by_centre_nm.items()))
        fallback_text = (f'; not in that file, computed from the chip placement: '
                         f'{sorted(chip_placement.fallback_centres_nm)}'
                         if chip_placement.fallback_centres_nm else '')
        print(f'[triax_positions] copied from {triax_positions_from}: {copied_text}'
              f'{fallback_text}')
    return paths
