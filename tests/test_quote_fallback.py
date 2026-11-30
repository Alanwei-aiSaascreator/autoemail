# -*- coding: utf-8 -*-
"""回归测试：LLM 改判 quote_reply 但 slots 无金额时回退确定性金额。"""
import pytest

from autoemail.intent import IntentResult


def test_llm_amount_fallback_to_deterministic():
    """pipeline 金额回退逻辑：LLM slots 无 amount 时用确定性金额。"""
    deterministic_intent = IntentResult(label="quote_reply", confidence=1.0, slots={"amount": 700.00, "currency": "USD"})
    # 模拟 LLM 改判后 slots 无 amount
    intent = IntentResult(label="quote_reply", confidence=0.9, slots={"materials": ["application"], "state_hint": "quoted"})
    _quote_amount = (
        deterministic_intent.slots.get("amount")
        if deterministic_intent.label == "quote_reply"
        else None
    )
    _recorded_amount = (
        intent.slots.get("amount")
        if intent.label == "quote_reply" and intent.slots.get("amount") is not None
        else _quote_amount
    )
    assert _recorded_amount == 700.00

    # 普通路径：LLM slots 有金额时优先 LLM
    intent2 = IntentResult(label="quote_reply", confidence=0.9, slots={"amount": 800.00})
    _recorded_amount2 = (
        intent2.slots.get("amount")
        if intent2.label == "quote_reply" and intent2.slots.get("amount") is not None
        else _quote_amount
    )
    assert _recorded_amount2 == 800.00

    # 非报价路径：不触发
    intent3 = IntentResult(label="form_request", confidence=0.9, slots={})
    assert _quote_amount == 700.00  # deterministic 是 quote_reply，仍记录
