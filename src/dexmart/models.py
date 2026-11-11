"""Model and parameter definitions loaded from dexmart/data/*.json. Add a model by editing JSON only."""

import json
import math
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
    verified_firmware: tuple[
        str, ...
    ] = ()  # exact 100Ah strings bench-verified; one way through Motor._require_control()
    source: str = ""


def _read(name: str) -> dict:
    return json.loads(files("dexmart").joinpath("data", name).read_text(encoding="utf-8"))


def _entries(name: str, key: str, build) -> list:
    """Build every entry of data/<name>; a malformed file raises ConfigError, not KeyError/TypeError."""
    try:
        return [build(entry) for entry in _read(name)[key]]
    except ConfigError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ConfigError(f"data/{name}: malformed entry: {type(exc).__name__}: {exc}") from None


def _model(entry: dict) -> ModelSpec:
    return ModelSpec(**{k: tuple(v) if isinstance(v, list) else v for k, v in entry.items()})


def load_models() -> dict[str, ModelSpec]:
    return {m.name: m for m in _entries("models.json", "models", _model)}


def get_model(name: str) -> ModelSpec:
    models = load_models()
    if name not in models:
        raise ConfigError(f"unknown model {name!r}; known: {', '.join(sorted(models))}")
    return models[name]


CUSTOM_SOURCE = "custom motor: figures entered by the user"  # ModelSpec.source of every custom motor


def custom_model(
    name: str, peak_torque_nm: float, rated_current_a: float, peak_current_a: float
) -> ModelSpec:
    """A customer's own motor on a Dexmart drive board (user 2026-11-11). All three values are required: the peak
    torque caps MIT tau, the currents cap CiA 402 torque. They are the caller's figures, never checked."""
    values = {
        "peak_torque_nm": peak_torque_nm,
        "rated_current_a": rated_current_a,
        "peak_current_a": peak_current_a,
    }
    for key, value in values.items():
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value <= 0
        ):
            raise ConfigError(f"custom motor {key} must be a number > 0, not {value!r}")
    if peak_current_a < rated_current_a:
        raise ConfigError(f"custom motor peak current {peak_current_a} A is below rated {rated_current_a} A")
    return ModelSpec(name=name, **{k: float(v) for k, v in values.items()}, source=CUSTOM_SOURCE)


def model_for_device(device_name: str) -> ModelSpec | None:
    """The first model whose device_names list contains this 1008h string, or None."""
    return next((m for m in load_models().values() if device_name in m.device_names), None)


def _param(entry: dict) -> ParamSpec:
    ParamId.parse(entry["id"])  # reject ids without a CAN mapping
    if "enum" in entry:
        entry["enum"] = {int(k): v for k, v in entry["enum"].items()}
    return ParamSpec(**entry)


def load_params() -> dict[str, ParamSpec]:
    return {p.id: p for p in _entries("params.json", "params", _param)}
