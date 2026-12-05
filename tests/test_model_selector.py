from free_llm_harness.model_selector import build_model_chain


def test_model_chain_dedup_preserves_order():
    cfg = {"model": "a", "fallback_models": ["b", "a", "c"]}
    chain = build_model_chain(cfg, ["c", "d"], "d")
    assert chain == ["a", "b", "c", "d"]


def test_builtin_fallback_is_free_only():
    from free_llm_harness.model_selector import DEFAULT_OPENROUTER_FALLBACK_MODELS
    assert build_model_chain({}, [], "") == DEFAULT_OPENROUTER_FALLBACK_MODELS
    for m in DEFAULT_OPENROUTER_FALLBACK_MODELS:
        assert m.endswith(":free") or m == "openrouter/free", m
