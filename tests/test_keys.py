import pytest

from fsup.keys import ACTIONS, key_map, resolve_keys


def test_defaults():
    keys = resolve_keys({})
    assert keys["find"] == ["/", "ctrl+f"] and keys["window_9"] == ["9"]
    assert set(ACTIONS) <= set(keys)


def test_override_replaces_and_unbinds():
    assert resolve_keys({"quit": "ctrl+q", "pane_zoom": ["z", "m"]})["pane_zoom"] == ["z", "m"]
    assert resolve_keys({"raw": ""})["raw"] == []


def test_conflict_names_both():
    with pytest.raises(ValueError, match="bound to both pane_zoom and quit"):
        resolve_keys({"quit": "z"})


def test_unknown_action():
    with pytest.raises(ValueError, match="nope"):
        resolve_keys({"nope": "a"})


def test_bad_value_type():
    with pytest.raises(ValueError, match="pane_zoom"):
        resolve_keys({"pane_zoom": 3})


def test_key_map_is_case_sensitive():
    m = key_map(resolve_keys({}))
    assert m["g"] == "top" and m["G"] == "bottom" and m["N"] == "find_prev"
