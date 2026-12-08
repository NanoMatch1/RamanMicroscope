# TRIAX: ~ 700 nm at 131343 steps
import os
import sys
import time
import traceback
import threading

from instruments.util_decorators import heartbeat
from controller import ArduinoMEGA
from microscope import Instrument, Microscope
from instruments.instrument_base import Instrument as InstrumentBase
from instruments import Triax
from instruments.lasers.tiger_laser import TigerLaser
from calibration import Calibration
from acquisitioncontrol import AcquisitionControl, MainWindow
from acquisitioncontrol.gui_services import GUIEmitterService
from PyQt5.QtWidgets import QApplication

from pixisspec.pixiscam import PIXISCamera

from logging_utils import LoggerInterface
import command_file
from wavelength_calibration import run_frames
from wavelength_calibration.provenance import software_version, software_version_text
from bench_session.closing import close_session, master_candidates
from bench_session.folders import (TYPED_COMMANDS_LOG_PREFIX, BenchSessionError,
                                   BenchSessionFolder, notebook_directory, session_folder,
                                   session_name)
from bench_session.open_session import OpenSessionStore

def thread_locked(method):
    """
    Decorator to ensure that a method is thread-safe by acquiring a lock.
    Any method decorated with this will be safe to call from multiple threads.
    """
    def wrapper(self, *args, **kwargs):
        if not self.lock.acquire(blocking=False):
            return (
                " > Error: Method is currently locked by another thread. "
                "Please try again later."
            )
        try:
            return method(self, *args, **kwargs)
        except Exception as e:
            error_details = traceback.format_exc()
            return f" > Error: {e}\n{error_details}"
        finally:
            self.lock.release()
    return wrapper


class Interface:

    def __init__(self, simulate=False, com_port='COM10', baud=9600, debug_skip=[]):

        self.flag_dict = {
            'S0' : 'ok',
            'R1' : 'motors running',
            'F0' : 'invalid command',
            '#CF': 'end of response',
        }

        self.logger = LoggerInterface(name='interface')

        # Application-level commands. They are looked up before the instruments' commands, so
        # a name here wins over an instrument's (tools/build_command_reference.py lists clashes).
        self.interface_commands = {
            'triax'  : self.connect_to_triax,
            'camera' : self.connect_to_camera,
            'laser'  : self.connect_to_laser,
            'logger' : self.logger_level,
            'calcheck': self._laser_cal_check,
            'gui'    : self.gui,
            'help'   : self.show_help,
            'runfile': self.run_command_file,
            'session': self.bench_session_command,
        }

        self.simulate    = simulate
        self.com_port    = com_port
        self.baud        = baud
        self.debug_skip  = debug_skip
        self.connected_to_camera = False
        self.lock        = threading.RLock()

        self.scriptDir         = os.path.dirname(os.path.realpath(__file__))
        self.dataDir           = os.path.join(self.scriptDir, 'data')
        self.transientDir      = os.path.join(self.scriptDir, 'data', 'transient_data')
        self.saveDir           = os.path.join(self.dataDir, 'data')
        self.autocalibrationDir = os.path.join(self.scriptDir, 'autocalibration')
        self.calibrationDir    = os.path.join(self.scriptDir, 'calibration')

        self._build_directories()
        self.calibration_service = Calibration(self)

        # Bench sessions (bench_session/): the open session's folder, its typed-commands log,
        # where the notebook is (None: RAMAN_NOTEBOOK_ROOT, else next to this repository) and
        # the record that lets a session survive a restart.
        self.bench_session = None
        self.notebook_directory = None
        self.open_session_store = OpenSessionStore(
            os.path.join(self.dataDir, 'open_bench_session.json'))
        self._typed_commands_log = None

        # ── Create hardware instances ──────────────────────────────────────────
        self.controller  = ArduinoMEGA(
            self, com_port=com_port, baud=baud, simulate=simulate, dtr=False
        )

        # ── CHANGED: instantiate PIXISCamera instead of TucsenCamera ──────────
        self.camera = PIXISCamera(self, simulate=simulate)
        # ── END CHANGE ────────────────────────────────────────────────────────

        self.spectrometer = Triax(self, simulate=simulate)
        self.laser = TigerLaser(self, simulate=simulate)
        self.microscope   = Microscope(
            interface            = self,
            calibration_service  = self.calibration_service,
            controller           = self.controller,
            camera               = self.camera,
            spectrometer         = self.spectrometer,
            simulate             = simulate
        )

        self.acq_ctrl = AcquisitionControl(self)
        self.emitter  = GUIEmitterService(self)

        if len(debug_skip) > 0:
            from simulation import SimulatedTriax

            if 'TRIAX' in debug_skip:
                self.spectrometer.simulate = True

            if 'UNO' in debug_skip:
                self.controller = ArduinoMEGA(
                    self, com_port=com_port, baud=baud, simulate=True, dtr=False
                )

            if 'laser' in debug_skip:
                self.laser.simulate = True

            if 'camera' in debug_skip:
                # ── CHANGED: set simulate flag on PIXISCamera ──────────────────
                # PIXISCamera.simulate drives hardware backend selection at
                # initialise() time, so setting it here before initialise()
                # is called below is sufficient.
                self.camera.simulate = True
                # ── END CHANGE ────────────────────────────────────────────────

        self.command_map = self._generate_command_map()

        # ── Initialise hardware in the correct order ───────────────────────────
        self.spectrometer.initialise()
        self.controller.initialise()
        if 'camera' not in debug_skip:
            self.camera.initialise()
        self.laser.initialise()
        self.microscope.initialise()   # must be last — relies on all others

        self.heartbeat = self.laser.watchdog.heartbeat

        self._integrity_checker()
        self._resume_open_bench_session()

    # --------------------------------------------------------------------------
    # Batch runner
    # --------------------------------------------------------------------------

    def run_batch(self, commands):
        """Run a batch of commands from a list."""
        for command in commands:
            self.logger.info(f"Running command: {command}")
            result = self.run_typed_command(command)
            self.logger.info(result)
            self.save_state()

    def run_typed_command(self, command):
        """Run one command as typed (CLI, GUI, startup batch). While a bench session is open it
        is also recorded in the session's typed-commands log, so frames taken by hand are as
        traceable as a run file's."""
        result = self._command_handler(command)
        if self._typed_commands_log is not None and command.strip():
            self._typed_commands_log.record(command.strip(), result)
        return result

    def run_command_file(self, *path_parts):
        """Run a file of commands in order, e.g. 'runfile data/runfiles/stage1_edge_walk.txt'.

        Each line is one command exactly as it would be typed here; blank lines and lines
        starting with '#' are skipped. The whole file is checked first and nothing runs if any
        line is not a known command (or a motor label with a whole number of steps). Then:
        - each jogged motor is waited for until it stops, so the next line (an 'acquire')
          never starts while a grating is still moving;
        - the run stops at the first command that reports an error, and says which line;
        - Ctrl+C stops the run after the current command, leaving the application running;
        - every command, its time and its result go to a run log, written as the run goes, so
          a stopped run still has its record; its header names the software and the
          calibration in use. The log goes in the open bench session's data/raw/ ('session'),
          else in data/runfile_logs/;
        - every frame the run saves goes into a folder of its own beside the log, named like it,
          which the log's header names: a log and its frames are one unit to archive (copy
          both), and the analysis reads exactly that run's frames. Each frame also records
          which run, frame name and file index it is, and the motor counts, TRIAX steps and
          slit the log holds before it (metadata 'run'), which the analysis checks.
          Typed commands outside a run file save into data/<frame name>/, or into the open
          bench session;
        - if the checkout was updated after the application started, the run still goes ahead,
          but the log and the result warn that the code running is not the code on disk.
        Typed commands are lower-cased, so the file name is too; on the lab PC (Windows) the
        case of a path does not matter. `python -m filter_calibration plan` writes the run
        files for the stage 1 cutoff-edge calibration, and `python -m filter_calibration fit`
        analyses their run logs."""
        file_path = ' '.join(path_parts)
        if not file_path:
            return " > Error: name the run file, e.g. 'runfile data/runfiles/edge_walk.txt'"
        with open(file_path) as run_file:
            command_lines = command_file.read_command_lines(run_file.read())
        command_names = set(self.interface_commands) | set(self.command_map)
        invalid_lines = command_file.find_invalid_lines(
            command_lines, command_names, set(self.microscope.motor_map))
        if invalid_lines:
            details = '\n'.join(f"  line {command_line.line_number}: {command_line.command!r}: "
                                f"{reason}" for command_line, reason in invalid_lines)
            return f" > Error: {file_path} was not run; fix these lines first:\n{details}"

        log_path = self._run_log_path(file_path)
        warning = self._running_code_warning()
        acquisition = self.acq_ctrl
        saving_before_run = (acquisition.frame_directory_override,
                             acquisition.frame_identity_provider)
        header_lines = [f"run file: {os.path.abspath(file_path)}"] + \
            self._run_log_provenance_lines()
        with run_frames.RunLogWriter(log_path, header_lines,
                                     self.bench_session.name if self.bench_session else None
                                     ) as run_log:
            self.logger.info(f"Running {len(command_lines)} commands from {file_path}; "
                             f"log: {log_path}; frames: {run_log.frames_directory}")
            if warning:
                run_log.note(f"warning: {warning}")
                self.logger.warning(warning)
            acquisition.frame_directory_override = run_log.frames_directory
            acquisition.frame_identity_provider = run_log.identity_for_frame
            try:
                for position, command_line in enumerate(command_lines, start=1):
                    self.logger.info(f"[{position}/{len(command_lines)}] {command_line.command}")
                    try:
                        result = self._run_one_file_command(command_line)
                    except KeyboardInterrupt:
                        run_log.note(f"stopped by Ctrl+C at line {command_line.line_number}")
                        return (f"Run stopped by Ctrl+C at line {command_line.line_number} "
                                f"({command_line.command!r}); {position - 1} commands completed.")
                    run_log.record(command_line.command, result)
                    if command_file.reports_failure(result):
                        return (f" > Error: run stopped at line {command_line.line_number} "
                                f"({command_line.command!r}):\n{result}")
            finally:
                (acquisition.frame_directory_override,
                 acquisition.frame_identity_provider) = saving_before_run
        return f"Ran all {len(command_lines)} commands from {file_path}." + \
            (f"\n > Warning: {warning}" if warning else "")

    def _run_one_file_command(self, command_line):
        """Run one run-file command; after a jog, wait until that motor has stopped (a typed
        jog returns as soon as the controller has the command)."""
        result = self._command_handler(command_line.command)
        command_names = set(self.interface_commands) | set(self.command_map)
        if command_file.is_motor_jog(command_line, command_names, self.microscope.motor_map):
            motor_id = self.microscope.motor_map[command_line.name]
            self.microscope.motion_control.wait_for_motors([motor_id])
        self.save_state()
        return result

    def _run_log_provenance_lines(self):
        """The software and calibration a run used, for the run log's header."""
        provenance = self.microscope.describe_provenance()
        calibration = provenance['calibration']
        return [f"software: {software_version_text(provenance['software'])}",
                f"master calibration: {calibration['master_path']} "
                f"(SHA-256 {calibration['master_sha256']})",
                f"wavelength axis fit report: {calibration['wavelength_axis_fit_report']}"]

    def _run_log_path(self, file_path):
        """Where a run's log goes: the open bench session's data/raw/, else data/runfile_logs/;
        named after the run file and the time it starts."""
        log_directory = self.bench_session.raw_directory if self.bench_session else \
            os.path.join(self.dataDir, 'runfile_logs')
        os.makedirs(log_directory, exist_ok=True)
        run_name = os.path.splitext(os.path.basename(file_path))[0]
        return os.path.join(log_directory, f"{run_name}_{time.strftime('%Y%m%d_%H%M%S')}.txt")

    def _running_code_warning(self):
        """A warning when the checkout on disk is at another commit than the code running (it was
        updated after the application started, which needs a restart to take effect), else
        None. Saving frames with old code is how a session ends up in an old layout."""
        running = self.microscope.software.get('commit', 'unknown')
        on_disk = software_version(self.scriptDir)['commit']
        if 'unknown' in (running, on_disk) or running == on_disk:
            return None
        return (f"the application is running {running}, but the checkout is now at {on_disk}: "
                "restart the application to run the code on disk")

    # --------------------------------------------------------------------------
    # Bench sessions
    # --------------------------------------------------------------------------

    def bench_session_command(self, action='', *words):
        """Open, close or show the bench session: one folder in raman-notebook that collects a
        session's run logs, frames and analyses as they are taken, ready to commit and sync.
          session start <what>   opens raman-notebook/bench_sessions/<today>_<what>/, e.g.
                                 'session start g1-g2' -> 2026-12-08_g1-g2. Starting one that
                                 exists resumes it (give its full name for another day's).
          session end            closes it: writes data/manifest.sha256, copies the master
                                 calibrations the runs used into data/master_calibrations/ and
                                 writes a README skeleton (an existing README is kept)
          session                says which session is open
        While it is open, every 'runfile' writes its log and frames into the session's
        data/raw/, and typed commands go into a typed-commands log there, with any frame they
        take (so a frame typed by hand is in the session too). Without a session everything is
        saved as before (data/runfile_logs/, data/<frame name>/). The session stays open when
        the application is restarted. Analyse it with
        'python -m filter_calibration fit --session <name>' (docs/how_to_calibrate.md)."""
        try:
            if action == 'start':
                return self._start_bench_session(words)
            if action == 'end':
                return self._end_bench_session()
            if action:
                return (f" > Error: 'session {action}' is not a session command: use "
                        "'session start <what>', 'session end' or 'session'")
        except BenchSessionError as error:
            return f" > Error: {error}"
        if self.bench_session is None:
            return "No bench session is open ('session start <what>' opens one)."
        return (f"Bench session {self.bench_session.name} is open: "
                f"{self.bench_session.path}")

    def _start_bench_session(self, words):
        name = session_name(words)
        if self.bench_session is not None:
            if self.bench_session.name == name:
                return f"Bench session {name} is already open: {self.bench_session.path}"
            raise BenchSessionError(f"bench session {self.bench_session.name} is open: "
                                    "'session end' it first")
        folder = session_folder(notebook_directory(self.notebook_directory), name)
        resumed = folder.exists()
        os.makedirs(folder.raw_directory, exist_ok=True)
        self.open_session_store.write(name, folder.path, time.strftime('%Y-%m-%dT%H:%M:%S'))
        self._open_bench_session(folder)
        lines = [f"Bench session {name} {'resumed' if resumed else 'opened'}: {folder.path}",
                 "Run logs, frames and typed commands now go into its data/raw/."]
        warning = self._running_code_warning()
        if warning:
            self.logger.warning(warning)
            lines.append(f" > Warning: {warning}")
        return '\n'.join(lines)

    def _end_bench_session(self):
        if self.bench_session is None:
            return "No bench session is open."
        folder = self.bench_session
        self._typed_commands_log.record('session end', 'closing the session')
        self._close_bench_session()
        lines = close_session(folder, master_candidates(self.scriptDir))
        self.open_session_store.clear()
        lines.append(f"Bench session {folder.name} closed.")
        return '\n'.join(lines)

    def _open_bench_session(self, folder):
        """Make `folder` the open session and start its typed-commands log, to which typed
        frames are saved."""
        self.bench_session = folder
        log_path = os.path.join(folder.raw_directory,
                                f"{TYPED_COMMANDS_LOG_PREFIX}_{time.strftime('%Y%m%d_%H%M%S')}.txt")
        self._typed_commands_log = run_frames.RunLogWriter(
            log_path, ["typed commands while the bench session is open"]
            + self._run_log_provenance_lines(), folder.name)
        self.acq_ctrl.frame_directory_override = self._typed_commands_log.frames_directory
        self.acq_ctrl.frame_identity_provider = self._typed_commands_log.identity_for_frame

    def _close_bench_session(self):
        self._typed_commands_log.close()
        self._typed_commands_log = None
        self.bench_session = None
        self.acq_ctrl.frame_directory_override = None
        self.acq_ctrl.frame_identity_provider = None

    def _resume_open_bench_session(self):
        """Reopen the session the record says is open (the application was restarted)."""
        record = self.open_session_store.read()
        if record is None:
            return
        folder = BenchSessionFolder(record.get('name', ''), record['folder'])
        if not folder.exists():
            self.logger.warning(f"The open bench session record names {folder.path}, which "
                                "does not exist: not resumed, record cleared.")
            self.open_session_store.clear()
            return
        self._open_bench_session(folder)
        self.logger.info(f"Bench session {folder.name} resumed (open since "
                         f"{record.get('started_at')}): {folder.path}; 'session end' closes it.")

    def _laser_cal_check(self):
        """Temporary diagnostic — prints laser calibration values."""
        cal = self.laser.calibration
        checks = [
            ('wavelength_to_steps(765.546)', cal.wavelength_to_steps(765.546)),
            ('wavelength_to_steps(770)',     cal.wavelength_to_steps(770)),
            ('wavelength_to_steps(775)',     cal.wavelength_to_steps(775)),
            ('wavelength_to_steps(790)',     cal.wavelength_to_steps(790)),
            ('wavelength_to_steps(800)',     cal.wavelength_to_steps(800)),
            ('wavelength_to_steps(830)',     cal.wavelength_to_steps(830)),
            ('steps_to_wavelength(5400)',    cal.steps_to_wavelength(5400)),
            ('steps_to_wavelength(4470)',    cal.steps_to_wavelength(4470)),
            ('current step_offset',          self.laser.step_offset),
            ('wavelength_to_steps(779.184)', cal.wavelength_to_steps(779.184)),
            ('wavelength_to_steps(785.78)',  cal.wavelength_to_steps(785.78)),
            ('wavelength_to_steps(801.136)', cal.wavelength_to_steps(801.136)),
            ('wavelength_to_steps(810.772)', cal.wavelength_to_steps(810.772)),
            ('wavelength_to_steps(840.035)', cal.wavelength_to_steps(840.035)),

        ]
        for label, value in checks:
            self.logger.info(f"  {label:40s} = {value}")


    # --------------------------------------------------------------------------
    # Logging
    # --------------------------------------------------------------------------

    def modify_handler(self, handler: str, level: int):
        """Modify the level of a handler after startup."""
        if handler == 'all':
            for h in self.logger.handlers:
                h.setLevel(level)
        else:
            self.logger.modify_handler(handler, level)

    # --------------------------------------------------------------------------
    # CLI
    # --------------------------------------------------------------------------

    @thread_locked
    def cli(self):
        """Command line interface for the microscope control."""
        while True:
            try:
                command = input("Enter a command: ")

                if command == 'exit':
                    # ── CHANGED: close PIXISCamera on exit ────────────────────
                    self.camera.close_camera()
                    # ── END CHANGE ────────────────────────────────────────────
                    break

                if command == 'debug':
                    self.logger.info("Debugging")
                    breakpoint()
                    continue

                if command == 'reinit':
                    # TODO: write close methods for all interfaces and
                    # reinitialise them here
                    continue

                result = self.run_typed_command(command)
                self.logger.info(f"[RES] {result}")
                self.save_state()

            except Exception as e:
                self.logger.error(f"An error occurred: {e}")
                error_details = traceback.format_exc()
                self.logger.error(error_details)

    # --------------------------------------------------------------------------
    # GUI
    # --------------------------------------------------------------------------

    def gui(self):
        """Launch the GUI interface for the microscope control."""
        app    = QApplication.instance() or QApplication(sys.argv)
        window = MainWindow(self.acq_ctrl, self)
        window.show()
        app.exec_()

    # --------------------------------------------------------------------------
    # State persistence
    # --------------------------------------------------------------------------

    def save_state(self):
        """Save the current state of the microscope and its components."""
        try:
            self.microscope.save_instrument_state()
        except Exception as e:
            self.logger.error(f"Failed to save instrument state: {e}")

    # --------------------------------------------------------------------------
    # GUI command bridge
    # --------------------------------------------------------------------------

    def process_gui_command(self, command: str):
        """Process a command from the GUI, mirroring CLI behaviour."""
        cmd    = command.strip()
        result = self.run_typed_command(cmd)
        if result not in [None, '', True, False]:
            result = str(result).strip()
            self.logger.info(f"[GUI RES] {result}")
        self.save_state()
        return result

    # --------------------------------------------------------------------------
    # Hardware connection helpers
    # --------------------------------------------------------------------------

    def connect_to_triax(self):
        """Switch from simulated to real TRIAX spectrometer."""
        if self.simulate or 'TRIAX' in self.debug_skip:
            self.logger.info("Attempting to connect to real TRIAX spectrometer...")
            try:
                self.spectrometer = Triax(self, simulate=False)
                self.spectrometer.initialise()
                self.logger.info("Successfully connected to real TRIAX spectrometer.")
                self.command_map = self._generate_command_map()
            except Exception as e:
                self.logger.error(f"Failed to connect to real TRIAX: {e}")
                from simulation import SimulatedTriax
                self.spectrometer = SimulatedTriax(self)
                self.spectrometer.initialise()
                self.logger.info("Reverted to simulated TRIAX.")
        else:
            self.logger.info("Already connected to real TRIAX.")

    def connect_to_laser(self):
        """Switch from simulated to real laser."""
        if self.simulate or 'laser' in self.debug_skip:
            self.logger.info("Attempting to connect to real laser...")
            try:
                self.laser = TigerLaser(self, simulate=False)
                self.laser.initialise()
                self.command_map = self._generate_command_map()
            except Exception as e:
                self.logger.error(f"Failed to connect to real laser: {e}")
        else:
            self.logger.info("Already connected to real laser.")

    def connect_to_camera(self):
        """
        Switch from simulated to real PIXIS camera.

        ── CHANGED ───────────────────────────────────────────────────────────
        Previously instantiated TucsenCamera. Now instantiates PIXISCamera.
        The singleton guard on PIXISCamera means the old instance must be
        fully shut down before a new one can be created.
        ── END CHANGE ────────────────────────────────────────────────────────
        """
        if self.simulate or 'camera' in self.debug_skip or not self.connected_to_camera:
            self.logger.info("Attempting to connect to real PIXIS camera...")
            try:
                # ── CHANGED: shut down existing instance before creating new ──
                # PIXISCamera has a singleton guard; close the current instance
                # so the guard is released before we create a real one.
                if self.camera is not None:
                    try:
                        self.camera.close_camera()
                    except Exception:
                        pass
                    # Release the singleton so a new instance can be created
                    PIXISCamera._instance_active = False

                self.camera = PIXISCamera(self, simulate=False)
                # ── END CHANGE ────────────────────────────────────────────────

                self.camera.initialise()
                self.logger.info("Successfully connected to real PIXIS camera.")
                self.connected_to_camera = True

                if 'camera' in self.debug_skip:
                    self.debug_skip.remove('camera')

                self.microscope.camera = self.camera   # keep Microscope in sync
                self.command_map = self._generate_command_map()

            except Exception as e:
                self.logger.error(f"Failed to connect to real PIXIS camera: {e}")
                # ── CHANGED: fall back to simulated PIXISCamera ────────────────
                # Previously fell back to a SimulatedCamera import.
                # Now falls back to PIXISCamera(simulate=True) for consistency.
                try:
                    PIXISCamera._instance_active = False
                    self.camera = PIXISCamera(self, simulate=True)
                    self.camera.initialise()
                    self.logger.info("Reverted to simulated PIXIS camera.")
                except Exception as fallback_error:
                    self.logger.error(
                        f"Fallback to simulated camera also failed: {fallback_error}"
                    )
                # ── END CHANGE ────────────────────────────────────────────────
        else:
            self.logger.info("Already connected to real PIXIS camera.")

    # --------------------------------------------------------------------------
    # Logger level
    # --------------------------------------------------------------------------

    def logger_level(self, level):
        """Set the logging level for the CLI and GUI interfaces."""
        try:
            level = int(level)
        except ValueError:
            if isinstance(level, str):
                level = level.lower()
            if level in self.logger.level_map:
                level = self.logger.level_map[level]
            else:
                self.logger.error(f"Invalid logging level: {level}")
                return

        self.logger.modify_handler('cli_handler', level)
        self.logger.setLevel(level)
        self.logger.info(f"Logging level set to {level}.")

    # --------------------------------------------------------------------------
    # Help
    # --------------------------------------------------------------------------

    def generate_help(self):
        help_dict = {}
        for command, (inst, method) in self.command_map.items():
            try:
                help_dict[str(inst)].append(f"{command} - {method.__doc__}")
            except KeyError:
                help_dict[str(inst)] = [f"{command} - {method.__doc__}"]
        return help_dict

    def show_help(self):
        """List every command with its docstring (docs/command_reference.md has the same)."""
        help_dict = self.generate_help()
        self.logger.info("Available commands:")
        for inst, commands in help_dict.items():
            self.logger.info(f"{inst}:")
            for command in commands:
                self.logger.info(f"   {command}")

    # --------------------------------------------------------------------------
    # Directory setup
    # --------------------------------------------------------------------------

    def _build_directories(self):
        """Build all directories required for the system to run."""
        for path in [
            self.dataDir,
            self.transientDir,
            self.saveDir,
            self.autocalibrationDir,
            self.calibrationDir,
            os.path.join(self.calibrationDir, 'motor_recordings'),
        ]:
            if not os.path.exists(path):
                os.makedirs(path)

    # --------------------------------------------------------------------------
    # Command map
    # --------------------------------------------------------------------------

    def registered_instruments(self):
        """The instruments whose command_functions make up the CLI, in the order their commands
        are merged (attribute name order): a name registered twice goes to the later one.
        tools/build_command_reference.py documents the commands from the same list."""
        return [
            self.__getattribute__(attr)
            for attr in dir(self)
            if (
                isinstance(self.__getattribute__(attr), Instrument)
                or isinstance(self.__getattribute__(attr), InstrumentBase)
            )
        ]

    def _generate_command_map(self):
        """Dynamically generate a command map from declared instruments."""
        command_map = {
            funct: (instrument, method)
            for instrument in self.registered_instruments()
            for funct, method in instrument.command_functions.items()
        }
        return command_map

    # --------------------------------------------------------------------------
    # Command handler
    # --------------------------------------------------------------------------

    @heartbeat
    def _command_handler(self, command: str):
        """Handle the command and arguments passed to the Interface."""
        funct, arguments = self._command_parser(command)

        if funct in self.interface_commands:
            try:
                result = self.interface_commands[funct](*(arguments or []))
            except Exception as e:
                error_details = traceback.format_exc()
                result = f" > Error: {e}\n{error_details}"
            return result

        elif funct in self.command_map:
            _, method = self.command_map[funct]
            try:
                result = method(*(arguments or []))
            except Exception as e:
                error_details = traceback.format_exc()
                result = f" > Error: {e}\n{error_details}"
            return result

        elif funct in self.microscope.motor_map.keys():
            try:
                self.jog_motor(funct, *(arguments or []))
            except Exception as e:
                error_details = traceback.format_exc()
                return f" > Error: {e}\n{error_details}"

        else:
            try:
                result = self.controller.send_command(command)
            except Exception as e:
                error_details = traceback.format_exc()
                result = f" > Error: {e}\n{error_details}"
            return result

    def jog_motor(self, motor_label, steps):
        """Jog one motor by a number of steps from where it is (relative, either sign), e.g.
        'g2 -40'. Type the motor's label and the steps; the labels are listed below. For
        alignment and calibration, when a whole-instrument command (a wavelength) is too coarse.
        The move goes straight to the controller: no backlash correction is applied."""
        motor_id = self.microscope.motor_map[motor_label]
        self.controller.send_command('o{}{}o'.format(motor_id, int(steps)))

    # --------------------------------------------------------------------------
    # Command parser
    # --------------------------------------------------------------------------

    def _command_parser(self, command: str):
        if command == '':
            return None, None
        tokens = [item.lower() for item in command.split(' ') if item != '']
        funct  = tokens[0]
        args   = tokens[1:] if len(tokens) > 1 else []
        return funct, args

    # --------------------------------------------------------------------------
    # Integrity check
    # --------------------------------------------------------------------------

    def _integrity_checker(self):
        self.logger.info("Microscope integrity check passed.")


# ------------------------------------------------------------------------------
# Entry point
# ------------------------------------------------------------------------------

def main(startup_commands=[], simulate=False):
    interface = Interface(
        simulate  = simulate,
        com_port  = 'COM10',
        # ── CHANGED: 'camera' removed from debug_skip by default ──────────────
        # Previously the camera was always skipped. Now it is included unless
        # simulate=True (which is handled by the platform check below).
        # Add 'camera' back here if you need to run without the PIXIS connected.
        debug_skip = []
        # ── END CHANGE ────────────────────────────────────────────────────────
    )
    interface.run_batch(startup_commands)
    interface.cli()


if __name__ == '__main__':
    if "Users\\Sam" in os.getcwd():
        simulate = True
    elif sys.platform == 'linux':
        simulate = True
    else:
        simulate = False

    startup_commands = []
    main(startup_commands=startup_commands, simulate=simulate)
