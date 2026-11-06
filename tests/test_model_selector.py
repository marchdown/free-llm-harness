from free_llm_harness.model_selector import build_model_chain


def test_model_chain_dedup_preserves_order():
    cfg = {"model": "a", "fallback_models": ["b", "a", "c"]}
    chain = build_model_chain(cfg, ["c", "d"], "d")
    assert chain == ["a", "b", "c", "d"]
