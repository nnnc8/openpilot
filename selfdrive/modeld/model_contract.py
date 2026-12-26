"""What modeld needs from a driving model bundle, shared by the installer and the runtime."""

REQUIRED_OUTPUTS = frozenset({
  "meta", "desire_pred", "pose", "wide_from_device_euler", "road_transform", "lane_lines", "lane_lines_prob",
  "road_edges", "lead", "lead_prob", "hidden_state", "plan", "desire_state",
})
SPLIT_POLICY_INPUTS = frozenset({"desire_pulse", "traffic_convention", "features_buffer"})
SUPERCOMBO_INPUTS = frozenset({"img", "big_img", "features_buffer", "desire_pulse", "traffic_convention", "action_t"})
STATEFUL_INPUTS = frozenset({"new_img", "desire", "traffic_convention", "action_t"})
STATEFUL_IMG_SHAPE = (2, 6, 128, 256)  # road and wide camera


def is_stateful(input_shapes: dict[str, tuple[int, ...]]) -> bool:
  """Newer single-file models only get the latest frame. They return the history that they want back with the next one."""
  return any(name.startswith("state_") for name in input_shapes)


def stateful_errors(model: dict) -> list[str]:
  inputs, outputs = model["input_shapes"], model["output_shapes"]
  states = {name for name in inputs if name.startswith("state_")}
  errors = []
  if unsupported := inputs.keys() - STATEFUL_INPUTS - states:
    errors.append(f"unsupported inputs {sorted(unsupported)}")
  if missing := STATEFUL_INPUTS - inputs.keys():
    errors.append(f"missing inputs {sorted(missing)}")
  elif inputs["new_img"] != STATEFUL_IMG_SHAPE:
    errors.append(f"unsupported image size {inputs['new_img']}")
  if lost := [name for name in sorted(states) if outputs.get(f"next_{name}") != inputs[name]]:
    errors.append(f"doesn't return its history {lost}")
  return errors


def bundle_errors(metadata: dict[str, dict]) -> list[str]:
  """Return why modeld can't run this bundle. metadata maps model name to its input_shapes and output_slices."""
  errors = []
  outputs: set[str] = set()
  for name, model in metadata.items():
    inputs = set(model["input_shapes"])
    outputs |= set(model["output_slices"])
    if name == "driving_supercombo" and is_stateful(model["input_shapes"]):
      errors += [f"{name}: {error}" for error in stateful_errors(model)]
    elif name == "driving_supercombo":
      if missing := SUPERCOMBO_INPUTS - inputs:
        errors.append(f"{name}: missing inputs {sorted(missing)}")
    elif name in ("driving_policy", "driving_off_policy"):
      if inputs != SPLIT_POLICY_INPUTS:
        errors.append(f"{name}: unsupported inputs {sorted(inputs ^ SPLIT_POLICY_INPUTS)}")
      if "action" in model["output_slices"]:
        # curvature * 100 in op11v2 but lateral acceleration in Op model16, and the metadata doesn't say which
        errors.append(f"{name}: the unit of its 'action' output is unknown")

  if missing := REQUIRED_OUTPUTS - outputs:
    errors.append(f"missing outputs {sorted(missing)}")

  if "driving_off_policy" in metadata and "driving_policy" in metadata:
    on, off = (metadata[name]["input_shapes"] for name in ("driving_policy", "driving_off_policy"))
    if on != off:
      errors.append("driving_policy and driving_off_policy have different input shapes")
  return errors
