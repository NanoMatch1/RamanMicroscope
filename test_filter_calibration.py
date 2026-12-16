"""
Unit tests for filter_calibration: the stage 1 edge (g1) calibration.

Most tests build a session on disk without the application: the run files are "played" by a
small interpreter (play_run_file) that keeps track of the motor counts, the TRIAX and the slit
the way the application does, writes a run log in the application's format, and saves each
frame from a SimulatedFilterBench. The analysis must then recover the bench's true calibration.
The full workflow through the application (the real runfile command in simulate mode) is in
test_headless_simulation.py.

Run: python -m pytest test_filter_calibration.py -q
"""

import glob
import json
import os
import shutil
import tempfile

import numpy as np
import pytest
from scipy.special import ndtr

from filter_calibration import frame_names, run_files
from filter_calibration.__main__ import main as filter_calibration_main
from filter_calibration.analysis import analyse_session
from filter_calibration.axis_reference import measure_axis_reference
from filter_calibration.calibration_checks import run_edge_checks
from filter_calibration.edge_fit import analyse_edge_frame, attempt_edge_fit, fit_edge
from filter_calibration.session import read_session
from filter_calibration.simulated_bench import (ARGON_MERCURY, HALOGEN, STAGE_2_BENCH,
                                                SimulatedFilterBench)
from filter_calibration.stages import STAGE_1, STAGE_2
from wavelength_calibration import run_frames
from wavelength_calibration.calibration_checks import FAIL, PASS, WARN

MASTER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'calibration',
                           'master_calibration_microsteps_32.json')
CHIP_PLACEMENT = run_files.ChipPlacement(target_pixel=100, nm_per_pixel=0.0774)
IMAGE_HEIGHT = 200
SMALL_BENCH = dict(band_row=120.0, argon_rows=(40, 180))


def load_master():
    with open(MASTER_PATH) as master_file:
        return json.load(master_file)


def frame_axis_nm(st_wavelength_nm, columns=1024):
    """The axis 'st X' gives: X on the target pixel, nm_per_pixel per column."""
    return st_wavelength_nm + (np.arange(columns) - CHIP_PLACEMENT.target_pixel) * \
        CHIP_PLACEMENT.nm_per_pixel


class RunFilePlayer:
    """Plays run file lines as the application would, for the commands the run files use."""

    def __init__(self, bench, data_directory, log_directory, master, slit_width_um=500,
                 use_run_folders=False, stage=STAGE_1, with_identity=False):
        """use_run_folders: save each log's frames in its own run folder and name it in the log's
        header, as `runfile` does; otherwise in data_directory/<frame name>/ with no header line,
        as the logs from before run folders existed. with_identity: each frame carries its
        identity (metadata 'run'), as frames saved since 2026-12-09 do."""
        self.bench, self.data_directory, self.log_directory = bench, data_directory, log_directory
        self.use_run_folders = use_run_folders
        self.with_identity = with_identity
        self.tracker = run_frames.RunStateTracker()
        self.run_id = None
        self.frames_directory = data_directory
        self.master = master
        self.stage = stage          # whose edge and follower motors the bench reads
        self.motor_counts = {'g1': 0, 'g2': 0, 'g3': 0, 'g4': 0}
        self.st_wavelength_nm = 800.0
        self.slit_width_um = slit_width_um
        self.pending_name = None
        self.clock = 0

    def triax_steps(self):
        return int(round(self.st_wavelength_nm * 128))

    def play(self, lines, log_name):
        log_path = os.path.join(self.log_directory, log_name)
        self.run_id = run_frames.run_folder_name(log_path)
        self.tracker = run_frames.RunStateTracker()
        if self.use_run_folders:
            self.frames_directory = run_frames.run_frames_directory(log_path)
        with open(log_path, 'w') as log:
            log.write(f'# run file: {log_name}\n')
            if self.use_run_folders:
                log.write(f'# {run_frames.data_folder_header_line(log_path)}\n')
            for line in lines:
                if not line.strip() or line.startswith('#'):
                    continue
                result = self._run(line.strip())
                self.tracker.update(line.strip(), f'{result}')
                self.clock += 1
                log.write(f'2026-12-01T10:{self.clock // 60:02d}:{self.clock % 60:02d}\t{line}\t'
                          f'{result}\n')
        return log_path

    def _run(self, line):
        command, _, argument = line.partition(' ')
        if command == 'st':
            self.st_wavelength_nm = float(argument)
            return True
        if command in ('sg', 'sm'):         # sg moves all four gratings, sm g3 and g4
            for motor in ('g1', 'g2', 'g3', 'g4') if command == 'sg' else ('g3', 'g4'):
                self.motor_counts[motor] = int(round(np.polyval(
                    self.master[f'manual_{motor}'][f'wl_to_{motor}'], float(argument))))
            return True
        if command in ('g1', 'g2', 'g3', 'g4'):
            self.motor_counts[command] += int(argument)
            return None
        if command == 'rg':
            return self.triax_steps()
        if command == 'ren':
            return self.slit_width_um
        if command == 'allmotors':
            return dict(self.motor_counts)
        if command == 'filename':
            self.pending_name = argument
            return None
        if command == 'acquire':
            self._save_frame()
            return None
        return True                 # acqtime, nframe

    def _save_frame(self):
        name = self.pending_name
        folder = os.path.join(self.frames_directory, name)
        os.makedirs(folder, exist_ok=True)
        index = len(os.listdir(folder))
        axis = frame_axis_nm(self.st_wavelength_nm)
        image = self.bench.image(self.motor_counts[self.stage.edge_motor], axis,
                                 self.triax_steps(), image_height=IMAGE_HEIGHT,
                                 follower_count=self.motor_counts[self.stage.follower_motor])
        metadata = {'_current_parameters': {'acquisition_time': 1.0, 'filename': name}}
        if self.with_identity:
            metadata['run'] = run_frames.frame_identity(self.run_id, None, name, index,
                                                        self.tracker.state())
        # uncompressed: np.load reads it the same, and compressing noise took a third of the
        # time of a simulated session
        np.savez(os.path.join(folder, f'{name}_{index:06d}.npz'), image=image,
                 wavelength=axis, metadata=json.dumps(metadata))


@pytest.fixture
def workspace():
    directory = tempfile.mkdtemp(prefix='filter_calibration_test_')
    paths = {name: os.path.join(directory, name) for name in ('data', 'logs', 'reports',
                                                              'calibration')}
    for path in paths.values():
        os.makedirs(path)
    yield paths
    shutil.rmtree(directory, ignore_errors=True)


def play_session(workspace, bench, centres=(760, 800, 840), with_axis_references=True,
                 with_steps=True, with_repeatability=True):
    """Play a small session; returns the run log paths."""
    master = load_master()
    player = RunFilePlayer(bench, workspace['data'], workspace['logs'], master)
    grating_pair_at = lambda centre: run_files.GratingPair(
        run_files.follower_steps_per_edge_step(master, centre))
    logs = [player.play(run_files.edge_walk_lines(centres, CHIP_PLACEMENT, grating_pair_at,
                                                  exposure_seconds=1.0), 'walk.txt')]
    if with_steps:
        logs.append(player.play(run_files.single_step_lines(
            800, CHIP_PLACEMENT, grating_pair_at(800), half_range_steps=4, reverse_steps=2),
            'steps.txt'))
    if with_repeatability:
        logs.append(player.play(run_files.repeatability_lines(800, CHIP_PLACEMENT, cycles=1),
                                'repeatability.txt'))
    if with_axis_references:
        bench.lamp, player.slit_width_um = ARGON_MERCURY, 50
        logs.append(player.play(run_files.axis_reference_lines(centres, CHIP_PLACEMENT),
                                'axis.txt'))
        bench.lamp, player.slit_width_um = HALOGEN, 500
    return logs


def analyse(workspace, logs):
    return analyse_session(read_session(logs, workspace['data']), load_master())


def verdicts(check_results):
    return {result.name: result.verdict for result in check_results}


# ---------------------------------------------------------------------------- frame names

def test_every_name_the_run_files_write_parses_back():
    master = load_master()
    pair_at = lambda centre: run_files.GratingPair(run_files.follower_steps_per_edge_step(master, centre))
    all_lines = (run_files.edge_walk_lines([720, 800], CHIP_PLACEMENT, pair_at)
                 + run_files.single_step_lines(800, CHIP_PLACEMENT, pair_at(800))
                 + run_files.repeatability_lines(800, CHIP_PLACEMENT)
                 + run_files.axis_reference_lines([720, 800], CHIP_PLACEMENT))
    names = [line.split()[1] for line in all_lines if line.startswith('filename ')]
    parsed = [frame_names.parse_frame_name(name) for name in names]
    assert None not in parsed
    kinds = {frame_name.kind for frame_name in parsed}
    assert kinds == {frame_names.EDGE_WALK, frame_names.SINGLE_STEP, frame_names.REPEATABILITY,
                     frame_names.AXIS_REFERENCE}
    walk = [frame_name for frame_name in parsed if frame_name.kind == frame_names.EDGE_WALK]
    assert sorted({frame_name.edge_offset_steps for frame_name in walk}) == \
        [-150, -20, -10, 0, 10, 20, 150]
    visits = {frame_name.visit_kind for frame_name in parsed
              if frame_name.kind == frame_names.REPEATABILITY}
    assert visits == {'start', 'still', 'triax', 'gratings'}


def test_every_run_file_logs_the_slit_width_before_its_first_frame():
    for lines in (run_files.edge_walk_lines([800], CHIP_PLACEMENT, lambda centre:
                                            run_files.GratingPair(-1.0)),
                  run_files.axis_reference_lines([800], CHIP_PLACEMENT)):
        assert lines.index('ren') < lines.index('acquire')


# ---------------------------------------------------------------------------- one frame

def test_edge_fit_finds_the_simulated_edge_on_the_frame_axis():
    bench = SimulatedFilterBench(**SMALL_BENCH)
    axis = frame_axis_nm(768.0)
    triax_steps = 98304
    image = bench.image(5, axis, triax_steps, image_height=IMAGE_HEIGHT)
    closed = bench.image(-150, axis, triax_steps, image_height=IMAGE_HEIGHT)
    result = analyse_edge_frame(image, axis, closed)
    expected_on_axis = bench.true_edge_nm(5) + bench.axis_error_nm(triax_steps)
    assert result.band_found
    assert result.edge.edge_nm == pytest.approx(expected_on_axis, abs=0.02)
    assert result.edge.width_nm == pytest.approx(bench.edge_width_nm, abs=0.1)
    assert result.band_row_at_centre == pytest.approx(bench.band_row, abs=3)


def synthetic_band_signal(axis, edge_nm, height=20000.0, red_gradient=0.0, blue_gradient=0.0,
                          blue_level=0.0, noise=50.0, width_nm=0.8, seed=1):
    """A band signal: the edge model in nm (gradients in counts per nm), plus noise."""
    offset = axis - edge_nm
    step = ndtr(offset / (width_nm / 2.3548))
    signal = blue_level + blue_gradient * offset * (1 - step) + \
        (height + red_gradient * offset) * step
    return signal + np.random.default_rng(seed).normal(0, noise, len(axis))


def with_dip(signal, axis, centre_nm, width_nm, depth):
    """The signal with a narrow Gaussian dip (a thin, strong trough) multiplied in."""
    dip = np.exp(-0.5 * ((axis - centre_nm) / (width_nm / 2.3548)) ** 2)
    return signal * (1 - depth * dip)


@pytest.mark.parametrize('dip_nm', [20.0, 30.0, 40.0])
def test_edge_fit_is_not_taken_by_a_steep_dip_red_of_the_edge(dip_nm):
    """As on 2026-11-25 (RAM-F9): a shadow fixed on the CCD, about 35 % deep and 0.4 nm wide,
    20-40 nm red of a 1.6 nm wide edge, on a plateau rising to the red. The dip's recovery is
    steeper than the edge, so a fit started from the steepest rise lands on the dip; the first
    large rise is the edge."""
    axis = frame_axis_nm(790.0)
    clean = synthetic_band_signal(axis, 790.0, width_nm=1.6, red_gradient=300.0)
    signal = with_dip(clean, axis, 790.0 + dip_nm, 0.4, 0.35)
    fit = fit_edge(signal, axis)
    assert fit is not None
    assert fit.edge_nm == pytest.approx(fit_edge(clean, axis).edge_nm, abs=0.005)
    assert fit.edge_nm == pytest.approx(790.0, abs=0.02)


def test_edge_fit_ignores_thin_spikes_and_dips_before_the_edge():
    axis = frame_axis_nm(790.0)
    signal = with_dip(synthetic_band_signal(axis, 790.0), axis, 786.0, 0.5, 0.9)
    signal[300] += 30000.0
    signal[700] += 30000.0
    fit = fit_edge(signal, axis)
    assert fit.edge_nm == pytest.approx(790.0, abs=0.02)


@pytest.mark.parametrize('settings', [
    dict(red_gradient=-1200.0),
    dict(red_gradient=-1200.0, blue_level=1500.0),
    dict(red_gradient=+900.0)])
def test_edge_fit_follows_a_sloping_plateau(settings):
    """The plateau may rise or fall red of the edge (the lamp and the filter's passband); the
    model's red slope follows it. The blue side is flat in the model (the closed frame removes
    the background), so a sloping blue side is not tested."""
    axis = frame_axis_nm(790.0)
    fit = fit_edge(synthetic_band_signal(axis, 790.0, **settings), axis)
    assert fit.edge_nm == pytest.approx(790.0, abs=0.02)
    assert fit.width_nm == pytest.approx(0.8, abs=0.1)


def test_edge_fit_of_a_low_signal_edge_with_a_falling_plateau_is_attempted():
    axis = frame_axis_nm(790.0)
    signal = synthetic_band_signal(axis, 790.0, height=3500.0, red_gradient=-120.0, noise=300.0)
    fit = fit_edge(signal, axis)
    assert fit is not None
    assert fit.edge_nm == pytest.approx(790.0, abs=0.15)


def test_edge_fit_says_why_there_is_no_edge():
    axis = frame_axis_nm(790.0)
    fit, reason = attempt_edge_fit(synthetic_band_signal(axis, 790.0, height=500.0), axis)
    assert fit is None and 'too little light' in reason


def test_axis_reference_measures_the_axis_error():
    bench = SimulatedFilterBench(lamp=ARGON_MERCURY, **SMALL_BENCH)
    axis = frame_axis_nm(768.0)
    reference = measure_axis_reference(bench.image(0, axis, 98304, image_height=IMAGE_HEIGHT),
                                       axis, band_row=120.0)
    assert reference.correction_nm == pytest.approx(-bench.axis_error_nm(98304), abs=0.01)
    assert len(reference.lines_used) >= 5 and reference.spread_nm < 0.01


def test_axis_reference_does_not_take_a_brighter_neighbour_for_a_line():
    """800.616 and 801.479 nm are 0.86 nm apart: with the axis 0.9 nm off, the brightest pixel
    near where 800.616 should be is 801.479's. The two-pass search must still pair them right."""
    bench = SimulatedFilterBench(lamp=ARGON_MERCURY, axis_error_nm=lambda steps: 0.9,
                                 **SMALL_BENCH)
    axis = frame_axis_nm(768.0)
    reference = measure_axis_reference(bench.image(0, axis, 0, image_height=IMAGE_HEIGHT), axis,
                                       band_row=120.0)
    assert reference.correction_nm == pytest.approx(-0.9, abs=0.01)
    assert reference.spread_nm < 0.01


# ---------------------------------------------------------------------------- session

def test_session_takes_the_newest_frames_when_older_ones_share_a_name(workspace):
    bench = SimulatedFilterBench(**SMALL_BENCH)
    logs = play_session(workspace, bench, centres=(800,), with_axis_references=False,
                        with_steps=False, with_repeatability=False)
    old_folder = os.path.join(workspace['data'], 's1edge_t800_g1p000')
    shutil.copy(os.path.join(old_folder, 's1edge_t800_g1p000_000000.npz'),
                os.path.join(old_folder, 's1edge_t800_g1p000_000001.npz'))
    found = read_session(logs, workspace['data'])
    record = next(record for record in found.records if record.name == 's1edge_t800_g1p000')
    assert record.frame_path.endswith('_000001.npz')
    assert found.older_frames_present == ['s1edge_t800_g1p000']
    assert record.slit_width_um == 500 and record.triax_steps is not None
    assert record.edge_count is not None


PROBE_RUN = ['sg 800', 'rg', 'allmotors', 'filename s1ref_probe', 'acquire']


def play_probe_runs(workspace, log_names, use_run_folders=True, log_directory=None):
    """One frame of the same name taken by each of the logs (a bench re-running the same run
    file); returns the run log paths."""
    player = RunFilePlayer(SimulatedFilterBench(**SMALL_BENCH), workspace['data'],
                           log_directory or workspace['logs'], load_master(),
                           use_run_folders=use_run_folders)
    return [player.play(PROBE_RUN, log_name) for log_name in log_names]


def test_each_run_log_reads_the_frames_of_its_own_run_folder(workspace):
    """The same frame name taken by two runs: each log finds its own run's frame, at index 0, and
    neither sees the other's as an older frame (the ambiguity the run folders exist to remove)."""
    first_log, second_log = play_probe_runs(workspace, ['probe_20261204_100000.txt',
                                                        'probe_20261204_110000.txt'])
    for log_path in (first_log, second_log):
        found = read_session([log_path], workspace['data'])
        [record] = found.records
        run_name = os.path.splitext(os.path.basename(log_path))[0]
        assert record.frame_path == os.path.join(
            workspace['logs'], run_name, 's1ref_probe', 's1ref_probe_000000.npz'), \
            "the run's folder beside its log"
        assert not found.older_frames_present and not found.missing_frames
    both = read_session([first_log, second_log], workspace['data'])
    assert len({record.frame_path for record in both.records}) == 2


def test_a_log_without_a_data_folder_line_searches_the_data_directory_but_not_run_folders(
        workspace):
    """Logs from before run folders existed find their frames under the data directory by name,
    and do not take a same-named frame of a newer run's folder (here kept in the same data
    directory, as a session folder's data/raw/ keeps them) for an older frame."""
    [legacy_log] = play_probe_runs(workspace, ['legacy_20261120_100000.txt'],
                                   use_run_folders=False)
    [newer_log] = play_probe_runs(workspace, ['newer_20261204_100000.txt'],
                                  log_directory=workspace['data'])
    assert os.path.isfile(os.path.join(workspace['data'], 'newer_20261204_100000', 's1ref_probe',
                                       's1ref_probe_000000.npz'))
    found = read_session([legacy_log], workspace['data'])
    [record] = found.records
    assert record.frame_path == os.path.join(workspace['data'], 's1ref_probe',
                                             's1ref_probe_000000.npz')
    assert not found.older_frames_present
    [newer_record] = read_session([newer_log], workspace['data']).records
    assert 'newer_20261204_100000' in newer_record.frame_path


def test_a_run_folder_that_cannot_be_found_is_reported_and_its_frames_are_missing(workspace):
    [log_path] = play_probe_runs(workspace, ['probe_20261204_100000.txt'])
    shutil.rmtree(os.path.join(workspace['logs'], 'probe_20261204_100000'))
    found = read_session([log_path], workspace['data'])
    assert found.missing_frames == ['s1ref_probe']
    assert found.missing_run_folders == [os.path.join(workspace['logs'], 'probe_20261204_100000')]


def test_an_archived_log_finds_its_run_folder_beside_it_or_in_the_data_directory(workspace):
    """Archive = the log and its run folder copied together, anywhere (no setting); or a session
    folder that keeps the logs in one place and the run folders in the data directory."""
    [log_path] = play_probe_runs(workspace, ['probe_20261204_100000.txt'])
    run_folder = os.path.join(workspace['logs'], 'probe_20261204_100000')
    archive = os.path.join(workspace['reports'], 'archive')
    os.makedirs(archive)
    shutil.move(log_path, archive)
    shutil.move(run_folder, archive)
    found = read_session([os.path.join(archive, 'probe_20261204_100000.txt')],
                         workspace['data'])
    [record] = found.records
    assert record.frame_path == os.path.join(archive, 'probe_20261204_100000', 's1ref_probe',
                                             's1ref_probe_000000.npz')
    assert not found.missing_frames and not found.missing_run_folders

    split_logs = os.path.join(workspace['reports'], 'logs_only')
    os.makedirs(split_logs)
    shutil.move(os.path.join(archive, 'probe_20261204_100000.txt'), split_logs)
    shutil.move(os.path.join(archive, 'probe_20261204_100000'), workspace['data'])
    found = read_session([os.path.join(split_logs, 'probe_20261204_100000.txt')],
                         workspace['data'])
    assert not found.missing_frames and not found.missing_run_folders
    assert found.records[0].frame_path.startswith(workspace['data'])


def test_the_data_folder_line_is_read_from_the_header_only(workspace):
    log_path = os.path.join(workspace['logs'], 'probe_20261204_100000.txt')
    assert run_frames.data_folder_header_line(log_path) == 'data folder: probe_20261204_100000'
    with open(log_path, 'w') as log:
        log.write('# run file: x\n# data folder: probe_20261204_100000\n')
    assert run_frames.read_data_folder(log_path) == 'probe_20261204_100000'
    with open(log_path, 'w') as log:
        log.write('# run file: x\n2026-12-04T10:00:00\tsg 800\tTrue\n# data folder: elsewhere\n')
    assert run_frames.read_data_folder(log_path) is None


# ---------------------------------------------------------------------------- the analysis

def test_simulated_session_recovers_the_true_calibration(workspace):
    bench = SimulatedFilterBench(**SMALL_BENCH)
    session_analysis = analyse(workspace, play_session(workspace, bench))
    fit = session_analysis.calibration
    for count in fit.x_values:
        assert fit(count) == pytest.approx(bench.true_edge_nm(count), abs=0.03)
    assert fit.residual_rms < 0.02
    proposed = session_analysis.proposed
    for wavelength in (770, 800, 830):
        count = np.polyval(proposed.wl_to_edge, wavelength)
        assert bench.true_edge_nm(count) == pytest.approx(wavelength, abs=0.05)
    for summary in session_analysis.centres:
        assert summary.slope_nm_per_step == pytest.approx(
            np.polyval(np.polyder(bench.true_edge_count_to_nm), summary.master_count), abs=0.005)
        assert abs(summary.band_rows_per_edge_step) < 0.1
    assert len(session_analysis.single_step_runs) == 1
    assert abs(session_analysis.single_step_runs[0].offset_from_walk_nm) < 0.03
    assert session_analysis.repeatability.spread_nm('triax') < 0.03
    assert FAIL not in verdicts(run_edge_checks(session_analysis)).values()


def test_two_single_step_runs_are_analysed_separately(workspace):
    """Known answer: two single-step runs in one session share frame names; between them the
    bench edge moves by a planted 0.30 nm. Each run must come back on its own, at the true
    step size with no scatter, the second 0.30 nm off the walk; pooled by name they would
    interleave into a 0.15 nm sawtooth."""
    planted_shift_nm = 0.30
    bench = SimulatedFilterBench(**SMALL_BENCH)
    master = load_master()
    player = RunFilePlayer(bench, workspace['data'], workspace['logs'], master)
    pair_at = lambda centre: run_files.GratingPair(run_files.follower_steps_per_edge_step(master, centre))
    step_lines = run_files.single_step_lines(800, CHIP_PLACEMENT, pair_at(800),
                                             half_range_steps=4, reverse_steps=2)
    logs = [player.play(run_files.edge_walk_lines((760, 800, 840), CHIP_PLACEMENT, pair_at,
                                                  exposure_seconds=1.0), 'walk.txt'),
            player.play(step_lines, 'steps_first.txt')]
    shifted = list(bench.true_edge_count_to_nm)
    shifted[-1] += planted_shift_nm
    bench.true_edge_count_to_nm = tuple(shifted)
    logs.append(player.play(step_lines, 'steps_second.txt'))

    session_analysis = analyse(workspace, logs)
    runs = session_analysis.single_step_runs
    assert [run.run_log_name for run in runs] == ['steps_first.txt', 'steps_second.txt']
    for run in runs:
        true_slope = np.polyval(np.polyder(bench.true_edge_count_to_nm),
                                np.polyval(master['manual_g1']['wl_to_g1'], 800))
        assert run.slope_nm_per_step == pytest.approx(true_slope, abs=0.01)
        assert run.residual_rms_nm < 0.03
        assert len(run.step_sizes_nm) == 8 and len(run.reverse_offsets_nm) == 2
    assert abs(runs[0].offset_from_walk_nm) < 0.03
    assert runs[1].offset_from_walk_nm == pytest.approx(planted_shift_nm, abs=0.03)

    results = {result.name: result for result in run_edge_checks(session_analysis)}
    assert results['single steps'].summary.count('nm/step') == 2
    assert results['between runs'].summary.count('single steps (run at') == 2
    from filter_calibration.plots import plot_steps_and_repeatability
    assert plot_steps_and_repeatability(session_analysis,
                                        os.path.join(workspace['reports'], 'steps.png'))


def test_grating_step_axis_converts_nm_at_the_fit_slope():
    from matplotlib.figure import Figure
    from filter_calibration.analysis import PolynomialFit
    from filter_calibration.plots import _add_grating_step_axis, _nm_per_step_at
    fit = PolynomialFit(coefficients=[-1e-4, -0.44, 800.0], x_values=[], y_values=[],
                        residuals=[], labels=[])
    assert _nm_per_step_at(fit, 0.0) == pytest.approx(0.44)
    assert _nm_per_step_at(fit, 100.0) == pytest.approx(0.46)
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    figure = Figure()
    axes = figure.subplots()
    axes.set_ylim(-0.44, 0.88)
    step_axis = _add_grating_step_axis(axes, 0.44, 'g1 steps')
    FigureCanvasAgg(figure).draw()
    assert step_axis.get_ylim() == pytest.approx((-1.0, 2.0))


def test_repeatability_is_drawn_from_the_mean_when_the_start_frame_is_missing():
    from filter_calibration.analysis import RepeatabilityStatistics
    from filter_calibration.plots import repeatability_reference_edge
    with_start = RepeatabilityStatistics(centre_nm=800, offset_from_walk_nm=0.0,
                                         edges_by_visit_kind={'start': [('s', 800.1)],
                                                              'still': [('a', 800.3)]})
    assert repeatability_reference_edge(with_start) == (800.1, 'the start frame')
    without_start = RepeatabilityStatistics(centre_nm=800, offset_from_walk_nm=0.0,
                                            edges_by_visit_kind={'still': [('a', 800.2)],
                                                                 'triax': [('b', 800.4)]})
    edge, label = repeatability_reference_edge(without_start)
    assert edge == pytest.approx(800.3) and 'no start frame' in label


def test_without_axis_references_the_edges_are_off_by_the_axis_error_and_it_warns(workspace):
    bench = SimulatedFilterBench(axis_error_nm=lambda steps: 0.4, **SMALL_BENCH)
    session_analysis = analyse(workspace, play_session(workspace, bench,
                                                       with_axis_references=False))
    fit = session_analysis.calibration
    assert np.mean([fit(count) - bench.true_edge_nm(count) for count in fit.x_values]) == \
        pytest.approx(0.4, abs=0.03)
    assert verdicts(run_edge_checks(session_analysis))['axis references'] == WARN


def axis_gate_inputs(walk_centres, references):
    """What check_axis_references reads: the walk's centres and {centre: reference}."""
    from types import SimpleNamespace
    return SimpleNamespace(
        centres=[SimpleNamespace(centre_nm=centre) for centre in walk_centres],
        axis_references=references)


def axis_reference(lines=7, spread_nm=0.003, slit_um=20.0, correction_nm=-0.1):
    from types import SimpleNamespace
    return SimpleNamespace(correction_nm=correction_nm, spread_nm=spread_nm, slit_width_um=slit_um,
                           lines_used=list(range(lines)))


def test_axis_gate_warns_for_a_one_line_reference_at_a_centre_outside_the_fit_and_says_so():
    """960 nm had one argon line and no walk edge (2026-12-07): the gate still warns (weak signal
    is not skipped), and the report says that centre is not in the fit."""
    from filter_calibration.calibration_checks import check_axis_references, EdgeCheckLimits
    result = check_axis_references(
        axis_gate_inputs([720, 760], {720: axis_reference(), 760: axis_reference(),
                                      960: axis_reference(lines=1)}), EdgeCheckLimits())
    assert result.verdict == 'WARN'
    assert '2 of 2 centres corrected' in result.summary
    assert '960 nm: only 1 line (minimum 3)' in result.summary
    assert 'not in the fit' in result.summary
    assert any('960 nm' in detail and 'not in the fit' in detail for detail in result.details)


def test_axis_gate_warns_for_a_one_line_reference_at_a_walk_centre_with_matching_advice():
    from filter_calibration.calibration_checks import check_axis_references, EdgeCheckLimits
    result = check_axis_references(
        axis_gate_inputs([720, 760], {720: axis_reference(), 760: axis_reference(lines=1)}),
        EdgeCheckLimits())
    assert result.verdict == 'WARN'
    assert '760 nm: only 1 line (minimum 3)' in result.summary
    assert any('<- only 1 line' in detail for detail in result.details)
    assert len(result.likely_causes) == 1 and 'few argon lines' in result.likely_causes[0]
    assert not any('slit' in cause or 'run log' in cause for cause in result.likely_causes)


def test_axis_gate_slit_scatter_and_missing_reference_each_get_their_own_advice():
    from filter_calibration.calibration_checks import check_axis_references, EdgeCheckLimits
    limits = EdgeCheckLimits()
    wide = check_axis_references(
        axis_gate_inputs([720], {720: axis_reference(slit_um=500.0)}), limits)
    assert wide.verdict == 'WARN' and 'slit 500 um' in wide.summary
    assert 'about 50 um' in wide.likely_causes[0]
    scattered = check_axis_references(
        axis_gate_inputs([720], {720: axis_reference(spread_nm=0.2)}), limits)
    assert scattered.verdict == 'WARN' and 'spread 0.200 nm' in scattered.summary
    missing = check_axis_references(axis_gate_inputs([720, 760], {720: axis_reference()}), limits)
    assert missing.verdict == 'WARN' and 'uncorrected: [760]' in missing.summary
    assert 'no reference frame' in missing.summary and 'run log' in missing.likely_causes[0]
    clean = check_axis_references(axis_gate_inputs([720], {720: axis_reference()}), limits)
    assert clean.verdict == 'PASS' and clean.summary == '1 of 1 centres corrected'


def test_an_edge_that_does_not_move_with_g1_fails(workspace):
    """The intermediate slit left in: the edge on the CCD is that slit's, fixed (2026-11-17)."""
    bench = SimulatedFilterBench(true_edge_count_to_nm=(0.0, -0.01, 803.0), **SMALL_BENCH)
    session_analysis = analyse(workspace, play_session(workspace, bench, centres=(800,),
                                                       with_steps=False,
                                                       with_repeatability=False))
    assert verdicts(run_edge_checks(session_analysis))['edge moves with g1'] == FAIL


def test_a_grating_that_does_not_return_shows_in_the_repeatability_gate(workspace):
    """The edge jumps 0.5 nm after the gratings' second excursion: only 'gratings' spreads."""
    bench = SimulatedFilterBench(**SMALL_BENCH)
    logs = play_session(workspace, bench, centres=(760, 800, 840), with_axis_references=False,
                        with_steps=False, with_repeatability=False)
    master = load_master()
    player = RunFilePlayer(bench, workspace['data'], workspace['logs'], master)
    lines = run_files.repeatability_lines(800, CHIP_PLACEMENT, cycles=2)
    jump_at = max(index for index, line in enumerate(lines) if line == 'sg 920')
    original = bench.true_edge_count_to_nm
    logs.append(player.play(lines[:jump_at], 'repeatability_a.txt'))
    bench.true_edge_count_to_nm = (original[0], original[1], original[2] + 0.5)
    logs.append(player.play(lines[jump_at:], 'repeatability_b.txt'))
    session_analysis = analyse(workspace, logs)
    repeatability = session_analysis.repeatability
    assert repeatability.spread_nm('gratings') == pytest.approx(0.5, abs=0.05)
    assert repeatability.spread_nm('triax') < 0.03
    assert verdicts(run_edge_checks(session_analysis))['repeatability'] == WARN


# ---------------------------------------------------------------------------- command line

def test_fit_command_writes_a_report_and_applies_only_when_asked(workspace):
    bench = SimulatedFilterBench(**SMALL_BENCH)
    logs = play_session(workspace, bench)
    master_copy = os.path.join(workspace['calibration'], 'master.json')
    shutil.copy(MASTER_PATH, master_copy)
    common = logs + ['--data-directory', workspace['data'], '--master', master_copy,
                     '--report-directory', workspace['reports'],
                     '--backup-directory', os.path.join(workspace['calibration'], 'backup')]

    assert filter_calibration_main(['fit'] + common) == 0
    with open(master_copy) as master_file:
        assert json.load(master_file) == load_master(), "nothing written without --apply"
    report_directory = os.path.join(workspace['reports'], os.listdir(workspace['reports'])[0])
    assert {'report.txt', 'results.json', 'g1_calibration.png', 'edge_fits.png',
            'steps_and_repeatability.png', 'widths_and_band.png'} <= \
        set(os.listdir(report_directory))
    with open(os.path.join(report_directory, 'results.json')) as results_file:
        results = json.load(results_file)
    assert len(results['provenance']['frames']) == len(results['frames'])
    assert all(len(digest) == 64 for digest in results['provenance']['frames'].values())
    assert results['provenance']['software']['commit']

    shutil.rmtree(workspace['reports'])
    os.makedirs(workspace['reports'])
    assert filter_calibration_main(['fit'] + common + ['--apply', '--no-plots']) == 0
    with open(master_copy) as master_file:
        applied = json.load(master_file)
    report_directory = os.path.join(workspace['reports'], os.listdir(workspace['reports'])[0])
    with open(os.path.join(report_directory, 'results.json')) as results_file:
        rerun = json.load(results_file)
    assert rerun['calibration_fit']['coefficients'] == results['calibration_fit']['coefficients'], \
        "the same files give the same fit"
    assert applied['manual_g1']['wl_to_g1'] == rerun['proposed_master_entries']['wl_to_g1']
    assert applied['manual_g2']['wl_to_g2'] == rerun['proposed_master_entries']['wl_to_g2']
    assert applied['wavelength_axis'] == load_master()['wavelength_axis']
    assert len(os.listdir(os.path.join(workspace['calibration'], 'backup'))) == 1
    with open(os.path.join(workspace['calibration'],
                           'stage1_edge_calibration_history.json')) as history_file:
        history = json.load(history_file)
    assert len(history) == 1
    stored_directory = history[0]['report_directory']
    assert not os.path.isabs(stored_directory)      # committed with the master: no home path
    from filter_calibration.report import REPOSITORY_ROOT
    assert os.path.normpath(os.path.join(REPOSITORY_ROOT, stored_directory)) == \
        os.path.normpath(report_directory)


def test_apply_is_refused_when_a_gate_fails(workspace):
    bench = SimulatedFilterBench(true_edge_count_to_nm=(0.0, -0.01, 803.0), **SMALL_BENCH)
    logs = play_session(workspace, bench, centres=(800,), with_steps=False,
                        with_repeatability=False)
    master_copy = os.path.join(workspace['calibration'], 'master.json')
    shutil.copy(MASTER_PATH, master_copy)
    filter_calibration_main(['fit'] + logs + [
        '--data-directory', workspace['data'], '--master', master_copy, '--report-directory',
        workspace['reports'], '--backup-directory', os.path.join(workspace['calibration'], 'b'),
        '--apply', '--no-plots'])
    with open(master_copy) as master_file:
        assert json.load(master_file) == load_master()
    assert not os.path.exists(os.path.join(workspace['calibration'], 'b'))


def test_fit_command_expands_wildcards_itself(workspace):
    """The Windows command prompt passes 'stage1_*.txt' through unexpanded."""
    from wavelength_calibration.file_arguments import expand_file_arguments
    for name in ('stage1_edge_walk_20261201_1.txt', 'stage1_axis_references_20261201_2.txt',
                 'stage1_edge_walk_20261130_1.txt'):
        open(os.path.join(workspace['logs'], name), 'w').close()
    pattern = os.path.join(workspace['logs'], 'stage1_*_20261201_*.txt')
    assert [os.path.basename(path) for path in expand_file_arguments([pattern])] == \
        ['stage1_axis_references_20261201_2.txt', 'stage1_edge_walk_20261201_1.txt']


def test_plan_command_writes_every_run_file(workspace):
    assert filter_calibration_main(['plan', '--output-directory', workspace['logs'],
                                    '--exposure', '15', '--axis-exposure', '15',
                                    '--g2-centres', '800', '--g2-half-range', '10']) == 0
    assert sorted(os.listdir(workspace['logs'])) == sorted(run_files.RUN_FILE_NAMES.values())
    with open(os.path.join(workspace['logs'], 'stage1_g2_pinhole_stage2.txt')) as run_file:
        assert sum(line.strip() == 'acquire' for line in run_file) == 21


# ---------------------------------------------------------------------------- TRIAX positions

def st_values_in(directory, run_file_name):
    """Every 'st' wavelength a written run file sends, in order."""
    with open(os.path.join(directory, run_file_name)) as run_file:
        return [float(line.split()[1]) for line in run_file.read().splitlines()
                if line.startswith('st ')]


def write_plan(directory, triax_positions_from=None):
    run_files.write_all_run_files(
        directory, centres_nm=[720, 760, 800, 840], single_step_centre_nm=800,
        repeatability_centre_nm=800, repeatability_cycles=1, exposure_seconds=0.5,
        axis_exposure_seconds=5, chip_placement=CHIP_PLACEMENT, g2_centres_nm=[760, 840, 920],
        g2_half_range_steps=2, triax_positions_from=triax_positions_from)


def test_st_puts_the_centre_mid_chip_with_no_offset_of_its_own():
    """Known answer: centre - (512 - 100) * 0.08, nothing added."""
    placement = run_files.ChipPlacement(target_pixel=100, nm_per_pixel=0.08)
    assert placement.st_wavelength_for_chip_centre(800) == pytest.approx(800 - 412 * 0.08)


def test_every_run_file_of_one_plan_aims_the_triax_at_a_centre_with_the_same_st(workspace):
    write_plan(workspace['logs'])
    st_by_centre = {centre: CHIP_PLACEMENT.st_wavelength_for_chip_centre(centre)
                    for centre in (720, 760, 800, 840, 920)}
    expected_to_one_decimal = {centre: float(f'{st_nm:.1f}')
                               for centre, st_nm in st_by_centre.items()}
    with open(os.path.join(workspace['logs'], 'stage1_edge_walk.txt')) as walk_file:
        walk_positions = run_files.read_triax_positions(walk_file.read().splitlines())
    assert walk_positions == {centre: expected_to_one_decimal[centre]
                              for centre in (720, 760, 800, 840)}
    assert set(st_values_in(workspace['logs'], 'stage1_axis_references.txt')) == \
        set(walk_positions.values())
    assert set(st_values_in(workspace['logs'], 'stage1_single_steps.txt')) == \
        {walk_positions[800]}
    assert set(st_values_in(workspace['logs'], 'stage1_repeatability.txt')) <= \
        set(walk_positions.values()) | {expected_to_one_decimal[920]}
    for pinhole_file in ('stage1_g2_pinhole_stage2.txt', 'stage1_g2_pinhole_stage1.txt'):
        assert st_values_in(workspace['logs'], pinhole_file) == \
            [expected_to_one_decimal[760], expected_to_one_decimal[840],
             expected_to_one_decimal[920]]


def edit_walk_positions(walk_path, new_st_by_old_st):
    """Rewrite the walk's 'st' lines by hand, as a kept or edited walk differs from a new plan."""
    with open(walk_path) as walk_file:
        lines = walk_file.read().splitlines()
    edited = [f'st {new_st_by_old_st[float(line.split()[1])]}' if line.startswith('st ') else line
              for line in lines]
    with open(walk_path, 'w') as walk_file:
        walk_file.write('\n'.join(edited) + '\n')


def test_plans_default_centres_lie_inside_the_master_axis_fitted_range():
    """Every default centre, put mid-chip, lies inside the TRIAX range the master's wavelength
    axis was fitted over: outside it the axis is extrapolated. Fails when a new axis is fitted
    over a narrower range, so the defaults are revisited with it."""
    from wavelength_calibration.wavelength_axis_model import WavelengthAxisModel
    with open(run_files.MASTER_CALIBRATION_PATH) as master_file:
        axis_model = WavelengthAxisModel.from_dict(json.load(master_file)['wavelength_axis'])
    assert axis_model.metadata.get('calibrated_triax_drive_steps'), 'master records no range'
    steps_outside_by_centre = {
        centre_nm: axis_model.steps_outside_calibrated_range(axis_model.triax_steps_for_wavelength(
            centre_nm, at_pixel=run_files.CHIP_CENTRE_PIXEL))
        for centre_nm in run_files.DEFAULT_TRIAX_CENTRES_NM}
    assert all(steps == 0 for steps in steps_outside_by_centre.values()), steps_outside_by_centre
    assert 960 not in run_files.DEFAULT_TRIAX_CENTRES_NM


def test_plan_copies_the_edge_walks_triax_positions_into_every_other_run_file(workspace):
    """The walk's own values (hand-kept, here 0.1 nm above what the chip placement gives) are
    what the axis references, single steps, repeatability (its away visits too) and pinhole scans
    aim the TRIAX at; a centre the walk lacks (920 nm) is computed and reported. The walk being
    read is the one the command replaces."""
    write_plan(workspace['logs'])
    walk_path = os.path.join(workspace['logs'], 'stage1_edge_walk.txt')
    computed = {centre: float(f'{CHIP_PLACEMENT.st_wavelength_for_chip_centre(centre):.1f}')
                for centre in (720, 760, 800, 840, 920)}
    edit_walk_positions(walk_path, {computed[centre]: round(computed[centre] + 0.1, 1)
                                    for centre in (720, 760, 800, 840)})
    kept = {centre: round(computed[centre] + 0.1, 1) for centre in (720, 760, 800, 840)}
    with open(walk_path) as walk_file:
        assert run_files.read_triax_positions(walk_file.read().splitlines()) == kept

    write_plan(workspace['logs'], triax_positions_from=walk_path)

    assert set(st_values_in(workspace['logs'], 'stage1_edge_walk.txt')) == set(kept.values())
    assert st_values_in(workspace['logs'], 'stage1_axis_references.txt') == \
        [kept[centre] for centre in (720, 760, 800, 840)]
    assert set(st_values_in(workspace['logs'], 'stage1_single_steps.txt')) == {kept[800]}
    assert set(st_values_in(workspace['logs'], 'stage1_repeatability.txt')) == \
        {kept[800], kept[720], computed[920]}
    assert st_values_in(workspace['logs'], 'stage1_g2_pinhole_stage2.txt') == \
        [kept[760], kept[840], computed[920]]


def test_triax_positions_copying_reports_centres_it_could_not_copy(workspace, capsys):
    write_plan(workspace['logs'])
    capsys.readouterr()
    write_plan(workspace['logs'],
               triax_positions_from=os.path.join(workspace['logs'], 'stage1_edge_walk.txt'))
    report_line = next(line for line in capsys.readouterr().out.splitlines()
                       if line.startswith('[triax_positions]'))
    assert '720 nm -> st' in report_line
    assert 'computed from the chip placement: [920]' in report_line


def test_reading_triax_positions_ignores_away_visits_and_refuses_a_contradiction():
    lines = ['# walk', 'st 688.1', 'sg 720', 'rg', 'st 728.1', '', 'sg 760',
             'st 888.0', 'st 768.0', 'rg']          # the last pair is a repeatability visit
    assert run_files.read_triax_positions(lines) == {720: 688.1, 760: 728.1}
    with pytest.raises(ValueError, match='720 nm has two'):
        run_files.read_triax_positions(['st 688.1', 'sg 720', 'st 688.0', 'sg 720'])


# ---------------------------------------------------------------------------- g2 pinhole scans

from filter_calibration.g2_analysis import OFFSET, G2AnalysisSettings, analyse_g2_session
from filter_calibration.g2_checks import run_g2_checks
from filter_calibration.pinhole_scan import fit_window, window_model

G2_TRUE_OFFSET_STEPS = 3.0
G2_SCAN = dict(half_range_steps=15)


def g2_bench(offset_steps=G2_TRUE_OFFSET_STEPS, master=None, **overrides):
    """A bench whose g1 is exactly the master's and whose g2 centres the pinhole offset_steps
    from the master's g2 at every wavelength."""
    master = master or load_master()
    wavelengths = np.linspace(700, 980, 40)
    g1_counts = np.polyval(master['manual_g1']['wl_to_g1'], wavelengths)
    edges = np.polyval(master['manual_g1']['g1_to_wl'], g1_counts)
    g2_centres = np.polyval(master['manual_g2']['wl_to_g2'], edges) + offset_steps
    settings = dict(SMALL_BENCH, band_row=100.0, band_rows_per_follower_step=1.5, aperture_in=True,
                    true_edge_count_to_nm=tuple(master['manual_g1']['g1_to_wl']),
                    true_edge_to_follower_centre=tuple(np.polyfit(g1_counts, g2_centres, 4)))
    settings.update(overrides)
    return SimulatedFilterBench(**settings)


def play_g2_scans(workspace, bench, centres=(760, 840, 920), pinhole='stage2', master=None,
                  log_name='g2.txt', half_range_steps=G2_SCAN['half_range_steps']):
    player = RunFilePlayer(bench, workspace['data'], workspace['logs'], master or load_master())
    return player.play(run_files.g2_pinhole_scan_lines(pinhole, centres, CHIP_PLACEMENT,
                                                       half_range_steps=half_range_steps),
                       log_name)


def analyse_g2(workspace, logs, master=None, settings=G2AnalysisSettings()):
    return analyse_g2_session(read_session(logs, workspace['data']), master or load_master(),
                              settings)


OFFSET_ONLY = G2AnalysisSettings(proposal=OFFSET)


def test_g2_scan_names_parse_back_and_the_edge_analysis_leaves_them_alone(workspace):
    lines = run_files.g2_pinhole_scan_lines('stage1', [800], CHIP_PLACEMENT, half_range_steps=2)
    names = [line.split()[1] for line in lines if line.startswith('filename ')]
    parsed = [frame_names.parse_frame_name(name) for name in names]
    assert [frame_name.follower_offset_steps for frame_name in parsed] == [-2, -1, 0, 1, 2]
    assert {(frame_name.kind, frame_name.pinhole, frame_name.centre_nm) for frame_name in parsed} \
        == {(frame_names.G2_PINHOLE_SCAN, 'stage1', 800)}
    assert all(frame_name.edge_offset_steps is None for frame_name in parsed)
    with pytest.raises(ValueError):
        frame_names.g2_pinhole_scan_name('stage3', 800, 0)
    assert lines.index('ren') < lines.index('acquire') and lines[-1] == 'sg 800'

    log = play_g2_scans(workspace, g2_bench(), centres=(800,))
    edge_analysis = analyse(workspace, [log])
    assert all(frame.result is None for frame in edge_analysis.frames)


@pytest.mark.parametrize('width, sigma', [(3.0, 1.0), (3.0, 5.0), (0.5, 4.0)])
def test_window_fit_finds_the_centre_whatever_the_beam_and_pinhole_sizes(width, sigma):
    """The centre is fixed by the symmetry of the two sides, so a beam wider or narrower than
    the pinhole gives the same centre."""
    counts = np.arange(-20, 21, dtype=float) + 1234.0
    random = np.random.default_rng(3)
    window = window_model(counts, 1.0, 1236.3, width, sigma, 0.0)
    light = 1e5 * window / window.max() + 2000.0 + random.normal(0, 300, counts.size)
    fit = fit_window(counts, light)
    assert abs(fit.centre_count - 1236.3) < 0.1 and fit.peak_inside_scan
    assert fit.centre_uncertainty < 0.1


def test_g2_scans_recover_the_offset_the_target_row_and_the_rows_per_step(workspace):
    """A bench whose g2 sits a constant 3 steps off the master's (curved) pairing: the offset
    proposal (--offset-only) recovers it and every gate passes."""
    bench = g2_bench()
    analysis = analyse_g2(workspace, [play_g2_scans(workspace, bench)], settings=OFFSET_ONLY)
    assert [scan.centre_nm for scan in analysis.scans] == [760, 840, 920]
    for scan in analysis.scans:
        assert abs(scan.offset_steps - G2_TRUE_OFFSET_STEPS) < 0.15, scan.offset_steps
        assert abs(scan.rows_per_g2_step - bench.band_rows_per_follower_step) < 0.1
        middle_column_nm = frame_axis_nm(
            CHIP_PLACEMENT.st_wavelength_for_chip_centre(scan.centre_nm))[512]
        expected_row = bench.band_row + bench.band_rows_per_nm * \
            (middle_column_nm - bench.axis_error_nm(scan.triax_steps) - 800.0)
        assert abs(scan.target_band_row - expected_row) < 1.0
        assert abs(scan.mismatch_steps_per_nm) < 0.01
    proposed = analysis.proposed
    assert proposed.pinhole == 'stage2' and abs(proposed.offset_steps - G2_TRUE_OFFSET_STEPS) < 0.1
    results = run_g2_checks(analysis)
    assert not [result for result in results if result.verdict != 'PASS'], \
        [(result.name, result.summary) for result in results if result.verdict != 'PASS']


def test_g2_mismatch_across_the_chip_is_measured_and_does_not_move_the_offset(workspace):
    analysis = analyse_g2(workspace, [play_g2_scans(workspace,
                                                    g2_bench(pointing_steps_per_nm=0.06))])
    for scan in analysis.scans:     # longer wavelengths point further: g2 centres them lower
        assert abs(scan.mismatch_steps_per_nm + 0.06) < 0.01
        assert abs(scan.offset_steps - G2_TRUE_OFFSET_STEPS) < 0.2
    assert verdicts(run_g2_checks(analysis))['g1 and g2 matched across the chip'] == WARN


def test_fit_g2_offset_only_applies_the_offset_and_a_rescan_then_reads_zero(workspace):
    master_copy = os.path.join(workspace['calibration'], 'master.json')
    shutil.copy(MASTER_PATH, master_copy)
    log = play_g2_scans(workspace, g2_bench())
    common = ['--data-directory', workspace['data'], '--master', master_copy,
              '--backup-directory', os.path.join(workspace['calibration'], 'backup'),
              '--report-directory', workspace['reports']]
    assert filter_calibration_main(['fit-g2', log] + common + ['--apply', '--offset-only']) == 0
    [report_directory] = os.listdir(workspace['reports'])
    assert report_directory.startswith('stage1_g2_')
    report_files = sorted(os.listdir(os.path.join(workspace['reports'], report_directory)))
    assert report_files == ['g2_pinhole.png', 'report.txt', 'results.json']
    with open(master_copy) as master_file:
        applied = json.load(master_file)
    original = load_master()
    assert applied['manual_g1'] == original['manual_g1']
    for wavelength in (760.0, 840.0, 920.0):
        shift = np.polyval(applied['manual_g2']['wl_to_g2'], wavelength) - \
            np.polyval(original['manual_g2']['wl_to_g2'], wavelength)
        assert abs(shift - G2_TRUE_OFFSET_STEPS) < 0.1
        count = np.polyval(applied['manual_g2']['wl_to_g2'], wavelength)
        assert abs(np.polyval(applied['manual_g2']['g2_to_wl'], count) -
                   np.polyval(original['manual_g2']['g2_to_wl'], count - shift)) < 1e-6
    with open(os.path.join(workspace['calibration'],
                           'stage1_edge_calibration_history.json')) as history_file:
        [entry] = json.load(history_file)
    assert entry['kind'] == 'g2 pinhole (stage2)' and 'manual_g1' not in entry['applied']
    assert entry['method'] == 'offset'

    shutil.rmtree(workspace['data'])
    os.makedirs(workspace['data'])
    rescan = analyse_g2(workspace, [play_g2_scans(workspace, g2_bench(), master=applied,
                                                  log_name='g2_again.txt')], master=applied,
                        settings=OFFSET_ONLY)
    assert abs(rescan.proposed.offset_steps) < 0.15


# g2 = slope * g1 + intercept: the slope measured in RAM-F11s; the intercept puts the offsets
# from the master's pairing at about -15 to +15 steps, so the windows sit inside the scan.
TRUE_PAIRING = (-1.02, -11.0)
PAIRING_CENTRES = (760, 840, 880, 920)
PAIRING_SCAN_HALF_RANGE = 30


def pairing_bench(pairing=TRUE_PAIRING, curvature_per_step_squared=0.0, **overrides):
    """A bench whose g1 is exactly the master's and whose g2 centres the pinhole on a planted
    pairing line in g1's count (plus an optional quadratic term, a pairing that is not a line)."""
    master = load_master()
    slope, intercept = pairing
    settings = dict(SMALL_BENCH, band_row=100.0, band_rows_per_follower_step=0.1, aperture_in=True,
                    true_edge_count_to_nm=tuple(master['manual_g1']['g1_to_wl']),
                    true_edge_to_follower_centre=(curvature_per_step_squared, slope, intercept))
    settings.update(overrides)
    return SimulatedFilterBench(**settings)


WRONG_PAIRING_IN_USE = (-0.95, -4.0)


def master_with_wrong_pairing(workspace):
    """The repository master with its g2 entries replaced by a planted pairing line that differs
    from TRUE_PAIRING (about -14 steps at 760 nm to +12 at 920), so the known answer does not
    depend on how wrong the committed calibration happens to be. Also written to the workspace,
    for the command line. Returns (master, path)."""
    master = load_master()
    slope, intercept = WRONG_PAIRING_IN_USE
    wl_to_g2 = slope * np.array(master['manual_g1']['wl_to_g1'], dtype=float)
    wl_to_g2[-1] += intercept
    wavelengths = np.linspace(680.0, 960.0, 50)
    master['manual_g2'] = {
        'wl_to_g2': [float(value) for value in wl_to_g2],
        'g2_to_wl': [float(value) for value in
                     np.polyfit(np.polyval(wl_to_g2, wavelengths), wavelengths, 4)]}
    master_path = os.path.join(workspace['calibration'], 'master.json')
    with open(master_path, 'w') as master_file:
        json.dump(master, master_file, indent=4)
    return master, master_path


def test_g2_pairing_known_answer_recovers_the_planted_line_and_a_rescan_reads_zero(workspace):
    """Known answer (DECISIONS §10): a planted straight pairing that differs from the master's
    curved one. fit-g2 proposes the line, the gates pass apart from the warning that the pairing
    in use is wrong, --apply writes it, and on a rescan with the new master the g2 that sg sets
    centres the beam at every centre (the constant offset would leave the ends ~9 steps out)."""
    master_in_use, master_copy = master_with_wrong_pairing(workspace)
    log = play_g2_scans(workspace, pairing_bench(), master=master_in_use, centres=PAIRING_CENTRES,
                        half_range_steps=PAIRING_SCAN_HALF_RANGE)
    analysis = analyse_g2(workspace, [log], master=master_in_use)
    pairing = analysis.proposed
    assert pairing is analysis.proposed_pairing
    assert abs(pairing.slope - TRUE_PAIRING[0]) < 0.003, pairing.slope
    assert abs(pairing.intercept - TRUE_PAIRING[1]) < 0.3, pairing.intercept
    assert pairing.largest_residual_steps < 0.3
    offset_spread = analysis.proposed_offset.spread_steps
    assert offset_spread > 20, offset_spread      # the pairing in use is planted wrong
    results = verdicts(run_g2_checks(analysis))
    assert results['pairing line fit'] == PASS
    assert results['offsets agree between centres'] == WARN
    assert FAIL not in results.values(), results

    common = ['--data-directory', workspace['data'], '--master', master_copy,
              '--backup-directory', os.path.join(workspace['calibration'], 'backup'),
              '--report-directory', workspace['reports'], '--no-plots']
    assert filter_calibration_main(['fit-g2', log] + common + ['--apply']) == 0
    with open(master_copy) as master_file:
        applied = json.load(master_file)
    assert applied['manual_g1'] == load_master()['manual_g1']
    for wavelength in (700.0, 800.0, 950.0):     # g2_to_wl inverts the new wl_to_g2
        count = np.polyval(applied['manual_g2']['wl_to_g2'], wavelength)
        assert abs(np.polyval(applied['manual_g2']['g2_to_wl'], count) - wavelength) < 0.05
    with open(os.path.join(workspace['calibration'],
                           'stage1_edge_calibration_history.json')) as history_file:
        [entry] = json.load(history_file)
    assert entry['method'] == 'pairing' and abs(entry['pairing']['slope'] - TRUE_PAIRING[0]) < 0.003
    [report_directory] = os.listdir(workspace['reports'])
    with open(os.path.join(workspace['reports'], report_directory, 'report.txt')) as report_file:
        report_text = report_file.read()
    assert '[proposed] g1:g2 pairing' in report_text and '[not proposed] constant' in report_text

    shutil.rmtree(workspace['data'])
    os.makedirs(workspace['data'])
    rescan = analyse_g2(workspace, [play_g2_scans(workspace, pairing_bench(), master=applied,
                                                  centres=PAIRING_CENTRES,
                                                  half_range_steps=PAIRING_SCAN_HALF_RANGE,
                                                  log_name='g2_again.txt')], master=applied)
    # What sg now does: the g2 it sets (the scan's offset-0 frame) centres the beam, to within
    # the rounding of both counts. (The reported offsets read against g1_to_wl, a separately
    # fitted inverse that can miss wl_to_g1 near the ends of the walk (#40), so they are not
    # the measure here.)
    for scan in rescan.scans:
        [sg_record] = [record for record in scan.records
                       if record.frame_name.follower_offset_steps == 0]
        assert abs(scan.centre_count - sg_record.follower_count) < 0.8, \
            (scan.centre_nm, scan.centre_count, sg_record.follower_count)
    assert abs(rescan.proposed.slope - TRUE_PAIRING[0]) < 0.003


def test_g2_pairing_needs_three_centres_and_proposes_the_offset_with_fewer(workspace):
    analysis = analyse_g2(workspace, [play_g2_scans(workspace, pairing_bench(),
                                                    centres=(800, 880),
                                                    half_range_steps=PAIRING_SCAN_HALF_RANGE)])
    assert analysis.proposed_pairing is None and analysis.proposed is analysis.proposed_offset
    assert '2 centres measured, a line needs 3' in analysis.pairing_not_proposed
    assert verdicts(run_g2_checks(analysis))['pairing line fit'] == WARN


def test_g2_pairing_line_gate_fails_a_pairing_that_is_not_a_line_and_apply_refuses(workspace):
    """A planted curved pairing (quadratic in g1's count): the line misses the centres by more
    than 2 steps, the gate fails, and --apply leaves the master alone."""
    master_in_use, master_copy = master_with_wrong_pairing(workspace)
    log = play_g2_scans(workspace, pairing_bench(curvature_per_step_squared=1.5e-4),
                        master=master_in_use, centres=PAIRING_CENTRES,
                        half_range_steps=PAIRING_SCAN_HALF_RANGE)
    analysis = analyse_g2(workspace, [log], master=master_in_use)
    assert analysis.proposed.largest_residual_steps > 2.0
    assert verdicts(run_g2_checks(analysis))['pairing line fit'] == FAIL
    filter_calibration_main(['fit-g2', log, '--data-directory', workspace['data'],
                             '--report-directory', workspace['reports'], '--no-plots', '--apply',
                             '--master', master_copy,
                             '--backup-directory', os.path.join(workspace['calibration'], 'b')])
    with open(master_copy) as master_file:
        assert json.load(master_file) == master_in_use, "a failed gate must leave the master alone"


def test_g2_gates_fail_on_another_g1_calibration_and_a_window_off_the_scan(workspace):
    master = load_master()
    log = play_g2_scans(workspace, g2_bench(offset_steps=25.0))
    shifted_g1 = json.loads(json.dumps(master))
    shifted_g1['manual_g1']['wl_to_g1'][-1] += 4.0
    analysis = analyse_g2(workspace, [log], master=shifted_g1)
    results = verdicts(run_g2_checks(analysis))
    assert results['g1 where the calibration puts it'] == FAIL
    assert results['window inside the scan'] == FAIL

    master_copy = os.path.join(workspace['calibration'], 'master.json')
    shutil.copy(MASTER_PATH, master_copy)
    filter_calibration_main(['fit-g2', log, '--data-directory', workspace['data'],
                             '--report-directory', workspace['reports'], '--no-plots', '--apply',
                             '--master', master_copy,
                             '--backup-directory', os.path.join(workspace['calibration'], 'b')])
    with open(master_copy) as master_file:
        assert json.load(master_file) == master, "a failed gate must leave the master alone"


def test_g2_stage1_exit_cross_check_warns_when_the_relay_is_off(workspace):
    stage2 = play_g2_scans(workspace, g2_bench(), centres=(800, 880))
    stage1 = play_g2_scans(workspace, g2_bench(offset_steps=G2_TRUE_OFFSET_STEPS + 1.2),
                           centres=(800, 880), pinhole='stage1', log_name='g2_stage1.txt')
    analysis = analyse_g2(workspace, [stage2, stage1])
    assert analysis.reference_pinhole == 'stage2'
    assert abs(analysis.proposed.offset_steps - G2_TRUE_OFFSET_STEPS) < 0.15
    assert verdicts(run_g2_checks(analysis))['stage 1 exit cross-check'] == WARN


def test_fit_residual_gate_passes_to_0_20_nm_and_fails_above_0_30_nm():
    """DECISIONS §5: the fit residual passes up to 0.20 nm rms, warns to 0.30, fails above.
    Planted fits of a known rms (the earlier sessions' 0.136, 0.160, 0.240 and 0.700 nm among
    them) must land on the verdicts the limits give."""
    from types import SimpleNamespace
    from filter_calibration.analysis import PolynomialFit
    from filter_calibration.calibration_checks import EdgeCheckLimits, check_fit_residual

    def verdict_for_rms(rms_nm):
        residuals = list(np.array([1.0, -1.0] * 15) * rms_nm)
        fit = PolynomialFit(coefficients=[0.0, -0.44, 800.0], x_values=[], y_values=[],
                            residuals=residuals, labels=[f'frame{index}' for index in
                                                         range(len(residuals))])
        assert fit.residual_rms == pytest.approx(rms_nm)
        return check_fit_residual(SimpleNamespace(calibration=fit), EdgeCheckLimits()).verdict

    assert verdict_for_rms(0.136) == PASS
    assert verdict_for_rms(0.160) == PASS
    assert verdict_for_rms(0.199) == PASS
    assert verdict_for_rms(0.240) == WARN
    assert verdict_for_rms(0.299) == WARN
    assert verdict_for_rms(0.301) == FAIL
    assert verdict_for_rms(0.700) == FAIL


# ---------------------------------------------------------------------------- manual review
# DECISIONS §6: frames fitted by hand. The known answer is a frame with a second light component
# (RAM-F8): the automatic fit sums it with the core and is several nm off; the core's rows alone
# give the true edge.

from dataclasses import replace
from types import SimpleNamespace

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

from filter_calibration.analysis import FrameAnalysis
from filter_calibration.edge_fit import EdgeFit, FrameEdgeResult
from filter_calibration.manual_review import (ManualSelection, ManualSelectionError,
                                              ReviewSettings, columns_for_wavelengths,
                                              fit_manual_selection, frames_needing_review,
                                              rows_per_column_of)
from filter_calibration.manual_review_session import (ReviewCancelled, build_review_items,
                                                      review_session)
from filter_calibration.manual_review_window import (ACCEPTED, FrameReviewView, OverviewState,
                                                     OverviewView)
from filter_calibration.session import FrameRecord

LOBE_EDGE_SHIFT_NM = 4.5
CORE_BENCH = dict(SMALL_BENCH, band_sigma_rows=1.0)     # 2.4 rows FWHM, the core of 2026-11-23


def lobe_bench_of(bench):
    """The diffuse light 10 rows below the core whose edge is 4.5 nm redder (RAM-F8): light
    only, no bias or noise, to be added to the core's frame."""
    a, b, c = bench.true_edge_count_to_nm
    return replace(bench, true_edge_count_to_nm=(a, b, c + LOBE_EDGE_SHIFT_NM),
                   band_row=bench.band_row + 10, band_sigma_rows=3.5,
                   band_peak_counts=0.6 * bench.band_peak_counts, stray_light_counts=0.0,
                   bias_counts=0.0, noise_counts=0.0, random_seed=bench.random_seed + 1)


def add_lobe_to_saved_frame(path, bench, edge_count, triax_steps):
    with np.load(path, allow_pickle=False) as stored:
        arrays = {name: stored[name] for name in stored.files}
    lobe = lobe_bench_of(bench).image(edge_count, arrays['wavelength'], triax_steps,
                                      image_height=IMAGE_HEIGHT)
    arrays['image'] = (arrays['image'] + lobe).astype(np.float32)
    np.savez(path, **arrays)


def session_with_a_lobe_frame(workspace):
    """(bench, logs, damaged frame's file key, its true edge on the frame's axis): a played
    session whose walk frame nearest g1 +0 at 800 nm has the second light component added."""
    bench = SimulatedFilterBench(**CORE_BENCH)
    logs = play_session(workspace, bench, with_steps=False, with_repeatability=False)
    first_pass = analyse(workspace, logs)
    walk_at_800 = [frame for frame in first_pass.walk_frames_with_edges()
                   if frame.record.frame_name.centre_nm == 800]
    damaged = min(walk_at_800, key=lambda frame: abs(frame.record.frame_name.edge_offset_steps))
    add_lobe_to_saved_frame(damaged.record.frame_path, bench, damaged.record.edge_count,
                            damaged.record.triax_steps)
    truth = bench.true_edge_nm(damaged.record.edge_count) + \
        bench.axis_error_nm(damaged.record.triax_steps)
    return bench, logs, damaged.record.file_key, truth


def core_rows_reviewer(half_height_rows=3.0, choose=lambda item: item.flagged):
    """A reviewer that picks the rows within half_height_rows of the band's start row, for the
    frames `choose` accepts: what a person dragging over the core does."""
    def reviewer(items):
        return {item.name: ManualSelection(
            first_row=float(np.mean(item.start_rows)) - half_height_rows,
            last_row=float(np.mean(item.start_rows)) + half_height_rows,
            rows_per_column=item.rows_per_column) for item in items if choose(item)}
    return reviewer


def frame_of(analysis, file_key):
    return next(frame for frame in analysis.frames if frame.record.file_key == file_key)


def test_edge_fit_in_a_chosen_column_range_is_not_taken_by_a_bigger_light_step_outside_it():
    axis = frame_axis_nm(790.0)
    signal = synthetic_band_signal(axis, 800.0, height=12000.0) + \
        synthetic_band_signal(axis, 806.0, height=20000.0, noise=0.0)
    default_fit = fit_edge(signal, axis)
    assert abs(default_fit.edge_nm - 806.0) > 3.0, "the first rise is the one at 800 nm"
    first, last = columns_for_wavelengths(axis, 802.0, 825.0)
    fit, reason = attempt_edge_fit(signal, axis, column_range=(first, last))
    assert fit is not None, reason
    assert fit.edge_nm == pytest.approx(806.0, abs=0.05)
    assert fit.fit_window == (first, last + 1)


def test_edge_fit_in_a_column_range_cut_close_to_the_edge_is_refused():
    """A chosen range must reach minimum_chosen_margin_nm (3 nm) past the edge on both sides: the
    same clean edge fits with 5 nm each side, or 3.5 and 8, and is refused with 2.5 nm on
    either side."""
    axis = frame_axis_nm(790.0)
    signal = synthetic_band_signal(axis, 800.0)
    for blue_nm, red_nm, fitted in ((5.0, 5.0, True), (3.5, 8.0, True), (8.0, 3.5, True),
                                    (2.5, 8.0, False), (8.0, 2.5, False)):
        first, last = columns_for_wavelengths(axis, 800.0 - blue_nm, 800.0 + red_nm)
        fit, reason = attempt_edge_fit(signal, axis, column_range=(first, last))
        if fitted:
            assert fit is not None, reason
            assert fit.edge_nm == pytest.approx(800.0, abs=0.05)
        else:
            assert fit is None and 'past the edge' in reason, (blue_nm, red_nm, reason)


def test_edge_fit_in_a_column_range_too_short_for_a_rise_says_so():
    axis = frame_axis_nm(790.0)
    signal = synthetic_band_signal(axis, 800.0)
    fit, reason = attempt_edge_fit(signal, axis, column_range=(200, 230))
    assert fit is None and 'chosen x range' in reason


def test_columns_for_wavelengths_is_inclusive_clipped_and_order_free():
    axis = frame_axis_nm(790.0)
    assert columns_for_wavelengths(axis, 800.0, 790.0) == columns_for_wavelengths(axis, 790.0,
                                                                                   800.0)
    first, last = columns_for_wavelengths(axis, 700.0, 2000.0)
    assert (first, last) == (0, len(axis) - 1)
    assert columns_for_wavelengths(axis[::-1], axis[100], axis[200]) == (
        len(axis) - 201, len(axis) - 101)


def test_manual_rows_recover_the_core_edge_where_the_automatic_fit_sums_two_lights():
    bench = SimulatedFilterBench(**CORE_BENCH)
    axis, triax_steps = frame_axis_nm(768.0), 98304
    core = bench.image(5, axis, triax_steps, image_height=IMAGE_HEIGHT)
    image = core + lobe_bench_of(bench).image(5, axis, triax_steps, image_height=IMAGE_HEIGHT)
    closed = bench.image(-150, axis, triax_steps, image_height=IMAGE_HEIGHT)
    truth = bench.true_edge_nm(5) + bench.axis_error_nm(triax_steps)

    automatic = analyse_edge_frame(image, axis, closed)
    assert abs(automatic.edge.edge_nm - truth) > 1.0 and automatic.edge.width_nm > 2.0

    centre_row = automatic.band_row_at_centre
    selection = ManualSelection(centre_row - 3, centre_row + 3,
                                rows_per_column_of(automatic, axis))
    manual = fit_manual_selection(image, axis, closed, selection)
    assert manual.edge.edge_nm == pytest.approx(truth, abs=0.03)
    assert manual.edge.width_nm == pytest.approx(bench.edge_width_nm, abs=0.1)
    assert manual.band_row_at_centre == pytest.approx(centre_row, abs=0.01)

    columns = columns_for_wavelengths(axis, truth - 4.0, truth + 8.0)
    on_columns = fit_manual_selection(image, axis, closed, replace(
        selection, first_column=columns[0], last_column=columns[1]))
    assert on_columns.edge.edge_nm == pytest.approx(truth, abs=0.03)
    assert on_columns.edge.fit_window == (columns[0], columns[1] + 1)


def test_manual_rows_fit_a_band_too_faint_for_the_automatic_search():
    """The automatic search wants 300 counts of contrast to call something a band; a person can
    point at a fainter one, and the signal gate is off (they are the check)."""
    bench = SimulatedFilterBench(**dict(CORE_BENCH, band_peak_counts=220.0))
    axis, triax_steps = frame_axis_nm(768.0), 98304
    image = bench.image(5, axis, triax_steps, image_height=IMAGE_HEIGHT)
    closed = bench.image(-150, axis, triax_steps, image_height=IMAGE_HEIGHT)
    assert not analyse_edge_frame(image, axis, closed).band_found
    selection = ManualSelection(113.0, 127.0, 0.25 * 0.0774)     # the band's row is about 120
    manual = fit_manual_selection(image, axis, closed, selection)
    assert manual.band_found
    assert manual.edge.edge_nm == pytest.approx(
        bench.true_edge_nm(5) + bench.axis_error_nm(triax_steps), abs=0.1)


@pytest.mark.parametrize('selection, fragment', [
    (ManualSelection(10.0, 10.2, 0.0), 'less than'),
    (ManualSelection(-5.0, 10.0, 0.0), 'off the image'),
    (ManualSelection(10.0, 500.0, 0.0), 'off the image'),
    (ManualSelection(10.0, 20.0, 0.0, first_column=5), 'both ends'),
    (ManualSelection(10.0, 20.0, 0.0, first_column=500, last_column=100), 'not inside'),
    (ManualSelection(10.0, 20.0, 0.0, first_column=0, last_column=5000), 'not inside')])
def test_a_selection_that_does_not_fit_the_image_is_refused_with_a_reason(selection, fragment):
    image = np.zeros((IMAGE_HEIGHT, 1024))
    with pytest.raises(ManualSelectionError, match=fragment):
        fit_manual_selection(image, frame_axis_nm(790.0), None, selection)


def test_selections_survive_a_dictionary_round_trip():
    selection = ManualSelection(10.0, 20.0, 0.02, 300, 500, reasons=('edge width 2.5 nm',))
    assert ManualSelection.from_dictionary(json.loads(json.dumps(
        selection.to_dictionary()))) == selection


def stub_frame(name, edge_nm=None, width_nm=0.8, band_found=True, failure=''):
    """A FrameAnalysis with a made-up result, for the review triggers."""
    frame_name = frame_names.parse_frame_name(name)
    record = FrameRecord(frame_name=frame_name, index=0, motor_counts={}, triax_steps=None,
                         slit_width_um=None, acquired_at='', run_log_path='',
                         frame_path=f'/frames/{name}_000000.npz')
    edge = None if edge_nm is None else EdgeFit(
        edge_nm=edge_nm, edge_pixel=0.0, edge_uncertainty_nm=0.01, width_nm=width_nm,
        plateau=1.0, residual_fraction=0.01, window_reaches_chip_end=False, fit_window=(0, 10),
        parameters=())
    return FrameAnalysis(record=record, result=FrameEdgeResult(
        band_found=band_found, edge=edge, edge_failure=failure))


def stub_walk(changes_by_offset=None):
    """Seven walk frames at 800 nm on the line edge = 805.7 - 0.45 * offset, with changes
    ({offset: keyword arguments of stub_frame})."""
    frames = []
    for offset in (-30, -20, -10, 0, 10, 20, 30):
        arguments = dict(edge_nm=805.7 - 0.45 * offset)
        arguments.update((changes_by_offset or {}).get(offset, {}))
        frames.append(stub_frame(frame_names.edge_walk_name(800, offset), **arguments))
    return frames


def reasons_by_offset(flagged):
    return {entry.frame.record.frame_name.edge_offset_steps: entry.reasons for entry in flagged}


def test_clean_frames_are_not_flagged_and_every_trigger_names_its_reason():
    frames = stub_walk({-30: dict(edge_nm=None, failure='too little light'),
                        -20: dict(band_found=False, edge_nm=None),
                        -10: dict(width_nm=2.6),
                        0: dict(width_nm=0.1),
                        10: dict(edge_nm=805.7 - 4.5 + 0.8)})
    flagged = reasons_by_offset(frames_needing_review(frames))
    assert set(flagged) == {-30, -20, -10, 0, 10}, "20 and 30 are clean"
    assert 'too little light' in flagged[-30][0]
    assert flagged[-20] == ('no band found',)
    assert 'above 2 nm' in flagged[-10][0]
    assert 'below 0.3 nm' in flagged[0][0]
    assert '+0.80 nm from where its neighbours put it' in flagged[10][0]


def test_an_edge_just_inside_every_limit_is_not_flagged_and_a_frame_can_be_asked_for():
    frames = stub_walk({0: dict(width_nm=1.99, edge_nm=805.7 + 0.45), 10: dict(width_nm=0.31)})
    assert frames_needing_review(frames) == []
    asked = frames_needing_review(frames, requested_names=['s1edge_t800_g1p010',
                                                          's1edge_t800_g1m010_000000'])
    assert reasons_by_offset(asked) == {10: ('asked for by name',), -10: ('asked for by name',)}


def test_the_review_limits_are_settings():
    frames = stub_walk({0: dict(width_nm=1.2)})
    assert frames_needing_review(frames) == []
    assert len(frames_needing_review(frames, ReviewSettings(maximum_width_nm=1.0))) == 1


def test_two_bad_edges_among_seven_are_flagged_and_the_good_ones_are_not():
    """The robust line through the rest still says where each good frame belongs."""
    frames = stub_walk({-30: dict(edge_nm=805.7 + 13.5 + 1.0),
                        30: dict(edge_nm=805.7 - 13.5 - 1.0)})
    assert set(reasons_by_offset(frames_needing_review(frames))) == {-30, 30}


def test_one_bad_edge_among_the_five_of_a_walk_does_not_flag_its_good_neighbours():
    for bad_offset in (-20, 0, 20):
        frames = [frame for frame in stub_walk({bad_offset: dict(edge_nm=805.7 + 2.0 -
                                                                   0.45 * bad_offset)})
                  if abs(frame.record.frame_name.edge_offset_steps) != 30]
        assert len(frames) == 5
        assert set(reasons_by_offset(frames_needing_review(frames))) == {bad_offset}


def test_a_session_with_a_lobe_frame_flags_that_frame_and_no_clean_one(workspace):
    bench, logs, damaged_key, truth = session_with_a_lobe_frame(workspace)
    first_pass = analyse(workspace, logs)
    flagged = frames_needing_review(first_pass.frames)
    assert [entry.frame.record.file_key for entry in flagged] == [damaged_key]
    assert abs(frame_of(first_pass, damaged_key).edge.edge_nm - truth) > 1.0


def test_manual_rows_repair_the_calibration_a_lobe_frame_spoiled(workspace):
    bench, logs, damaged_key, truth = session_with_a_lobe_frame(workspace)
    first_pass = analyse(workspace, logs)
    selections = review_session(first_pass, core_rows_reviewer())
    assert list(selections) == [damaged_key]
    assert selections[damaged_key].reasons and 'width' in selections[damaged_key].reasons[0]

    repaired = analyse_session(read_session(logs, workspace['data']), load_master(),
                               manual_selections=selections)
    frame = frame_of(repaired, damaged_key)
    assert frame.edge.edge_nm == pytest.approx(truth, abs=0.05)
    assert frame.automatic_result.edge.edge_nm == frame_of(first_pass, damaged_key).edge.edge_nm
    assert repaired.calibration.residual_rms < first_pass.calibration.residual_rms / 3
    assert verdicts(run_edge_checks(repaired))['manual fits'] == WARN
    assert 'manual fits' not in verdicts(run_edge_checks(first_pass))
    others = [other for other in repaired.frames if other is not frame]
    assert all(other.manual_selection is None for other in others)


def test_a_selection_naming_no_edge_frame_is_refused(workspace):
    bench = SimulatedFilterBench(**CORE_BENCH)
    logs = play_session(workspace, bench, centres=(800,), with_steps=False,
                        with_repeatability=False)
    with pytest.raises(ManualSelectionError, match='no edge frame to fit by hand'):
        analyse_session(read_session(logs, workspace['data']), load_master(),
                        manual_selections={'s1edge_t800_g1p150_000000': ManualSelection(
                            100.0, 110.0, 0.0)})


def test_the_reviewer_cannot_choose_a_frame_it_was_not_offered(workspace):
    bench = SimulatedFilterBench(**CORE_BENCH)
    logs = play_session(workspace, bench, centres=(800,), with_steps=False,
                        with_repeatability=False)
    first_pass = analyse(workspace, logs)
    with pytest.raises(ManualSelectionError, match='not offered'):
        review_session(first_pass, lambda items: {'nothing_000000': ManualSelection(
            100.0, 110.0, 0.0)})


def manual_command(workspace, logs, extra=(), reviewer=None, no_plots=True):
    master_copy = os.path.join(workspace['calibration'], 'master.json')
    if not os.path.exists(master_copy):
        shutil.copy(MASTER_PATH, master_copy)
    arguments = ['manual'] + logs + [
        '--data-directory', workspace['data'], '--master', master_copy,
        '--report-directory', workspace['reports'],
        '--backup-directory', os.path.join(workspace['calibration'], 'backup')] + list(extra)
    return filter_calibration_main(arguments + (['--no-plots'] if no_plots else []),
                                   reviewer=reviewer)


def newest_report(workspace):
    return os.path.join(workspace['reports'], sorted(os.listdir(workspace['reports']))[-1])


def read_results(report_directory):
    with open(os.path.join(report_directory, 'results.json')) as results_file:
        return json.load(results_file)


def test_manual_command_end_to_end_then_replays_exactly_and_refuses_changed_frames(workspace):
    """The whole workflow without a window: the scripted reviewer stands in for the person, the
    report says what was done by hand, and the saved choices replay to the same calibration."""
    bench, logs, damaged_key, truth = session_with_a_lobe_frame(workspace)

    assert manual_command(workspace, logs, reviewer=core_rows_reviewer(), no_plots=False) == 0
    report = newest_report(workspace)
    assert {'manual_selections.json', 'report.txt', 'results.json', 'edge_fits.png'} <= \
        set(os.listdir(report))
    results = read_results(report)
    rows = {f"{row['name']}_{row['index']:06d}": row for row in results['frames']}
    assert [key for key, row in rows.items() if row['fit'] == 'by hand'] == [damaged_key]
    assert abs(rows[damaged_key]['edge_nm'] - truth) < 0.05
    assert abs(rows[damaged_key]['automatic_edge_nm'] - truth) > 1.0
    assert {check['name']: check['verdict'] for check in results['gate_checks']}[
        'manual fits'] == WARN
    with open(os.path.join(report, 'report.txt')) as report_file:
        assert '[by hand]' in report_file.read()
    with open(os.path.join(report, 'manual_selections.json')) as selections_file:
        saved = json.load(selections_file)
    assert list(saved['selections']) == [damaged_key]
    assert len(saved['selections'][damaged_key]['frame_sha256']) == 64

    replay_directory = os.path.join(workspace['reports'], 'replay')
    os.makedirs(replay_directory)
    saved_path = os.path.join(report, 'manual_selections.json')
    replay_arguments = ['manual'] + logs + [
        '--overrides', saved_path, '--data-directory', workspace['data'], '--master',
        os.path.join(workspace['calibration'], 'master.json'), '--report-directory',
        replay_directory, '--no-plots']
    assert filter_calibration_main(replay_arguments) == 0
    replayed = read_results(os.path.join(replay_directory, os.listdir(replay_directory)[0]))
    assert replayed['calibration_fit']['coefficients'] == \
        results['calibration_fit']['coefficients'], "the same choices give the same fit"

    with np.load(rows[damaged_key]['frame_path'], allow_pickle=False) as stored:
        arrays = {name: stored[name] for name in stored.files}
    arrays['image'] = arrays['image'] + 1.0
    np.savez(rows[damaged_key]['frame_path'], **arrays)
    assert filter_calibration_main(replay_arguments) == 2


def test_cancelling_the_review_writes_nothing(workspace):
    bench = SimulatedFilterBench(**CORE_BENCH)
    logs = play_session(workspace, bench, centres=(800,), with_steps=False,
                        with_repeatability=False)

    def closes_the_window(items):
        raise ReviewCancelled('closed')

    assert manual_command(workspace, logs, reviewer=closes_the_window) == 1
    assert os.listdir(workspace['reports']) == []


def test_manual_command_with_nothing_chosen_gives_the_fit_commands_result(workspace):
    bench = SimulatedFilterBench(**CORE_BENCH)
    logs = play_session(workspace, bench, with_steps=False, with_repeatability=False)
    assert manual_command(workspace, logs, reviewer=lambda items: {}) == 0
    manual_results = read_results(newest_report(workspace))
    assert 'manual fits' not in {check['name'] for check in manual_results['gate_checks']}
    assert filter_calibration_main(
        ['fit'] + logs + ['--data-directory', workspace['data'], '--master',
                          os.path.join(workspace['calibration'], 'master.json'),
                          '--report-directory', workspace['reports'], '--no-plots']) == 0
    fit_results = read_results(newest_report(workspace))
    assert fit_results['calibration_fit']['coefficients'] == \
        manual_results['calibration_fit']['coefficients']
    assert [row['edge_nm'] for row in fit_results['frames']] == \
        [row['edge_nm'] for row in manual_results['frames']]


# ---- the window's views, driven on an Agg canvas without a window

def review_items_of(workspace):
    bench, logs, damaged_key, truth = session_with_a_lobe_frame(workspace)
    first_pass = analyse(workspace, logs)
    flagged = frames_needing_review(first_pass.frames)
    items = build_review_items(first_pass, flagged)
    return items, damaged_key, truth


def agg_figure(width=14, height=9):
    figure = Figure(figsize=(width, height))
    FigureCanvasAgg(figure)
    return figure


def test_frame_view_refits_as_rows_and_columns_change_and_accepts_only_an_edge(workspace):
    items, damaged_key, truth = review_items_of(workspace)
    item = next(item for item in items if item.name == damaged_key)
    finished = []
    view = FrameReviewView(agg_figure(), item, '1 of 1', finished.append)
    view.figure.canvas.draw()
    assert abs(item.frame.result.edge.edge_nm - truth) > 1.0, "the automatic fit is wrong"
    assert item.reasons and 'edge width' in view.describe()

    centre = float(np.mean(item.start_rows))
    view.set_rows(centre + 3, centre - 3)               # either order
    assert (view.first_row, view.last_row) == (centre - 3, centre + 3)
    assert view.result.edge.edge_nm == pytest.approx(truth, abs=0.05)

    first_column, last_column = columns_for_wavelengths(view.wavelength_nm, truth - 4, truth + 8)
    view.set_columns_nm(truth + 8, truth - 4)
    assert (view.first_column, view.last_column) == (first_column, last_column)
    assert view.result.edge.fit_window == (first_column, last_column + 1)
    assert view.result.edge.edge_nm == pytest.approx(truth, abs=0.05)

    view.set_columns_nm(truth + 20, truth + 21)         # no edge up there
    assert view.result.edge is None
    view.accept()
    assert finished == [] and view.outcome is None, "nothing to accept without an edge"
    assert 'Nothing to accept' in view.info_text.get_text()

    view.clear_columns()
    assert view.first_column is None and view.result.edge is not None
    view.set_rows(centre - 400, centre)                 # off the image
    assert view.result is None and 'off the image' in view.problem
    assert 'NOT USABLE' in view.describe()
    view.reset_rows()
    assert view.first_row == item.start_rows[0]
    view.set_rows(centre - 3, centre + 3)
    view.accept()
    assert finished == [ACCEPTED]
    selection = view.current_selection()
    assert selection.reasons == item.reasons and selection.first_column is None
    assert selection.rows_per_column == pytest.approx(item.rows_per_column)


def test_frame_view_typed_rows_and_wavelengths_do_what_dragging_does(workspace):
    items, damaged_key, truth = review_items_of(workspace)
    item = next(item for item in items if item.name == damaged_key)
    view = FrameReviewView(agg_figure(), item, '1 of 1', lambda outcome: None)
    centre = float(np.mean(item.start_rows))
    first_typed, last_typed = round(centre - 3, 1), round(centre + 3, 1)
    view.row_boxes[0].set_val(f'{first_typed:.1f}')
    view.row_boxes[1].set_val(f'{last_typed:.1f}')
    assert (view.first_row, view.last_row) == (first_typed, last_typed)
    assert view.result.edge.edge_nm == pytest.approx(truth, abs=0.05)
    view.column_boxes[0].set_val(f'{truth - 4:.2f}')
    view.column_boxes[1].set_val(f'{truth + 8:.2f}')
    assert view.first_column is not None
    view.column_boxes[0].set_val('')
    view.column_boxes[1].set_val('')
    assert view.first_column is None


def test_frame_view_keep_and_stop_report_their_outcome(workspace):
    items, damaged_key, _ = review_items_of(workspace)
    item = next(item for item in items if item.name == damaged_key)
    outcomes = []
    FrameReviewView(agg_figure(), item, '1 of 2', outcomes.append).keep_automatic()
    FrameReviewView(agg_figure(), item, '2 of 2', outcomes.append).stop()
    assert outcomes == ['kept automatic', 'stopped']


def test_overview_marks_flagged_frames_pages_and_toggles_on_click(workspace):
    items, damaged_key, _ = review_items_of(workspace)
    state = OverviewState(items, panels_per_page=6)
    assert state.marked == {damaged_key}
    assert state.page_count == -(-len(items) // 6) and state.page == 0
    finished = []
    view = OverviewView(agg_figure(15, 9), state, lambda: finished.append(True))
    view.figure.canvas.draw()
    panel_axes = list(view.axes_items)
    assert len(panel_axes) == min(6, len(items))
    unmarked = next(axes for axes in panel_axes if view.axes_items[axes].name != damaged_key)
    unmarked_name = view.axes_items[unmarked].name
    view._clicked(SimpleNamespace(inaxes=unmarked))
    assert unmarked_name in state.marked
    unmarked = next(axes for axes in view.axes_items if view.axes_items[axes].name == unmarked_name)
    view._clicked(SimpleNamespace(inaxes=unmarked))
    assert unmarked_name not in state.marked
    view._clicked(SimpleNamespace(inaxes=None))         # a click outside the panels
    state.turn_page(+1)
    assert state.page == 1
    state.turn_page(-5)
    assert state.page == 0
    assert [item.name for item in state.marked_items()] == [damaged_key]
    view.start()
    assert state.started and finished == [True]


def test_the_neighbours_prediction_is_shown_by_default_and_can_be_hidden(workspace):
    """DECISIONS §6: by default the review shows where the neighbours put the edge; with
    show_neighbour_prediction off nothing shown gives it away (no line, no distance in the
    readout or in the flag reason), and the saved selection still records the full reason."""
    bench, logs, damaged_key, truth = session_with_a_lobe_frame(workspace)
    first_pass = analyse(workspace, logs)
    hidden = ReviewSettings(show_neighbour_prediction=False)

    def neighbour_line_drawn(view):
        return any(line.get_label() == 'where its neighbours put the edge'
                   for line in view.spectrum_axes.get_lines())

    shown_items = build_review_items(first_pass, frames_needing_review(first_pass.frames))
    shown = next(item for item in shown_items if item.name == damaged_key)
    assert shown.expected_edge_nm is not None
    assert any('nm from where its neighbours put it (limit' in reason for reason in shown.reasons)
    shown_view = FrameReviewView(agg_figure(), shown, '1 of 1', lambda outcome: None)
    assert neighbour_line_drawn(shown_view) and 'from its neighbours' in shown_view.describe()

    hidden_items = build_review_items(first_pass, frames_needing_review(first_pass.frames, hidden),
                                      review_settings=hidden)
    assert all(item.expected_edge_nm is None for item in hidden_items)
    item = next(item for item in hidden_items if item.name == damaged_key)
    neighbour_reasons = [reason for reason in item.reasons if 'neighbours' in reason]
    assert neighbour_reasons == ['edge is more than 0.5 nm from where its neighbours put it '
                                 '(prediction hidden)']
    view = FrameReviewView(agg_figure(), item, '1 of 1', lambda outcome: None)
    centre = float(np.mean(item.start_rows))
    view.set_rows(centre - 3, centre + 3)
    assert view.result.edge.edge_nm == pytest.approx(truth, abs=0.05)
    assert not neighbour_line_drawn(view) and 'from its neighbours' not in view.describe()

    selections = review_session(first_pass, core_rows_reviewer(
        choose=lambda candidate: candidate.name == damaged_key), hidden)
    assert any('nm from where its neighbours put it (limit' in reason
               for reason in selections[damaged_key].reasons)


def test_edge_frames_at_a_triax_position_without_an_axis_reference_are_reported():
    """Known answer, the 2026-12-04 case: the walk at TRIAX 102683 matches the axis reference,
    the single steps at 102672 (an 'st' 0.1 nm lower, from another plan) match nothing; the
    check names them. Without any axis reference the check stays silent (the 'axis references'
    check reports that)."""
    from filter_calibration.calibration_checks import check_frames_without_an_axis_reference
    from filter_calibration.calibration_checks import EdgeCheckLimits
    from filter_calibration.frame_names import EDGE_WALK, SINGLE_STEP, FrameName

    def frame(kind, steps, correction):
        return SimpleNamespace(edge=object(), axis_correction_nm=correction, record=SimpleNamespace(
            triax_steps=steps, frame_name=FrameName(name='x', kind=kind, centre_nm=800)))

    frames = [frame(EDGE_WALK, 102683, -0.187)] * 5 + [frame(SINGLE_STEP, 102672, None)] * 46
    reference = SimpleNamespace(correction_nm=-0.187, triax_steps=102683)
    with_reference = SimpleNamespace(frames=frames, axis_references={800: reference})
    result = check_frames_without_an_axis_reference(with_reference, EdgeCheckLimits())
    assert result.verdict == WARN and result.summary.startswith('46 edge frames')
    assert result.details[0] == 'single_step at 800 nm, TRIAX 102672: 46 frames'
    assert result.details[-1] == 'axis references at TRIAX [102683]'
    without = SimpleNamespace(frames=frames, axis_references={})
    assert check_frames_without_an_axis_reference(without, EdgeCheckLimits()) is None


# ---------------------------------------------------------------------------- bench session bundle

def make_notebook(workspace):
    notebook = os.path.join(os.path.dirname(workspace['data']), 'raman-notebook')
    os.makedirs(os.path.join(notebook, 'bench_sessions'))
    return notebook


def manifest_entries(session_folder):
    with open(os.path.join(session_folder, 'data', 'manifest.sha256')) as manifest:
        return dict(reversed(line.rstrip('\n').split('  ', 1)) for line in manifest)


def test_bundle_copies_a_run_folder_session_and_its_fit_matches_the_original(workspace):
    """Known answer: a session saved in run folders, bundled, gives the same calibration from the
    bundled copy as from the original files; every raw file is in the manifest with its hash."""
    from filter_calibration.bench_session_bundle import file_sha256
    bench = SimulatedFilterBench(**SMALL_BENCH)
    player = RunFilePlayer(bench, workspace['data'], workspace['logs'], load_master(),
                           use_run_folders=True)
    grating_pair_at = lambda centre: run_files.GratingPair(
        run_files.follower_steps_per_edge_step(load_master(), centre))
    logs = [player.play(run_files.edge_walk_lines((760, 800, 840), CHIP_PLACEMENT,
                                                  grating_pair_at, exposure_seconds=1.0),
                        'walk_20261201_100000.txt')]
    bench.lamp, player.slit_width_um = ARGON_MERCURY, 50
    logs.append(player.play(run_files.axis_reference_lines((760, 800, 840), CHIP_PLACEMENT),
                            'axis_20261201_110000.txt'))
    original = analyse(workspace, logs)
    assert original.calibration is not None
    notebook = make_notebook(workspace)

    status = filter_calibration_main(['bundle', *logs, '--session', '2026-12-01_test-session',
                                      '--data-directory', workspace['data'], '--notebook',
                                      notebook, '--no-plots'])
    assert status == 0
    session = os.path.join(notebook, 'bench_sessions', '2026-12-01_test-session')
    raw = os.path.join(session, 'data', 'raw')
    entries = manifest_entries(session)
    on_disk = sorted(os.path.relpath(os.path.join(root, name), raw).replace(os.sep, '/')
                     for root, _, names in os.walk(raw) for name in names)
    assert sorted(entries) == on_disk
    assert all(file_sha256(os.path.join(raw, path)) == digest for path, digest in entries.items())
    assert 'walk_20261201_100000.txt' in entries and \
        any(path.startswith('walk_20261201_100000/s1edge_t800_') for path in entries)
    with open(os.path.join(session, 'data', 'run_logs.txt')) as run_log_list:
        assert run_log_list.read().split() == [os.path.basename(log) for log in logs]
    assert file_sha256(os.path.join(session, 'data', 'master_calibration_at_session.json')) == \
        file_sha256(MASTER_PATH)
    results_paths = glob.glob(os.path.join(session, 'output', 'calibration_fit', '*',
                                           'results.json'))
    assert len(results_paths) == 1
    with open(results_paths[0]) as results_file:
        bundled = json.load(results_file)
    assert bundled['calibration_fit']['coefficients'] == pytest.approx(
        original.calibration.coefficients, abs=1e-12)
    with open(os.path.join(session, 'README.md')) as readme:
        text = readme.read()
    assert '## Conclusions' in text and '`walk_20261201_100000.txt`' in text


def test_bundle_of_old_layout_logs_with_an_include_and_its_refusals(workspace):
    """Logs without run folders: each frame is copied from its path under the data directory;
    --include adds a hand-typed folder. A second bundle under the same name, a malformed name and
    a dry run write nothing."""
    bench = SimulatedFilterBench(**SMALL_BENCH)
    logs = play_session(workspace, bench, centres=(800,), with_steps=False,
                        with_repeatability=False)
    reference_folder = os.path.join(workspace['data'], 's1ref_dark')
    os.makedirs(reference_folder)
    with open(os.path.join(reference_folder, 's1ref_dark_000000.npz'), 'wb') as reference:
        reference.write(b'not a real frame')
    notebook = make_notebook(workspace)
    common = [*logs, '--data-directory', workspace['data'], '--notebook', notebook, '--no-fit']

    assert filter_calibration_main(['bundle', *common, '--session', '2026-12-01_dry',
                                    '--dry-run']) == 0
    assert not os.path.exists(os.path.join(notebook, 'bench_sessions', '2026-12-01_dry'))
    assert filter_calibration_main(['bundle', *common, '--session', 'Bad Name']) == 1

    assert filter_calibration_main(['bundle', *common, '--session', '2026-12-01_old-layout',
                                    '--include', reference_folder]) == 0
    session = os.path.join(notebook, 'bench_sessions', '2026-12-01_old-layout')
    entries = manifest_entries(session)
    assert 's1ref_dark/s1ref_dark_000000.npz' in entries
    assert any(path.startswith('s1edge_t800_g1p000/') for path in entries)
    assert any(path.startswith('s1axis_t800_arhg/') for path in entries)
    found_again = read_session([os.path.join(session, 'data', 'raw', os.path.basename(log))
                                for log in logs], os.path.join(session, 'data', 'raw'))
    assert not found_again.missing_frames and len(found_again.records) == \
        len(read_session(logs, workspace['data']).records)

    manifest_before = manifest_entries(session)
    assert filter_calibration_main(['bundle', *common, '--session',
                                    '2026-12-01_old-layout']) == 1
    assert manifest_entries(session) == manifest_before


def test_bundle_copies_the_master_the_run_logs_record(workspace):
    """The logs' headers record the master's SHA-256: the matching file among the candidates is
    chosen (also when only its line endings differ, as on the Windows bench PC), a mismatch or
    several recorded masters are noted, and with nothing recorded the current master is taken
    and the note says so."""
    from filter_calibration.bench_session_bundle import choose_master, file_sha256
    older, newer = (os.path.join(workspace['calibration'], name) for name in ('older.json',
                                                                              'newer.json'))
    for path, text in ((older, '{"a": 1}'), (newer, '{"a": 2}')):
        with open(path, 'w') as master_file:
            master_file.write(text)

    def log_recording(name, master_path):
        path = os.path.join(workspace['logs'], name)
        with open(path, 'w') as log:
            log.write(f'# run file: x\n# master calibration: C:\\\\somewhere\\\\master.json '
                      f'(SHA-256 {file_sha256(master_path)})\n2026-12-01T10:00:00\trg\t1\n')
        return path

    logs = [log_recording('a.txt', older), log_recording('b.txt', older)]
    choice = choose_master(logs, candidate_paths=[newer, older])
    assert choice.path == older and choice.matches_the_logs and choice.note == ''
    mixed = choose_master(logs + [log_recording('c.txt', newer)], candidate_paths=[newer, older])
    assert mixed.path == older and 'different master calibrations' in mixed.note
    given = choose_master(logs, given_master=newer)
    assert given.path == newer and not given.matches_the_logs and '--master' in given.note
    plain = os.path.join(workspace['logs'], 'plain.txt')
    with open(plain, 'w') as log:
        log.write('2026-12-01T10:00:00\trg\t1\n')
    unrecorded = choose_master([plain], candidate_paths=[newer])
    assert not unrecorded.matches_the_logs and 'record no master' in unrecorded.note

    windows_copy = os.path.join(workspace['calibration'], 'windows.json')
    with open(windows_copy, 'wb') as master_file:
        master_file.write(b'{\r\n "a": 3\r\n}\r\n')
    recorded_on_windows = log_recording('d.txt', windows_copy)
    checked_out_here = os.path.join(workspace['calibration'], 'here.json')
    with open(checked_out_here, 'wb') as master_file:
        master_file.write(b'{\n "a": 3\n}\n')
    line_endings = choose_master([recorded_on_windows], candidate_paths=[newer, checked_out_here])
    assert line_endings.path == checked_out_here and line_endings.matches_the_logs
    assert 'line endings' in line_endings.note


# ---------------------------------------------------------------------------- stage descriptions

def test_stage_2_names_and_run_files_use_its_own_motors_and_move():
    """DECISIONS §7: stage 2's frame names parse back to stage 2 with g3 offsets; a name with the
    other stage's motor is not a frame of either; its run files move with 'sm', jog g3 with g4
    following, and are named stage2_*.txt."""
    from filter_calibration.stages import STAGE_1, STAGE_2
    name = frame_names.edge_walk_name(800, -3, STAGE_2)
    assert name == 's2edge_t800_g3m003'
    parsed = frame_names.parse_frame_name(name)
    assert (parsed.stage, parsed.kind, parsed.edge_offset_steps) == (2, frame_names.EDGE_WALK, -3)
    assert frame_names.parse_frame_name('s2edge_t800_g1m003') is None
    assert frame_names.parse_frame_name('s1edge_t800_g3m003') is None
    assert frame_names.parse_frame_name(frame_names.edge_walk_name(800, 30, STAGE_2)).is_edge_free
    assert not frame_names.parse_frame_name(frame_names.edge_walk_name(800, 4, STAGE_2)).is_edge_free

    pair = run_files.GratingPair(-0.97, STAGE_2)
    lines = run_files.edge_walk_lines([800], CHIP_PLACEMENT, lambda centre: pair, stage=STAGE_2)
    assert 'sm 800' in lines and not any(line.startswith('sg ') for line in lines)
    assert any(line.startswith('g3 ') for line in lines) and \
        any(line.startswith('g4 ') for line in lines)
    assert not any(line.split()[0] in ('g1', 'g2') for line in lines if line)
    walk_names = [line.split()[1] for line in lines if line.startswith('filename ')]
    assert walk_names[:9] == [frame_names.edge_walk_name(800, offset, STAGE_2)
                              for offset in STAGE_2.walk_offsets_steps]
    with pytest.raises(ValueError):
        run_files.edge_walk_lines([800], CHIP_PLACEMENT, lambda centre: pair, stage=STAGE_1)
    repeat = run_files.repeatability_lines(800, CHIP_PLACEMENT, stage=STAGE_2, cycles=1)
    assert 'sm 720' in repeat and not any(line.startswith('sg ') for line in repeat)
    assert set(run_files.run_file_names(STAGE_2).values()) == {
        'stage2_edge_walk.txt', 'stage2_single_steps.txt', 'stage2_repeatability.txt',
        'stage2_axis_references.txt', 'stage2_g4_slit_scan.txt'}


def test_the_follower_ratio_and_limits_come_from_the_stage():
    """Stage 2's pairing is d g4 / d g3 from manual_g3 and manual_g4 (about -0.97 in the master
    in use); its slope limits are its own; stage 1's are the defaults."""
    from filter_calibration.calibration_checks import EdgeCheckLimits, limits_for_stage
    from filter_calibration.stages import STAGE_1, STAGE_2
    master = load_master()
    expected = master['manual_g4']['wl_to_g4'][0] / master['manual_g3']['wl_to_g3'][0]
    assert run_files.follower_steps_per_edge_step(master, 800, STAGE_2) == \
        pytest.approx(expected)
    assert limits_for_stage(STAGE_1) == EdgeCheckLimits()
    assert limits_for_stage(STAGE_2).slope_range_nm_per_step == (1.0, 4.0)


def test_a_session_mixing_both_stages_is_refused():
    from filter_calibration.analysis import stage_of_session
    from filter_calibration.session import FramesFound
    records = [SimpleNamespace(frame_name=frame_names.parse_frame_name(name))
               for name in ('s1edge_t800_g1p000', 's2edge_t800_g3p000')]
    with pytest.raises(ValueError, match='each stage on its own'):
        stage_of_session(FramesFound(records=records))
    assert stage_of_session(FramesFound(records=records[1:])).number == 2
    assert stage_of_session(FramesFound()).number == 1


def play_stage_2_session(workspace, bench, centres=(760, 800, 840)):
    """A stage 2 session played on a stage 2 bench: walk, single steps, repeatability, axis
    references, as `plan --stage 2` writes them. Returns the run log paths."""
    master = load_master()
    player = RunFilePlayer(bench, workspace['data'], workspace['logs'], master, stage=STAGE_2)
    pair_at = lambda centre: run_files.GratingPair(
        run_files.follower_steps_per_edge_step(master, centre, STAGE_2), STAGE_2)
    logs = [player.play(run_files.edge_walk_lines(centres, CHIP_PLACEMENT, pair_at,
                                                  exposure_seconds=1.0, stage=STAGE_2),
                        'walk2.txt'),
            player.play(run_files.single_step_lines(800, CHIP_PLACEMENT, pair_at(800),
                                                    reverse_steps=2, stage=STAGE_2),
                        'steps2.txt'),
            player.play(run_files.repeatability_lines(800, CHIP_PLACEMENT, cycles=1,
                                                      stage=STAGE_2), 'repeatability2.txt')]
    bench.lamp, player.slit_width_um = ARGON_MERCURY, 50
    logs.append(player.play(run_files.axis_reference_lines(centres, CHIP_PLACEMENT,
                                                           stage=STAGE_2), 'axis2.txt'))
    bench.lamp, player.slit_width_um = HALOGEN, 500
    return logs


def test_a_simulated_stage_2_session_recovers_the_planted_g3_calibration(workspace):
    """Known answer: a stage 2 bench whose edge sits at a planted polynomial in the g3 count (about
    2.1 nm per step) and whose axis reads high. The analysis reads the session as stage 2,
    corrects the axis with the Ar-Hg frames, recovers the planted calibration, proposes manual_g3
    and manual_g4 entries (g4 moved at the master's pairing), and reports in g3 and g4 terms."""
    bench = SimulatedFilterBench(**dict(SMALL_BENCH, **STAGE_2_BENCH))
    logs = play_stage_2_session(workspace, bench)
    session_analysis = analyse(workspace, logs)
    assert session_analysis.stage is STAGE_2
    assert set(session_analysis.master) == {'manual_g3', 'manual_g4'}
    fit = session_analysis.calibration
    assert len(fit.x_values) == 27                      # 3 centres x 9 offsets
    for count in fit.x_values:
        assert fit(count) == pytest.approx(bench.true_edge_nm(count), abs=0.03)
    for summary in session_analysis.centres:
        assert summary.slope_nm_per_step == pytest.approx(2.1, abs=0.05)
    proposed = session_analysis.proposed
    for wavelength in (770, 800, 830):
        count = np.polyval(proposed.wl_to_edge, wavelength)
        assert bench.true_edge_nm(count) == pytest.approx(wavelength, abs=0.05)
    steps = session_analysis.single_step_runs[0]
    assert steps.slope_nm_per_step == pytest.approx(2.1, abs=0.05)
    results = verdicts(run_edge_checks(session_analysis))
    assert results['edge moves with g3'] == PASS and FAIL not in results.values()

    assert filter_calibration_main(['fit', *logs, '--data-directory', workspace['data'],
                                    '--report-directory', workspace['reports']]) == 0
    [report] = glob.glob(os.path.join(workspace['reports'], '*'))
    assert os.path.basename(report).startswith('stage2_edge_')     # the folder names its stage
    with open(os.path.join(report, 'results.json')) as results_file:
        saved = json.load(results_file)
    assert saved['format'] == 'stage2_edge_calibration/1'
    assert 'g3_count' in saved['frames'][0] and 'g1_count' not in saved['frames'][0]
    assert set(saved['proposed_master_entries']) >= {'g3_to_wl', 'wl_to_g3', 'wl_to_g4',
                                                     'g4_to_wl'}
    assert os.path.isfile(os.path.join(report, 'g3_calibration.png'))
    with open(os.path.join(report, 'report.txt')) as report_file:
        text = report_file.read()
    assert text.startswith('Stage 2 edge calibration (g3)') and 'manual_g3.wl_to_g3' in text


def test_plan_stage_2_writes_the_stage_2_run_files(workspace):
    output = os.path.join(workspace['logs'], 'runfiles')
    assert filter_calibration_main(['plan', '--stage', '2', '--exposure', '1',
                                    '--axis-exposure', '15', '--output-directory', output]) == 0
    assert sorted(os.listdir(output)) == ['stage2_axis_references.txt', 'stage2_edge_walk.txt',
                                          'stage2_g4_slit_scan.txt', 'stage2_repeatability.txt',
                                          'stage2_single_steps.txt']
    with open(os.path.join(output, 'stage2_edge_walk.txt')) as walk_file:
        walk = walk_file.read().splitlines()
    assert 'sm 800' in walk and 'filename s2edge_t800_g3m004' in walk
    assert any(line.startswith('# Halogen lamp in the straight section before stage 2')
               for line in walk)


def g4_slit_bench(master, offset_steps, trend_steps_per_g3_step=0.0, pointing_steps_per_nm=0.0):
    """A stage 2 bench whose best g4 sits offset_steps (plus a trend in the g3 count) from where
    the master's manual_g4 puts it for the wavelength manual_g3 gives, seen through the narrowed
    TRIAX slit (the aperture)."""
    edge_to_wl = np.poly1d(master['manual_g3']['g3_to_wl'])
    wl_to_g4 = np.poly1d(master['manual_g4']['wl_to_g4'])
    planted = wl_to_g4(edge_to_wl) + np.poly1d([trend_steps_per_g3_step, offset_steps])
    return SimulatedFilterBench(**dict(SMALL_BENCH, **STAGE_2_BENCH),
                                true_edge_to_follower_centre=tuple(planted.coeffs),
                                aperture_in=True, pointing_steps_per_nm=pointing_steps_per_nm)


def play_g4_slit_scan(workspace, bench, centres=(760, 800, 840)):
    master = load_master()
    player = RunFilePlayer(bench, workspace['data'], workspace['logs'], master, slit_width_um=50,
                           stage=STAGE_2)
    return [player.play(run_files.g4_slit_scan_lines(centres, CHIP_PLACEMENT,
                                                     exposure_seconds=1.0), 'g4scan.txt')]


def test_the_g4_slit_scan_finds_a_planted_g4_offset_and_a_flat_band(workspace):
    """Known answer: best g4 planted +1.5 steps from the calibration in use at every centre. The
    scan finds +1.5 at each centre with no trend, no residual dispersion and the band not moving
    with g4 (stage 2 has no periscope); every check passes; fit-g4 writes its report."""
    from filter_calibration.g4_slit_analysis import analyse_g4_slit_session, run_g4_checks
    master = load_master()
    logs = play_g4_slit_scan(workspace, g4_slit_bench(master, 1.5))
    analysis = analyse_g4_slit_session(read_session(logs, workspace['data']), master)
    assert [scan.centre_nm for scan in analysis.scans] == [760, 800, 840]
    for scan in analysis.scans:
        assert scan.offset_steps == pytest.approx(1.5, abs=0.1), scan.centre_nm
        assert abs(scan.mismatch_steps_per_nm) < 0.005
        assert abs(scan.rows_per_g4_step) < 0.05
    assert analysis.mean_offset_steps == pytest.approx(1.5, abs=0.1)
    assert abs(analysis.offset_trend_steps_per_100nm) < 0.2
    assert set(verdicts(run_g4_checks(analysis)).values()) == {PASS}

    assert filter_calibration_main(['fit-g4', *logs, '--data-directory', workspace['data'],
                                    '--report-directory', workspace['reports']]) == 0
    report = glob.glob(os.path.join(workspace['reports'], 'stage2_g4_*'))[0]
    assert os.path.isfile(os.path.join(report, 'g4_slit_scan.png'))
    with open(os.path.join(report, 'results.json')) as results_file:
        assert json.load(results_file)['mean_offset_steps'] == pytest.approx(1.5, abs=0.1)


def test_the_g4_slit_scan_measures_a_planted_trend_and_residual_dispersion(workspace):
    """Known answer: g4's best count drifts 0.02 steps per g3 step from the calibration in use
    (about 0.94 steps per 100 nm at 0.47 g3 steps/nm), and within a frame the best g4 changes by
    -0.03 steps per nm (pointing +0.03 steps per nm away from the edge). Both are recovered and
    flagged."""
    from filter_calibration.g4_slit_analysis import analyse_g4_slit_session, run_g4_checks
    master = load_master()
    logs = play_g4_slit_scan(workspace, g4_slit_bench(master, 1.5, 0.02, 0.03),
                             centres=(720, 800, 880))
    analysis = analyse_g4_slit_session(read_session(logs, workspace['data']), master)
    g3_steps_per_nm = master['manual_g3']['wl_to_g3'][0]
    assert analysis.offset_trend_steps_per_100nm == pytest.approx(
        0.02 * g3_steps_per_nm * 100, abs=0.15)
    for scan in analysis.scans:
        assert scan.mismatch_steps_per_nm == pytest.approx(-0.03, abs=0.005)
    results = verdicts(run_g4_checks(analysis))
    assert results['g4 follows g3'] == WARN and results['residual dispersion'] == WARN


def test_fit_leaves_the_g4_slit_scan_frames_out(workspace):
    """A wildcard over a stage 2 session's logs catches the g4 slit scan's too: `fit` must give
    the same calibration with it as without it."""
    master = load_master()
    bench = g4_slit_bench(master, 1.5)
    edge_logs = play_stage_2_session(workspace, bench)
    scan_logs = play_g4_slit_scan(workspace, bench, centres=(800,))
    without = analyse(workspace, edge_logs)
    with_scan = analyse(workspace, edge_logs + scan_logs)
    assert with_scan.calibration.coefficients == pytest.approx(without.calibration.coefficients)
    assert all(frame.result is None for frame in with_scan.frames
               if frame.record.frame_name.kind == frame_names.G4_SLIT_SCAN)


# ---------------------------------------------------------------------------- frame identity

def play_identified_session(workspace, bench):
    """A small session saved as `runfile` saves it now: run folders, frames carrying identity."""
    master = load_master()
    player = RunFilePlayer(bench, workspace['data'], workspace['logs'], master,
                           use_run_folders=True, with_identity=True)
    pair_at = lambda centre: run_files.GratingPair(
        run_files.follower_steps_per_edge_step(master, centre))
    walk = player.play(run_files.edge_walk_lines((760, 800, 840), CHIP_PLACEMENT, pair_at,
                                                 exposure_seconds=1.0),
                       'stage1_edge_walk_20261209_100000.txt')
    bench.lamp, player.slit_width_um = ARGON_MERCURY, 50
    axis = player.play(run_files.axis_reference_lines((760, 800, 840), CHIP_PLACEMENT),
                       'stage1_axis_references_20261209_101000.txt')
    bench.lamp, player.slit_width_um = HALOGEN, 500
    return [walk, axis]


def test_the_log_writer_and_the_reader_agree_on_every_frame(workspace):
    """RunLogWriter (what `runfile` writes through) records commands as the analysis reads them,
    and the identity it gives a frame is the one read_session expects for it."""
    log_path = os.path.join(workspace['logs'], 'probe_20261209_090000.txt')
    with run_frames.RunLogWriter(log_path, ['run file: probe.txt'], 'sess',
                                 clock=lambda: '2026-12-09T09:00:00') as writer:
        writer.record('allmotors', {'g1': 4, 'g2': -4})
        writer.record('rg', 102684)
        writer.record('ren', 500.0)
        writer.record('filename s1ref_probe', None)
        folder = os.path.join(writer.frames_directory, 's1ref_probe')
        os.makedirs(folder)
        identity = writer.identity_for_frame('s1ref_probe', 0)
        np.savez(os.path.join(folder, 's1ref_probe_000000.npz'), image=np.zeros((2, 2)),
                 wavelength=np.zeros(2), metadata=json.dumps({'run': identity}))
        writer.record('acquire', None)
    with open(log_path) as log:
        header = [line for line in log if line.startswith('#')]
    assert header == ['# run file: probe.txt\n', '# data folder: probe_20261209_090000\n',
                      '# bench session: sess\n']
    assert identity['state_in_log'] == {'motor_counts': {'g1': 4, 'g2': -4},
                                        'triax_steps': 102684, 'slit_width_um': 500.0}
    found = read_session([log_path], workspace['data'])
    assert found.frames_with_identity == 1 and not found.identity_disagreements
    assert run_frames.read_frame_identity(found.records[0].frame_path)['bench_session'] == 'sess'


def test_frames_carrying_identity_pass_and_older_frames_add_no_gate_line(workspace):
    """The gate reports only on frames that carry an identity: a session from before has no
    'frames match their run logs' line, so its report is unchanged."""
    bench = SimulatedFilterBench(**SMALL_BENCH)
    identified = analyse(workspace, play_identified_session(workspace, bench))
    assert identified.frames_found.frames_with_identity == len(
        [record for record in identified.frames_found.records if record.frame_path])
    assert verdicts(run_edge_checks(identified))['frames match their run logs'] == PASS

    older = os.path.join(workspace['reports'], 'older')
    for name in ('data', 'logs'):
        os.makedirs(os.path.join(older, name))
    old_session = analyse({'data': os.path.join(older, 'data')}, play_session(
        {'data': os.path.join(older, 'data'), 'logs': os.path.join(older, 'logs')},
        SimulatedFilterBench(**SMALL_BENCH), with_steps=False, with_repeatability=False))
    assert old_session.frames_found.frames_with_identity == 0
    assert 'frames match their run logs' not in verdicts(run_edge_checks(old_session))


def test_a_frame_copied_into_another_run_fails_the_identity_gate(workspace):
    """The 2026-12-08 risk: a frame of one run sitting where another run's frame of the same name
    should be. Its identity names the other run, and the gate fails (apply refuses)."""
    bench = SimulatedFilterBench(**SMALL_BENCH)
    logs = play_identified_session(workspace, bench)
    walk_folder = os.path.splitext(logs[0])[0]
    axis_folder = os.path.splitext(logs[1])[0]
    walk_frame = sorted(glob.glob(os.path.join(walk_folder, '*', '*.npz')))[0]
    axis_frame = sorted(glob.glob(os.path.join(axis_folder, '*', '*.npz')))[0]
    shutil.copy(walk_frame, axis_frame)
    session_analysis = analyse(workspace, logs)
    [(file_key, disagreements)] = session_analysis.frames_found.identity_disagreements
    assert file_key == os.path.basename(axis_frame)[:-4]
    assert any('run' in text and 'stage1_edge_walk_20261209_100000' in text
               for text in disagreements)
    assert verdicts(run_edge_checks(session_analysis))['frames match their run logs'] == FAIL


# ---------------------------------------------------------------------------- bench sessions

from bench_session import closing as session_closing  # noqa: E402
from bench_session import folders as session_folders  # noqa: E402


def test_session_names_take_the_date_unless_given_one():
    import datetime
    today = datetime.date(2026, 12, 9)
    assert session_folders.session_name(['g1-g2'], today) == '2026-12-09_g1-g2'
    assert session_folders.session_name(['G1', 'g2', 'attempt'], today) == \
        '2026-12-09_g1-g2-attempt'
    assert session_folders.session_name(['2026-12-08_g1-g2'], today) == '2026-12-08_g1-g2'
    for words in ([], ['g1_g2'], ['g1/g2']):
        with pytest.raises(session_folders.BenchSessionError):
            session_folders.session_name(words, today)


def test_run_selection_by_kind_and_by_run_id():
    logs = ['/s/stage1_edge_walk_20261208_140154.txt', '/s/stage1_edge_walk_20261208_160000.txt',
            '/s/stage1_axis_references_20261208_131152.txt',
            '/s/stage1_g2_pinhole_stage2_20261208_142056.txt',
            '/s/typed_commands_20261208_130000.txt']
    by_kind = session_folders.select_run_logs(logs, {'stage1_edge_walk',
                                                     'stage1_axis_references'})
    assert [os.path.basename(path) for path in by_kind] == [
        'stage1_edge_walk_20261208_140154.txt', 'stage1_edge_walk_20261208_160000.txt',
        'stage1_axis_references_20261208_131152.txt']
    assert len(session_folders.select_run_logs(logs)) == 4, 'typed commands are never default'
    chosen = session_folders.select_run_logs(logs, {'stage1_edge_walk'}, ['140154', '131152'])
    assert [os.path.basename(path) for path in chosen] == [
        'stage1_edge_walk_20261208_140154.txt', 'stage1_axis_references_20261208_131152.txt']
    assert session_folders.select_run_logs(logs, None, ['typed']) == [logs[-1]]
    with pytest.raises(session_folders.BenchSessionError, match='--runs 14015x'):
        session_folders.select_run_logs(logs, None, ['140154', '14015x'])


def make_notebook(workspace):
    notebook = os.path.join(workspace['reports'], 'raman-notebook')
    os.makedirs(os.path.join(notebook, 'bench_sessions'))
    return notebook


def test_closing_a_session_writes_the_manifest_the_masters_and_keeps_a_readme(workspace):
    notebook = make_notebook(workspace)
    folder = session_folders.session_folder(notebook, '2026-12-09_probe')
    os.makedirs(folder.raw_directory)
    master_lf = os.path.join(workspace['calibration'], 'master.json')
    with open(master_lf, 'wb') as master_file:
        master_file.write(b'{\n "a": 1\n}\n')
    crlf_sha = __import__('hashlib').sha256(b'{\r\n "a": 1\r\n}\r\n').hexdigest()
    log_path = os.path.join(folder.raw_directory, 'stage1_edge_walk_20261209_100000.txt')
    with open(log_path, 'w') as log:
        log.write(f'# master calibration: C:\\x\\master.json (SHA-256 {crlf_sha})\n'
                  '2026-12-09T10:00:00\tacquire\tNone\n')
    os.makedirs(os.path.join(folder.raw_directory, 'stage1_edge_walk_20261209_100000', 'a'))
    with open(os.path.join(folder.raw_directory, 'stage1_edge_walk_20261209_100000', 'a',
                           'a_000000.npz'), 'wb') as frame:
        frame.write(b'frame')
    lines = session_closing.close_session(folder, [master_lf])
    assert any('same content, other line endings' in line for line in lines)
    assert os.path.isfile(os.path.join(folder.data_directory, 'master_calibrations',
                                       f'{crlf_sha[:12]}.json'))
    with open(os.path.join(folder.data_directory, 'manifest.sha256')) as manifest:
        manifest_paths = [line.split('  ', 1)[1].strip() for line in manifest]
    assert manifest_paths == ['stage1_edge_walk_20261209_100000.txt',
                              'stage1_edge_walk_20261209_100000/a/a_000000.npz']
    readme_path = os.path.join(folder.path, 'README.md')
    with open(readme_path) as readme:
        text = readme.read()
    assert '| `stage1_edge_walk_20261209_100000.txt` | 10:00:00 | 1 |' in text
    assert 'fit --session 2026-12-09_probe' in text
    with open(readme_path, 'w') as readme:
        readme.write('written by hand')
    session_closing.close_session(folder, [master_lf])
    with open(readme_path) as readme:
        assert readme.read() == 'written by hand'


def test_fit_takes_a_bench_session_by_name_and_reports_into_it(workspace):
    """`fit --session`: the session's edge runs from data/raw/, the report and a copy of the
    master in output/calibration_fit/; --runs narrows it; the errors say what to give."""
    notebook = make_notebook(workspace)
    folder = session_folders.session_folder(notebook, '2026-12-09_probe')
    os.makedirs(folder.raw_directory)
    play_identified_session({'data': folder.raw_directory, 'logs': folder.raw_directory},
                            SimulatedFilterBench(**SMALL_BENCH))
    with open(os.path.join(folder.raw_directory, 'typed_commands_20261209_090000.txt'),
              'w') as typed:
        typed.write('# data folder: typed_commands_20261209_090000\n')
    common = ['--session', folder.name, '--notebook', notebook, '--no-plots']
    assert filter_calibration_main(['fit', *common]) == 0
    [report] = glob.glob(os.path.join(folder.output_directory, 'calibration_fit', 'stage1_edge_*'))
    assert os.path.isfile(os.path.join(report, 'master_calibration_used.json'))
    with open(os.path.join(report, 'results.json')) as results_file:
        results = json.load(results_file)
    assert sorted(os.path.basename(path) for path in results['provenance']['run_logs']) == [
        'stage1_axis_references_20261209_101000.txt', 'stage1_edge_walk_20261209_100000.txt']
    assert {check['name']: check['verdict'] for check in results['gate_checks']}[
        'frames match their run logs'] == PASS

    assert filter_calibration_main(['fit', *common, '--runs', '100000']) == 0
    assert filter_calibration_main(['fit', *common, '--runs', '235959']) == 1
    assert filter_calibration_main(['fit', '--runs', '100000', '--no-plots']) == 1
    assert filter_calibration_main(['fit', 'x.txt', *common]) == 1
    assert filter_calibration_main(['fit-g2', *common]) == 1, 'no pinhole runs in it'
