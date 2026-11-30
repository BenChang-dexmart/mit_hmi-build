"""The Source cell of a 'ReadOpTable' diagnosis row (Table03 and its kin), ported from A_HMI V3.02.

Reference: A_HMI Module_D/tmDiagnosis.cpp tmDiagOPTableLookUpCode85 (the rule) and FormManage.cpp
tmUpdate_DiagnosisItem (which puts the result in the Source cell). A row such as
`Diag10,M1: 目標速度,...,Table03,ReadOpTable,Diag07,Diag08,Diag09,Speed` reads: the arguments are the control
mode, the speed setting method, the digital number and the key. The rule walks the tables from the table named
in Source: [control mode][setting method] names the next table, [digital number] picks its row, and the first
column of that row whose cell contains the key is the answer. When that column is 'Digit', the answer is the
key's Digital* list at the digital number, for example '參數 03-05'.

Pure: nothing here reads a drive or a file. The caller passes the raw register values of the Diag rows.
"""

import re
from collections.abc import Sequence

from .driverlist import DiagItem, DiagTable, OpTables

# the ddi2 Codes whose Diagnosis section A_HMI parses (tmOpenDDI2: Code 85 and 91); it handles no other
CODES = ("85", "91")
KEYS = ("Speed", "Duty", "ACC", "DEC", "Torque")
_NOT_AVAILABLE = "NA"
_UNKNOWN = "?"  # A_HMI's own 'no such cell'
_CONTROL_MODE_SPEED, _CONTROL_MODE_DUTY, _CONTROL_MODE_MIT = 0, 1, 6
_MIT_MODE = "MIT_Mode"
_INT_MIN, _INT_MAX = -(2**31), 2**31 - 1  # A_HMI's C++ int: StrToInt and the Add sum
_MAX_DEPTH = 300  # each nested table uses an argument; a longer row would reach Python's recursion limit


class _Unresolved(Exception):
    """A_HMI would read outside a vector, or fail to parse a number: its answer is undefined here."""


def _kind(text: str) -> str:
    """tm_DiagReadItem: 'Diag' (Diag07), 'Add' (Add4Diag20), 'Table' (Table05) or '' for anything else."""
    if text.startswith("Add"):
        return "Add"
    if text.startswith("Diag"):
        return "Diag"
    return "Table" if text.startswith("Table") else ""


def _integer(text: str) -> int:
    if not re.fullmatch(r"[+-]?[0-9]{1,40}", text):  # ASCII only: A_HMI's UTF-16 text has no other digits
        raise _Unresolved(f"not a number: {text!r}")
    number = int(text)
    if not _INT_MIN <= number <= _INT_MAX:  # A_HMI's StrToInt fails on it
        raise _Unresolved(f"not a C int: {text!r}")
    return number


def _raw(raws: Sequence[int | None], diag: str) -> int:
    """The register value of the Diag row named by `diag`'s two digits (A_HMI Items[n - 1].Value)."""
    index = _integer(diag) - 1
    value = raws[index] if 0 <= index < len(raws) else None
    if value is None:
        raise _Unresolved(f"no value for Diag{diag}")
    return value


def _number(argument: str, raws: Sequence[int | None]) -> int:
    """An argument that is a Diag row (its value) or a plain number."""
    return _raw(raws, argument[4:6]) if _kind(argument) == "Diag" else _integer(argument)


def _index(value: int) -> int:
    if value < 0:
        raise _Unresolved("negative index")
    return value


def _digit_row(
    optables: OpTables, table: DiagTable, args: Sequence[str], start: int, raws: Sequence[int | None]
) -> str:
    """The last two arguments: a digital number (a Diag row, Add<n>Diag<m> or a number) and the key."""
    argument, key = args[start], args[start + 1]
    if key not in KEYS:
        raise _Unresolved(f"unknown key {key!r}")
    if _kind(argument) == "Add":
        at = argument.find("Diag", 3)
        if at < 0:
            raise _Unresolved(f"not an Add argument: {argument!r}")
        base = _raw(raws, argument[at + 4 : at + 6])
        row, number = base, _integer(argument[3:at]) + base
        if not _INT_MIN <= number <= _INT_MAX:
            raise _Unresolved("the offset overflows A_HMI's int")
    else:
        row = number = _number(argument, raws)
    if _index(row) >= len(table.cells):
        return _UNKNOWN
    cells = table.cells[row]
    if not cells:
        raise _Unresolved("table row without cells")
    found = None
    for column, cell in zip(table.columns, cells):
        if key in cell:
            found = column
            break
    answer = _UNKNOWN if found is None else found
    if answer == "Digit":
        digital = optables.digital.get(key, ())
        if _index(number) >= len(digital):
            raise _Unresolved(f"{key} has no entry {number}")
        answer = digital[number]
    mode = _number(args[0], raws)
    if (key == "Speed" and mode != _CONTROL_MODE_SPEED) or (key == "Duty" and mode != _CONTROL_MODE_DUTY):
        answer = _NOT_AVAILABLE
    return _NOT_AVAILABLE if found is None else answer


def _lookup(
    optables: OpTables, table_index: int, args: Sequence[str], start: int, raws: Sequence[int | None]
) -> str:
    if start > _MAX_DEPTH:
        raise _Unresolved("tables nest too deep")
    _index(table_index)
    if table_index >= len(optables.tables):
        return _UNKNOWN
    table = optables.tables[table_index]
    left = len(args) - start
    if left < 2:
        return _UNKNOWN
    if left == 2:
        return _digit_row(optables, table, args, start, raws)
    used = start
    answer = _UNKNOWN
    if len(table.rows) <= 1:
        if not table.cells:
            raise _Unresolved("table without rows")
        column = _index(_number(args[used], raws))
        if column < len(table.cells[0]):
            answer = table.cells[0][column]
    else:
        row = _index(_number(args[used], raws))
        used += 1
        column = _index(_number(args[used], raws))
        if row < len(table.cells) and column < len(table.cells[row]):
            answer = table.cells[row][column]
    if _kind(answer) == "Table":
        return _lookup(optables, _integer(answer[5:7]) - 1, args, used + 1, raws)
    return answer


def resolve_op_source(item: DiagItem, raws: Sequence[int | None], optables: OpTables) -> str | None:
    """The text A_HMI shows in the Source cell of a ReadOpTable row, for these register values (`raws[n]` is
    the raw value of the n-th Diag row of the file, None when it has no mapping). The text is a parameter such
    as '參數 03-05', a column name such as 'Analog X', or 'NA'.

    None when the row is no ReadOpTable row, the file's Code is not one A_HMI handles, or the rule has no
    defined answer here: A_HMI's own '?', an empty cell, a value or index outside a table, or an argument that
    is not a number. The caller keeps the file's Source text then."""
    if (
        item.function != "ReadOpTable"
        or _kind(item.source) != "Table"
        or optables.code not in CODES
        or not optables.trusted
    ):
        return None
    raws = [None if i in optables.unreadable else v for i, v in enumerate(raws)]  # A_HMI has no address there
    try:
        answer = _lookup(optables, _integer(item.source[5:7]) - 1, item.arguments, 0, raws)
    except _Unresolved:
        return None
    if answer in (_UNKNOWN, "") and _mit_mode(item, raws, optables):
        # files older than OMS2MD1 V0101 end Table03 at mode 5; ACC and DEC follow V0101's MIT row (Table11).
        # V0101 names a Digit parameter for Torque there; this file names none, so Torque stays NA.
        return _MIT_MODE if item.arguments[-1] in ("ACC", "DEC") else _NOT_AVAILABLE
    return answer if answer not in (_UNKNOWN, "") else None


def _mit_mode(item: DiagItem, raws: Sequence[int | None], optables: OpTables) -> bool:
    """Control mode 6 on a Table03 row of a file whose Table03 has no row for that mode."""
    if item.source != "Table03" or not item.arguments or item.arguments[-1] not in KEYS:
        return False
    if len(optables.tables) > 2 and len(optables.tables[2].cells) > _CONTROL_MODE_MIT:
        return False
    try:
        return _number(item.arguments[0], raws) == _CONTROL_MODE_MIT
    except _Unresolved:
        return False
