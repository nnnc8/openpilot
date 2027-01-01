from openpilot.selfdrive.modeld.model_contract import (REQUIRED_OUTPUTS, SPLIT_POLICY_INPUTS, STATEFUL_IMG_SHAPE, STATEFUL_INPUTS,
                                                       SUPERCOMBO_INPUTS, bundle_errors, is_stateful)

OFF_POLICY = {"lane_lines", "lane_lines_prob", "road_edges", "lead", "lead_prob"}
ON_POLICY = {"plan", "desire_state"}
VISION = REQUIRED_OUTPUTS - ON_POLICY


def metadata(inputs, outputs) -> dict:
  return {"input_shapes": dict.fromkeys(inputs, (1, 2)), "output_slices": dict.fromkeys(outputs)}


def stateful_metadata(**changed_inputs) -> dict:
  states = {"state_img_q": (2, 5, 6, 128, 256), "state_feat_q": (128, 1, 512)}
  return {
    "input_shapes": dict.fromkeys(STATEFUL_INPUTS, (1, 2)) | {"new_img": STATEFUL_IMG_SHAPE} | states | changed_inputs,
    "output_shapes": {"outputs": (1, 2580)} | {f"next_{name}": shape for name, shape in states.items()},
    "output_slices": dict.fromkeys(REQUIRED_OUTPUTS),
  }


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


def test_split_policy_that_outputs_an_action():
  errors = bundle_errors({
    "driving_vision": metadata({"img", "big_img"}, VISION - OFF_POLICY),
    "driving_policy": metadata(SPLIT_POLICY_INPUTS, {"action"}),
    "driving_off_policy": metadata(SPLIT_POLICY_INPUTS, OFF_POLICY | ON_POLICY),
  })
  assert errors == ["driving_policy: the unit of its 'action' output is unknown"]


def test_unsupported_policy_inputs():
  errors = bundle_errors({
    "driving_vision": metadata({"img", "big_img"}, VISION),
    "driving_policy": metadata(SPLIT_POLICY_INPUTS | {"action_t"}, ON_POLICY),
  })
  assert errors == ["driving_policy: unsupported inputs ['action_t']"]


def test_model_with_its_own_history():
  assert not is_stateful(metadata(SUPERCOMBO_INPUTS, REQUIRED_OUTPUTS)["input_shapes"])
  model = stateful_metadata()
  assert is_stateful(model["input_shapes"])
  assert not bundle_errors({"driving_supercombo": model})


def test_unsupported_models_with_their_own_history():
  for changed_input, error in (
    ({"state_nav_q": (128, 1, 64)}, "doesn't return its history ['state_nav_q']"),
    ({"state_feat_q": (96, 1, 512)}, "doesn't return its history ['state_feat_q']"),
    ({"nav_map": (1, 1, 256, 256)}, "unsupported inputs ['nav_map']"),
    ({"new_img": (2, 6, 256, 512)}, "unsupported image size (2, 6, 256, 512)"),
  ):
    assert bundle_errors({"driving_supercombo": stateful_metadata(**changed_input)}) == [f"driving_supercombo: {error}"]

  model = stateful_metadata()
  model["input_shapes"]["warped"] = model["input_shapes"].pop("new_img")
  assert bundle_errors({"driving_supercombo": model}) == [
    "driving_supercombo: unsupported inputs ['warped']", "driving_supercombo: missing inputs ['new_img']"]
