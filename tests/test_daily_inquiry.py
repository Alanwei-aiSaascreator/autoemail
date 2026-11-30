"""每日随机询价调度测试。"""

from types import SimpleNamespace
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from autoemail.daily_inquiry import run_daily_batch
from autoemail.invoices import mark_paid
from autoemail.models import Agent, Case, Commission, CommissionDocument, Invoice
from autoemail.textutil import normalize_text


def _make_ready_commission(session, name: str) -> Commission:
    commission = Commission(
        legal_name=name,
        legal_name_norm=normalize_text(name),
        entity_type="LLC",
        ein="12-3456789",
        state_of_inc="DE",
        addr_line1="1200 N Market St",
        addr_city="Wilmington",
        addr_state="DE",
        addr_zip="19801",
        signer_name="Wei Zhang",
        signer_title="Manager",
    )
    session.add(commission)
    session.flush()
    for doc_type in ("articles", "ein", "id"):
        session.add(
            CommissionDocument(
                commission_id=commission.id,
                doc_type=doc_type,
                filename=f"{doc_type}.pdf",
                size=4,
                sha256=f"hash-{name}-{doc_type}",
                content=b"test",
            )
        )
    session.flush()
    return commission


def _make_agents(session, count: int, prefix: str = "Broker") -> list[Agent]:
    agents = []
    for i in range(count):
        agent = Agent(
            name=f"{prefix} {i:03d}",
            email_addresses=[f"{prefix.lower()}{i:03d}@example.com"],
            email_domains=["example.com"],
        )
        session.add(agent)
        agents.append(agent)
    session.flush()
    return agents


def _pairs(session, commission_id: int) -> set[int]:
    return set(
        session.scalars(select(Case.agent_id).where(Case.commission_id == commission_id))
    )


def test_batch_plans_twenty_and_never_repeats(session):
    _make_agents(session, 25)
    commission = _make_ready_commission(session, "Alpha LLC")

    first = run_daily_batch(session, batch_size=20, actor="cli")
    assert first["ran"] is True
    assert first["planned"] == 20
    assert len(_pairs(session, commission.id)) == 20

    # 同一天重复触发：跳过
    second = run_daily_batch(session, batch_size=20, actor="cli")
    assert second["ran"] is False

    # 强制再跑：不会重复已询过的，只补选剩余未询过的 5 家
    third = run_daily_batch(session, batch_size=20, force=True, actor="cli")
    assert third["ran"] is True
    assert third["planned"] == 5
    assert len(_pairs(session, commission.id)) == 25

    # 全部询过之后，再强制跑也不再新增
    fourth = run_daily_batch(session, batch_size=20, force=True, actor="cli")
    assert fourth["planned"] == 0
    assert len(_pairs(session, commission.id)) == 25


def test_watch_dry_run_does_not_consume_daily_slot(session):
    """回归：watch 忘带 --allow-auto-send 时（actor=agent、channel=None）只出草稿。

    这种误配置批次必须：1) 显式标注 dry_run_no_send；2) 不写"今日已执行"审计，
    避免占掉当天名额导致正式批次被跳过（2026-11-28 700 封询价未发的事故根因）。
    """
    from autoemail.models import AuditEvent

    _make_agents(session, 5)
    _make_ready_commission(session, "Alpha LLC")

    summary = run_daily_batch(session, batch_size=5, actor="agent", channel=None)
    assert summary["ran"] is True
    assert summary["dry_run_no_send"] is True
    # 不写常规审计（decision=日期），只留一条显式警告
    from sqlalchemy import func

    normal = session.scalar(
        select(func.count()).select_from(AuditEvent).where(
            AuditEvent.action == "daily_inquiry.batch",
            AuditEvent.decision == datetime.now(timezone.utc).date().isoformat(),
        )
    )
    assert normal == 0
    warned = session.scalar(
        select(func.count()).select_from(AuditEvent).where(
            AuditEvent.action == "daily_inquiry.batch",
            AuditEvent.decision.like("%-dry-run-no-send"),
        )
    )
    assert warned == 1

    # 随后正式批次（带可用渠道）同日仍可正常执行，不会被 dry_run 占位
    class _OkChannel:
        def verify(self):
            return True, ""

        def send(self, message):
            return SimpleNamespace(ok=True, channel_msg_id=f"test-{message.to_addrs[0]}")

    summary2 = run_daily_batch(session, batch_size=5, actor="agent", channel=_OkChannel())
    assert summary2["ran"] is True
    assert summary2["dry_run_no_send"] is False


def test_batch_avoids_same_agent_across_commissions(session):
    _make_agents(session, 30)
    alpha = _make_ready_commission(session, "Alpha LLC")
    beta = _make_ready_commission(session, "Beta LLC")

    summary = run_daily_batch(session, batch_size=20, actor="cli")

    alpha_agents = _pairs(session, alpha.id)
    beta_agents = _pairs(session, beta.id)
    assert len(alpha_agents) == 20
    assert len(beta_agents) == 10  # 池子只剩 30-20=10 家，不与 Alpha 重叠
    assert alpha_agents.isdisjoint(beta_agents)
    assert summary["planned"] == 30


def test_batch_skips_commission_already_paid(session):
    _make_agents(session, 5)
    commission = _make_ready_commission(session, "Paid LLC")
    paid_case = Case(
        case_no="BOND-2026-9001",
        commission_id=commission.id,
        agent_id=_make_agents(session, 1, "Existing")[0].id,
        state="paid",
    )
    session.add(paid_case)
    session.commit()

    summary = run_daily_batch(session, batch_size=20, force=True, actor="cli")
    assert summary["commissions"] == []


def test_batch_skips_closed_pair_but_uses_rest(session):
    agents = _make_agents(session, 5)
    commission = _make_ready_commission(session, "Gamma LLC")
    closed = Case(
        case_no="BOND-2026-9002",
        commission_id=commission.id,
        agent_id=agents[0].id,
        state="closed",
    )
    session.add(closed)
    session.commit()

    summary = run_daily_batch(session, batch_size=3, force=True, actor="cli")
    picked = _pairs(session, commission.id)
    # 已关闭的那家不会被重复询价，只新选 3 家
    assert agents[0].id in picked  # 来自已关闭 case，不是新询价
    picked_new = picked - {agents[0].id}
    assert len(picked_new) == 3
    assert agents[0].id not in picked_new


def test_mark_paid_closes_sibling_cases(session):
    commission = _make_ready_commission(session, "Delta LLC")
    agents = _make_agents(session, 2)
    winner = Case(
        case_no="BOND-2026-9010",
        commission_id=commission.id,
        agent_id=agents[0].id,
        state="invoiced",
    )
    loser = Case(
        case_no="BOND-2026-9011",
        commission_id=commission.id,
        agent_id=agents[1].id,
        state="quoted",
    )
    session.add_all([winner, loser])
    session.flush()
    invoice = Invoice(
        case_id=winner.id,
        invoice_no="5001",
        amount="500.00",
        currency="USD",
        payment_method="wire",
        status="unpaid",
    )
    session.add(invoice)
    session.commit()

    assert mark_paid(session, invoice, method="wire", reference="WT-1") is True
    session.refresh(winner)
    session.refresh(loser)
    assert winner.state == "paid"
    assert loser.state == "closed"


def test_batch_with_no_ready_commissions_records_audit(session):
    _make_agents(session, 3)
    summary = run_daily_batch(session, batch_size=20, actor="cli")
    assert summary["ran"] is True
    assert summary["commissions"] == []
    assert session.scalars(select(Case.id)).first() is None


def test_batch_throttle_uses_ny_business_date_not_utc(session):
    """回归 f1：节流必须按纽约日期（发送窗口时区），不能按 UTC 日期。

    2026-11-28 事故：北京 29 日凌晨（UTC 已换日、纽约还是 28 日）守护再次
    触发批次，UTC 节流认为是"新的一天"，导致纽约同一天跑了两轮、重复发信
    1402 封。修复后审计节流键 = 纽约日历日。
    """
    from zoneinfo import ZoneInfo

    from autoemail import audit
    from autoemail.config import settings
    from autoemail.models import AuditEvent

    _make_agents(session, 3)
    _make_ready_commission(session, "Alpha LLC")

    # 模拟 UTC 已换日、纽约仍是"昨天"的时刻：北京 2026-11-29 01:00 = 纽约 28 日 12:00
    fake_now = datetime(2026, 11, 29, 1, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

    class _FakeDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fake_now.astimezone(tz) if tz else fake_now.replace(tzinfo=None)

    import autoemail.daily_inquiry as di

    orig_datetime = di.datetime
    di.datetime = _FakeDateTime
    try:
        first = run_daily_batch(session, batch_size=2, actor="cli")
        assert first["ran"] is True
        # 记录的审计 decision 必须是纽约日期 2026-11-28，而非 UTC 的 2026-11-28 之后换日值
        recorded = session.scalar(
            select(AuditEvent.decision).where(AuditEvent.action == "daily_inquiry.batch")
        )
        assert recorded == "2026-11-28", f"审计日期应为纽约日期，实际 {recorded}"

        # 同一纽约日（UTC 已进入 29 日）再次触发：必须被节流拦下
        second = run_daily_batch(session, batch_size=2, actor="cli")
        assert second["ran"] is False
    finally:
        di.datetime = orig_datetime


def test_batch_second_rung_blocks_reinquiry_same_day(session):
    """回归 f1：每委托每天至多一轮（二道保险）。

    守护路径（force=False）即使审计节流失效，同一委托当天已建过询价 case
    就必须整委托跳过，杜绝 2026-11-28 双批次重发。force=True 是人工补选
    语义，不受保险拦截（由既有"不重复已询过的"逻辑保证不重复）。
    """
    _make_agents(session, 6)
    commission = _make_ready_commission(session, "Alpha LLC")

    first = run_daily_batch(session, batch_size=3, actor="cli")
    assert first["ran"] is True
    assert len(_pairs(session, commission.id)) == 3

    # 模拟审计节流失效：删掉审计记录后按守护路径再跑（force=False）
    from autoemail.models import AuditEvent

    session.query(AuditEvent).filter(AuditEvent.action == "daily_inquiry.batch").delete()
    session.commit()

    second = run_daily_batch(session, batch_size=3, force=False, actor="cli")
    # 委托级保险生效：整委托跳过，不再建任何新 case
    assert len(_pairs(session, commission.id)) == 3
    assert any(item.get("skipped") for item in second["commissions"])
