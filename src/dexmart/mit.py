"""OMX MIT Mode v7 frame codec. Pure functions, no I/O. Section numbers refer to MIT v7."""

import math
from dataclasses import dataclass

from .errors import ConfigError

COMMAND_PREFIX = b"\xff" * 7  # shared by the special commands below
ENTER_MOTOR_MODE = bytes.fromhex("FFFFFFFFFFFFFFFC")  # §1.1
EXIT_MOTOR_MODE = bytes.fromhex("FFFFFFFFFFFFFFFD")  # §1.2
SET_ZERO = bytes.fromhex("FFFFFFFFFFFFFFFE")  # §1.3
MIT_CONTROL_MODE = 6  # parameter 01-11 value for MIT_Mode, §6

# §1.4 and §5: the only valid motor_id values (60 ids)
VALID_MOTOR_IDS = frozenset([*range(0x01, 0x10), *range(0x21, 0x30), *range(0x41, 0x50), *range(0x61, 0x70)])

ERROR_NAMES = {  # §3.2
    0x0: "ok",
    0x1: "startup failed (UVW open)",
    0x2: "EEP fault",
    0x3: "overspeed",
    0x4: "encoder fault",
    0x5: "parameter setting error",
    0x6: "position outside -PMax..PMax (protection set by 05-30)",
    0x7: "other protection",
    0x8: "overvoltage",
    0x9: "undervoltage",
    0xA: "overcurrent",
    0xB: "MOS overtemperature",
    0xC: "motor overtemperature",
    0xD: "communication timeout",
    0xE: "overload",
    0xF: "reserved",
}


def feedback_id(motor_id: int) -> int:
    """CAN id of the drive's MIT reply (§1.4)."""
    return 0x10 + motor_id


@dataclass(frozen=True)
class MitLimits:
    """Encoding ranges. P/V/T come from drive RAM 07-23/24/25; Kp/Kd are the §2.1 defaults."""

    p_max: float = 12.5
    v_max: float = 65.0
    t_max: float = 18.0
    kp_max: float = 500.0
    kd_max: float = 5.0

    @classmethod
    def from_raw(cls, pmax_raw: int, vmax_raw: int, tmax_raw: int) -> "MitLimits":
        """Raw unit is 0.1. Raw 0 means the native default (§6)."""
        return cls(
            p_max=pmax_raw / 10 if pmax_raw else 12.5,
            v_max=vmax_raw / 10 if vmax_raw else 65.0,
            t_max=tmax_raw / 10 if tmax_raw else 18.0,
        )


def float_to_uint(x: float, lo: float, hi: float, bits: int, name: str = "value") -> int:
    """§2.3 conversion (truncates). Rejects NaN, Inf, and values outside [lo, hi]."""
    if not math.isfinite(x) or not lo <= x <= hi:
        raise ConfigError(f"{name}={x!r} outside [{lo}, {hi}]")
    return int((x - lo) / (hi - lo) * ((1 << bits) - 1))


def uint_to_float(u: int, lo: float, hi: float, bits: int) -> float:
    """§3.1 conversion."""
    return u / ((1 << bits) - 1) * (hi - lo) + lo


def encode_command(pos: float, vel: float, kp: float, kd: float, tau: float, limits: MitLimits) -> bytes:
    """Pack one MIT control frame (§2.2)."""
    p = float_to_uint(pos, -limits.p_max, limits.p_max, 16, "pos")
    v = float_to_uint(vel, -limits.v_max, limits.v_max, 12, "vel")
    k = float_to_uint(kp, 0.0, limits.kp_max, 12, "kp")
    d = float_to_uint(kd, 0.0, limits.kd_max, 12, "kd")
    t = float_to_uint(tau, -limits.t_max, limits.t_max, 12, "tau")
    return bytes(
        [
            p >> 8,
            p & 0xFF,
            v >> 4,
            (v & 0xF) << 4 | k >> 8,
            k & 0xFF,
            d >> 4,
            (d & 0xF) << 4 | t >> 8,
            t & 0xFF,
        ]
    )


def decode_command(data: bytes, limits: MitLimits) -> tuple[float, float, float, float, float]:
    """Inverse of encode_command. Used by the mock drive and tests."""
    p = data[0] << 8 | data[1]
    v = data[2] << 4 | data[3] >> 4
    k = (data[3] & 0xF) << 8 | data[4]
    d = data[5] << 4 | data[6] >> 4
    t = (data[6] & 0xF) << 8 | data[7]
    return (
        uint_to_float(p, -limits.p_max, limits.p_max, 16),
        uint_to_float(v, -limits.v_max, limits.v_max, 12),
        uint_to_float(k, 0.0, limits.kp_max, 12),
        uint_to_float(d, 0.0, limits.kd_max, 12),
        uint_to_float(t, -limits.t_max, limits.t_max, 12),
    )


@dataclass(frozen=True)
class Feedback:
    """Decoded MIT reply (§3). Temperatures stay raw: v7 gives no scale for them."""

    id_nibble: int
    error_code: int
    pos: float
    vel: float
    tau: float
    mos_temp_raw: int
    motor_temp_raw: int

    @property
    def error_name(self) -> str:
        return ERROR_NAMES[self.error_code]


def decode_feedback(data: bytes, limits: MitLimits) -> Feedback:
    if len(data) != 8:
        raise ConfigError(f"MIT feedback needs 8 bytes, got {len(data)}")
    p = data[1] << 8 | data[2]
    v = data[3] << 4 | data[4] >> 4
    t = (data[4] & 0xF) << 8 | data[5]
    return Feedback(
        id_nibble=data[0] & 0xF,
        error_code=data[0] >> 4,
        pos=uint_to_float(p, -limits.p_max, limits.p_max, 16),
        vel=uint_to_float(v, -limits.v_max, limits.v_max, 12),
        tau=uint_to_float(t, -limits.t_max, limits.t_max, 12),
        mos_temp_raw=data[6],
        motor_temp_raw=data[7],
    )


def encode_feedback(
    motor_id: int,
    error_code: int,
    pos: float,
    vel: float,
    tau: float,
    mos_temp_raw: int,
    motor_temp_raw: int,
    limits: MitLimits,
) -> bytes:
    """Build a §3 reply. Used by the mock drive and tests."""
    p = float_to_uint(pos, -limits.p_max, limits.p_max, 16, "pos")
    v = float_to_uint(vel, -limits.v_max, limits.v_max, 12, "vel")
    t = float_to_uint(tau, -limits.t_max, limits.t_max, 12, "tau")
    return bytes(
        [
            error_code << 4 | motor_id & 0xF,
            p >> 8,
            p & 0xFF,
            v >> 4,
            (v & 0xF) << 4 | t >> 8,
            t & 0xFF,
            mos_temp_raw,
            motor_temp_raw,
        ]
    )
