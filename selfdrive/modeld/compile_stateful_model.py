#!/usr/bin/env python3
"""
compile3.py for driving models that keep their own history of frames, desires and features. Those take the history as
inputs and return the next one. The compiled model updates the tensors it is given in place, so that the history stays
on the GPU, and only returns the driving outputs.
"""
import gc
import os
import pickle
import sys
import time

# same defaults as compile3.py
for name, value in {"FLOAT16": "1", "IMAGE": "2", "NOLOCALS": "1", "JIT_BATCH_SIZE": "0"}.items():
  os.environ.setdefault(name, value)

import numpy as np
from tinygrad import Device, Tensor, TinyJit, dtypes
from tinygrad.frontend.onnx import OnnxRunner

FRAME_CHANNELS = 6  # YUV 4:2:0, the four Y samples of every 2x2 block are separate channels
TEST_FRAMES = 3
BENCHMARK_FRAMES = 20


def load_inputs(onnx_path: str) -> tuple[OnnxRunner, dict[str, np.ndarray], dict[str, np.ndarray]]:
  """The model, zeros for everything that it needs with every frame, and zeros for its history."""
  run_onnx = OnnxRunner(onnx_path)
  zeros = {name: np.zeros(spec.shape, dtype=np.uint8 if spec.dtype is dtypes.uint8 else np.float32)
           for name, spec in run_onnx.graph_inputs.items()}
  state = {name: zeros.pop(name) for name in list(zeros) if name.startswith("state_")}
  _, channels, height, width = zeros.pop("new_img").shape
  assert channels == FRAME_CHANNELS
  # what openpilot's frame buffers look like: an older and the latest frame of a camera
  frames = {name: np.zeros((1, 2 * channels, height, width), dtype=np.uint8) for name in ("img", "big_img")}
  return run_onnx, {**frames, **zeros}, state


def compile_model(run_onnx: OnnxRunner) -> TinyJit:
  def step(img: Tensor, big_img: Tensor, **inputs: Tensor) -> Tensor:
    state = {name: inputs.pop(name) for name in list(inputs) if name.startswith("state_")}
    # contiguous puts the two cameras in one buffer first. The comma three's OpenCL compiler crashes on the kernel that
    # tinygrad makes otherwise, which reads both cameras and the history of frames.
    new_img = img[:, -FRAME_CHANNELS:].cat(big_img[:, -FRAME_CHANNELS:], dim=0).contiguous()
    outputs = run_onnx({"new_img": new_img, **{name: value.to(Device.DEFAULT) for name, value in inputs.items()}, **state})
    ret: Tensor = outputs["outputs"].cast("float32")
    next_state = {name: outputs[f"next_{name}"].contiguous() for name in state}
    # Compute everything first and then replace the history. In a single realize, tinygrad doesn't always wait with an
    # assign until all kernels have read the old values.
    Tensor.realize(ret, *next_state.values())
    Tensor.realize(*(tensor.assign(next_state[name]) for name, tensor in state.items()))
    return ret

  return TinyJit(step, prune=True)


def run(model: TinyJit, inputs: dict[str, np.ndarray], state: dict[str, np.ndarray], frames: int, verbose: bool = False) -> np.ndarray:
  """Drives through some random frames, starting without any history."""
  rng = np.random.default_rng(0)
  history = {name: Tensor(value).realize() for name, value in state.items()}
  outputs = []
  for _ in range(frames):
    images = {name: Tensor(rng.integers(0, 255, value.shape, dtype=np.uint8)).realize() for name, value in inputs.items() if "img" in name}
    others = {name: Tensor(rng.random(value.shape, dtype=np.float32), device="NPY").realize() for name, value in inputs.items() if "img" not in name}
    start = time.perf_counter()
    output = model(**images, **others, **history)
    enqueued = time.perf_counter()
    outputs.append(output.numpy().copy())
    if verbose:
      print(f"enqueue {(enqueued - start) * 1e3:6.2f} ms -- total run {(time.perf_counter() - start) * 1e3:6.2f} ms")
  return np.concatenate(outputs)


def main(onnx_path: str, output_path: str) -> None:
  run_onnx, inputs, state = load_inputs(onnx_path)
  model = compile_model(run_onnx)
  # the first two frames run while it is captured, from the third on it's the compiled model
  run(model, inputs, state, TEST_FRAMES)
  expected = run(model, inputs, state, TEST_FRAMES)
  assert np.isfinite(expected).all(), "model outputs aren't finite"
  with open(output_path, "wb") as f:
    pickle.dump(model, f)

  # the pickled model shares buffers with the original for as long as that one exists
  del model, run_onnx
  gc.collect()
  with open(output_path, "rb") as f:
    pickled = pickle.load(f)
  np.testing.assert_equal(run(pickled, inputs, state, TEST_FRAMES), expected, "the pickled model gives other results")
  run(pickled, inputs, state, BENCHMARK_FRAMES, verbose=True)
  print("**** compile done ****")


if __name__ == "__main__":
  main(sys.argv[1], sys.argv[2])
