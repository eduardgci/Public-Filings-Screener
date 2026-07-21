from datetime import date

from src.fundamentals.cache import EdgarCache


def test_cache_miss_when_absent(tmp_path):
    cache = EdgarCache(tmp_path)
    result = cache.get("companyfacts", "0000320193", date(2026, 7, 8))
    assert result.hit is False
    assert result.data is None


def test_cache_put_then_hit(tmp_path):
    cache = EdgarCache(tmp_path)
    cache.put("companyfacts", "0000320193", date(2026, 7, 8), {"cik": 320193})
    result = cache.get("companyfacts", "0000320193", date(2026, 7, 8))
    assert result.hit is True
    assert result.data == {"cik": 320193}


def test_cache_key_includes_fetch_date(tmp_path):
    cache = EdgarCache(tmp_path)
    cache.put("companyfacts", "0000320193", date(2026, 7, 8), {"day": 8})
    # A different date is a different cache key -> miss, per "keyed by CIK +
    # fetch date" requirement (never silently reuse a stale day's data).
    result = cache.get("companyfacts", "0000320193", date(2026, 7, 9))
    assert result.hit is False


def test_cache_key_includes_kind(tmp_path):
    cache = EdgarCache(tmp_path)
    cache.put("companyfacts", "company_tickers", date(2026, 7, 8), {"a": 1})
    # Same "key" string, different "kind" -> must not collide.
    result = cache.get("company_tickers", "company_tickers", date(2026, 7, 8))
    assert result.hit is False


def test_cache_handles_malformed_json_as_miss(tmp_path):
    cache = EdgarCache(tmp_path)
    path = cache._path("companyfacts", "0000320193", date(2026, 7, 8))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not valid json", encoding="utf-8")

    result = cache.get("companyfacts", "0000320193", date(2026, 7, 8))
    assert result.hit is False
    assert result.data is None


def test_cache_put_is_atomic_no_tmp_file_left(tmp_path):
    cache = EdgarCache(tmp_path)
    path = cache.put("companyfacts", "0000320193", date(2026, 7, 8), {"x": 1})
    assert path.exists()
    assert not path.with_suffix(".json.tmp").exists()


def test_has_fresh(tmp_path):
    cache = EdgarCache(tmp_path)
    assert cache.has_fresh("companyfacts", "0000320193", date(2026, 7, 8)) is False
    cache.put("companyfacts", "0000320193", date(2026, 7, 8), {"x": 1})
    assert cache.has_fresh("companyfacts", "0000320193", date(2026, 7, 8)) is True
