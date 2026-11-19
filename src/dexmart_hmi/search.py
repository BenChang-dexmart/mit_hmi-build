"""Find the link settings of a drive nobody knows them for. Every interface and channel is tried at every
setting a drive can be set to: CAN bitrate and node id, UART baud rate, protocol, framing and slave id. The
likely settings come first (stages); a later stage runs only when the earlier ones found nothing. Pure: the
probe that talks to a drive is passed in, so nothing here opens an adapter or needs Tk."""

from collections.abc import Callable
from dataclasses import dataclass

from dexmart.transport.modbus_serial import probe_seconds

from . import detect, log, theme
from .i18n import T
from .worker import brief

UART_BACKENDS = ("uart", "mock-uart")
MOCK_BACKENDS = ("mock", "mock-uart")
CAN, RTU, ASCII = "can", "rtu", "ascii"

CAN_NODES = range(1, 128)  # CANopen node ids; 09-19 stops at 32 on most families
FIRST_SLAVES = (255, 17, 1)  # the HMI's RS-485 and RS-232 ids (A_HMI), then the default of 09-19
NEAR_SLAVES = range(1, 33)  # 09-19 on most families
ALL_SLAVES = range(1, 256)  # 09-19 goes to 254 or 255 on two families
LINE_8N1 = (8, "N", 1)
RTU_LINES = tuple((8, p, s) for s in (1, 2) for p in "NEO")  # 09-18 bits 1-3; RTU has 8 data bits
ASCII_LINES = tuple((b, p, s) for b in (8, 7) for s in (1, 2) for p in "NEO")  # 09-18 bit 4: 7 data bits
SLAVES_PER_ATTEMPT = 16  # 停止 is asked between attempts: about a second apart
DEEP_STAGE = 5  # slave ids above NEAR_SLAVES at every setting: tens of minutes, only when asked for


@dataclass(frozen=True)
class Attempt:
    backend: str
    channel: str  # what the transport takes: "can0", "0", "/dev/ttyUSB0"
    label: str
    rate: int  # bit/s on CAN, baud on UART
    protocol: str
    bytesize: int = 8
    parity: str = "N"
    stopbits: int = 1
    slaves: tuple[int, ...] = ()
    stage: int = 1

    @property
    def uart(self) -> bool:
        return self.protocol != CAN

    @property
    def line(self) -> str:
        return f"{self.bytesize}{self.parity}{self.stopbits}"


@dataclass(frozen=True)
class Found:
    attempt: Attempt
    ids: tuple[int, ...]  # CAN: the nodes that answered; UART: the drive's 09-19 (none for a candidate)
    slave: int = 0
    candidate: bool = False  # UART: a Modbus exception or a value that is no node id: any Modbus device can


@dataclass(frozen=True)
class Outcome:
    """What one channel came to: a drive answered (found), or the reason none did (note). key is the
    (backend, channel) searched; opened: at least one attempt on it ran without an error."""

    label: str
    found: Found | None
    note: str = ""
    key: tuple[str, str] = ("", "")
    opened: bool = False


def opened_channels(outcomes) -> frozenset[tuple[str, str]]:
    return frozenset(o.key for o in outcomes if o.opened)


@dataclass(frozen=True)
class Plan:
    attempts: tuple[Attempt, ...]
    skipped: tuple[Outcome, ...]  # channels that cannot be tried (an interface that is down)


def rate_text(a: Attempt) -> str:
    if not a.uart:
        if not a.rate:
            return "？"
        return "1M" if a.rate == 1_000_000 else f"{a.rate // 1000}K"
    return f"{'RTU' if a.protocol == RTU else 'ASCII'} {a.rate}"


def _ranges(ids) -> str:
    """1, 2, 3, 17, 255 -> '1-3, 17, 255'."""
    ids, parts = sorted(set(ids)), []
    for n in ids:
        if parts and parts[-1][1] == n - 1:
            parts[-1][1] = n
        else:
            parts.append([n, n])
    return ", ".join(str(lo) if lo == hi else f"{lo}-{hi}" for lo, hi in parts)


def progress_text(a: Attempt) -> str:
    if not a.uart:
        return T("搜尋中：{c}　{r}", c=a.channel, r=rate_text(a))
    return T(
        "搜尋中：{c}　{r} {line}　站號 {ids}", c=a.channel, r=rate_text(a), line=a.line, ids=_ranges(a.slaves)
    )


def _unique(items):
    return list(dict.fromkeys(items))


def _can_rates(saved: dict) -> list[int]:
    first = [saved["bitrate"]] if saved.get("bitrate") in theme.BITRATES else []
    return _unique(first + list(theme.BITRATES))


def _uart_settings(saved: dict) -> tuple[list[tuple], list[tuple]]:
    """(the 8N1 settings, every other one), each (protocol, baud, data bits, parity, stop bits). The saved
    setting leads the first list, whatever its framing."""
    bauds = sorted(theme.BAUDS, reverse=True)
    plain = [(p, b, *LINE_8N1) for p in (RTU, ASCII) for b in bauds]
    other = [
        (p, b, *line)
        for line in ASCII_LINES  # in this order RTU and ASCII take turns at each framing
        for p, lines in ((RTU, RTU_LINES), (ASCII, ASCII_LINES))
        if line in lines and line != LINE_8N1
        for b in bauds
    ]
    was = tuple(saved.get(k) for k in ("protocol", "baud", "bytesize", "parity", "stopbits"))
    if was in plain or was in other:
        plain = _unique([was, *plain])
        other = [x for x in other if x != was]
    return plain, other


def _chunks(ids: list[int]) -> list[tuple[int, ...]]:
    return [tuple(ids[i : i + SLAVES_PER_ATTEMPT]) for i in range(0, len(ids), SLAVES_PER_ATTEMPT)]


def _uart_attempts(backend: str, c, saved: dict, deep: bool) -> list[Attempt]:
    was = saved.get("slave")
    first = _unique(([was] if isinstance(was, int) and was in ALL_SLAVES else []) + list(FIRST_SLAVES))
    near = [n for n in NEAR_SLAVES if n not in first]
    far = [n for n in ALL_SLAVES if n not in first and n not in NEAR_SLAVES]
    plain, other = _uart_settings(saved)
    stages = (
        [(DEEP_STAGE, plain + other, far)]
        if deep
        else [(1, plain, first), (2, plain, near), (3, other, first), (4, other, near)]
    )
    return [
        Attempt(backend, c.channel, c.label, baud, p, bits, parity, stop, ids, stage)
        for stage, settings, slaves in stages
        for p, baud, bits, parity, stop in settings
        for ids in _chunks(slaves)
    ]


def plan(
    backends,
    saved: dict,
    channels: Callable = detect.channels,
    bitrate_of: Callable = detect.can_bitrate,
    deep: bool = False,
    only: frozenset[tuple[str, str]] | None = None,
) -> Plan:
    """Every attempt, in stages. `saved` (backend, channel as the transport takes it, bitrate, baud, protocol,
    framing, slave; any may be missing) goes first: its channel first, then its settings. only: the
    (backend, channel) pairs to plan, all when None.

    CAN is one stage: every bitrate (gs_usb), nodes 1-127 each. A SocketCAN interface is tried once at the
    bitrate the system set (the app cannot change it); one that is down is skipped with the commands that
    bring it up. UART: stage 1 the HMI's own slave ids and 09-19's default at 8N1, every baud rate, RTU and
    ASCII; stage 2 slave ids 1-32 at 8N1; stages 3 and 4 the same ids at every other framing. deep=True plans
    only what is left: slave ids 33-254 at every setting."""
    groups = [(b, c) for b in backends for c in channels(b) if only is None or (b, c.channel) in only]
    groups.sort(key=lambda g: (g[0], g[1].channel) != (saved.get("backend"), saved.get("channel")))
    attempts: list[Attempt] = []
    skipped: list[Outcome] = []
    for backend, c in groups:
        if backend in UART_BACKENDS:
            attempts += _uart_attempts(backend, c, saved, deep)
        elif deep:
            continue
        elif backend == "socketcan":
            if c.up:  # rate 0: the system's bitrate could not be read (the probe does not need it)
                attempts.append(Attempt(backend, c.channel, c.label, bitrate_of(c.channel) or 0, CAN))
            else:
                rate = bitrate_of(c.channel) or saved.get("bitrate") or theme.BITRATES[0]
                note = (
                    T("{c} 未啟用，請在終端機執行：", c=c.channel) + "\n" + detect.down_hint(c.channel, rate)
                )
                skipped.append(Outcome(c.label, None, note))
        else:
            attempts += [Attempt(backend, c.channel, c.label, r, CAN) for r in _can_rates(saved)]
    attempts.sort(key=lambda a: a.stage)
    return Plan(tuple(attempts), tuple(skipped))


def seconds(attempts) -> float:
    """About how long the attempts take when nothing answers (UART: one wait per slave id)."""
    return sum(
        len(a.slaves) * probe_seconds(a.rate, a.protocol == ASCII) if a.uart else 0.5 for a in attempts
    )


def not_found_note(tried: list[Attempt]) -> str:
    first = tried[0]
    if first.backend == "socketcan":
        rates = [r for r in theme.BITRATES if r != first.rate]
        commands = "\n".join(detect.down_hint(first.channel, r) for r in rates)
        return (
            T(
                "{c} 的位元率由系統設定（{r}），無法由本程式更改。要試其他速率，請先停用介面再在終端機執行：",
                c=first.channel,
                r=rate_text(first),
            )
            + f"\nsudo ip link set {first.channel} down\n{commands}"
        )
    if not first.uart:
        return T("已試：{rates}", rates=", ".join(rate_text(a) for a in tried))
    lines = _unique(a.line for a in tried)
    return T(
        "已試：{protocols}，鮑率 {rates}，格式 {lines}，站號 {ids}",
        protocols="／".join(p.upper() for p in _unique(a.protocol for a in tried)),
        rates=", ".join(map(str, sorted({a.rate for a in tried}, reverse=True))),
        lines=lines[0] if len(lines) == 1 else T("{first} 等 {n} 種", first=lines[0], n=len(lines)),
        ids=_ranges(n for a in tried for n in a.slaves),
    )


def run(
    plan: Plan,
    probe: Callable[[Attempt], "Found | list[int] | None"],
    cancelled: Callable[[], bool],
    progress: Callable[[Attempt], None],
) -> list[Outcome]:
    """Try the plan stage by stage. A channel ends at its first find; the stage is finished for the other
    channels, and no later stage runs once any channel has found a drive. The probe returns a Found, or the
    ids that answered (a CAN probe), or nothing. An error ends only that attempt: a gs_usb send at a wrong
    bitrate may raise (no ACK) where the right rate answers. A channel where nothing answered reports what
    was tried, or its last error when every attempt failed; such a channel is left out of the later stages.
    `cancelled` is asked before each attempt; after it only the finds made so far are returned, or the
    candidates when no drive was found. Stage 1 attempts, finds and errors are logged.

    A candidate (a Found with candidate=True) ends nothing: the channel and the stages go on. If a drive
    answers anywhere, the candidates are dropped; if none does, each channel reports its first candidate, with
    the note of what was tried, when the plan has run through."""
    labels: dict[tuple[str, str], str] = {}
    found: dict[tuple[str, str], Found] = {}
    candidates: dict[tuple[str, str], Found] = {}
    tried: dict[tuple[str, str], list[Attempt]] = {}
    errors: dict[tuple[str, str], str] = {}
    dead: set[tuple[str, str]] = set()

    def finds() -> list[Outcome]:
        return list(plan.skipped) + [
            Outcome(labels[k], f, "", k, True) for k, f in (found or candidates).items()
        ]

    for stage in sorted({a.stage for a in plan.attempts}):
        for a in plan.attempts:
            key = (a.backend, a.channel)
            labels.setdefault(key, a.label)
            if a.stage != stage or key in found or key in dead:
                continue
            if cancelled():
                return finds()
            progress(a)
            fields = {"backend": a.backend, "channel": a.channel, "rate": a.rate, "protocol": a.protocol}
            if a.uart:
                fields.update(line=a.line, slaves=_ranges(a.slaves), stage=a.stage)
            try:
                hit = probe(a)
            except Exception as exc:
                log.info("search", **fields, error=f"{type(exc).__name__}: {exc}")
                errors[key] = brief(exc)
                continue
            if hit and not isinstance(hit, Found):
                hit = Found(a, tuple(hit))
            if hit or stage == 1:
                log.info(
                    "search",
                    **fields,
                    ids=list(hit.ids) if hit else [],
                    slave=hit.slave if hit else 0,
                    candidate=bool(hit and hit.candidate),
                )
            tried.setdefault(key, []).append(a)
            if hit and hit.candidate:
                candidates.setdefault(key, hit)
            elif hit:
                found[key] = hit
        if found:
            return finds()
        dead = {k for k in errors if k not in tried}
    return list(plan.skipped) + [
        Outcome(
            label,
            candidates.get(k),
            not_found_note(tried[k]) if k in tried else errors.get(k, ""),
            k,
            k in tried,
        )
        for k, label in labels.items()
    ]


def form_values(found: Found) -> dict[str, str]:
    """The ConnectDialog fields a find sets (all strings, as the dialog's variables hold them)."""
    a = found.attempt
    values = {"backend": a.backend, "channel": a.label}
    if a.uart:
        return {
            **values,
            "baud": str(a.rate),
            "protocol": a.protocol,
            "bytesize": str(a.bytesize),
            "parity": a.parity,
            "stopbits": str(a.stopbits),
            "slave": str(found.slave),
        }
    bitrate = {"bitrate": str(a.rate)} if a.rate else {}  # unknown SocketCAN rate: the form keeps its own
    return {**values, **bitrate, "nodes": ",".join(map(str, found.ids))}


def _port_name(a: Attempt) -> str:
    """A /dev/serial/by-id label ends with the device it links to, in brackets."""
    bracket = a.label.partition("(")[2].split()
    name = bracket[0] if bracket and bracket[0].startswith("/dev/") else a.channel
    return name.rsplit("/", 1)[-1]


def found_line(found: Found) -> str:
    a = found.attempt
    ids = ", ".join(map(str, found.ids))
    if not a.uart:
        return f"{a.label}　{rate_text(a)}　Node {ids}"
    parts = [
        _port_name(a),
        "RTU" if a.protocol == RTU else "ASCII",
        T("鮑率 {n}", n=a.rate),
        a.line,
        T("站號 {n}", n=found.slave),
    ]
    return "　".join(parts + ([f"ID {ids}"] if ids else []))
