"""What modeld needs from a driving model bundle, shared by the installer and the runtime."""

REQUIRED_OUTPUTS = frozenset({
  "meta", "desire_pred", "pose", "wide_from_device_euler", "road_transform", "lane_lines", "lane_lines_prob",
  "road_edges", "lead", "lead_prob", "hidden_state", "plan", "desire_state",
})
SPLIT_POLICY_INPUTS = frozenset({"desire_pulse", "traffic_convention", "features_buffer"})
SUPERCOMBO_INPUTS = frozenset({"img", "big_img", "features_buffer", "desire_pulse", "traffic_convention", "action_t"})


def bundle_errors(metadata: dict[str, dict]) -> list[str]:
  """Return why modeld can't run this bundle. metadata maps model name to its input_shapes and output_slices."""
  errors = []
  outputs: set[str] = set()
  for name, model in metadata.items():
    inputs = set(model["input_shapes"])
    outputs |= set(model["output_slices"])
    if name == "driving_supercombo":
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
