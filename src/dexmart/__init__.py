"""Dexmart motor SDK: OMX MIT control and CANopen SDO parameters."""

from . import cia402, errors, mit, multidrive
from .controller import Controller
from .mit import MitLimits
from .models import ModelSpec
from .monitor import DiagReading, Reading
from .motor import Identity, Motor, MotorState, WriteResult
from .pdo import MapEntry
from .snapshot import Snapshot, load_pelb, save_pelb
from .transport.mock import MockDrive

__version__ = "1.2.1"
__all__ = [
    "Controller",
    "cia402",
    "multidrive",
    "DiagReading",
    "Identity",
    "MapEntry",
    "MitLimits",
    "MockDrive",
    "ModelSpec",
    "Motor",
    "MotorState",
    "Reading",
    "Snapshot",
    "WriteResult",
    "errors",
    "load_pelb",
    "mit",
    "save_pelb",
]
