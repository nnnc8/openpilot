#!/usr/bin/env python3
import json
import os
from openpilot.system.hardware import TICI
os.environ['DEV'] = 'QCOM' if TICI else 'CPU'
USBGPU = "USBGPU" in os.environ
if USBGPU:
  os.environ['DEV'] = 'AMD'
  os.environ['AMD_IFACE'] = 'USB'
from tinygrad.tensor import Tensor
from tinygrad.dtype import dtypes
import time
import pickle
import numpy as np
import cereal.messaging as messaging
from cereal import car, log
from pathlib import Path
from cereal.messaging import PubMaster, SubMaster
from msgq.visionipc import VisionIpcClient, VisionStreamType, VisionBuf
from opendbc.car.car_helpers import get_demo_car_params
from openpilot.common.swaglog import cloudlog
from openpilot.common.params import Params
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.realtime import config_realtime_process, DT_MDL
from openpilot.common.transformations.camera import DEVICE_CAMERAS
from openpilot.common.transformations.model import get_warp_matrix
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
from openpilot.selfdrive.controls.lib.drive_helpers import get_accel_from_plan, smooth_value, get_curvature_from_plan
from openpilot.selfdrive.modeld.model_contract import STATEFUL_IMG_SHAPE, bundle_errors, is_stateful
from openpilot.selfdrive.modeld.parse_model_outputs import Parser
from openpilot.selfdrive.modeld.fill_model_msg import fill_model_msg, fill_pose_msg, PublishState
from openpilot.selfdrive.modeld.constants import LAT_SMOOTH_SECONDS, ModelConstants, Plan
from openpilot.selfdrive.modeld.models.commonmodel_pyx import DrivingModelFrame, CLContext
from openpilot.selfdrive.modeld.runners.tinygrad_helpers import qcom_tensor_from_opencl_address
from top.selfdrive.controls.lib.road_edge_detector import RoadEdgeDetector


PROCESS_NAME = "selfdrive.modeld.modeld"
SEND_RAW_PRED = os.getenv('SEND_RAW_PRED')

DEFAULT_MODEL_DIR = Path(__file__).parent / 'models'

LONG_SMOOTH_SECONDS = 0.3
MIN_LAT_CONTROL_SPEED = 0.3
CAMERA_RIGHT_OF_CENTER = (0.0, 0.05, 0.10, 0.15, 0.20, 0.25)  # m, for each value of CameraRightOfCenter


def model_cache_root() -> Path:
  configured = os.environ.get('OPENPILOT_MODEL_CACHE')
  return Path(configured) if configured else Path('/data/model-cache')


def resolve_model_dir() -> Path:
  active_dir = model_cache_root() / 'active-v5'  # CACHE_ACTIVE_NAME in tools/model_selector.py
  has_supercombo = (active_dir / 'driving_supercombo_tinygrad.pkl').is_file() and \
                   (active_dir / 'driving_supercombo_metadata.pkl').is_file()
  has_split = all((active_dir / f'{name}_{suffix}.pkl').is_file()
                  for name in ('driving_vision', 'driving_policy')
                  for suffix in ('tinygrad', 'metadata'))
  return active_dir if has_supercombo or has_split else DEFAULT_MODEL_DIR


def get_camera_right_of_center(params: Params) -> float:
  choice = params.get("CameraRightOfCenter", return_default=True)
  return CAMERA_RIGHT_OF_CENTER[choice] if choice in range(len(CAMERA_RIGHT_OF_CENTER)) else 0.0


def get_action_from_model(model_output: dict[str, np.ndarray], prev_action: log.ModelDataV2.Action,
                          lat_action_t: float, long_action_t: float, v_ego: float) -> log.ModelDataV2.Action:
    plan = model_output['plan'][0]
    desired_accel, should_stop = get_accel_from_plan(plan[:,Plan.VELOCITY][:,0],
                                                     plan[:,Plan.ACCELERATION][:,0],
                                                     ModelConstants.T_IDXS,
                                                     action_t=long_action_t)
    desired_curvature = get_curvature_from_plan(plan[:,Plan.T_FROM_CURRENT_EULER][:,2],
                                                plan[:,Plan.ORIENTATION_RATE][:,2],
                                                ModelConstants.T_IDXS,
                                                v_ego,
                                                lat_action_t)
    if 'action' in model_output:
      # newer models directly output the lateral and longitudinal acceleration to drive with, same handling as upstream
      desired_curvature = model_output['action'][0,0] / max(2.5, v_ego)**2
      desired_accel = model_output['action'][0,1]

    desired_accel = smooth_value(desired_accel, prev_action.desiredAcceleration, LONG_SMOOTH_SECONDS)
    if v_ego > MIN_LAT_CONTROL_SPEED:
      desired_curvature = smooth_value(desired_curvature, prev_action.desiredCurvature, LAT_SMOOTH_SECONDS)
    else:
      desired_curvature = prev_action.desiredCurvature

    return log.ModelDataV2.Action(desiredCurvature=float(desired_curvature),
                                  desiredAcceleration=float(desired_accel),
                                  shouldStop=bool(should_stop))

class FrameMeta:
  frame_id: int = 0
  timestamp_sof: int = 0
  timestamp_eof: int = 0

  def __init__(self, vipc=None):
    if vipc is not None:
      self.frame_id, self.timestamp_sof, self.timestamp_eof = vipc.frame_id, vipc.timestamp_sof, vipc.timestamp_eof

class InputQueues:
  def __init__ (self, model_fps, env_fps, n_frames_input):
    assert env_fps % model_fps == 0
    assert env_fps >= model_fps
    self.model_fps = model_fps
    self.env_fps = env_fps
    self.n_frames_input = n_frames_input

    self.dtypes = {}
    self.shapes = {}
    self.q = {}

  def update_dtypes_and_shapes(self, input_dtypes, input_shapes) -> None:
    self.dtypes.update(input_dtypes)
    if self.env_fps == self.model_fps:
      self.shapes.update(input_shapes)
    else:
      for k in input_shapes:
        shape = list(input_shapes[k])
        if 'img' in k:
          n_channels = shape[1] // self.n_frames_input
          shape[1] = (self.env_fps // self.model_fps + (self.n_frames_input - 1)) * n_channels
        else:
          shape[1] = (self.env_fps // self.model_fps) * shape[1]
        self.shapes[k] = tuple(shape)

  def reset(self) -> None:
    self.q = {k: np.zeros(self.shapes[k], dtype=self.dtypes[k]) for k in self.dtypes.keys()}

  def enqueue(self, inputs:dict[str, np.ndarray]) -> None:
    for k in inputs.keys():
      if inputs[k].dtype != self.dtypes[k]:
        raise ValueError(f'supplied input <{k}({inputs[k].dtype})> has wrong dtype, expected {self.dtypes[k]}')
      input_shape = list(self.shapes[k])
      input_shape[1] = -1
      single_input = inputs[k].reshape(tuple(input_shape))
      sz = single_input.shape[1]
      self.q[k][:,:-sz] = self.q[k][:,sz:]
      self.q[k][:,-sz:] = single_input

  def get(self, *names) -> dict[str, np.ndarray]:
    if self.env_fps == self.model_fps:
      return {k: self.q[k] for k in names}
    else:
      out = {}
      for k in names:
        shape = self.shapes[k]
        if 'img' in k:
          n_channels = shape[1] // (self.env_fps // self.model_fps + (self.n_frames_input - 1))
          out[k] = np.concatenate([self.q[k][:, s:s+n_channels] for s in np.linspace(0, shape[1] - n_channels, self.n_frames_input, dtype=int)], axis=1)
        elif 'pulse' in k:
          # any pulse within interval counts
          out[k] = self.q[k].reshape((shape[0], shape[1] * self.model_fps // self.env_fps, self.env_fps // self.model_fps, -1)).max(axis=2)
        else:
          idxs = np.arange(-1, -shape[1], -self.env_fps // self.model_fps)[::-1]
          out[k] = self.q[k][:, idxs]
      return out

class ModelState:
  frames: dict[str, DrivingModelFrame]
  inputs: dict[str, np.ndarray]
  output: np.ndarray
  prev_desire: np.ndarray  # for tracking the rising edge of the pulse

  def __init__(self, context: CLContext, model_dir: Path):
    vision_metadata_path = model_dir / 'driving_vision_metadata.pkl'
    policy_metadata_path = model_dir / 'driving_policy_metadata.pkl'
    vision_pkl_path = model_dir / 'driving_vision_tinygrad.pkl'
    policy_pkl_path = model_dir / 'driving_policy_tinygrad.pkl'
    off_policy_metadata_path = model_dir / 'driving_off_policy_metadata.pkl'
    off_policy_pkl_path = model_dir / 'driving_off_policy_tinygrad.pkl'

    with open(vision_metadata_path, 'rb') as f:
      vision_metadata = pickle.load(f)
      self.vision_input_shapes =  vision_metadata['input_shapes']
      self.vision_input_names = list(self.vision_input_shapes.keys())
      self.vision_output_slices = vision_metadata['output_slices']
      vision_output_size = vision_metadata['output_shapes']['outputs'][1]

    with open(policy_metadata_path, 'rb') as f:
      policy_metadata = pickle.load(f)
      self.policy_input_shapes =  policy_metadata['input_shapes']
      self.policy_output_slices = policy_metadata['output_slices']
      policy_output_size = policy_metadata['output_shapes']['outputs'][1]

    # newer models move the lane line, road edge and lead outputs into a third model
    self.off_policy_run = None
    metadata = {'driving_vision': vision_metadata, 'driving_policy': policy_metadata}
    if off_policy_metadata_path.is_file():
      with open(off_policy_metadata_path, 'rb') as f:
        metadata['driving_off_policy'] = pickle.load(f)
      self.off_policy_output_slices = metadata['driving_off_policy']['output_slices']
    if errors := bundle_errors(metadata):
      raise ValueError(f"unsupported driving model: {'; '.join(errors)}")

    self.frames = {name: DrivingModelFrame(context, ModelConstants.MODEL_RUN_FREQ//ModelConstants.MODEL_CONTEXT_FREQ) for name in self.vision_input_names}
    self.prev_desire = np.zeros(ModelConstants.DESIRE_LEN, dtype=np.float32)

    # policy inputs
    self.numpy_inputs = {k: np.zeros(self.policy_input_shapes[k], dtype=np.float32) for k in self.policy_input_shapes}
    self.full_input_queues = InputQueues(ModelConstants.MODEL_CONTEXT_FREQ, ModelConstants.MODEL_RUN_FREQ, ModelConstants.N_FRAMES)
    for k in ['desire_pulse', 'features_buffer']:
      self.full_input_queues.update_dtypes_and_shapes({k: self.numpy_inputs[k].dtype}, {k: self.numpy_inputs[k].shape})
    self.full_input_queues.reset()

    # img buffers are managed in openCL transform code
    self.vision_inputs: dict[str, Tensor] = {}
    self.vision_output = np.zeros(vision_output_size, dtype=np.float32)
    self.policy_inputs = {k: Tensor(v, device='NPY').realize() for k,v in self.numpy_inputs.items()}
    self.policy_output = np.zeros(policy_output_size, dtype=np.float32)
    self.parser = Parser()

    with open(vision_pkl_path, "rb") as f:
      self.vision_run = pickle.load(f)

    with open(policy_pkl_path, "rb") as f:
      self.policy_run = pickle.load(f)

    if 'driving_off_policy' in metadata:
      with open(off_policy_pkl_path, "rb") as f:
        self.off_policy_run = pickle.load(f)

  def slice_outputs(self, model_outputs: np.ndarray, output_slices: dict[str, slice]) -> dict[str, np.ndarray]:
    parsed_model_outputs = {k: model_outputs[np.newaxis, v] for k,v in output_slices.items()}
    return parsed_model_outputs

  def run(self, bufs: dict[str, VisionBuf], transforms: dict[str, np.ndarray],
                inputs: dict[str, np.ndarray], prepare_only: bool) -> dict[str, np.ndarray] | None:
    # Model decides when action is completed, so desire input is just a pulse triggered on rising edge
    inputs['desire_pulse'][0] = 0
    new_desire = np.where(inputs['desire_pulse'] - self.prev_desire > .99, inputs['desire_pulse'], 0)
    self.prev_desire[:] = inputs['desire_pulse']

    imgs_cl = {name: self.frames[name].prepare(bufs[name], transforms[name].flatten()) for name in self.vision_input_names}

    if TICI and not USBGPU:
      # The imgs tensors are backed by opencl memory, only need init once
      for key in imgs_cl:
        if key not in self.vision_inputs:
          self.vision_inputs[key] = qcom_tensor_from_opencl_address(imgs_cl[key].mem_address, self.vision_input_shapes[key], dtype=dtypes.uint8)
    else:
      for key in imgs_cl:
        frame_input = self.frames[key].buffer_from_cl(imgs_cl[key]).reshape(self.vision_input_shapes[key])
        self.vision_inputs[key] = Tensor(frame_input, dtype=dtypes.uint8).realize()

    if prepare_only:
      return None

    self.vision_output = self.vision_run(**self.vision_inputs).contiguous().realize().uop.base.buffer.numpy()
    outputs = self.slice_outputs(self.vision_output, self.vision_output_slices)

    self.full_input_queues.enqueue({'features_buffer': outputs['hidden_state'], 'desire_pulse': new_desire})
    for k in ['desire_pulse', 'features_buffer']:
      self.numpy_inputs[k][:] = self.full_input_queues.get(k)[k]
    self.numpy_inputs['traffic_convention'][:] = inputs['traffic_convention']

    self.policy_output = self.policy_run(**self.policy_inputs).contiguous().realize().uop.base.buffer.numpy()
    raw_outputs = [self.vision_output, self.policy_output]
    if self.off_policy_run is not None:
      off_policy_output = self.off_policy_run(**self.policy_inputs).contiguous().realize().uop.base.buffer.numpy()
      raw_outputs.append(off_policy_output)
      outputs.update(self.slice_outputs(off_policy_output, self.off_policy_output_slices))
    # the on-policy plan is the one to drive, so it replaces the off-policy one
    outputs.update(self.slice_outputs(self.policy_output, self.policy_output_slices))

    raw_pred = np.concatenate(raw_outputs) if SEND_RAW_PRED else None
    combined_outputs_dict = self.parser.parse_outputs(outputs)
    if raw_pred is not None:
      combined_outputs_dict['raw_pred'] = raw_pred

    return combined_outputs_dict


class SupercomboModelState:
  """
  Runtime for the signed single-file model bundles. Newer models keep their own history of frames, desires and features.
  compile_stateful_model.py makes those take the usual camera buffers and update their history in place.
  """

  def __init__(self, context: CLContext, model_dir: Path):
    metadata_path = model_dir / 'driving_supercombo_metadata.pkl'
    pkl_path = model_dir / 'driving_supercombo_tinygrad.pkl'

    with open(metadata_path, 'rb') as f:
      metadata = pickle.load(f)
    if errors := bundle_errors({'driving_supercombo': metadata}):
      raise ValueError(f"unsupported driving model: {'; '.join(errors)}")

    self.input_shapes = metadata['input_shapes']
    self.stateful = is_stateful(self.input_shapes)
    self.history: dict[str, Tensor] = {}
    if self.stateful:
      self.history = {name: Tensor(np.zeros(shape, dtype=np.uint8 if 'img' in name else np.float32)).realize()
                      for name, shape in self.input_shapes.items() if name.startswith('state_')}
      _, channels, height, width = STATEFUL_IMG_SHAPE
      frames = dict.fromkeys(('img', 'big_img'), (1, ModelConstants.N_FRAMES * channels, height, width))
      self.input_shapes = frames | {name: self.input_shapes[name] for name in ('desire', 'traffic_convention', 'action_t')}
    self.vision_input_names = [name for name in self.input_shapes if 'img' in name]
    self.output_slices = metadata['output_slices']
    self.frames = {name: DrivingModelFrame(context, ModelConstants.MODEL_RUN_FREQ//ModelConstants.MODEL_CONTEXT_FREQ)
                   for name in self.vision_input_names}
    self.prev_desire = np.zeros(ModelConstants.DESIRE_LEN, dtype=np.float32)
    self.hidden_state = np.zeros((1, ModelConstants.FEATURE_LEN), dtype=np.float32)
    self.numpy_inputs = {name: np.zeros(shape, dtype=np.float32)
                         for name, shape in self.input_shapes.items() if name not in self.vision_input_names}
    if not self.stateful:
      self.full_input_queues = InputQueues(ModelConstants.MODEL_CONTEXT_FREQ, ModelConstants.MODEL_RUN_FREQ, ModelConstants.N_FRAMES)
      self.full_input_queues.update_dtypes_and_shapes(
        {name: self.numpy_inputs[name].dtype for name in ('desire_pulse', 'features_buffer')},
        {name: self.numpy_inputs[name].shape for name in ('desire_pulse', 'features_buffer')},
      )
      self.full_input_queues.reset()
    self.image_inputs: dict[str, Tensor] = {}
    self.scalar_inputs = {name: Tensor(value, device='NPY').realize() for name, value in self.numpy_inputs.items()}
    self.parser = Parser()

    with open(pkl_path, 'rb') as f:
      self.run_model = pickle.load(f)

  def slice_outputs(self, model_outputs: np.ndarray) -> dict[str, np.ndarray]:
    return {name: model_outputs[np.newaxis, output_slice]
            for name, output_slice in self.output_slices.items() if name != 'pad'}

  def run(self, bufs: dict[str, VisionBuf], transforms: dict[str, np.ndarray],
          inputs: dict[str, np.ndarray], prepare_only: bool) -> dict[str, np.ndarray] | None:
    inputs['desire_pulse'][0] = 0
    new_desire = np.where(inputs['desire_pulse'] - self.prev_desire > .99, inputs['desire_pulse'], 0)
    self.prev_desire[:] = inputs['desire_pulse']

    imgs_cl = {name: self.frames[name].prepare(bufs[name], transforms[name].flatten()) for name in self.vision_input_names}
    if TICI and not USBGPU:
      for key in imgs_cl:
        if key not in self.image_inputs:
          self.image_inputs[key] = qcom_tensor_from_opencl_address(imgs_cl[key].mem_address, self.input_shapes[key], dtype=dtypes.uint8)
    else:
      for key in imgs_cl:
        frame_input = self.frames[key].buffer_from_cl(imgs_cl[key]).reshape(self.input_shapes[key])
        self.image_inputs[key] = Tensor(frame_input, dtype=dtypes.uint8).realize()

    # a model that keeps its own history only knows the frames that it runs on, upstream also doesn't skip any for those
    if prepare_only and not self.stateful:
      return None

    if self.stateful:
      self.numpy_inputs['desire'][:] = new_desire
    else:
      self.full_input_queues.enqueue({'features_buffer': self.hidden_state, 'desire_pulse': new_desire})
      for name in ('desire_pulse', 'features_buffer'):
        self.numpy_inputs[name][:] = self.full_input_queues.get(name)[name]
    self.numpy_inputs['traffic_convention'][:] = inputs['traffic_convention']
    self.numpy_inputs['action_t'][:] = inputs['action_t']

    model_inputs = {**self.image_inputs, **self.scalar_inputs, **self.history}
    output = self.run_model(**model_inputs).contiguous().realize().uop.base.buffer.numpy()
    if output.ndim == 2 and output.shape[0] == 1:
      output = output[0]
    outputs = self.slice_outputs(output)
    parsed_outputs = self.parser.parse_outputs(outputs)
    self.hidden_state = parsed_outputs['hidden_state'].copy()
    if SEND_RAW_PRED:
      parsed_outputs['raw_pred'] = output.copy()
    return parsed_outputs


def is_supercombo_dir(model_dir: Path) -> bool:
  return (model_dir / 'driving_supercombo_tinygrad.pkl').is_file() and \
         (model_dir / 'driving_supercombo_metadata.pkl').is_file()


def load_model(context: CLContext, model_dir: Path) -> tuple[ModelState | SupercomboModelState, Path]:
  """Load model_dir. A downloaded model that can't be loaded must not leave the car without a model."""
  try:
    return (SupercomboModelState if is_supercombo_dir(model_dir) else ModelState)(context, model_dir), model_dir
  except Exception:
    if model_dir == DEFAULT_MODEL_DIR:
      raise
    cloudlog.exception(f"failed to load driving model from {model_dir}, using the built-in model")
    return load_model(context, DEFAULT_MODEL_DIR)


def update_model_name(params: Params, selected_dir: Path, loaded_dir: Path) -> None:
  """Settings > Software must show the model that really drives, not just the one that was selected."""
  if selected_dir == DEFAULT_MODEL_DIR:
    return
  try:
    name = json.loads((selected_dir / 'bundle.json').read_text())['name']
  except (OSError, ValueError, KeyError):
    name = params.get("DrivingModelV5")
  if loaded_dir != selected_dir:
    name = f"Stock ({name} failed to load)"
  if params.get("DrivingModelNameV5") != name:
    params.put("DrivingModelNameV5", name)


def main(demo=False):
  cloudlog.warning("modeld init")
  params = Params()
  model_dir = resolve_model_dir()

  if not USBGPU:
    # USB GPU currently saturates a core so can't do this yet,
    # also need to move the aux USB interrupts for good timings
    config_realtime_process(7, 54)

  st = time.monotonic()
  cloudlog.warning("setting up CL context")
  cl_context = CLContext()
  cloudlog.warning("CL context ready; loading model")
  model, loaded_dir = load_model(cl_context, model_dir)
  update_model_name(params, model_dir, loaded_dir)
  model_dir = loaded_dir
  cloudlog.event(
    "driving_model_loaded",
    model_id=params.get("DrivingModelV5"),
    model_name=params.get("DrivingModelNameV5"),
    model_dir=str(model_dir),
    layout='top01013-supercombo' if is_supercombo_dir(model_dir) else 'top01013-two-onnx',
  )
  cloudlog.warning(f"models loaded in {time.monotonic() - st:.1f}s, modeld starting")

  # visionipc clients
  while True:
    available_streams = VisionIpcClient.available_streams("camerad", block=False)
    if available_streams:
      use_extra_client = VisionStreamType.VISION_STREAM_WIDE_ROAD in available_streams and VisionStreamType.VISION_STREAM_ROAD in available_streams
      main_wide_camera = VisionStreamType.VISION_STREAM_ROAD not in available_streams
      break
    time.sleep(.1)

  vipc_client_main_stream = VisionStreamType.VISION_STREAM_WIDE_ROAD if main_wide_camera else VisionStreamType.VISION_STREAM_ROAD
  vipc_client_main = VisionIpcClient("camerad", vipc_client_main_stream, True, cl_context)
  vipc_client_extra = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_WIDE_ROAD, False, cl_context)
  cloudlog.warning(f"vision stream set up, main_wide_camera: {main_wide_camera}, use_extra_client: {use_extra_client}")

  while not vipc_client_main.connect(False):
    time.sleep(0.1)
  while use_extra_client and not vipc_client_extra.connect(False):
    time.sleep(0.1)

  cloudlog.warning(f"connected main cam with buffer size: {vipc_client_main.buffer_len} ({vipc_client_main.width} x {vipc_client_main.height})")
  if use_extra_client:
    cloudlog.warning(f"connected extra cam with buffer size: {vipc_client_extra.buffer_len} ({vipc_client_extra.width} x {vipc_client_extra.height})")

  # messaging
  pm = PubMaster(["modelV2", "drivingModelData", "cameraOdometry", "modelExt"])
  sm = SubMaster(["deviceState", "carState", "roadCameraState", "liveCalibration", "driverMonitoringState", "carControl", "liveDelay"])

  publish_state = PublishState()

  # setup filter to track dropped frames
  frame_dropped_filter = FirstOrderFilter(0., 10., 1. / ModelConstants.MODEL_RUN_FREQ)
  frame_id = 0
  last_vipc_frame_id = 0
  run_count = 0

  model_transform_main = np.zeros((3, 3), dtype=np.float32)
  model_transform_extra = np.zeros((3, 3), dtype=np.float32)
  live_calib_seen = False
  buf_main, buf_extra = None, None
  meta_main = FrameMeta()
  meta_extra = FrameMeta()


  if demo:
    CP = get_demo_car_params()
  else:
    CP = messaging.log_from_bytes(params.get("CarParams", block=True), car.CarParams)
  cloudlog.info("modeld got CarParams: %s", CP.brand)

  # TODO this needs more thought, use .2s extra for now to estimate other delays
  # TODO Move smooth seconds to action function
  long_delay = CP.longitudinalActuatorDelay + LONG_SMOOTH_SECONDS
  prev_action = log.ModelDataV2.Action()

  DH = DesireHelper()
  RED = RoadEdgeDetector(params.get_bool("road_edge_detection"))
  camera_right_of_center = get_camera_right_of_center(params)

  while True:
    # Keep receiving frames until we are at least 1 frame ahead of previous extra frame
    while meta_main.timestamp_sof < meta_extra.timestamp_sof + 25000000:
      buf_main = vipc_client_main.recv()
      meta_main = FrameMeta(vipc_client_main)
      if buf_main is None:
        break

    if buf_main is None:
      cloudlog.debug("vipc_client_main no frame")
      continue

    if use_extra_client:
      # Keep receiving extra frames until frame id matches main camera
      while True:
        buf_extra = vipc_client_extra.recv()
        meta_extra = FrameMeta(vipc_client_extra)
        if buf_extra is None or meta_main.timestamp_sof < meta_extra.timestamp_sof + 25000000:
          break

      if buf_extra is None:
        cloudlog.debug("vipc_client_extra no frame")
        continue

      if abs(meta_main.timestamp_sof - meta_extra.timestamp_sof) > 10000000:
        cloudlog.error(f"frames out of sync! main: {meta_main.frame_id} ({meta_main.timestamp_sof / 1e9:.5f}),\
                         extra: {meta_extra.frame_id} ({meta_extra.timestamp_sof / 1e9:.5f})")

    else:
      # Use single camera
      buf_extra = buf_main
      meta_extra = meta_main

    sm.update(0)
    desire = DH.desire
    is_rhd = sm["driverMonitoringState"].isRHD
    frame_id = sm["roadCameraState"].frameId
    v_ego = max(sm["carState"].vEgo, 0.)
    lat_delay = sm["liveDelay"].lateralDelay + LAT_SMOOTH_SECONDS
    if sm.updated["liveCalibration"] and sm.seen['roadCameraState'] and sm.seen['deviceState']:
      device_from_calib_euler = np.array(sm["liveCalibration"].rpyCalib, dtype=np.float32)
      dc = DEVICE_CAMERAS[(str(sm['deviceState'].deviceType), str(sm['roadCameraState'].sensor))]
      model_transform_main = get_warp_matrix(device_from_calib_euler, dc.ecam.intrinsics if main_wide_camera else dc.fcam.intrinsics, False,
                                             camera_right_of_center).astype(np.float32)
      model_transform_extra = get_warp_matrix(device_from_calib_euler, dc.ecam.intrinsics, True, camera_right_of_center).astype(np.float32)
      live_calib_seen = True

    traffic_convention = np.zeros(2)
    traffic_convention[int(is_rhd)] = 1

    vec_desire = np.zeros(ModelConstants.DESIRE_LEN, dtype=np.float32)
    if desire >= 0 and desire < ModelConstants.DESIRE_LEN:
      vec_desire[desire] = 1

    # tracked dropped frames
    vipc_dropped_frames = max(0, meta_main.frame_id - last_vipc_frame_id - 1)
    frames_dropped = frame_dropped_filter.update(min(vipc_dropped_frames, 10))
    if run_count < 10: # let frame drops warm up
      frame_dropped_filter.x = 0.
      frames_dropped = 0.
    run_count = run_count + 1

    frame_drop_ratio = frames_dropped / (1 + frames_dropped)
    prepare_only = vipc_dropped_frames > 0
    if prepare_only:
      cloudlog.error(f"skipping model eval. Dropped {vipc_dropped_frames} frames")

    # DT_MDL: time passed since the frame was captured, timestamp_eof is 50ms old on average
    # DT_MDL / 2: the steering target holds until the next frame, so aim for the middle of that interval
    lat_action_t = lat_delay + DT_MDL + DT_MDL / 2
    long_action_t = long_delay + DT_MDL

    bufs = {name: buf_extra if 'big' in name else buf_main for name in model.vision_input_names}
    transforms = {name: model_transform_extra if 'big' in name else model_transform_main for name in model.vision_input_names}
    inputs:dict[str, np.ndarray] = {
      'desire_pulse': vec_desire,
      'traffic_convention': traffic_convention,
      'action_t': np.array([lat_action_t, long_action_t], dtype=np.float32),
    }

    mt1 = time.perf_counter()
    model_output = model.run(bufs, transforms, inputs, prepare_only)
    mt2 = time.perf_counter()
    model_execution_time = mt2 - mt1

    if model_output is not None:
      modelv2_send = messaging.new_message('modelV2')
      drivingdata_send = messaging.new_message('drivingModelData')
      posenet_send = messaging.new_message('cameraOdometry')
      model_ext_send = messaging.new_message('modelExt')

      action = get_action_from_model(model_output, prev_action, lat_action_t, long_action_t, v_ego)
      prev_action = action
      fill_model_msg(drivingdata_send, modelv2_send, model_output, action,
                     publish_state, meta_main.frame_id, meta_extra.frame_id, frame_id,
                     frame_drop_ratio, meta_main.timestamp_eof, model_execution_time, live_calib_seen)

      desire_state = modelv2_send.modelV2.meta.desireState
      l_lane_change_prob = desire_state[log.Desire.laneChangeLeft]
      r_lane_change_prob = desire_state[log.Desire.laneChangeRight]
      lane_change_prob = l_lane_change_prob + r_lane_change_prob
      RED.update(modelv2_send.modelV2.roadEdgeStds, modelv2_send.modelV2.laneLineProbs)
      model_ext_send.modelExt.leftEdgeDetected = RED.left_edge_detected
      model_ext_send.modelExt.rightEdgeDetected = RED.right_edge_detected
      model_ext_send.modelExt.cameraRightOfCenter = camera_right_of_center
      DH.update(sm['carState'], sm['carControl'].latActive, lane_change_prob, RED.left_edge_detected, RED.right_edge_detected)
      modelv2_send.modelV2.meta.laneChangeState = DH.lane_change_state
      modelv2_send.modelV2.meta.laneChangeDirection = DH.lane_change_direction
      drivingdata_send.drivingModelData.meta.laneChangeState = DH.lane_change_state
      drivingdata_send.drivingModelData.meta.laneChangeDirection = DH.lane_change_direction

      fill_pose_msg(posenet_send, model_output, meta_main.frame_id, vipc_dropped_frames, meta_main.timestamp_eof, live_calib_seen)
      pm.send('modelV2', modelv2_send)
      pm.send('drivingModelData', drivingdata_send)
      pm.send('cameraOdometry', posenet_send)
      pm.send('modelExt', model_ext_send)
    last_vipc_frame_id = meta_main.frame_id


if __name__ == "__main__":
  try:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--demo', action='store_true', help='A boolean for demo mode.')
    args = parser.parse_args()
    main(demo=args.demo)
  except KeyboardInterrupt:
    cloudlog.warning("got SIGINT")
