import pytest

from dexmart.errors import ConfigError
from dexmart.models import get_model, load_models, load_params, model_for_device
from dexmart.params import ParamId


def test_param_id_addresses():
    pid = ParamId.parse("07-23")
    assert str(pid) == "07-23"
    assert pid.address("ram") == (0x3043, 23)  # 303Dh = group 01
    assert pid.address("eep") == (0x3007, 23)
    assert pid.address("default") == (0x3011, 23)  # 300Bh = group 01 (CANopen v8 §8.2)
    assert pid.address("max") == (0x301B, 23)  # 3015h = group 01
    assert pid.address("min") == (0x3025, 23)  # 301Fh = group 01
    assert ParamId.parse("01-01").address("ram") == (0x303D, 1)
    assert ParamId.parse("09-32").address("eep") == (0x3009, 32)


@pytest.mark.parametrize(
    "text, match",
    [
        ("10-01", "no CAN mapping"),
        ("00-01", "no CAN mapping"),
        ("07-33", "01..32"),
        ("07-00", "01..32"),
        ("7-23", "07-23"),
        ("07_23", "07-23"),
    ],
)
def test_param_id_rejects(text, match):
    with pytest.raises(ConfigError, match=match):
        ParamId.parse(text)


def test_param_id_rejects_bad_target():
    with pytest.raises(ConfigError, match="target"):
        ParamId.parse("07-23").address("flash")


def test_maintenance_and_net_io_indices_are_unreachable():
    every = {
        ParamId(g, i).address(t)[0]
        for g in range(1, 10)
        for i in (1, 32)
        for t in ("ram", "eep", "default", "max", "min")
    }
    assert not {0x300A, 0x3014, 0x301E} & every


def test_models_match_datasheets():
    models = load_models()
    assert sorted(models) == ["PJI106", "PJI57", "PJI78"]
    assert (models["PJI57"].peak_torque_nm, models["PJI57"].gear_ratio) == (14, 10)
    assert (models["PJI78"].peak_torque_nm, models["PJI78"].gear_ratio) == (18, 7.75)
    assert (models["PJI106"].peak_torque_nm, models["PJI106"].gear_ratio) == (60, None)
    # only firmware read on the bench (2026-10-05, node 6) is allowed to write and control
    assert models["PJI106"].verified_firmware == ("OMS2MD1V100b 2026070210T11", "OMS2MD1V100b 2026052510Test")
    assert models["PJI106"].device_names == ("01-OMS2C-N015RE",)
    assert models["PJI57"].verified_firmware == models["PJI78"].verified_firmware == ()


def test_get_model_unknown():
    with pytest.raises(ConfigError, match="PJI106"):
        get_model("PJI999")


def test_model_for_device():
    assert model_for_device("01-OMS2C-N015RE").name == "PJI106"
    assert model_for_device("nope") is None


def test_overlay_json():
    params = load_params()
    assert params["07-23"].zero_means == 12.5 and params["07-23"].raw_max == 65535
    assert params["01-11"].enum[6] == "MIT_Mode"
    assert (params["05-30"].writable_mask, params["05-30"].raw_max) == (1, 1)
    assert params["09-19"].raw_max is None  # file range applies


def test_malformed_data_file_raises_config_error(monkeypatch):
    from dexmart import models

    monkeypatch.setattr(models, "_read", lambda name: {"models": [{"name": "X", "typo_field": 1}]})
    with pytest.raises(ConfigError, match="malformed"):
        load_models()
    monkeypatch.setattr(models, "_read", lambda name: {"params": [{"name": "no id"}]})
    with pytest.raises(ConfigError, match="malformed"):
        load_params()


def test_versions_agree():
    import re
    from pathlib import Path

    import dexmart
    from dexmart_hmi.app import APP_VERSION

    toml = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^version = "([^"]+)"', toml, re.M)[1] == dexmart.__version__ == "1.8.0"
    assert APP_VERSION.endswith(dexmart.__version__)
    root = Path(__file__).resolve().parents[1]  # hand-typed copies of the version a customer sees
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert re.search(r"badge/version-([0-9.]+)-", readme)[1] == dexmart.__version__
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(r"^## ([0-9.]+)", changelog, re.M)[1] == dexmart.__version__
    manual = (root / "docs" / "manual" / "manual.html").read_text(encoding="utf-8")
    assert set(re.findall(r"DexmartHMI ([0-9]+\.[0-9]+\.[0-9]+)", manual)) == {dexmart.__version__}
