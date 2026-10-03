import math

import pytest

from dexmart import mit
from dexmart.errors import ConfigError

DEFAULT = mit.MitLimits()


@pytest.mark.parametrize(
    "args, expected",
    [
        ((0, 5, 0, 1, 0), "7F FF 89 D0 00 33 37 FF"),  # MIT v7 §2.4 example 1
        ((0, 0, 0, 0, 2), "7F FF 7F F0 00 00 08 E3"),  # example 3
        # Example 2: packed from the doc's own uints (A026, 7FF, 333, 666, 7FF). The doc's printed
        # Data line "92 25 80 03 33 66 68 00" contradicts those uints and is treated as a doc error.
        ((3.14, 0, 100, 2, 0), "A0 26 7F F3 33 66 67 FF"),
    ],
)
def test_encode_matches_doc_examples(args, expected):
    assert mit.encode_command(*args, DEFAULT) == bytes.fromhex(expected)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf, 12.6, -12.6])
def test_encode_rejects_bad_pos(bad):
    with pytest.raises(ConfigError, match="pos"):
        mit.encode_command(bad, 0, 0, 0, 0, DEFAULT)


def test_encode_rejects_negative_gain():
    with pytest.raises(ConfigError, match="kp"):
        mit.encode_command(0, 0, -1, 0, 0, DEFAULT)


def test_range_edges_give_all_ones_and_all_zeros():
    assert mit.encode_command(12.5, 65, 500, 5, 18, DEFAULT) == bytes.fromhex("FF" * 8)
    assert mit.encode_command(-12.5, -65, 0, 0, -18, DEFAULT) == bytes(8)


def test_limits_from_raw_zero_means_native_default():
    assert mit.MitLimits.from_raw(0, 0, 0) == DEFAULT
    lim = mit.MitLimits.from_raw(33, 100, 50)
    assert (lim.p_max, lim.v_max, lim.t_max) == (3.3, 10.0, 5.0)


def test_command_roundtrip_within_one_quantization_step():
    lim = mit.MitLimits.from_raw(33, 100, 50)
    got = mit.decode_command(mit.encode_command(1.0, -2.0, 50.0, 1.5, 0.75, lim), lim)
    want = (1.0, -2.0, 50.0, 1.5, 0.75)
    steps = (6.6 / 65535, 20 / 4095, 500 / 4095, 5 / 4095, 10 / 4095)
    for value, target, step in zip(got, want, steps):
        assert abs(value - target) <= step


def test_feedback_byte_layout():
    # §3: B0 = err<<4 | id; p=0x8000, v=0x800, t=0x800, MOS 25, motor 30
    fb = mit.decode_feedback(bytes([0x06, 0x80, 0x00, 0x80, 0x08, 0x00, 25, 30]), DEFAULT)
    assert (fb.id_nibble, fb.error_code, fb.mos_temp_raw, fb.motor_temp_raw) == (6, 0, 25, 30)
    assert fb.pos == pytest.approx(0x8000 / 65535 * 25 - 12.5)
    assert fb.vel == pytest.approx(0x800 / 4095 * 130 - 65)
    assert fb.tau == pytest.approx(0x800 / 4095 * 36 - 18)


def test_feedback_roundtrip_and_error_name():
    data = mit.encode_feedback(6, 0x6, 1.0, -3.0, 2.0, 40, 41, DEFAULT)
    fb = mit.decode_feedback(data, DEFAULT)
    assert (fb.id_nibble, fb.error_code) == (6, 6)
    assert fb.error_name.startswith("position outside")
    assert abs(fb.pos - 1.0) <= 25 / 65535
    assert abs(fb.vel + 3.0) <= 130 / 4095
    assert abs(fb.tau - 2.0) <= 36 / 4095


def test_feedback_rejects_wrong_length():
    with pytest.raises(ConfigError):
        mit.decode_feedback(bytes(7), DEFAULT)


def test_motor_ids_and_feedback_id():
    assert {0x01, 0x0F, 0x21, 0x6F} <= mit.VALID_MOTOR_IDS
    assert not {0x00, 0x10, 0x20, 0x30, 0x70, 0x7F} & mit.VALID_MOTOR_IDS
    assert len(mit.VALID_MOTOR_IDS) == 60
    assert mit.feedback_id(0x06) == 0x16


def test_every_error_code_has_a_name():
    assert sorted(mit.ERROR_NAMES) == list(range(16))
