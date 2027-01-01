"""Compiles and runs a tiny model with the same interface as the driving models that keep their own history."""
import codecs
import pickle
import sys
from collections import deque
from pathlib import Path

import numpy as np
import onnx
import pytest
from onnx import TensorProto, helper

from openpilot.common.basedir import BASEDIR
from openpilot.selfdrive.modeld import modeld
from openpilot.selfdrive.modeld.model_contract import REQUIRED_OUTPUTS, STATEFUL_IMG_SHAPE
from openpilot.tools.model_selector import rebuild_artifacts

IMG_HISTORY, DESIRE_HISTORY = 5, 4
CAMERAS, *FRAME_SHAPE = STATEFUL_IMG_SHAPE
OUTPUT_SIZE = CAMERAS * IMG_HISTORY + DESIRE_HISTORY * 8 + 2 + 2


def write_model(path: Path) -> None:
  """Outputs the brightness of all frames that it remembers, all desires that it remembers and its other inputs."""
  img_q, desire_q = (CAMERAS, IMG_HISTORY, *FRAME_SHAPE), (DESIRE_HISTORY, 1, 8)
  constants = {
    "one": [1], "zero": [0], "end": [1000], "pixels": [2, 3, 4], "img_shape": (CAMERAS, 1, *FRAME_SHAPE), "desire_shape": (1, 1, 8), "flat": (1, -1),
  }
  nodes = [
    helper.make_node("Slice", ["state_img_q", "one", "end", "one"], ["later_imgs"]),
    helper.make_node("Reshape", ["new_img", "img_shape"], ["last_img"]),
    helper.make_node("Concat", ["later_imgs", "last_img"], ["next_state_img_q"], axis=1),
    helper.make_node("Slice", ["state_desire_q", "one", "end", "zero"], ["later_desires"]),
    helper.make_node("Reshape", ["desire", "desire_shape"], ["last_desire"]),
    helper.make_node("Concat", ["later_desires", "last_desire"], ["next_state_desire_q"], axis=0),
    helper.make_node("Cast", ["next_state_img_q"], ["imgs"], to=TensorProto.FLOAT),
    helper.make_node("ReduceMean", ["imgs", "pixels"], ["brightness"], keepdims=0),
    helper.make_node("Reshape", ["brightness", "flat"], ["flat_brightness"]),
    helper.make_node("Reshape", ["next_state_desire_q", "flat"], ["flat_desires"]),
    helper.make_node("Concat", ["flat_brightness", "flat_desires", "traffic_convention", "action_t"], ["outputs"], axis=1),
  ]
  inputs = {
    "new_img": (TensorProto.UINT8, STATEFUL_IMG_SHAPE), "desire": (TensorProto.FLOAT, (8,)),
    "traffic_convention": (TensorProto.FLOAT, (1, 2)), "action_t": (TensorProto.FLOAT, (1, 2)),
    "state_img_q": (TensorProto.UINT8, img_q), "state_desire_q": (TensorProto.FLOAT, desire_q),
  }
  outputs = {
    "outputs": (TensorProto.FLOAT, (1, OUTPUT_SIZE)),
    "next_state_img_q": (TensorProto.UINT8, img_q), "next_state_desire_q": (TensorProto.FLOAT, desire_q),
  }
  graph = helper.make_graph(
    nodes, "tiny",
    [helper.make_tensor_value_info(name, *spec) for name, spec in inputs.items()],
    [helper.make_tensor_value_info(name, *spec) for name, spec in outputs.items()],
    [helper.make_tensor(name, TensorProto.INT64, [len(value)], value) for name, value in constants.items()],
  )
  model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 18)], ir_version=8)
  slices = pickle.dumps(dict.fromkeys(REQUIRED_OUTPUTS, slice(0, OUTPUT_SIZE)))
  helper.set_model_props(model, {"output_slices": codecs.encode(slices, "base64").decode(), "model_checkpoint": "tiny"})
  onnx.save(model, str(path))


class FakeFrame:
  """The buffer that the camera frames are prepared in, with an older frame in front of the latest one."""
  def __init__(self, *_args):
    pass

  def prepare(self, frame, _transform):
    return frame

  def buffer_from_cl(self, frame):
    return np.concatenate([np.full(FRAME_SHAPE, 255, dtype=np.uint8), frame])


class FakeParser:
  def parse_outputs(self, outputs):
    return outputs


@pytest.fixture(scope="module")
def model_dir(tmp_path_factory) -> Path:
  path: Path = tmp_path_factory.mktemp("stateful_model")
  write_model(path / "driving_supercombo.onnx")
  # this also needs the run times that the compiler prints
  assert rebuild_artifacts(Path(BASEDIR), path, sys.executable, ("driving_supercombo",), temp_dir=path / "tmp", stateful=True) is not None
  return path


def test_history_is_kept_between_frames(model_dir, monkeypatch):
  monkeypatch.setattr(modeld, "DrivingModelFrame", FakeFrame)
  monkeypatch.setattr(modeld, "Parser", FakeParser)
  model = modeld.SupercomboModelState(None, model_dir)
  assert model.vision_input_names == ["img", "big_img"]

  rng = np.random.default_rng(0)
  brightness = {name: deque([0.] * IMG_HISTORY, maxlen=IMG_HISTORY) for name in model.vision_input_names}
  desires = deque([np.zeros(8)] * DESIRE_HISTORY, maxlen=DESIRE_HISTORY)
  prev_desire = np.zeros(8)
  traffic_convention, action_t = np.array([1., 0.]), np.array([.35, .5])

  for n in range(12):
    frames = {name: rng.integers(0, 255, FRAME_SHAPE, dtype=np.uint8) for name in model.vision_input_names}
    # the desire is held for some frames, the model only gets to see when it starts
    desire = np.zeros(8, dtype=np.float32)
    desire[0 if n % 6 < 2 else 3] = 1
    # frames were dropped before every third one. The model still has to see that one
    outputs = model.run(frames, dict.fromkeys(frames, np.eye(3)),
                        {"desire_pulse": desire.copy(), "traffic_convention": traffic_convention, "action_t": action_t}, prepare_only=n % 3 == 2)

    for name, frame in frames.items():
      brightness[name].append(frame.mean())
    desire[0] = 0
    desires.append(np.where(desire - prev_desire > .99, desire, 0))
    prev_desire = desire
    expected = np.concatenate([*brightness.values(), *desires, traffic_convention, action_t])
    np.testing.assert_allclose(outputs["plan"][0], expected, rtol=1e-4, atol=1e-4, err_msg=f"frame {n}")


def test_cameras_are_joined_first(model_dir):
  """The comma three's OpenCL compiler crashes on a kernel that reads both cameras and the history of frames."""
  with open(model_dir / "driving_supercombo_tinygrad.pkl", "rb") as f:
    captured = pickle.load(f).captured
  cameras = {captured.expected_names.index(name) for name in ("img", "big_img")}
  kernels = {kernel for (kernel, _), i in captured.input_replace.items() if i in cameras}
  # one output and the two cameras
  assert [len(captured.jit_cache[kernel].bufs) for kernel in kernels] == [3]
