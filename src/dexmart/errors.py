"""Exception types. Every SDK error derives from DexmartError."""


class DexmartError(Exception):
    """Base class for all SDK errors."""


class ConfigError(DexmartError, ValueError):
    """Bad argument, model, parameter id, or value outside its range. Nothing was sent."""


class SafetyError(DexmartError):
    """An SDK safety rule refused the action. Nothing was sent."""


class BusyError(SafetyError):
    """The motor's operation lock is held (an SDO exchange is running); nothing was sent."""


class TorqueModeError(SafetyError):
    """Cia402.enable_operation(allow_torque=False) while 6060h or 6061h shows a torque mode. Raised before the
    first controlword (nothing sent), or before the enable word after Shutdown and Switch On went out."""


class NetIoInvertedError(SafetyError):
    """Net IO X while RAM 09-16 is not 0: X = 0 switches on each input whose bit is set, so the stop cannot clear
    X. write_net_io refuses X != 0 and clear_net_io refuses X = 0; nothing was sent."""


class TransportError(DexmartError):
    """The CAN transport failed. The session then accepts only best-effort disable."""


class SessionClosedError(DexmartError):
    """The controller is closed or closing; the call was cancelled."""


class ClosedBeforeSendError(SessionClosedError):
    """The controller started closing before the request was sent; nothing was sent."""


class SdoTimeoutError(DexmartError):
    """No SDO reply in time. For a write, the result is unknown."""


class SdoProtocolError(DexmartError):
    """An SDO reply did not match the request."""


class SdoAbortError(DexmartError):
    """The drive answered with an SDO abort."""

    def __init__(self, node: int, index: int, sub: int, code: int, text: str):
        self.node, self.index, self.sub, self.code, self.text = node, index, sub, code, text
        super().__init__(f"node {node} {index:04X}h:{sub:02X}h SDO abort 0x{code:08X}: {text}")


class ReadbackError(DexmartError):
    """A write was acknowledged, so it was written, but reading it back failed: the value now held is unknown."""


class ReadbackMismatchError(ReadbackError):
    """A write was acknowledged, but reading it back gave a different value."""


class StaleStateError(DexmartError):
    """No MIT feedback newer than the requested age."""


class MotorFaultError(DexmartError):
    """MIT feedback reports a non-zero error code."""

    def __init__(self, state):
        self.state = state
        super().__init__(f"motor error 0x{state.error_code:X}: {state.error_name}")
