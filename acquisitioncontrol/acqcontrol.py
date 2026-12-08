import os
import time
import json
import numpy as np
import tkinter as tk

import numpy as np
import math

import traceback

from PyQt5.QtCore import QObject, pyqtSignal
# from ..instruments.instrument_base import heartbeat
from instruments.util_decorators import heartbeat
from wavelength_calibration.run_frames import FRAME_IDENTITY_KEY


def average_frames(frames):
    """Mean of the frames, each weighted equally, as float32."""
    return np.mean([frame.astype(np.float32) for frame in frames], axis=0)


class ScanSequenceGenerator:

    def __init__(self, acq_ctrl):
        self.acq_ctrl = acq_ctrl
        self.scan_mode = acq_ctrl.scan_mode
        self.motion_parameters = acq_ctrl.motion_parameters
        self.wavelength_parameters = acq_ctrl.wavelength_parameters
        self.polarization_parameters = acq_ctrl.polarization_parameters

    def _generate_array(self, start, end, step):
        """
        Return a list from start to end (exclusive) in increments of step.
        If step <= 0 or start == end, returns [start].
        """
        if step <= 0 or start == end:
            return [start]
        try:
            return np.arange(start, end, step).tolist()
        except Exception as e:
            print(f"Error generating array from {start} to {end} step {step}: {e}")
            return [start]

    def generate_map_sequence(self):
        """
        Build a 3D map scan sequence over X, Y with varying polarization and wavelength.
        Uses X resolution for both X and Y as a temporary workaround.
        Returns list of [position, polarization, wavelength] entries, with None for unchanged values.
        """
        # Unpack parameters
        wl_params = self.wavelength_parameters
        pol_params = self.polarization_parameters['input']
        motion = self.motion_parameters
        z0 = motion['start_position']['z']
        x_res = motion['resolution']['x']
        y_res = x_res  # workaround: use X resolution for Y

        # Generate axes
        wl_list = self._generate_array(wl_params['start_wavelength'], wl_params['end_wavelength'], wl_params['resolution'])
        pol_list = self._generate_array(pol_params['start_angle'], pol_params['end_angle'], pol_params['resolution'])
        x_list = self._generate_array(motion['start_position']['x'], motion['end_position']['x'], x_res)
        y_list = self._generate_array(motion['start_position']['y'], motion['end_position']['y'], y_res)

        sequence = []
        prev = [None, None, None]

        for wl in wl_list:
            for pol in pol_list:
                for y in y_list:
                    for x in x_list:
                        pos = [x, y, z0]
                        entry = [
                            pos   if pos != prev[0] else None,
                            pol   if pol != prev[1] else None,
                            wl    if wl  != prev[2] else None
                        ]
                        # if all(val is None for val in entry):
                        # # Skip if all values are None (no change)
                        #     continue
                        sequence.append(entry)
                        prev = [pos, pol, wl]

        return sequence

    def generate_linescan_sequence(self):
        """
        Build a linescan sequence between start and end XY positions.
        Points are spaced by X resolution along the line. Z is fixed.
        Returns list of [position, None, None] entries.
        """
        # Unpack parameters
        wl_params = self.wavelength_parameters
        pol_params = self.polarization_parameters['input']
        motion = self.motion_parameters
        start = motion['start_position']
        end   = motion['end_position']
        step  = motion['resolution']['x']
        z0    = start['z']

        # Compute number of segments
        dx = end['x'] - start['x']
        dy = end['y'] - start['y']
        length = math.hypot(dx, dy)
        num_steps = 1 if step == 0 else max(1, int(length / step))

        # Generate line points
        if length == 0:
            # If start and end are the same, just return one point
            xs = [start['x']]
            ys = [start['y']]
        else:
            xs = np.linspace(start['x'], end['x'], num_steps + 1)
            ys = np.linspace(start['y'], end['y'], num_steps + 1)

        sequence = []
        prev_pos = None

        wavelength_list = self._generate_array(wl_params['start_wavelength'], wl_params['end_wavelength'], wl_params['resolution'])
        polarization_list = self._generate_array(pol_params['start_angle'], pol_params['end_angle'], pol_params['resolution'])

        prev_pos = [self.acq_ctrl.current_stage_coordinates, None, None]
        for wl in wavelength_list:
            for pol in polarization_list:
                for x, y in zip(xs, ys):
                    target_positions = [x, y, z0]
                    current = [target_positions, pol, wl]
                    entry = [current[i] if current[i] != prev_pos[i] else None for i in range(3)]
                    # if all(val is None for val in entry):
                    #     # Skip if all values are None (no change)
                    #     continue
                    sequence.append(entry)
                    prev_pos = current

        return sequence

    def generate_scan_sequence(self):
        """
        Dispatch to the appropriate scan sequence generator based on scan_mode.
        """
        if self.scan_mode == 'linescan':
            return self.generate_linescan_sequence()
        elif self.scan_mode == 'map':
            return self.generate_map_sequence()
        else:
            raise ValueError(f"Not yet implemented: {self.scan_mode}. Supported modes are 'linescan' and 'map'.")


class CameraScanner:


    def __init__(self, acq_ctrl, timeout=50000):
        self.acq_ctrl = acq_ctrl
        self.interface = acq_ctrl.interface
        self.microscope = acq_ctrl.interface.microscope
        self.camera = acq_ctrl.interface.camera
        self.timeout = timeout
        self.logger = acq_ctrl.interface.logger.getChild('camera_scanner')

    def _acquire_once(self):
        """acquires a single frame and saves it."""
        if not self.camera.stop_flag.is_set():
            self.interface.microscope.stop_continuous_acquisition()

        try:
            # self.camera.open_stream()
            acquired_frames = []
            n_frames = self.acq_ctrl.general_parameters['n_frames']

            for frame_idx in range(n_frames):
                new_frame = self.camera.grab_frame_safe(timeout=self.timeout)
                if new_frame is None:
                    new_frame = self._retry_frame(self.timeout, 2)

                if new_frame is None:
                    print(f"Step failed at frame {frame_idx + 1}/{n_frames}")
                    return None

                acquired_frames.append(new_frame)


            return average_frames(acquired_frames)
        
        # finally:
        except Exception as e:
            self.logger.info(f"Error during acq_ctrl._acquire_once frame acquisition: {e}")
            # self.camera.close_stream()

    def _acquire_scan(self, cancel_event, status_cb, progress_cb, timeout=100000):
        """
        Acquire a series of averaged frames according to self.scan_sequence.
        Opens stream once, iterates steps, and cleans up safely.
        Returns a list of (step_index, step) for any failed steps.
        """
        total_steps = len(self.acq_ctrl.scan_sequence)
        start_time = time.time()
        failed_steps = []

        try:
            # self.camera.open_stream()

            for idx, step in enumerate(self.acq_ctrl.scan_sequence):
                self.acq_ctrl.hidden_parameters['scan_index'] = idx

                if cancel_event.is_set():
                    status_cb("Scan cancelled.")
                    break

                # Report progress
                self._report_step(idx, step, total_steps, start_time, status_cb, progress_cb)

                # Execute hardware commands and grab frames
                success, image_data = self._execute_step(step, timeout)
                if not success:
                    failed_steps.append((idx, step))
                    continue

                # Save transient spectrum for this step
                self.acq_ctrl.save_spectrum_transient(
                    image_data,
                    wavelength_axis=self.microscope.wavelength_axis,
                    report=False
                )

                self.acq_ctrl.save_spectrum(image_data, scan_index=idx)

        except Exception as e:
            # get the traceback
            tb = traceback.format_exc()
            self.logger.error(f"Unexpected error during scan: {tb}")
            status_cb(f"Scan aborted due to unexpected error: {e}")

        # finally:
        #     self.camera.close_stream()

        return failed_steps

    def _report_step(self, idx, step, total, start_time, status_cb, progress_cb):
        """
        Helper to update UI callbacks at the start of each scan step.
        """
        status_cb(f"Running step {idx + 1}/{total}")
        percentage = round((idx / total) * 100)
        progress_cb(percentage)

    def _execute_step(self, step, timeout, retries=5):
        """
        Apply scan commands for a step, then grab and average frames.
        Returns (True, averaged_image) or (False, None).
        """
        # 1) Apply hardware commands
        for command, change in zip(self.acq_ctrl.scan_command_hierarchy, step):
            if change is not None:
                command(change)

        # 2) Acquire frames and average
        acquired_frames = []
        n_frames = self.acq_ctrl.general_parameters['n_frames']
        for frame_idx in range(n_frames):
            self.interface.heartbeat()  # Update heartbeat to keep watchdog active during long scans
            new_frame = self.camera.grab_frame_safe(timeout=timeout)
            if new_frame is None:
                new_frame = self._retry_frame(timeout, retries)

            if new_frame is None:
                print(f"Step failed at frame {frame_idx + 1}/{n_frames}")
                return False, None

            acquired_frames.append(new_frame)


        return True, average_frames(acquired_frames)

    def _retry_frame(self, timeout, retries):
        """
        Retry grab_frame up to `retries` times. Returns first non-None frame or None.
        """
        for attempt in range(1, retries + 1):
            print(f"Retry {attempt}/{retries} for image data...")
            frame = self.camera.grab_frame_safe(timeout=timeout)
            if frame is not None:
                return frame
        return None
    
    def acquire_custom_scan(self):
        '''CUSTOM SCAN, edit to design your own scan routine'''
        acqtimelist = [1, 2, 4, 8, 16, 32, 64, 128] # seconds acqtime
        # acqtimelist = [1, 2, 4, 8, 12, 16, 20, 22, 23, 24, 25, 26, 27, 28]
        
        # self.camera.open_stream()

        try:
            for acqtime in acqtimelist:
                self.microscope.set_acquisition_time(acqtime)
                
                acquired_frames = []
                n_frames = self.acq_ctrl.general_parameters['n_frames']

                for frame_idx in range(n_frames):
                    new_frame = self.camera.grab_frame_safe(timeout=self.timeout)
                    if new_frame is None:
                        new_frame = self._retry_frame(self.timeout, 2)

                    if new_frame is None:
                        print(f"Step failed at frame {frame_idx + 1}/{n_frames}")
                        return None

                    acquired_frames.append(new_frame)


                image_data = average_frames(acquired_frames)
                # Save the image data to a file
                self.acq_ctrl.save_spectrum_transient(
                    image_data,
                    wavelength_axis=self.microscope.wavelength_axis,
                    report=False
                )
                filename = self.acq_ctrl.general_parameters['filename']
                dataDir = os.path.join(self.acq_ctrl.frame_directory, filename)
                if not os.path.exists(dataDir):
                    os.makedirs(dataDir)
                index = len([file for file in os.listdir(dataDir) if filename in file]) 
                self.acq_ctrl.save_spectrum(image_data, scan_index=index)
        
        except Exception as e:
            self.logger.error(f"Error during custom scan acquisition: {e}")
            # print(f"Error during custom scan acquisition: {e}")
        # finally:
        #     self.camera.close_stream()


class AcquisitionControl(QObject):
    spectrum_ready = pyqtSignal(np.ndarray, np.ndarray)  

    def __init__(self, interface):
        super().__init__()
        self.interface = interface
        self.logger = interface.logger.getChild('Acquisition')

        self.camera = interface.microscope.camera
        self.acquisitionControlDir = interface.microscope.acquisitionControlDir

        # Where frames are saved instead of the data directory, while `runfile` runs (the run's
        # own folder beside its log, wavelength_calibration/run_frames.py) or a bench session is
        # open (its typed-commands folder); None otherwise.
        self.frame_directory_override = None
        # frame_identity_provider(frame name, file index) -> the frame's identity, saved in its
        # metadata under 'run' (run_frames.FRAME_IDENTITY_KEY); set by the same owners.
        self.frame_identity_provider = None


        # define the command hierarchy for the scan here
        self.scan_command_hierarchy = [
            self.move_stage_absolute,
            self.interface.microscope.go_to_polarization_in,
            self.interface.microscope.go_to_wavelength_all,
        ]

        self.general_parameters = {
            # ── CHANGED: acquisition_time is now stored in SECONDS to match
            # the camera layer convention (PIXISCamera, TucsenCamera both
            # expect seconds). Previously stored in milliseconds (1000.0)
            # which caused a 1000× overrun when passed to set_exposure_time.
            'acquisition_time': 1.0,   # seconds
            'filename': 'default',
            'raman_shift': 0.0,
            'laser_power': 4.5,
            'n_frames': 1,
        }

        self.hidden_parameters = {
            'scan_mode': 'linescan',
            'scan_index': 0,
        }
        
        self.motion_parameters = {
            'start_position': {'x': 0.0, 'y': 0.0, 'z': 0.0},
            'end_position': {'x': 0.0, 'y': 0.0, 'z': 0.0},
            'resolution': {'x': 0.0, 'y': 0.0, 'z': 0.0}
        }
        
        self.wavelength_parameters = {
            'start_wavelength': 0.0,
            'end_wavelength': 0.0,
            'resolution': 1.0
        }

        self.polarization_parameters = {
            'input': {'start_angle': 0.0, 'end_angle': 0.0, 'resolution': 1.0},
            'output': {'start_angle': 0.0, 'end_angle': 0.0, 'resolution': 1.0}
        }

        self._current_parameters = {
            'sample_position': {'x': 0.0, 'y': 0.0, 'z': 0.0},
            'laser_wavelength': 0.0,
            'laser_wavelength_uncalibrated': 0.0,
            'polarization_in_angle': 0.0,
            'polarization_out_angle': 0.0,
            'monochromator_wavelength': 0.0,
            'spectrometer_steps': 0.0,
            'scan_index': 0,
            'scan_mode': 'linescan',
            'detector_temperature': 0.0,
            'spec_slit_width': 0.0,
        }

        self.x_position = self._current_parameters['sample_position']['x']
        self.y_position = self._current_parameters['sample_position']['y']
        self.z_position = self._current_parameters['sample_position']['z']

        # Optional/UI-linked parameters
        self.separate_resolution = False
        self.z_scan = False
        self.scan_mode_types = ['linescan', 'map']

        self.scan_sequence = []
        self.estimated_scan_time = {'duration': 0.0, 'units': 'seconds'}
        self.all_parameters = {dict_name: getattr(self, dict_name) for dict_name in self.__dict__.keys() if dict_name.endswith('_parameters')}
        self.load_config()

        print("Acquisition Control initialized.")

    def toggle_scan_mode(self):
        self.scan_mode = 'linescan' if self.scan_mode == 'map' else 'map'
        print("Set scan mode to {}".format(self.scan_mode))

    @property
    def scan_mode(self):
        return self.hidden_parameters['scan_mode']
    
    @scan_mode.setter
    def scan_mode(self, value):
        if value in self.scan_mode_types:
            self.hidden_parameters['scan_mode'] = value
        else:
            raise ValueError("Invalid scan mode. Choose one of: {}".format(", ".join(self.scan_mode_types)))
        
    # @property
    def start_position(self):
        positions = ", ".join(str(value) for value in self.motion_parameters['start_position'].values())
        return positions
    
    def stop_position(self):
        positions = ", ".join(str(value) for value in self.motion_parameters['end_position'].values())
        return positions
    
    def update_stage_positions(self):
        self.stage_positions = {
            'x': self.interface.microscope.stage_positions_microns['x'],
            'y': self.interface.microscope.stage_positions_microns['y'],
            'z': self.interface.microscope.stage_positions_microns['z']
        }
        self._current_parameters['sample_position'] = self.stage_positions

    @property
    def current_stage_coordinates(self):
        current_coords = [
            self.interface.microscope.stage_positions_microns['x'], 
            self.interface.microscope.stage_positions_microns['y'], 
            self.interface.microscope.stage_positions_microns['z']
            ]
        
        self._current_parameters['sample_position'] = {
            'x': current_coords[0], 
            'y': current_coords[1], 
            'z': current_coords[2]
        }

        return current_coords

    def get_all_parameters(self):
        detector_temp = self.interface.microscope.get_detector_temperature()
        self.set_current_parameters({'detector_temperature': detector_temp})

        self._current_parameters.update(self.general_parameters)
        self._current_parameters['laser_wavelength'] = self.interface.microscope.laser_wavelength_calibrated
        self._current_parameters['laser_wavelength_uncalibrated'] = self.interface.microscope.laser_wavelengths.get('l1', 0.0)
        # From the motor positions now: the cached wavelengths are only refreshed by some
        # commands ('sm', not 'sg' or a jog), so a cached value can be stale (#32).
        self._current_parameters['monochromator_wavelength'] = (
            self.interface.microscope.calculate_monochromator_wavelength().get('g3', 0.0))
        self._current_parameters['spec_slit_width'] = self.interface.microscope.report_enterance_slit_width
        # TODO: Add polarization angles when implemented
        # self._current_parameters['polarization_in_angle'] = self.interface.microscope.polarization_angles.get('in', 0.0)

        return self.all_parameters
    
    def set_current_parameters(self, parameters):
        if not isinstance(parameters, dict):
            raise ValueError("Error in AcquisitionControl.set_current_parameters: Parameters should be a dictionary.")
        for key, value in parameters.items():
            if key in self._current_parameters:
                self._current_parameters[key] = value
            else:
                raise ValueError(f"Invalid parameter: {key}")
            
    def _construct_metadata(self):
        '''Constructs the dictionary of metadata to include in the saved file. This includes all
        parameters in the acquisition control, as well as the current stage position and the
        current laser wavelength.
        'camera' holds the readout as the camera reports it: ROI rows and their binning, exposure,
        readout time, gain, ADC speed, sensor temperature (PIXISCamera.describe_readout).
        'software' and 'calibration' say what took it (Microscope.describe_provenance).'''

        metadata = dict(self.get_all_parameters())
        try:
            metadata['camera'] = self.interface.camera.describe_readout()
        except Exception as error:  # a missing reading must not stop the save
            metadata['camera'] = {'error': f"readout not recorded: {error}"}
        try:
            metadata.update(self.interface.microscope.describe_provenance())
        except Exception as error:  # a missing record must not stop the save
            metadata['software'] = {'error': f"provenance not recorded: {error}"}
        return metadata
    


    def estimate_scan_duration(self):
        """
        Estimate scan duration in seconds.
        acquisition_time is in seconds, so no conversion needed.
        """
        frames   = self.general_parameters['n_frames']
        acq_time = self.general_parameters['acquisition_time']  # seconds
        return self.scan_size * acq_time * frames * 1.2
    
    def update_scan_estimate(self):
        try:
            duration = self.estimate_scan_duration()


            if 3600 > duration >= 600:
                scan_time = duration / 60
                units = 'minutes'
            elif duration >= 3600:
                scan_time = duration / 3600
                units = 'hours'
            else:
                scan_time = duration
                units = 'seconds'

            scan_time = {
                'duration': round(scan_time, 2),
                'units': units
            }

            self.estimated_scan_time = scan_time
            return scan_time
        except Exception as e:
            print(f"Error estimating scan time: {e}")
        

    def prompt_for_cli_parameters(self):
        print("\n--- CLI Parameter Entry ---")
        self._prompt_section(self.general_parameters, "General Parameters")
        self._prompt_nested_section(self.motion_parameters, "Motion Parameters")
        self._prompt_section(self.wavelength_parameters, "Wavelength Parameters")
        self._prompt_nested_section(self.polarization_parameters, "Polarization Parameters")

    def _prompt_section(self, param_dict, section_name):
        print(f"\n{section_name}:")
        for key, default in param_dict.items():
            while True:
                user_input = input(f"  {key} (default: {default}): ")
                if user_input == "":
                    break
                try:
                    param_dict[key] = float(user_input) if isinstance(default, float) else int(user_input)
                    break
                except ValueError:
                    print(f"Invalid input for {key}. Expected type {type(default).__name__}.")

    def _prompt_nested_section(self, nested_dict, section_name):
        print(f"\n{section_name}:")
        for subgroup, subdict in nested_dict.items():
            print(f"  {subgroup.capitalize()}:")
            for key, default in subdict.items():
                while True:
                    user_input = input(f"    {key} (default: {default}): ")
                    if user_input == "":
                        break
                    try:
                        nested_dict[subgroup][key] = float(user_input) if isinstance(default, float) else int(user_input)
                        break
                    except ValueError:
                        print(f"Invalid input for {key}. Expected type {type(default).__name__}.")

    def save_config(self, filename="acquisition_config.json"):
        config = {
            'general_parameters': self.general_parameters,
            'hidden_parameters': self.hidden_parameters,
            'motion_parameters': self.motion_parameters,
            'wavelength_parameters': self.wavelength_parameters,
            'polarization_parameters': self.polarization_parameters,
        }

        filepath = os.path.join(self.acquisitionControlDir, filename)
        with open(filepath, 'w') as f:
            json.dump(config, f, indent=2)

    def load_config(self, filename="acquisition_config.json"):

        filepath = os.path.join(self.acquisitionControlDir, filename)

        try:
            with open(filepath, 'r') as f:
                config = json.load(f)

        except Exception as e:
            print(f"Error loading Acquisition Control configuration file: {e}. Using default parameters.")
            config = {'general_parameters': self.general_parameters,
                      'hidden_parameters': self.hidden_parameters,
                      'motion_parameters': self.motion_parameters,
                      'wavelength_parameters': self.wavelength_parameters,
                      'polarization_parameters': self.polarization_parameters,
                      }

        self.general_parameters.update(config.get('general_parameters', self.general_parameters))
        self.motion_parameters.update(config.get('motion_parameters', self.motion_parameters))
        self.wavelength_parameters.update(config.get('wavelength_parameters', self.wavelength_parameters))
        self.polarization_parameters.update(config.get('polarization_parameters', self.polarization_parameters))

        print("Acquisition Control configuration loaded successfully.")

    def calculate_relative_motion(self, current_positions, target_positions):

        relative_motion = [target_positions[0] - current_positions[0], target_positions[1] - current_positions[1], target_positions[2] - current_positions[2]]

        return relative_motion

    def generate_scan_sequence(self):
        # TODO: Add linescan
        def generate_array(start, end, resolution):
            if resolution == 0 or start == end:
                return [start]
            try:
                return np.arange(start, end, resolution).tolist()
            except Exception as e:
                print(f"Error generating array: {e}")
                return [start]

        sequence = []
        wavelength_list = generate_array(
            self.wavelength_parameters['start_wavelength'],
            self.wavelength_parameters['end_wavelength'],
            self.wavelength_parameters['resolution']
        )
        polarization_list = generate_array(
            self.polarization_parameters['input']['start_angle'],
            self.polarization_parameters['input']['end_angle'],
            self.polarization_parameters['input']['resolution']
        )
        x_positions = generate_array(
            self.motion_parameters['start_position']['x'],
            self.motion_parameters['end_position']['x'],
            self.motion_parameters['resolution']['x']
        )
        y_positions = generate_array(
            self.motion_parameters['start_position']['y'],
            self.motion_parameters['end_position']['y'],
            self.motion_parameters['resolution']['y']
        )
        z_val = self.motion_parameters['start_position']['z']

        if self.scan_mode == 'linescan':
            self.generate_linescan_sequence()

        prev = [self.current_stage_coordinates, None, None]
        for wl in wavelength_list:
            for pol in polarization_list:
                for y in y_positions:
                    for x in x_positions:
                        # current_positions = self.current_stage_coordinates
                        target_positions = [x, y, z_val]
                        # relative_motion = self.calculate_relative_motion(current_positions, target_positions)
                        current = [target_positions, pol, wl]
                        entry = [current[i] if current[i] != prev[i] else None for i in range(3)]
                        sequence.append(entry)
                        prev = current

        self.scan_sequence = sequence
        return sequence
    
    @property
    def scan_size(self):
        '''Returns an extimate of the scan length by calculating the distance between the start and end positions. Used as a quick scan length estimate.'''

        def get_size(start, end, resolution):
            if resolution == 0 or start == end:
                return 1
            try:
                return abs((end - start)) / resolution
            except Exception as e:
                print(f"Error generating array: {e}")
                return 1
            
        wavelength_list = get_size(
            self.wavelength_parameters['start_wavelength'],
            self.wavelength_parameters['end_wavelength'],
            self.wavelength_parameters['resolution']
        )
        polarization_list = get_size(
            self.polarization_parameters['input']['start_angle'],
            self.polarization_parameters['input']['end_angle'],
            self.polarization_parameters['input']['resolution']
        )
        x_positions = get_size(
            self.motion_parameters['start_position']['x'],
            self.motion_parameters['end_position']['x'],
            self.motion_parameters['resolution']['x']
        )
        y_positions = get_size(
            self.motion_parameters['start_position']['y'],
            self.motion_parameters['end_position']['y'],
            self.motion_parameters['resolution']['y']
        )
        z_val = get_size(
            self.motion_parameters['start_position']['z'],
            self.motion_parameters['end_position']['z'],
            self.motion_parameters['resolution']['z']
        )

        if self.hidden_parameters['scan_mode'] == 'linescan':
            length = math.hypot(x_positions, y_positions)
            x_resolution = self.motion_parameters['resolution']['x']
            num_steps = 1 if x_resolution == 0 else max(1, int(length / x_resolution))
            scan_size = wavelength_list * polarization_list * num_steps
        elif self.hidden_parameters['scan_mode'] == 'map':
            scan_size = wavelength_list * polarization_list * x_positions * y_positions * z_val
        
        return scan_size


    def move_stage_absolute(self, new_coordinates):
        '''Moves the microcsope sample stage to the specified absolute position in micrometers. Used by the acquisition control to move the stage to the next position in a scan.'''
        
        current_positions = self.current_stage_coordinates
        target_microns = [new-old for new, old in zip(new_coordinates, current_positions)]

        micron_dict = {
            'x': target_microns[0],
            'y': target_microns[1],
            'z': target_microns[2]
        }

        motor_dict = self.interface.microscope.calibration_service.microns_to_steps(micron_dict)
        # self.interface.microscope.move_motors(motor_dict)  # Uncomment this line to actually move the stage
        self.interface.microscope.motion_control.move_motors(motor_dict, backlash=False)
        print("Sent Command {}".format(motor_dict))
        self.logger.info("Stage moved to ({})".format(", ".join([f"{value:.2f}" for value in new_coordinates])))

        self.interface.microscope.update_stage_positions(micron_dict)
        self.update_stage_positions()


    def prepare_acquisition_params(self):
        """
        Push current general_parameters down to hardware before any acquisition.
        acquisition_time is in SECONDS throughout this codebase.
        """
        self.interface.microscope.set_acquisition_time(
            self.general_parameters['acquisition_time']
        )
        self.interface.microscope.set_laser_power(
            self.general_parameters['laser_power']
        )


    def build_scan_sequence(self):
        '''Builds the scan sequence from GUI parameters. Confirms parameters then calls the scan sequence.'''

        sequence_generator = ScanSequenceGenerator(self)
        self.scan_sequence = sequence_generator.generate_scan_sequence()

        return self.scan_sequence
    
    def _acquire_one_frame(self):
        '''Acquires a single frame and returns it without saving'''
        camera_scanner = CameraScanner(self)
        self.logger.info("Acquiring for {} seconds...".format(self.general_parameters['acquisition_time']))
        image_data = camera_scanner._acquire_once()
        if image_data is None:
            self.logger.error("Error: image data is None. Aborting acquisition.")
            return
        

        return image_data
    
    def _acquire_laser(self):
        '''Acquires a single frame for the live laser calibration. Not intented to save data, and returns image and wavelength axis.'''
        
        # if self.camera.is_running:
        #     self.camera.stop_continuous_acquisition()
        #     time.sleep(0.5)  # wait for the camera to stop
        if self.general_parameters['n_frames'] > 1:
            self.general_parameters['n_frames'] = 1  # set n_frames to 1 for laser calibration
            
        image_data = self._acquire_one_frame()
        if image_data is None:
            print("Error: image data is None. Aborting acquisition.")
            return None, None
        return image_data, self.wavelength_axis
        

    def acquire_once(self, filename=None):
        '''Acquires a single frame and saves it. Returns False, saving nothing, if no frame
        could be acquired, so a run file stops at that line.'''
        if filename is not None:
            self.general_parameters['filename'] = filename
        self.prepare_acquisition_params()  # ensures acqtime is set correctly at camera level
        self.interface.microscope.check_roi_for_data_collection()
        self.logger.info("Acquiring single frame...")
        image_data = self._acquire_one_frame()
        if image_data is None:
            return False

        self.save_spectrum_transient(image_data, wavelength_axis=self.wavelength_axis, report=True)

        filename = self.general_parameters['filename']
        dataDir = os.path.join(self.frame_directory, filename)
        if not os.path.exists(dataDir):
            os.makedirs(dataDir)
        index = len([file for file in os.listdir(dataDir) if filename in file]) 
        # self.logger.info("scan_index = {}".format(index)) # autoincrement the scan index based on the number of files in the directory matching the filename

        self.save_spectrum(image_data, scan_index=index)
        self.logger.info(f"File Saved: {filename}_{index:06d}.npz")
        self.logger.info("Acquisition complete.")  

    def cli_acquire_scan(self):
        """Acquires a scan sequence from the command line. Should only be called from the CLI after completing the confirmation dialogue."""
        self.prepare_acquisition_params()
        self.logger.info("Acquiring scan...")
        self.build_scan_sequence()

        class CancelEvent:
            def is_set(self):
                return False

        self.acquire_scan(
            CancelEvent(),
            lambda msg: print(msg),
            lambda percentage: print(f"Progress: {percentage}%")
        )
        self.logger.info("Scan complete.")

    def acquire_scan(self, cancel_event, status_callback, progress_callback, timeout=100000):
        """Acquires a confirmed scan sequence. Should only be called from the UI after completing the confirmation dialogue."""

        self.interface.microscope.check_roi_for_data_collection()
        camera_scanner = CameraScanner(self)
        failed_steps = camera_scanner._acquire_scan(cancel_event, status_callback, progress_callback, timeout=timeout)

        self.logger.info("Scan complete.")

        if failed_steps:
            record_failed_steps = json.dumps(failed_steps)
            status_dir = os.path.join(self.interface.microscope.dataDir, 'status')
            if not os.path.exists(status_dir):
                os.makedirs(status_dir)
            with open(os.path.join(status_dir, 'failed_steps.json'), 'w') as f:
                json.dump(failed_steps, f, indent=2)
            print(f"Failed steps recorded in {os.path.join(status_dir, 'failed_steps.json')}")
        else:
            print("All steps completed successfully.")
        status_callback("Scan complete.")
        
    def acquire_custom_scan(self):
        camera_scanner = CameraScanner(self)
        camera_scanner.acquire_custom_scan()
        self.logger.info("Scan complete.")

    # def save_transient_spectrum(self, image_data, wavelength_axis, **kwargs):
    def save_spectrum_transient(self, image_data, wavelength_axis=None, **kwargs):
        if wavelength_axis is None:
            # print("No wavelength axis provided—defaulting to pixel indices.")
            wavelength_axis = np.arange(image_data.shape[1])

        # TODO:add wavelength axis to the image data along a new axis
        save_path = os.path.join(self.interface.microscope.dataDir, 'transient_data', 'transient_data.npy')

        try:
            np.save(save_path, image_data) # TODO: remove once integrated data viewer is complete
        except OSError as e:
            self.logger.error(str(traceback.print_exc()))
            self.logger.error(f"Transient save failed - skipping")
            
        self.spectrum_ready.emit(image_data, wavelength_axis)

    def save_spectrum(self, image_data, **kwargs):
        scan_index     = kwargs.get('scan_index',     self.hidden_parameters['scan_index'])
        wavelength_axis = kwargs.get('wavelength_axis', self.interface.microscope.wavelength_axis)
        filename       = kwargs.get('filename',       self.general_parameters['filename'])
        save_dir       = kwargs.get('save_dir',       self.frame_directory)

        file_path = os.path.join(save_dir, f"{filename}", f"{filename}_{scan_index:06d}.npz")
        if not os.path.exists(os.path.dirname(file_path)):
            os.makedirs(os.path.dirname(file_path))

        metadata = self.metadata
        if self.frame_identity_provider is not None:
            try:
                metadata[FRAME_IDENTITY_KEY] = self.frame_identity_provider(filename, scan_index)
            except Exception as error:  # a missing identity must not stop the save
                metadata[FRAME_IDENTITY_KEY] = {'error': f"identity not recorded: {error}"}
        np.savez_compressed(
            file_path,
            image=image_data,
            wavelength=wavelength_axis,
            metadata=json.dumps(metadata)
        )

        self.spectrum_ready.emit(image_data, wavelength_axis)

    @property
    def wavelength_axis(self):
        return self.interface.microscope.wavelength_axis
    
    @property
    def frame_directory(self):
        """The folder each frame's own folder is made in: the data directory, or the running
        run file's frame folder."""
        return self.frame_directory_override or self.interface.microscope.dataDir

    @property
    def filename(self):
        return self.general_parameters['filename']
    
    @property
    def metadata(self):
        return self._construct_metadata()
    
    @property
    def acquisitionDir(self):
        return os.path.join(self.interface.microscope.scriptDir, 'acquisition_control')
    
    @property
    def current_position(self):
        return self._current_parameters['sample_position']
    
    @property
    def scan_wavelengths(self):
        if self.wavelength_parameters['start_wavelength'] == self.wavelength_parameters['end_wavelength'] or self.wavelength_parameters['resolution'] == 0:
            return f"{self.wavelength_parameters['start_wavelength']:.2f}"
        
        wavelength_list = np.arange(
            self.wavelength_parameters['start_wavelength'],
            self.wavelength_parameters['end_wavelength'],
            self.wavelength_parameters['resolution']
        )
        wavelength_list = ", ".join([f"{wl:.2f}" for wl in wavelength_list])
        return wavelength_list
    
    @property
    def scan_polarizations_in(self):
        if self.polarization_parameters['input']['start_angle'] == self.polarization_parameters['input']['end_angle'] or self.polarization_parameters['input']['resolution'] == 0:
            return f"{self.polarization_parameters['input']['start_angle']:.2f}"
        
        polarization_list = np.arange(
            self.polarization_parameters['input']['start_angle'],
            self.polarization_parameters['input']['end_angle'],
            self.polarization_parameters['input']['resolution']
        )
        polarization_list = ", ".join([f"{pol:.2f}" for pol in polarization_list])
        return polarization_list
    
    @property
    def scan_polarizations_out(self):
        if self.polarization_parameters['output']['start_angle'] == self.polarization_parameters['output']['end_angle'] or self.polarization_parameters['output']['resolution'] == 0:
            return f"{self.polarization_parameters['output']['start_angle']:.2f}"
        
        polarization_list = np.arange(
            self.polarization_parameters['output']['start_angle'],
            self.polarization_parameters['output']['end_angle'],
            self.polarization_parameters['output']['resolution']
        )
        polarization_list = ", ".join([f"{pol:.2f}" for pol in polarization_list])
        return polarization_list
    