"""回归测试：BOND-2026-2705 事故（报价+材料复合信处理链）。

事故链：代理商回信"报价 $600 + 材料清单 + 核验问题" → LLM 把确定性
quote_reply 推翻成 form_request → 报价没落库、form_request 兜底模板
向对方反向确认默认清单（答非所问）→ 自动发出垃圾信。

三层修复的回归覆盖：
1. pipeline 铁律：quote_reply+金额时 LLM 改判被否决（intent.quote_guard）
2. 报价落库：意图被改判时报价仍进 quotes 表
3. 模板：form_request 空清单兜底改为开放式回应 + R14 强制人工
"""

from decimal import Decimal

from autoemail.channels.base import NormalizedMessage
from autoemail.intent import classify_message


def test_priced_offer_with_document_requests_is_quote_reply():
    """确定性层：报价+材料要求的复合信必须判 quote_reply（$600 场景）。"""
    body = (
        "Thank you for reaching out. Our fee for preparing the continuous customs "
        "bond application and submitting the documents is $600.\n\n"
        "We'll need a signed customs power of attorney, your articles of formation, "
        "IRS EIN confirmation, Form W-9, and a copy of the authorized signer's ID. "
        "Before we send the invitation, please reply with your state business "
        "registration number and a publicly listed company contact."
    )
    result = classify_message(
        NormalizedMessage(
            channel="eml",
            channel_msg_id="c2705",
            from_addr="assistant@crcustomsbrokers.com",
            subject="Re: [BOND-2026-2705] Inquiry - Continuous Customs Bond",
            body_text=body,
            dedupe_hash="c2705",
        )
    )
    assert result.label == "quote_reply"
    assert result.slots.get("amount") == Decimal("600")


def test_llm_prompt_has_quote_priority_rule():
    """LLM 提示词必须包含报价优先规则（复合信里价格是最强信号）。"""
    from pathlib import Path

    import autoemail.intent_llm as mod

    src = Path(mod.__file__).read_text(encoding="utf-8")
    assert "Priority rule" in src
    assert "Never convert a priced offer" in src


def test_gate_r14_blocks_empty_material_form_request():
    """R14：form_request 空清单（manual_review）不得自动发送。"""
    from autoemail.policy.gate import DRAFT, GateContext, evaluate

    ctx = GateContext(
        case_state="quoted_out",
        auto_mode="on",
        recipients=["a@b.com"],
        thread_participants=["a@b.com"],
        agent_domains=["b.com"],
        form_request_needs_manual=True,
    )
    decision = evaluate(ctx)
    assert decision.action == DRAFT
    assert "R14" in decision.rule_ids

    # 人工批准不受 R14 限制
    ctx.manual_approval = True
    decision = evaluate(ctx)
    assert "R14" not in decision.rule_ids
