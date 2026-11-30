"""The Source cell of ReadOpTable rows (A_HMI tmDiagOPTableLookUpCode85) on the bundled DRIVERLIST files.

The expected texts are derived by hand from the A_HMI code and the file rows named in each case, not from the
function under test. In OMS2MD1 V0101 / OMS1MD1 V0102 (CH) the rows are Diag10 (Speed), Diag11 (Duty),
Diag12 (ACC), Diag13 (DEC) and Diag14 (Torque), all `Table03,ReadOpTable,Diag07,Diag08,Diag09,<key>`: Diag07 is
the control mode, Diag08 the setting method and Diag09 the digital number. Table03 (SpeedSrc) names the table
by [mode][method]; that table's row [digital number] is searched left to right for the first cell that
contains the key; its column title is the answer, and for the column 'Digit' it is the key's Digital* list
entry at the digital number (DigitalSpeed lists '參數 03-01' first, A_HMI reads item n + 1 of the line).
"""

import random
from dataclasses import replace

import pytest

from dexmart import driverlist
from dexmart.driverlist import _ahmi_fields, load_driver_file, scan_files
from dexmart.optable import resolve_op_source


def _raws(f, **values):
    raws = [0] * len(f.diagnosis)
    for key, value in values.items():
        raws[[d.key for d in f.diagnosis].index(key)] = value
    return raws


def _resolve(f, key, mode, method, number):
    row = next(d for d in f.diagnosis if d.key == key)
    assert row.source == "Table03" and row.function == "ReadOpTable"
    return resolve_op_source(row, _raws(f, Diag07=mode, Diag08=method, Diag09=number), f.optables)


@pytest.fixture(scope="module")
def oms2():
    return load_driver_file("OMS2", "MD1", 101)


@pytest.fixture(scope="module")
def oms1():
    return load_driver_file("OMS1", "MD1", 102)


@pytest.mark.parametrize(
    "key, mode, method, number, expected",
    [
        # Table03[0][1] = Table06 (SpeedMode1): row 2 holds '-' in every column but Digit, which lists Speed;
        # DigitalSpeed[2] = '參數 03-03'
        ("Diag10", 0, 1, 2, "參數 03-03"),
        # Table03[1][1] = Table06; Duty is in Digit; mode 1 is Duty so it stays; DigitalDuty[5] = '參數 03-22'
        ("Diag11", 1, 1, 5, "參數 03-22"),
        # Table03[0][0] = Table05: column 'Analog X' holds 'Speed ( Duty )', which contains Speed
        ("Diag10", 0, 0, 3, "Analog X"),
        # Table03[0][2] = Table07: column 'XH' holds 'Speed ( Duty )'
        ("Diag10", 0, 2, 0, "XH"),
        # the Speed answer is NA unless the control mode is 0, the Duty answer unless it is 1
        ("Diag10", 1, 1, 2, "NA"),
        ("Diag11", 0, 1, 5, "NA"),
        # Table03[2][0] = Table04 (MultiDrive): ACC is only in Digit; DigitalACC[0] = '參數 04-01'
        ("Diag12", 2, 0, 0, "參數 04-01"),
        # same table: DigitalDEC[7] = '參數 04-28'
        ("Diag13", 2, 0, 7, "參數 04-28"),
        # Table03[0][5] = Table05: Torque is only in Digit; DigitalTorque[4] = '參數 03-25'
        ("Diag14", 0, 5, 4, "參數 03-25"),
        # Table03[6][*] = Table11 (MITMode): column MIT_Mode holds 'Speed, Duty, ACC, DEC', before Digit
        ("Diag12", 6, 3, 1, "MIT_Mode"),
        ("Diag10", 6, 3, 1, "NA"),
        # ... but Torque is not in it: Digit, DigitalTorque[7] = '參數 03-28'
        ("Diag14", 6, 3, 7, "參數 03-28"),
    ],
)
def test_oms2_table03_rows_resolve_as_a_hmi_does(oms2, key, mode, method, number, expected):
    assert _resolve(oms2, key, mode, method, number) == expected


@pytest.mark.parametrize(
    "key, expected",
    [
        ("Diag10", "NA"),
        ("Diag11", "NA"),
        ("Diag12", "MIT_Mode"),
        ("Diag13", "MIT_Mode"),
        ("Diag14", "NA"),
    ],
)
def test_mit_mode_past_the_files_table03_rows_shows_na_or_mit_mode(key, expected):
    v0100 = load_driver_file("OMS2", "MD1", 100)
    assert _resolve(v0100, key, 6, 0, 0) == expected


def test_mit_mode_in_a_file_with_a_mit_row_keeps_the_rule_undefined_past_its_table(oms2):
    # OMS2MD1 V0101 has Table03[6] = Table11; a setting method past its columns has no answer
    assert _resolve(oms2, "Diag14", 6, 9, 0) is None


def test_a_table03_row_without_arguments_has_no_answer(oms2):
    row = replace(next(d for d in oms2.diagnosis if d.key == "Diag10"), arguments=())
    assert resolve_op_source(row, _raws(oms2, Diag07=6), oms2.optables) is None


def test_oms1_cia402_modes_name_the_cia402_column(oms1):
    # Table03[4][*] = Table10 (OMS1 file): column 'Cia402' holds 'Speed, Duty, ACC, DEC, Torque' before Digit
    assert _resolve(oms1, "Diag12", 4, 0, 3) == "Cia402"
    assert _resolve(oms1, "Diag10", 4, 0, 3) == "NA"  # mode 4 is not Speed
    assert _resolve(oms1, "Diag13", 0, 1, 6) == "參數 04-27"  # Table06: DigitalDEC[6]


def test_add_argument_offsets_the_digital_list_but_not_the_table_row():
    """I04VDU1 V0102 M2 rows read `Diag18,Diag19,Add4Diag20,<key>`: Diag18 mode, Diag19 method, Diag20 the
    digital number n. A_HMI picks the table row n and the Digital* entry 4 + n (M2 uses the second half of the
    lists: DigitalSpeed[6] = '參數 03-19', DigitalACC[7] = '參數 04-20'). Table03[0][1] = Table06."""
    f = load_driver_file("I04", "VDU1", 102)
    by_key = {d.key: d for d in f.diagnosis}
    raws = _raws(f, Diag18=0, Diag19=1, Diag20=2)
    assert resolve_op_source(by_key["Diag21"], raws, f.optables) == "參數 03-19"
    raws = _raws(f, Diag18=0, Diag19=1, Diag20=3)
    assert resolve_op_source(by_key["Diag23"], raws, f.optables) == "參數 04-20"
    raws = _raws(f, Diag18=0, Diag19=1, Diag20=4)  # 4 + 4 is past the 8 entries
    assert resolve_op_source(by_key["Diag21"], raws, f.optables) is None


@pytest.mark.parametrize(
    "mode, method, number, why",
    [
        (0, 7, 0, "the method column does not exist (Table03 has columns 0..6): A_HMI answers '?'"),
        (7, 0, 0, "the mode row does not exist"),
        (0, 1, 8, "the digital number row does not exist in Table06"),
        (None, 1, 2, "the register has no value"),
        (0, None, 2, "the register has no value"),
        (0, 1, None, "the register has no value"),
    ],
)
def test_undefined_answers_stay_none(oms2, mode, method, number, why):
    row = next(d for d in oms2.diagnosis if d.key == "Diag10")
    raws = _raws(oms2, Diag07=mode, Diag08=method, Diag09=number)
    assert resolve_op_source(row, raws, oms2.optables) is None, why


def test_only_read_op_table_rows_of_a_code_a_hmi_parses_resolve(oms2):
    plain = next(d for d in oms2.diagnosis if d.key == "Diag03")
    raws = _raws(oms2, Diag07=0, Diag08=1, Diag09=2)
    assert resolve_op_source(plain, raws, oms2.optables) is None
    row = next(d for d in oms2.diagnosis if d.key == "Diag10")
    assert resolve_op_source(row, raws, oms2.optables) == "參數 03-03"
    for code in ("83", "84", "86", ""):  # A_HMI reads the Diagnosis section only of Code 85 and 91
        assert resolve_op_source(row, raws, replace(oms2.optables, code=code)) is None
    assert resolve_op_source(row, raws, replace(oms2.optables, code="91")) == "參數 03-03"


def test_a_missing_digital_list_or_table_is_none_not_an_error(oms2):
    row = next(d for d in oms2.diagnosis if d.key == "Diag10")
    raws = _raws(oms2, Diag07=0, Diag08=1, Diag09=2)
    assert resolve_op_source(row, raws, replace(oms2.optables, digital={})) is None
    assert resolve_op_source(row, raws, replace(oms2.optables, tables=oms2.optables.tables[:5])) is None
    assert resolve_op_source(row, [], oms2.optables) is None


def test_english_files_name_the_same_parameters(oms2):
    driverlist.set_language("EN")
    english = load_driver_file("OMS2", "MD1", 101)
    row = next(d for d in english.diagnosis if d.key == "Diag10")
    assert resolve_op_source(row, _raws(english, Diag07=0, Diag08=1, Diag09=2), english.optables) == (
        "Parameter 03-03"
    )
    assert english.optables.tables == oms2.optables.tables  # the tables decide the cell: from the CH file


def test_ddi2_tables_and_digital_lists_are_kept(oms2):
    o = oms2.optables
    assert o.code == "85"
    assert [t.name for t in o.tables][:4] == ["OPTypeM0", "OPTypeM1", "SpeedSrc", "MultiDrive"]
    speed_src = o.tables[2]
    assert speed_src.columns == tuple("0123456") and speed_src.rows == tuple("0123456")
    assert speed_src.cells[0] == ("Table05", "Table06", "Table07", "Table07", "Table08", "Table05", "Table07")
    assert o.tables[3].columns == ("Analog X", "XH", "Multi-Drive CMD", "Cia402", "Digit")
    assert o.digital["Speed"][:2] == ("參數 03-01", "參數 03-02") and len(o.digital["Speed"]) == 8
    row = next(d for d in oms2.diagnosis if d.key == "Diag10")
    assert (row.function, row.arguments) == ("ReadOpTable", ("Diag07", "Diag08", "Diag09", "Speed"))


@pytest.mark.parametrize(
    "line, expected",
    [
        ("a,b,", ["a", "b,"]),  # a lone final comma stays in the text
        ("a,b,,", ["a", "b", ""]),  # one empty field after the last comma is dropped
        ("a,,,", ["a", "", ""]),
        ("a,b", ["a", "b"]),
        ("", []),
        ('a,"b,c",d', ["a", "b,c", "d"]),
        ('a,"Speed",', ["a", "Speed"]),  # a quoted last field followed by a comma: no empty field after it
        ('a,"b""c",d', ["a", 'b"c', "d"]),
        ('x,y"z,w', ["x"]),  # a quote inside a plain field: the reader gives up and keeps what it had
        ('x,"y"z,w', ["x"]),  # text after a closing quote: same
    ],
)
def test_ahmi_csv_reader(line, expected):
    assert _ahmi_fields(line) == expected


def _oms2_text():
    found = scan_files().files[("OMS2", "MD1", 101)]
    return found.ddi2.read_text(encoding="utf-8-sig")


def _resolve_in(text, key="Diag10", **values):
    parsed = driverlist.parse_ddi2(text)
    row = next(d for d in parsed["diagnosis"] if d.key == key)
    raws = [0] * len(parsed["diagnosis"])
    for k, v in values.items():
        raws[[d.key for d in parsed["diagnosis"]].index(k)] = v
    return resolve_op_source(row, raws, parsed["optables"])


_SPEED_ROW = "DigitalSpeed,參數 03-01,參數 03-02,"


def test_a_broken_quote_in_a_digital_list_leaves_no_entry_to_guess():
    """A_HMI's reader gives up at the quote and keeps only the cells before it: entry 1 does not exist there."""
    text = _oms2_text()
    assert _SPEED_ROW in text
    values = {"Diag07": 0, "Diag08": 1, "Diag09": 1}
    assert _resolve_in(text, **values) == "參數 03-02"
    assert _resolve_in(text.replace(_SPEED_ROW, 'DigitalSpeed,參數 03-01",參數 03-02,'), **values) is None


def test_a_quoted_key_with_a_final_comma_is_the_key():
    text = _oms2_text()
    row = "Diag10,M1: 目標速度,OP Data,Signed,4603h,單位: RPM,Table03,ReadOpTable,Diag07,Diag08,Diag09,Speed"
    assert row in text
    values = {"Diag07": 0, "Diag08": 1, "Diag09": 2}
    assert _resolve_in(text.replace(row, row.replace(",Speed", ',"Speed",') + ","), **values) == "參數 03-03"


def test_a_second_digital_list_line_is_appended_not_substituted():
    text = _oms2_text()
    more = text.replace(_SPEED_ROW, "DigitalSpeed,參數 03-05,,\n" + _SPEED_ROW, 1)
    assert _resolve_in(more, Diag07=0, Diag08=1, Diag09=0) == "參數 03-05"  # the extra line comes first
    assert _resolve_in(more, Diag07=0, Diag08=1, Diag09=1) == "參數 03-01"


def test_a_quoted_newline_in_a_diag_description_keeps_every_row_and_the_other_rules():
    """A CSV reader of the whole file reads the row whole; A_HMI's line reader loses its rule columns, so that
    row keeps the file's Source. The other rows still resolve."""
    text = _oms2_text()
    row = "Diag10,M1: 目標速度,OP Data,Signed,4603h,單位: RPM,Table03,"
    assert row in text
    broken = text.replace(row, row.replace("單位: RPM", '"單位:\nRPM"'))
    keys = [d.key for d in driverlist.parse_ddi2(text)["diagnosis"]]
    parsed = driverlist.parse_ddi2(broken)
    assert [d.key for d in parsed["diagnosis"]] == keys
    assert next(d for d in parsed["diagnosis"] if d.key == "Diag10").description == "單位:\nRPM"
    assert _resolve_in(broken, Diag07=0, Diag08=1, Diag09=2) is None
    assert _resolve_in(broken, "Diag12", Diag07=2, Diag08=0, Diag09=0) == "參數 04-01"


def test_a_diag_row_whose_address_a_hmi_cannot_read_makes_the_positions_untrusted():
    """A_HMI's line reader stops at the quote: Diag09 gets no address there, so its value is undefined."""
    text = _oms2_text()
    row = "Diag09,M1: Digital Num.,"
    assert row in text
    broken = text.replace(row, 'Diag09,"M1:\nDigital Num.",')
    assert "Diag09" in [d.key for d in driverlist.parse_ddi2(broken)["diagnosis"]]
    assert _resolve_in(broken, Diag07=0, Diag08=1, Diag09=2) is None


def test_the_code_is_read_from_the_second_line_as_a_hmi_does():
    text = _oms2_text()
    assert text.startswith("Profile,DDI2,") and "\nCode,85," in text and "\nModel,OMS2," in text
    swapped = text.replace("\nCode,85,", "\n\x00", 1).replace("\nModel,OMS2,", "\nCode,85,", 1)
    swapped = swapped.replace("\n\x00", "\nModel,OMS2,", 1)
    assert _resolve_in(swapped, Diag07=0, Diag08=1, Diag09=2) is None


def test_an_add_offset_past_the_c_int_range_gives_none(oms2):
    row = next(d for d in oms2.diagnosis if d.key == "Diag10")
    raws = _raws(oms2, Diag07=0, Diag08=0, Diag09=2)
    assert resolve_op_source(row, raws, oms2.optables) == "Analog X"
    wide = replace(row, arguments=(*row.arguments[:2], "Add2147483647Diag09", row.arguments[3]))
    assert resolve_op_source(wide, raws, oms2.optables) is None
    assert (
        resolve_op_source(
            replace(wide, arguments=(*row.arguments[:2], "Add4Diag09", "Speed")), raws, oms2.optables
        )
        == "Analog X"
    )


def test_an_add_offset_that_is_not_a_c_int_gives_none_even_when_the_sum_is(oms2):
    # Diag09 = 1 and Table05 row 1 names Speed in 'Analog X'; A_HMI's StrToInt fails on -2147483649 itself
    row = next(d for d in oms2.diagnosis if d.key == "Diag10")
    raws = _raws(oms2, Diag07=0, Diag08=0, Diag09=1)
    add = replace(row, arguments=(*row.arguments[:2], "Add-2147483648Diag09", "Speed"))
    assert resolve_op_source(add, raws, oms2.optables) == "Analog X"
    past = replace(row, arguments=(*row.arguments[:2], "Add-2147483649Diag09", "Speed"))
    assert resolve_op_source(past, raws, oms2.optables) is None


def test_a_table_that_runs_into_data_end_makes_the_positions_untrusted():
    text = _oms2_text()
    end = "TableEnd,,,,,,,,,,,,,,,,,,,\nDataEnd,"
    assert text.replace("\r\n", "\n").count(end) == 1
    unclosed = text.replace("\r\n", "\n").replace(end, "DataEnd,")
    assert driverlist.parse_ddi2(unclosed)["optables"].trusted is False
    assert _resolve_in(unclosed, "Diag12", Diag07=6, Diag08=3, Diag09=1) is None


@pytest.mark.parametrize("address", ["00101h", "2h"])
def test_a_diag_address_a_hmi_reads_otherwise_gives_no_value(address):
    """A_HMI reads the first four characters as hex: '00101h' is 0010h there, '2h' reads past the text."""
    text = _oms2_text()
    row = next(line for line in text.splitlines() if line.startswith("Diag09,"))
    assert ",4602h," in row
    broken = text.replace(row, row.replace(",4602h,", f",{address},"))
    assert _resolve_in(broken, Diag07=0, Diag08=1, Diag09=2) is None
    assert _resolve_in(text, Diag07=0, Diag08=1, Diag09=2) == "參數 03-03"


def test_a_non_ascii_digit_in_a_diag_argument_gives_none(oms2):
    row = next(d for d in oms2.diagnosis if d.key == "Diag10")
    raws = _raws(oms2, Diag07=0, Diag08=1, Diag09=2)
    odd = replace(row, arguments=(*row.arguments[:2], "Diag0\U0001d7d7", row.arguments[3]))  # MATHEMATICAL 9
    assert resolve_op_source(odd, raws, oms2.optables) is None


def test_a_diag_row_we_do_not_keep_makes_the_positions_untrusted():
    text = _oms2_text().replace("\nDiag01,", "\nDiagAux,", 1)
    assert driverlist.parse_ddi2(text)["optables"].trusted is False
    assert _resolve_in(text, Diag07=0, Diag08=1, Diag09=2) is None


def test_malformed_arguments_and_looping_tables_give_none_not_an_error(oms2):
    row = next(d for d in oms2.diagnosis if d.key == "Diag10")
    raws = _raws(oms2, Diag07=0, Diag08=1, Diag09=2)
    assert (
        resolve_op_source(replace(row, arguments=("9" * 4301, "1", "2", "Speed")), raws, oms2.optables)
        is None
    )
    loop = driverlist.DiagTable("loop", ("0",), ("0",), (("Table01",),))
    tables = replace(oms2.optables, tables=(loop,))
    deep = replace(row, source="Table01", arguments=("0",) * 1100)
    assert resolve_op_source(deep, raws, tables) is None


def test_the_diagnosis_page_opens_only_a_whole_parameter_id():
    from types import SimpleNamespace

    from dexmart_hmi.pages import DiagnosisPage

    page = SimpleNamespace(
        motor=SimpleNamespace(
            catalog={"03-05": object()},
            driver=SimpleNamespace(params={"03-05": SimpleNamespace(reserved=False)}),
        )
    )

    def reading(text):
        return SimpleNamespace(shown_source=text, resolved=text)

    assert DiagnosisPage._param_id(page, reading("參數 03-05")) == "03-05"
    assert DiagnosisPage._param_id(page, reading("參數 103-05")) is None
    assert DiagnosisPage._param_id(page, reading("Input 03-05-1")) is None
    assert DiagnosisPage._param_id(page, reading("參數 03-06")) is None


@pytest.mark.parametrize(
    "key", [("F02", "MDB", 203), ("F02", "MDB", 300), ("F02", "MDB", 400), ("C05", "IDA1", 300)]
)
def test_files_whose_rows_end_in_one_comma_keep_the_hint(key):
    """In these files every ReadOpTable row ends `...,Speed,`: A_HMI reads the key as 'Speed,' and shows
    'Digit' or 'NA'. The file stays unresolved (the hint) instead of showing what was probably not meant."""
    f = load_driver_file(*key)
    rows = [d for d in f.diagnosis if d.function == "ReadOpTable"]
    assert rows and all(d.arguments[-1].endswith(",") for d in rows)
    rnd = random.Random(2)
    for d in rows:
        for _ in range(20):
            raws = [rnd.randint(0, 7) for _ in f.diagnosis]
            assert resolve_op_source(d, raws, f.optables) is None


def test_the_rule_never_raises_on_any_bundled_file():
    """Every bundled .ddi2, every ReadOpTable row, register values from nothing to out of range."""
    rnd = random.Random(1)
    checked = answers = parameters = 0
    for key, found in scan_files().files.items():
        if found.ddi2 is None:
            continue
        f = load_driver_file(*key)
        # an answer is one of the file's own words, or NA / MIT_Mode for control mode 6 (user 2026-11-30)
        known = {"NA", "MIT_Mode"}
        for t in f.optables.tables:
            known.update(t.columns)
            known.update(c for row in t.cells for c in row)
        for entries in f.optables.digital.values():
            known.update(entries)
        for d in f.diagnosis:
            if d.function != "ReadOpTable":
                continue
            for _ in range(20):
                raws = [rnd.choice([0, 1, 2, 3, 4, 5, 6, 7, 8, 99, 65535, None]) for _ in f.diagnosis]
                got = resolve_op_source(d, raws, f.optables)
                assert got is None or got in known
                checked += 1
                answers += got is not None
                parameters += got is not None and driverlist._PARAM_ID.search(got) is not None
    assert checked > 5000 and answers > 500  # the rule answers on the real files, not only refuses
    assert parameters > 200


def test_a_quoted_section_name_and_a_short_code_line_are_read_as_a_reader_would():
    text = _oms2_text()
    values = {"Diag07": 0, "Diag08": 1, "Diag09": 2}
    assert (
        _resolve_in(text.replace("DataType,Diagnosis", 'DataType,"Diagnosis"', 1), **values) == "參數 03-03"
    )
    assert _resolve_in(text.replace("Code,85" + "," * 18, "Code,85,", 1), **values) is None


def test_a_long_number_is_fine_and_an_id_must_be_whole(oms2):
    row = next(d for d in oms2.diagnosis if d.key == "Diag10")
    raws = _raws(oms2, Diag07=0, Diag08=1, Diag09=2)
    padded = replace(row, arguments=("0000000000", "1", "2", "Speed"))
    assert resolve_op_source(padded, raws, oms2.optables) == "參數 03-03"
    assert driverlist._PARAM_ID.findall("Parameter 03-05A Input 03-05-1 參數 103-05 參數 03-06") == ["03-06"]


def test_the_page_does_not_open_a_letter_glued_id():
    from types import SimpleNamespace

    from dexmart_hmi.pages import DiagnosisPage

    page = SimpleNamespace(
        motor=SimpleNamespace(
            catalog={"03-05": object()},
            driver=SimpleNamespace(params={"03-05": SimpleNamespace(reserved=False)}),
        )
    )
    for text in ("參數 03-05A", "Input CH03-05A"):
        assert DiagnosisPage._param_id(page, SimpleNamespace(shown_source=text, resolved=text)) is None


def test_a_translation_keeps_the_table_a_row_names(oms2):
    row = next(d for d in oms2.diagnosis if d.key == "Diag10")
    other = replace(row, source="Table01", name="translated")
    got = driverlist._texts_from([row], [other])[0]
    assert got.source == "Table03" and got.name == "translated"
