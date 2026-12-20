from types import SimpleNamespace

from bridge.run import build_universe
from bridge.scout import ScoutConfig, merge_sources, parse_picks, rank, rejection

CFG = ScoutConfig(min_price=5, min_market_cap_b=10)


def asset(name="Acme Corp", tradable=True, fractionable=True):
    return SimpleNamespace(name=name, tradable=tradable, fractionable=fractionable)


GOOD = {"price": 120.0, "market_cap_b": 300.0, "quote_type": "EQUITY"}


# universo -------------------------------------------------------------------

def test_universe_keeps_order_and_dedupes():
    assert build_universe(["NVDA", "AAPL"], ["TSLA", "AAPL"], ["PLTR", "NVDA", "TSLA"]) == \
        ["NVDA", "AAPL", "TSLA", "PLTR"]


def test_universe_always_includes_held_positions():
    assert "XOM" in build_universe(["NVDA"], ["XOM"], [])


def test_universe_keeps_one_share_class_per_company():
    # GOOGL na watchlist, o scout traz GOOG: fica só a primeira
    assert build_universe(["NVDA", "GOOGL"], [], ["GOOG", "PLTR"]) == ["NVDA", "GOOGL", "PLTR"]


def test_universe_prefers_the_share_class_you_hold():
    # tens GOOG em carteira: entra no lugar do GOOGL da watchlist (senão comprava GOOGL além do GOOG)
    assert build_universe(["NVDA", "GOOGL"], ["GOOG"], [], owned={"GOOG"}) == ["NVDA", "GOOG"]


def test_universe_keeps_both_share_classes_if_both_are_held():
    assert build_universe(["GOOGL"], ["GOOG"], [], owned={"GOOGL", "GOOG"}) == ["GOOGL", "GOOG"]


# candidatos e pontuação ---------------------------------------------------------

def test_sources_add_up_and_rank():
    cands = merge_sources(["PLTR", "NVDA"], ["PLTR"], [("PLTR", 8.0)], [("INTC", -6.0)], {"NVDA": 4})
    assert cands["PLTR"].sources == ["mais negócios", "mais volume", "maiores subidas"]
    assert cands["PLTR"].change_pct == 8.0
    assert [c.symbol for c in rank(cands, exclude=set())][:2] == ["PLTR", "NVDA"]


def test_rank_skips_other_share_class_of_excluded_company():
    cands = merge_sources(["GOOG", "PLTR"], [], [], [], {})
    assert [c.symbol for c in rank(cands, exclude={"GOOGL"})] == ["PLTR"]


def test_rank_keeps_best_share_class_only():
    cands = merge_sources(["GOOG"], ["GOOG", "GOOGL"], [], [], {})
    assert [c.symbol for c in rank(cands, exclude=set())] == ["GOOG"]


def test_single_news_mention_is_not_a_candidate():
    cands = merge_sources([], [], [], [], {"ABC": 1, "XYZ": 3})
    assert "ABC" not in cands and cands["XYZ"].news == 3


def test_rank_excludes_watchlist_and_odd_symbols():
    cands = merge_sources(["NVDA", "BEATW1", "BRK.B", "AMD"], [], [], [], {})
    assert [c.symbol for c in rank(cands, exclude={"NVDA"})] == ["AMD"]


# filtros ----------------------------------------------------------------------

def test_good_large_cap_passes():
    assert rejection(asset(), GOOD, CFG) is None


def test_filters_reject_with_reason():
    assert rejection(None, GOOD, CFG) == "não existe na Alpaca"
    assert rejection(asset(fractionable=False), GOOD, CFG) == "não fracionável"
    assert rejection(asset(name="ProShares UltraPro QQQ"), GOOD, CFG) == "parece ETF/fundo"
    assert rejection(asset(), {**GOOD, "quote_type": "ETF"}, CFG).startswith("não é ação")
    assert rejection(asset(), {**GOOD, "price": 0.03}, CFG).startswith("preço")
    assert rejection(asset(), {**GOOD, "market_cap_b": 0.5}, CFG).startswith("capitalização")
    assert rejection(asset(), {"price": None, "market_cap_b": None}, CFG) == "sem preço/capitalização"


# resposta do LLM ----------------------------------------------------------------

def test_parse_picks_from_chatty_reply():
    text = 'Aqui está:\n```json\n{"picks": [{"symbol": "pltr", "reason": "Resultados  acima"},' \
           ' {"symbol": "AMD", "reason": "Novo chip"}]}\n```'
    assert parse_picks(text, ["PLTR", "AMD", "INTC"], 3) == [
        {"symbol": "PLTR", "reason": "Resultados acima"}, {"symbol": "AMD", "reason": "Novo chip"}]


def test_parse_picks_ignores_symbols_outside_shortlist_and_caps_n():
    text = '{"picks": [{"symbol": "GME"}, {"symbol": "AMD"}, {"symbol": "AMD"}, {"symbol": "INTC"}]}'
    assert [p["symbol"] for p in parse_picks(text, ["AMD", "INTC"], 1)] == ["AMD"]


def test_parse_picks_bad_reply_returns_empty():
    assert parse_picks("não sei", ["AMD"], 3) == []
    assert parse_picks("{not json}", ["AMD"], 3) == []
