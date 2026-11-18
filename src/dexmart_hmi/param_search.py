"""Keyword search over the parameter table. Pure: no Tk, so tests/test_param_search.py runs without a display."""

from collections.abc import Collection, Mapping


def param_matches(entries: Mapping[str, object], text: str, hidden: Collection[str] = ()) -> list[str]:
    """Parameter ids (in id order) whose id, Modbus address, name or description contains `text`, ignoring case.

    `entries` is a catalog: {"01-29": Entry}. The id matches with and without the dash ("01-29", "1-29" and
    "0129" all find 01-29), the address as the table shows it ("011C" and "011Ch" both work). A parameter in
    `hidden` (engineer level at access level 0) matches on id and address only, so a search cannot show what
    the table hides. Blank text matches nothing."""
    needle = text.strip().casefold()
    if not needle:
        return []
    found = []
    for pid, e in sorted(entries.items()):
        fields = [pid, pid.replace("-", ""), f"{e.eep_modbus:04X}h"]
        if pid not in hidden:
            fields += [e.name, e.description]
        if any(needle in f.casefold() for f in fields):
            found.append(pid)
    return found
