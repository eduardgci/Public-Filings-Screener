from src.universe.cik_base_list import parse_company_tickers


def test_parses_basic_entries():
    raw = {
        "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
        "1": {"cik_str": 69891, "ticker": "FIZZ", "title": "National Beverage Corp."},
    }
    rows = parse_company_tickers(raw)
    assert len(rows) == 2
    assert rows[0].ticker == "AAPL"
    assert rows[0].cik == "0000320193"
    assert rows[0].name == "Apple Inc."


def test_skips_entry_missing_ticker():
    raw = {"0": {"cik_str": 320193, "title": "No Ticker Co"}}
    rows = parse_company_tickers(raw)
    assert rows == []


def test_skips_entry_missing_cik():
    raw = {"0": {"ticker": "NOCIK", "title": "No CIK Co"}}
    rows = parse_company_tickers(raw)
    assert rows == []


def test_zero_pads_cik():
    raw = {"0": {"cik_str": 1, "ticker": "A", "title": "A Corp"}}
    rows = parse_company_tickers(raw)
    assert rows[0].cik == "0000000001"


def test_empty_input_returns_empty_list():
    assert parse_company_tickers({}) == []
