"""发送前签名强制检查（signcheck）测试。

规则：出站 PDF 里有空签名域时，发送前一律补盖委托签名图样（最高优先级）；
无签名域的官方原件（章程等）与无签名字段名特征的 PDF 不动。
"""

import io
from pathlib import Path

from reportlab.pdfgen import canvas
from pypdf import PdfReader, PdfWriter

from autoemail.models import Draft, SignatureAsset, Thread
from autoemail.signcheck import enforce_signatures, find_empty_signature_fields


def _make_draft(session, world, attachment_path: Path) -> Draft:
    thread = Thread(case_id=world["case"].id, subject_norm="sig check", participants=["x@y.com"])
    session.add(thread)
    session.flush()
    draft = Draft(
        case_id=world["case"].id,
        thread_id=thread.id,
        source_message_id=None,
        intent="form_request",
        status="pending",
        to_addrs=["x@y.com"],
        subject="t",
        body="b",
        attachments=[str(attachment_path)],
    )
    session.add(draft)
    session.flush()
    return draft


def _pdf_with_sig_fields(values: dict[str, str]) -> bytes:
    """构造带指定签名字段的 PDF：值空/非空可控。"""
    import io as _io

    from reportlab.pdfgen import canvas as _canvas

    field_names = list(values)
    buf = _io.BytesIO()
    c = _canvas.Canvas(buf, pagesize=(612, 792))
    c.setFont("Helvetica", 10)
    c.drawString(50, 750, "Signature test page")
    # 生成 acroform 文本域
    for name in field_names:
        c.drawString(50, 700, f"{name}:")
        c.acroForm.textfield(name=name, x=150, y=690, width=200, height=20, borderWidth=0)
    c.save()
    pdf = buf.getvalue()
    # 用 pypdf 填值
    reader = PdfReader(_io.BytesIO(pdf))
    writer = PdfWriter(clone_from=reader)
    for name, value in values.items():
        writer.update_page_form_field_values(writer.pages[0], {name: value})
    out = _io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _png_signature(width: int = 220, height: int = 80) -> bytes:
    """生成一张可用的手写风签名测试图（黑笔画、白底）。"""
    import io as _io

    from PIL import Image, ImageDraw

    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    draw.line([(10, height // 2), (width // 3, 10), (width * 2 // 3, height - 10), (width - 10, height // 3)], fill="black", width=4)
    buf = _io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


PNG_SIG = _png_signature()


def test_find_empty_signature_fields_detects_blank_only():
    pdf = _pdf_with_sig_fields({"applicant_signature": "", "witness_signature": "  ", "company_name": "Acme"})
    empty = find_empty_signature_fields(pdf)
    assert sorted(empty) == ["applicant_signature", "witness_signature"]


def test_find_empty_signature_fields_ignores_filled_and_non_signature():
    pdf = _pdf_with_sig_fields({"applicant_signature": "JOHN SMITH", "city": ""})
    assert find_empty_signature_fields(pdf) == []


def test_find_empty_signature_fields_no_fields(tmp_path: Path):
    pdf = _pdf_with_sig_fields({})
    assert find_empty_signature_fields(pdf) == []


def test_enforce_signatures_stamps_and_reports(session, world, tmp_path: Path):
    pdf_path = tmp_path / "form.pdf"
    pdf_path.write_bytes(_pdf_with_sig_fields({"applicant_signature": "", "sig_name": ""}))

    session.add(
        SignatureAsset(
            commission_id=world["commission"].id,
            filename="sig.png",
            mime="image/png",
            size=len(PNG_SIG),
            sha256="hash",
            content=PNG_SIG,
            authorization_note="客户本人微信授权",
            uploaded_by="human",
        )
    )
    draft = _make_draft(session, world, pdf_path)

    report = enforce_signatures(session, draft)
    entry = report["form.pdf"]
    assert entry["stamped"] is True
    assert entry["empty_fields"] == ["applicant_signature", "sig_name"]
    # 盖章后重扫：签名字段仍为空文本值（盖章是图层，acroform 值本身为空是预期）
    assert find_empty_signature_fields(pdf_path.read_bytes()) == [
        "applicant_signature",
        "sig_name",
    ]


def test_enforce_signatures_skips_pdfs_without_sig_fields(session, world, tmp_path: Path):
    pdf_path = tmp_path / "official_articles.pdf"
    pdf_path.write_bytes(_pdf_with_sig_fields({"incorporator_name": "ALEXANDRA DOUGLAS"}))
    before = pdf_path.read_bytes()

    draft = _make_draft(session, world, pdf_path)

    report = enforce_signatures(session, draft)
    assert report == {}  # 无空签名域 → 完全不动文件
    assert pdf_path.read_bytes() == before


def test_enforce_signatures_without_asset_keeps_file_but_reports(session, world, tmp_path: Path):
    pdf_path = tmp_path / "form.pdf"
    pdf_path.write_bytes(_pdf_with_sig_fields({"applicant_signature": ""}))
    before = pdf_path.read_bytes()

    draft = _make_draft(session, world, pdf_path)

    report = enforce_signatures(session, draft)
    entry = report["form.pdf"]
    assert entry["stamped"] is False
    assert "签名图样" in entry["reason"]
    assert pdf_path.read_bytes() == before


def _articles_pdf_bytes() -> bytes:
    """构造无签名域的章程副本（Organizer Signature 为平面文本的官方格式）。"""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(612, 792))
    c.setFont("Helvetica", 10)
    c.drawString(50, 750, "Articles of Organization")
    c.drawString(50, 210, "Organizer Signature: ____________________")
    c.drawString(50, 195, "Typed name: ALEXANDRA DOUGLAS")
    c.save()
    return buf.getvalue()


def test_articles_copy_stamped_when_unsigned(session, world, tmp_path: Path):
    """章程副本未盖章 → 发送前兜底补盖 Organizer 手写签名。"""
    from autoemail.signcheck import _articles_signature_present

    pdf_path = tmp_path / "BOND-2026-0977_supporting_articles.pdf"
    pdf_path.write_bytes(_articles_pdf_bytes())
    session.add(
        SignatureAsset(
            commission_id=world["commission"].id,
            filename="sig.png",
            mime="image/png",
            size=len(PNG_SIG),
            sha256="hash",
            content=PNG_SIG,
            authorization_note="客户本人授权",
            uploaded_by="human",
        )
    )
    draft = _make_draft(session, world, pdf_path)

    report = enforce_signatures(session, draft)
    entry = report["BOND-2026-0977_supporting_articles.pdf"]
    assert entry["stamped"] is True
    assert "补盖" in entry["reason"]
    assert _articles_signature_present(pdf_path.read_bytes()) is True


def test_articles_copy_not_double_stamped(session, world, tmp_path: Path):
    """章程副本已含手写签名 → 不重复盖，字节不变。"""
    from autoemail.documents import stamp_articles_signature
    from autoemail.signcheck import _articles_signature_present

    pdf_path = tmp_path / "BOND-2026-0977_supporting_articles.pdf"
    pdf_path.write_bytes(stamp_articles_signature(_articles_pdf_bytes(), PNG_SIG))
    before = pdf_path.read_bytes()
    session.add(
        SignatureAsset(
            commission_id=world["commission"].id,
            filename="sig.png",
            mime="image/png",
            size=len(PNG_SIG),
            sha256="hash",
            content=PNG_SIG,
            authorization_note="客户本人授权",
            uploaded_by="human",
        )
    )
    draft = _make_draft(session, world, pdf_path)

    report = enforce_signatures(session, draft)
    entry = report["BOND-2026-0977_supporting_articles.pdf"]
    assert entry["stamped"] is False
    assert "已含手写签名" in entry["reason"]
    assert pdf_path.read_bytes() == before
    assert _articles_signature_present(pdf_path.read_bytes()) is True


def test_enforce_signatures_idempotent_across_retries(session, world, tmp_path: Path):
    """R11 反复重试场景回归（附件体积膨胀根修）：同一份待发 PDF 被多次 enforce，
    只允许盖一次章；第二次命中幂等标记直接跳过，字节不变，避免每 30s 重试反复
    叠加图层导致附件从 KB 膨胀到几十 MB。"""
    pdf_path = tmp_path / "form.pdf"
    pdf_path.write_bytes(_pdf_with_sig_fields({"applicant_signature": ""}))

    session.add(
        SignatureAsset(
            commission_id=world["commission"].id,
            filename="sig.png",
            mime="image/png",
            size=len(PNG_SIG),
            sha256="hash",
            content=PNG_SIG,
            authorization_note="客户本人微信授权",
            uploaded_by="human",
        )
    )
    draft = _make_draft(session, world, pdf_path)

    first = enforce_signatures(session, draft)
    assert first["form.pdf"]["stamped"] is True
    after_first = pdf_path.read_bytes()

    second = enforce_signatures(session, draft)
    entry = second["form.pdf"]
    assert entry["stamped"] is False
    assert "幂等跳过" in entry["reason"]
    assert pdf_path.read_bytes() == after_first
