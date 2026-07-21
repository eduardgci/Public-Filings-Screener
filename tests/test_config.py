from src.config import get_edgar_user_agent, load_thresholds


def test_load_thresholds_has_frozen_d1_d9_values():
    cfg = load_thresholds()
    assert cfg["market_cap"]["floor_usd"] == 100.0e6
    assert cfg["market_cap"]["ceiling_usd"] == 500.0e6
    assert cfg["gross_margin"]["min"] == 0.25
    assert cfg["gross_margin"]["ceiling"] is None
    assert cfg["valuation"]["pe_max"] == 25
    assert cfg["valuation"]["pe_basis"] == "trailing"
    assert cfg["valuation"]["eps_definition"] == "gaap_diluted_ttm"
    assert cfg["negative_eps"]["action"] == "exclude"
    assert cfg["negative_eps"]["ev_fcf_sidedoor"] is False
    assert cfg["fcf_gate"]["ttm_positive"] is True
    assert cfg["fcf_gate"]["lookback_years"] == 3
    assert cfg["fcf_gate"]["majority_positive"] is True
    assert cfg["fcf_gate"]["cfo_positive"] is True
    assert cfg["exclusions"] == {
        "financials": True,
        "reits_bdcs": True,
        "spacs_shells": True,
        "adrs_fpis": True,
        # WP-2b (D11 revision): replaces FMP isEtf/isFund flags with an
        # EDGAR filer-history check (src/universe/exclusions.py's
        # filer_type stage) — not a D1-D9 threshold change, a mechanical
        # exclusion-detection toggle in the same family as adrs_fpis above.
        "filer_type_operating_company": True,
    }
    assert cfg["composite_score"]["method"] == "rank_normalized"
    assert cfg["composite_score"]["weights_equal"] is True
    assert cfg["composite_score"]["components"] == [
        "fcf_yield",
        "roic",
        "gm_stability_inverted",
        "net_leverage_inverted",
    ]


def test_get_edgar_user_agent_reads_env_file(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text('EDGAR_USER_AGENT="Test User test@example.com"\n')
    assert get_edgar_user_agent(env_path=env_file) == "Test User test@example.com"


def test_get_edgar_user_agent_none_when_unset(tmp_path, monkeypatch):
    monkeypatch.delenv("EDGAR_USER_AGENT", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("# no user agent here\n")
    assert get_edgar_user_agent(env_path=env_file) is None
