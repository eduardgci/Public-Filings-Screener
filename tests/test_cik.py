import pytest

from src.fundamentals.cik import zero_pad_cik


def test_zero_pad_int():
    assert zero_pad_cik(320193) == "0000320193"


def test_zero_pad_str_no_padding_needed():
    assert zero_pad_cik("1234567890") == "1234567890"


def test_zero_pad_str_with_existing_padding():
    assert zero_pad_cik("0000320193") == "0000320193"


def test_zero_pad_single_digit():
    assert zero_pad_cik(1) == "0000000001"


def test_zero_pad_zero():
    assert zero_pad_cik(0) == "0000000000"


def test_zero_pad_strips_whitespace():
    assert zero_pad_cik(" 320193 ") == "0000320193"


def test_zero_pad_rejects_non_numeric():
    with pytest.raises(ValueError):
        zero_pad_cik("abc123")


def test_zero_pad_rejects_too_many_digits():
    with pytest.raises(ValueError):
        zero_pad_cik("12345678901")
