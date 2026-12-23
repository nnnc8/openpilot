from openpilot.selfdrive.modeld.model_contract import REQUIRED_OUTPUTS, SPLIT_POLICY_INPUTS, SUPERCOMBO_INPUTS, bundle_errors

OFF_POLICY = {"lane_lines", "lane_lines_prob", "road_edges", "lead", "lead_prob"}
ON_POLICY = {"plan", "desire_state"}
VISION = REQUIRED_OUTPUTS - ON_POLICY


def metadata(inputs, outputs) -> dict:
  return {"input_shapes": dict.fromkeys(inputs, (1, 2)), "output_slices": dict.fromkeys(outputs)}


def test_supported_layouts():
  assert not bundle_errors({"driving_supercombo": metadata(SUPERCOMBO_INPUTS, REQUIRED_OUTPUTS)})
  assert not bundle_errors({
    "driving_vision": metadata({"img", "big_img"}, VISION),
    "driving_policy": metadata(SPLIT_POLICY_INPUTS, ON_POLICY),
  })
  assert not bundle_errors({
    "driving_vision": metadata({"img", "big_img"}, VISION - OFF_POLICY),
    "driving_policy": metadata(SPLIT_POLICY_INPUTS, ON_POLICY),
    "driving_off_policy": metadata(SPLIT_POLICY_INPUTS, OFF_POLICY | {"plan"}),
  })


def test_off_policy_model_without_its_third_file():
  errors = bundle_errors({
    "driving_vision": metadata({"img", "big_img"}, VISION - OFF_POLICY),
    "driving_policy": metadata(SPLIT_POLICY_INPUTS, ON_POLICY),
  })
  assert errors == [f"missing outputs {sorted(OFF_POLICY)}"]


def test_model_that_only_outputs_an_action():
  errors = bundle_errors({
    "driving_vision": metadata({"img", "big_img"}, VISION - OFF_POLICY),
    "driving_policy": metadata(SPLIT_POLICY_INPUTS | {"action_t"}, {"action"}),
    "driving_off_policy": metadata(SPLIT_POLICY_INPUTS | {"action_t"}, OFF_POLICY | {"plan"}),
  })
  assert "driving_policy: unsupported inputs ['action_t']" in errors
  assert "missing outputs ['desire_state']" in errors
