"""Model and parameter definitions loaded from dexmart/data/*.json. Add a model by editing JSON only."""

import json
from dataclasses import dataclass
from importlib.resources import files

from .errors import ConfigError
from .params import ParamId, ParamSpec


@dataclass(frozen=True)
class ModelSpec:
    """Datasheet facts and commissioning state for one joint module. None means UNKNOWN."""

    name: str
    peak_torque_nm: float
    rated_torque_nm: float | None = None
    rated_voltage_v: float | None = None
    rated_current_a: float | None = None
    peak_current_a: float | None = None
    gear_ratio: float | None = None
    device_names: tuple[str, ...] = ()  # expected 1008h strings; empty = not checked
    verified_firmware: tuple[str, ...] = ()  # exact 100Ah strings allowed to write and control
    source: str = ""


def _read(name: str) -> dict:
    return json.loads(files("dexmart").joinpath("data", name).read_text(encoding="utf-8"))


def load_models() -> dict[str, ModelSpec]:
    models = {}
    for entry in _read("models.json")["models"]:
        entry = {k: tuple(v) if isinstance(v, list) else v for k, v in entry.items()}
        models[entry["name"]] = ModelSpec(**entry)
    return models


def get_model(name: str) -> ModelSpec:
    models = load_models()
    if name not in models:
        raise ConfigError(f"unknown model {name!r}; known: {', '.join(sorted(models))}")
    return models[name]


def load_params() -> dict[str, ParamSpec]:
    params = {}
    for entry in _read("params.json")["params"]:
        ParamId.parse(entry["id"])  # reject ids without a CAN mapping
        if "enum" in entry:
            entry["enum"] = {int(k): v for k, v in entry["enum"].items()}
        params[entry["id"]] = ParamSpec(**entry)
    return params
