"""复读检测回归测试（f2b）。

事故背景（草稿 #937 → #938）：代理商连续两封邮件都要求同样的材料清单，
系统为第二封生成了与第一封回复实质内容完全相同的草稿并发出——对方收到
两封几乎一样的信。修复：生成自动回复草稿前回看同线程上一封已发草稿，
实质内容重合（≥85% 核心行）则不再重复回复，改记审计跳过。
"""

from pathlib import Path

from autoemail.channels.base import NormalizedMessage
from autoemail.drafts import _reply_repeats_previous
from autoemail.models import Draft, Message
from autoemail.pipeline import process_message


def _form_request_message(msg_id: str, body: str, in_reply_to: str | None = None):
    return NormalizedMessage(
        channel="eml",
        channel_msg_id=msg_id,
        from_addr="toni@a1surety.com",
        subject="Re: [BOND-2026-0142] Application",
        body_text=body,
        in_reply_to=in_reply_to,
        dedupe_hash=f"dup-{msg_id}",
    )


def _process_form_request(session, message):
    """直接走完整 pipeline（与生产一致），返回 ProcessResult。"""
    return process_message(session, message)


# ---- 单元：_reply_repeats_previous ----

def test_repeats_message_level_duplicate_inquiry(session, world):
    """消息级：对方原样重发催问 → 判复读。"""
    prev = Draft(
        case_id=1, thread_id=1, intent="form_request",
        subject="Re: Application documents", to_addrs=["a@b.com"],
        body="anything", source_message_id=101,
    )
    session.add(prev)

    class _Msg:
        body_text = "Please send the POA and application form."

    # 直接构造 Message 记录供查
    msg = Message(id=101, thread_id=1, direction="in", channel="eml",
                  channel_msg_id="m101", from_addr="a@b.com", subject="s",
                  body_text="Please send the POA and application form.",
                  dedupe_hash="h101")
    session.add(msg)
    session.commit()

    src = _form_request_message("dup-x", "Please send the POA and application form.")
    assert _reply_repeats_previous(session, src, "any new body", prev) is True


def test_repeats_info_level_same_material_lines(session):
    """信息级：新草稿信息行全部在上一封出现过 → 判复读。"""
    prev = Draft(
        case_id=1, thread_id=1, intent="form_request",
        subject="Re: Application documents", to_addrs=["a@b.com"],
        body=(
            "Completed and enclosed:\n- Completed bond application form\n"
            "The following items are being prepared and will follow in a separate email:\n"
            "- Ownership breakdown\nBest regards,\nWei"
        ),
        source_message_id=101,
    )
    new_body = (
        "Hi Toni,\n\nCompleted and enclosed:\n- Completed bond application form\n"
        "The following items are being prepared and will follow in a separate email:\n"
        "- Ownership breakdown\nBest regards,\nWei"
    )
    assert _reply_repeats_previous(session, _form_request_message("dup-y", "x"), new_body, prev) is True


def test_repeats_allows_new_information(session):
    """新草稿有上一封没有的信息行 → 不判复读（正常跟进）。"""
    prev = Draft(
        case_id=1, thread_id=1, intent="quote_reply",
        subject="Re: quote", to_addrs=["a@b.com"],
        body="quoted amount of $750 USD\nBest regards,\nWei", source_message_id=101,
    )
    new_body = (
        "Hi Toni,\n\nThank you — quoted amount of $750 USD confirmed.\n"
        "The following items are being prepared and will follow in a separate email:\n"
        "- Completed bond application form\nBest regards,\nWei"
    )
    assert _reply_repeats_previous(session, _form_request_message("dup-z", "new question"), new_body, prev) is False


def test_repeats_none_previous_is_false(session):
    assert _reply_repeats_previous(session, _form_request_message("dup-n", "x"), "body", None) is False


# ---- 集成：同线程重复材料请求 → 第二次不建重复草稿 ----

def test_duplicate_form_request_suppressed(session, world):
    body = (
        "In order to proceed, the forms and other information we would need are:\n"
        "- Customs Bond application thoroughly completed and signed.\n"
        "- Current business financial statement (balance sheet and income statement).\n"
        "Please confirm if the goods are subject to any anti-dumping or countervailing duties."
    )
    first_msg = _form_request_message("dup-a", body)
    second_msg = _form_request_message("dup-b", body, in_reply_to="dup-a")

    first = process_message(session, first_msg)
    assert first.draft_id is not None

    # 对方换了个说法又发来一模一样的材料要求 → 新草稿与已发回复复读 → 抑制
    second = process_message(session, second_msg)
    assert second.draft_id is None
    assert second.ignored_reason == "duplicate_reply"

    # 已发的第一封草稿保持 sent/pending 原状，未产生新草稿记录
    drafts = session.query(Draft).all()
    assert len(drafts) == 1
