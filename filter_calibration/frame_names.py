"""
The names of the edge frames of both filter stages: written by the run files, read back by the
analysis.

A saved frame does not record the grating positions (the run log does, in 'allmotors'), so its
name says what kind of frame it is and where it was taken. Formatting and parsing live together
here, so every name a run file writes is one the analysis can read. The prefix is the stage
(s1, s2) and the motor in an offset is that stage's edge motor (stages.py):

    edge walk        s1edge_t800_g1m020            centre 800 nm, g1 20 steps below 'sg 800'
                     s2edge_t800_g3p002            stage 2: g3 2 steps above 'sm 800'
    single steps     s1step_t800_n007_g1m013       the 7th single step, g1 at -13
    repeatability    s1rep_t800_c2_triax_from720   cycle 2, after the TRIAX alone went to the
                                                   720 nm centre and back (visits: start, still,
                                                   triax_from<nm>, gratings_from<nm>)
    axis reference   s1axis_t800_arhg              Ar-Hg frame at the TRIAX position of centre 800
    g2 pinhole scan  s1g2_stage2_t800_g2m012       pinhole on stage 2's entrance axis (stage2) or
                                                   at stage 1's exit (stage1); g2 12 steps below
                                                   'sg 800', g1 where 'sg 800' put it (stage 1
                                                   only)
    g4 slit scan     s2g4slit_t800_g4m003          g4 alone 3 steps below 'sm 800', TRIAX slit
                                                   narrowed (stage 2 only)
    reference        s1ref_<anything>              taken by hand (slit series, dark, check pair)

Names are lower case: typed commands are lower-cased by the application.
"""

import re
from dataclasses import dataclass

from .stages import STAGE_1, STAGES

EDGE_WALK = 'edge_walk'
SINGLE_STEP = 'single_step'
REPEATABILITY = 'repeatability'
AXIS_REFERENCE = 'axis_reference'
G2_PINHOLE_SCAN = 'g2_pinhole_scan'
G4_SLIT_SCAN = 'g4_slit_scan'
REFERENCE = 'reference'

START_VISIT = 'start'
STILL_VISIT = 'still'
TRIAX_VISIT_PREFIX = 'triax_from'
GRATINGS_VISIT_PREFIX = 'gratings_from'

_STAGE = r's(?P<stage>\d)'
_OFFSET = r'(?P<motor>g\d)([mp])(\d{3})'
_G2_OFFSET = r'g2([mp])(\d{3})'
PINHOLE_POSITIONS = {
    'stage2': "on stage 2's entrance port axis",
    'stage1': "at stage 1's exit port",
}
_PATTERNS = {
    EDGE_WALK: re.compile(rf'^{_STAGE}edge_t(?P<centre>\d+)_{_OFFSET}$'),
    SINGLE_STEP: re.compile(rf'^{_STAGE}step_t(?P<centre>\d+)_n(?P<sequence>\d+)_{_OFFSET}$'),
    REPEATABILITY: re.compile(
        rf'^{_STAGE}rep_t(?P<centre>\d+)_c(?P<sequence>\d+)_(?P<visit>[a-z0-9_]+)$'),
    AXIS_REFERENCE: re.compile(rf'^{_STAGE}axis_t(?P<centre>\d+)_arhg$'),
    G2_PINHOLE_SCAN: re.compile(rf'^s1g2_(?P<pinhole>{"|".join(PINHOLE_POSITIONS)})'
                                rf'_t(?P<centre>\d+)_{_G2_OFFSET}$'),
    G4_SLIT_SCAN: re.compile(r'^s(?P<stage>2)g4slit_t(?P<centre>\d+)_g4([mp])(\d{3})$'),
    REFERENCE: re.compile(rf'^{_STAGE}ref_[a-z0-9_]+$'),
}


@dataclass(frozen=True)
class FrameName:
    """What a frame's name says about it. Fields a kind does not use are None."""
    name: str
    kind: str
    centre_nm: int = None
    edge_offset_steps: int = None   # edge-motor steps from where the stage's move put it
    sequence: int = None            # single-step number, or repeatability cycle
    visit: str = None               # repeatability: start, still, triax_from<nm>, gratings_from<nm>
    follower_offset_steps: int = None   # g2 pinhole or g4 slit scan: follower steps from where
                                        # the stage's move ('sg', 'sm') put it
    pinhole: str = None             # g2 pinhole scan: where the pinhole was (PINHOLE_POSITIONS)
    stage: int = 1                  # the filter stage (stages.py)

    @property
    def is_edge_free(self):
        """An edge-walk frame with the edge motor moved well off the edge (open or closed)."""
        return self.kind == EDGE_WALK and \
            abs(self.edge_offset_steps) >= STAGES[self.stage].edge_free_threshold_steps

    @property
    def visit_kind(self):
        """Repeatability: what moved before the frame ('start', 'still', 'triax', 'gratings')."""
        if self.visit is None:
            return None
        for prefix, label in ((TRIAX_VISIT_PREFIX, 'triax'), (GRATINGS_VISIT_PREFIX, 'gratings')):
            if self.visit.startswith(prefix):
                return label
        return self.visit



def offset_label(offset_steps):
    """'p010' for +10 steps, 'm020' for -20: file names stay lower case and sign-safe."""
    return f"{'m' if offset_steps < 0 else 'p'}{abs(offset_steps):03d}"


def edge_walk_name(centre_nm, edge_offset_steps, stage=STAGE_1):
    return (f'{stage.frame_prefix}edge_t{centre_nm}_'
            f'{stage.edge_motor}{offset_label(edge_offset_steps)}')


def single_step_name(centre_nm, sequence, edge_offset_steps, stage=STAGE_1):
    return (f'{stage.frame_prefix}step_t{centre_nm}_n{sequence:03d}_'
            f'{stage.edge_motor}{offset_label(edge_offset_steps)}')


def repeatability_name(centre_nm, cycle, visit, stage=STAGE_1):
    return f'{stage.frame_prefix}rep_t{centre_nm}_c{cycle}_{visit}'


def triax_visit(away_centre_nm):
    return f'{TRIAX_VISIT_PREFIX}{away_centre_nm}'


def gratings_visit(away_centre_nm):
    return f'{GRATINGS_VISIT_PREFIX}{away_centre_nm}'


def axis_reference_name(centre_nm, stage=STAGE_1):
    return f'{stage.frame_prefix}axis_t{centre_nm}_arhg'


def g4_slit_scan_name(centre_nm, follower_offset_steps):
    return f's2g4slit_t{centre_nm}_g4{offset_label(follower_offset_steps)}'


def g2_pinhole_scan_name(pinhole, centre_nm, follower_offset_steps):
    if pinhole not in PINHOLE_POSITIONS:
        raise ValueError(f'pinhole must be one of {list(PINHOLE_POSITIONS)}, not {pinhole!r}')
    return f's1g2_{pinhole}_t{centre_nm}_g2{offset_label(follower_offset_steps)}'


def parse_frame_name(name):
    """The FrameName for a frame name, or None if it is not an edge frame of a known stage (an
    offset must name that stage's edge motor)."""
    for kind, pattern in _PATTERNS.items():
        match = pattern.match(name)
        if match is None:
            continue
        fields = match.groupdict()
        stage_number = int(fields.get('stage') or 1)
        if stage_number not in STAGES:
            return None
        if fields.get('motor') is not None and \
                fields['motor'] != STAGES[stage_number].edge_motor:
            return None
        offset = None
        if kind in (EDGE_WALK, SINGLE_STEP, G2_PINHOLE_SCAN, G4_SLIT_SCAN):
            sign_letter, digits = match.groups()[-2:]
            offset = (-1 if sign_letter == 'm' else 1) * int(digits)
        return FrameName(stage=stage_number,
            name=name, kind=kind,
            centre_nm=int(fields['centre']) if 'centre' in fields else None,
            edge_offset_steps=offset if kind in (EDGE_WALK, SINGLE_STEP) else None,
            sequence=int(fields['sequence']) if fields.get('sequence') else None,
            visit=fields.get('visit'),
            follower_offset_steps=offset if kind in (G2_PINHOLE_SCAN, G4_SLIT_SCAN) else None,
            pinhole=fields.get('pinhole'))
    return None
