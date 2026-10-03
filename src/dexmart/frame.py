"""Classic CAN data frame."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Frame:
    """Classic CAN data frame with an 11-bit identifier."""

    can_id: int
    data: bytes

    def __post_init__(self):
        if not 0 <= self.can_id <= 0x7FF:
            raise ValueError(f"can_id 0x{self.can_id:X} is not an 11-bit id")
        if len(self.data) > 8:
            raise ValueError(f"data has {len(self.data)} bytes; classic CAN allows 8")
