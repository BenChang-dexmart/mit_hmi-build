"""Exception types. Every SDK error derives from DexmartError."""


class DexmartError(Exception):
    """Base class for all SDK errors."""


class ConfigError(DexmartError, ValueError):
    """Bad argument, model, parameter id, or value outside its range. Nothing was sent."""


class SafetyError(DexmartError):
    """An SDK safety rule refused the action. Nothing was sent."""


class MotionCancelled(SafetyError):
    """The frame never reached the transport."""


class StopNotSentError(DexmartError):
    """A stop ran while a write that can start the motor went out, and the stop that had to follow the write
    could not be sent: the motor may run. Stop again or cut the motor power. Not a SafetyError: the write may
    have gone out; when it failed as well, its error is the __cause__."""


class BusyError(SafetyError):
    """The motor's operation lock is held (an SDO exchange is running); nothing was sent."""


class TorqueModeError(SafetyError):
    """Cia402.enable_operation(allow_torque=False) while 6060h or 6061h shows a torque mode. Raised before the
    first controlword (nothing sent), or before the enable word after Shutdown and Switch On went out."""


class TransportError(DexmartError):
    """The CAN transport failed. The session then accepts only best-effort disable."""


class SendTimeoutError(TransportError):
    """A send failed after the adapter took no frame for its whole write timeout (transport.WriteTimeoutError):
    a gs_usb adapter off the bus, where every further send waits that long too."""


class SessionClosedError(DexmartError):
    """The controller is closed or closing; the call was cancelled."""


class ClosedBeforeSendError(SessionClosedError):
    """The controller started closing before the request was sent; nothing was sent."""


class SdoTimeoutError(DexmartError):
    """No SDO reply in time. For a write, the result is unknown."""


class SdoProtocolError(DexmartError):
    """An SDO reply did not match the request."""


class AmbiguousDownloadError(SdoProtocolError):
    """A response arrived, but an earlier download has the same reply signature."""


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


class PageChangedError(DexmartError):
    """The drive's watch page changed during a read of paged data; the values read were dropped."""


class MotorFaultError(DexmartError):
    """MIT feedback reports a non-zero error code."""

    def __init__(self, state):
        self.state = state
        super().__init__(f"motor error 0x{state.error_code:X}: {state.error_name}")
