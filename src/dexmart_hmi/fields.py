"""Numbers typed into the control windows: outside a field's range a value is refused, never clamped. Below
access level 3 the range is the window's own; at level 3 (free=True, App.unrestricted) an integer field goes
up to FREE_MAX and a MIT target to what its frame carries."""

from .i18n import T

FREE_MAX = 0x7FFFFFFF


def int_in(text: str, lo: int, hi: int, name: str, *, free: bool = False) -> int:
    """An integer from lo to hi (free: to FREE_MAX). Anything else raises ValueError with the reason."""
    hi = FREE_MAX if free else hi
    try:
        value = int(text)
    except ValueError:
        value = None
    if value is None or not lo <= value <= hi:
        raise ValueError(
            T(
                "{name} 要是 {lo} ~ {hi} 之間的整數（目前：「{v}」），未送出。",
                name=name,
                lo=lo,
                hi=hi,
                v=text,
            )
        )
    return value


_MIT_FRAME_RANGE = {"pos": "p_max", "vel": "v_max", "kp": "kp_max", "kd": "kd_max", "tau": "t_max"}


def mit_range(key: str, lo: float, hi: float, limits, free: bool) -> tuple[float, float]:
    """The range a MIT target field takes: the window's own lo..hi; free, what the frame carries at the drive's
    ranges (limits, read by prepare(); the window's own until then). Kp and Kd start at 0."""
    if not free or limits is None:
        return lo, hi
    top = getattr(limits, _MIT_FRAME_RANGE[key])
    return (0.0 if key in ("kp", "kd") else -top), top


def snap_value(value: float, step: float, digits: int, lo: float, hi: float) -> float:
    """Nearest multiple of step inside [lo, hi], rounded to digits so it prints without float noise.
    A multiple that overshoots an end steps back toward zero: a slider never writes a refused value."""
    steps = round(value / step)
    if round(steps * step, digits) > hi:
        steps -= 1
    elif round(steps * step, digits) < lo:
        steps += 1
    return round(steps * step, digits) + 0.0  # + 0.0 turns -0.0 into 0.0


def tau_refusal(tau: float, limits) -> str:
    """Why a feed-forward tau above the drive's own T_MAX (RAM 07-25, read by prepare()) is not sent; "" when
    it fits or the range is not read yet (prepare() reads it before the first FC)."""
    if limits is None or abs(tau) <= limits.t_max:
        return ""
    return T("前饋力矩 {v} Nm 超過驅動器的 T_MAX（07-25）{t} Nm，未送出", v=f"{tau:g}", t=f"{limits.t_max:g}")
