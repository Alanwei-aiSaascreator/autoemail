"""章程出站副本手写签名盖章（documents.stamp_articles_signature）测试。

规则：备案原件入库不动；落盘出站副本时在 Organizer Signature 栏盖客户
手写签名（委托方明确授权 + 提供签名图样）。坐标翻转正确性一并验证。
"""

import io
from pathlib import Path

import fitz
from PIL import Image, ImageDraw
from reportlab.pdfgen import canvas

from autoemail.documents import stamp_articles_signature


def _ca_articles_like_pdf() -> bytes:
    """构造与 CA SOS B5003-9087 首页版式一致的测试 PDF（612x792）。"""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(612, 792))
    c.setFont("Times-Italic", 11)
    # 打字签名行：顶部原点 y≈516-528 → 底部原点 y≈264-276
    c.drawString(48, 264, "ALEXANDRA DOUGLAS")
    c.setFont("Helvetica", 9)
    c.drawString(48, 250, "Organizer Signature")
    c.drawString(322, 264, "09/21/2026")
    c.drawString(322, 250, "Date")
    c.save()
    return buf.getvalue()


def _png_signature(width: int = 220, height: int = 80) -> bytes:
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    draw.line(
        [(10, height // 2), (width // 3, 10), (width * 2 // 3, height - 10), (width - 10, height // 3)],
        fill="black",
        width=4,
    )
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def test_stamp_articles_signature_places_image_near_typed_name():
    png = _png_signature()
    stamped = stamp_articles_signature(_ca_articles_like_pdf(), png)
    doc = fitz.open(stream=stamped, filetype="pdf")
    page = doc[0]
    imgs = page.get_image_info()
    text = page.get_text()
    doc.close()
    assert len(imgs) == 1
    x0, y0, x1, y1 = imgs[0]["bbox"]
    # 盖章区域（顶部原点）：打字名上方 y≈496-528；宽度按签名图高 80/宽 220
    # 等比缩放（受高度约束）→ 图宽约 31*2.75≈85pt，从 x0≈43 起排
    assert 480 < y0 < 510
    assert 500 < y1 < 535
    # 图按签名区居中放置：签名区 x≈43-220，图宽约 85 → x0≈80-95
    assert 60 < x0 < 110
    assert 130 < x1 < 230
    # 原打字名文字仍在（未删除内容）
    assert "ALEXANDRA DOUGLAS" in text


def test_stamp_articles_signature_keeps_original_when_no_png(tmp_path: Path):
    # 无签名图样时 stage_supporting_documents 原样落盘：盖章函数对空 png 抛错即视为不盖章
    original = _ca_articles_like_pdf()
    try:
        stamp_articles_signature(original, b"")
        raised = False
    except Exception:
        raised = True
    assert raised  # 空 png 必须失败而不是产出无签名副本
