"""Motor identity, feedback and parameter write results."""

import time
from dataclasses import dataclass


@dataclass(frozen=True)
class Identity:
    device_name: str  # 1008h
    hardware_version: str  # 1009h
    firmware_version: str  # 100Ah


@dataclass(frozen=True)
class MotorState:
    """Last decoded MIT feedback. `received_at` is time.monotonic(). Stale data does not mean stopped."""

    pos: float
    vel: float
    tau: float
    error_code: int
    error_name: str
    mos_temp_raw: int
    motor_temp_raw: int
    received_at: float
    seq: int

    @property
    def age(self) -> float:
        return time.monotonic() - self.received_at


@dataclass(frozen=True)
class WriteResult:
    id: str
    status: str  # "written" | "unchanged" | "failed" | "not_run"
    raw: int
    error: str = ""
