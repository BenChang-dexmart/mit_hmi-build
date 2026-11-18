"""The search covers every link setting a DRIVERLIST file lets a drive be set to. A new drive family with a
setting outside the search fails here, not at a customer's bench."""

import re
from pathlib import Path

from dexmart_hmi import search, theme

DRIVERLIST = Path(__file__).parents[1] / "src" / "dexmart" / "data" / "driverlist"
ROWS = [
    line
    for path in sorted(DRIVERLIST.iterdir())
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
]


def choices(pattern: str) -> set[str]:
    """The values after '=' in every 'n = value' list of the rows whose text has `pattern`."""
    return {v for row in ROWS if re.search(pattern, row) for v in re.findall(r"\d\s*=\s*(\d+K?)\b", row)}


def test_the_driverlist_rows_are_there():
    assert len(list(DRIVERLIST.iterdir())) >= 450


def test_every_can_bitrate_a_drive_offers_is_searched():
    offered = {v for v in choices(r"CAN: 0 = ") if v.endswith("K")}
    assert offered == {"100K", "125K", "250K", "500K", "1000K"}
    assert {int(v[:-1]) * 1000 for v in offered} == set(theme.BITRATES)


def test_every_rs485_baud_rate_a_drive_offers_is_searched():
    offered = {int(v) for v in choices(r"0 = 9600") if not v.endswith("K")}
    assert {9600, 230400} <= offered and offered <= set(theme.BAUDS)


def test_every_id_a_drive_can_take_is_searched():
    """The Max column of the id rows (09-19, or 09-18 on the families that keep the id there)."""
    ids = [row.split(",") for row in ROWS if re.match(r"09-1[89]:.*(RS485|CAN)[/ ]*(CAN )?ID", row)]
    highest = max(int(f[3]) for f in ids if f[3].isdigit() and int(f[3]) < 65535)
    assert 254 <= highest <= max(search.ALL_SLAVES)
    slaves = {*search.FIRST_SLAVES, *search.NEAR_SLAVES, *search.ALL_SLAVES}
    assert set(range(1, highest + 1)) <= slaves
    assert set(range(1, 128)) == set(search.CAN_NODES)  # CANopen allows no node id above 127


def test_every_framing_the_rs485_setting_bits_offer_is_searched():
    for offer in (
        r"Parity\s*:\s*0\s*=\s*None,\s*1\s*=\s*Odd,\s*2\s*=\s*Even",
        r"Stop bits\s*:\s*0\s*=\s*1bit,\s*1\s*=\s*2bits",
        r"Data bits\s*:\s*0\s*=\s*8bits,\s*1\s*=\s*7bits",
    ):
        assert any(re.search(offer, row) for row in ROWS), offer
    for word in ("Parity", "Stop bits", "Data bits"):  # no file offers a choice the patterns above miss
        rows = [row for row in ROWS if re.search(rf"{word}\s*:", row)]
        assert all(
            re.search(rf"{word}\s*:\s*0\s*=\s*\w+,\s*1\s*=\s*\w+(,\s*2\s*=\s*Even)?\s*(;|；|\"|$)", r)
            for r in rows
        )
    every = {(bits, parity, stop) for bits in (8, 7) for parity in "NOE" for stop in (1, 2)}
    assert set(search.ASCII_LINES) == every
    assert set(search.RTU_LINES) == {line for line in every if line[0] == 8}  # RTU needs 8 data bits
