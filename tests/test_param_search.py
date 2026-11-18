"""Keyword search of the parameter page: the matching rule, without Tk."""

from types import SimpleNamespace

from dexmart_hmi.param_search import param_matches


def _e(name, description="", addr=0x0100):
    return SimpleNamespace(name=name, description=description, eep_modbus=addr)


CATALOG = {
    "01-29": _e("減速比", "Gear ratio of the output", 0x011C),
    "01-30": _e("Torque constant KT", "motor KT in Nm/A", 0x011E),
    "02-01": _e("速度增益", "gear backlash compensation", 0x0204),
    "10-05": _e("Offset", "", 0x0A0A),
}


def test_id_matches_with_and_without_the_dash_and_leading_zero():
    for text in ("01-29", "1-29", "0129", "129", "-29"):
        assert "01-29" in param_matches(CATALOG, text), text
    assert param_matches(CATALOG, "01-29") == ["01-29"]
    assert param_matches(CATALOG, "0129") == ["01-29"]


def test_address_matches_as_the_table_shows_it():
    assert param_matches(CATALOG, "011C") == ["01-29"]
    assert param_matches(CATALOG, "011ch") == ["01-29"]
    assert param_matches(CATALOG, "0a0a") == ["10-05"]


def test_name_and_description_match_ignoring_case_in_id_order():
    assert param_matches(CATALOG, "減速比") == ["01-29"]
    assert param_matches(CATALOG, "GEAR") == ["01-29", "02-01"]
    assert param_matches(CATALOG, "kt") == ["01-30"]


def test_blank_text_and_no_hit_match_nothing():
    assert param_matches(CATALOG, "") == []
    assert param_matches(CATALOG, "   ") == []
    assert param_matches(CATALOG, "zzz") == []
    assert param_matches({}, "gear") == []


def test_text_is_stripped():
    assert param_matches(CATALOG, "  kt ") == ["01-30"]


def test_a_hidden_parameter_matches_only_on_id_and_address():
    assert param_matches(CATALOG, "ratio", hidden={"01-29"}) == []
    assert param_matches(CATALOG, "減速比", hidden={"01-29"}) == []
    assert param_matches(CATALOG, "01-29", hidden={"01-29"}) == ["01-29"]
    assert param_matches(CATALOG, "011C", hidden={"01-29"}) == ["01-29"]
    assert param_matches(CATALOG, "gear", hidden={"01-29"}) == ["02-01"]
