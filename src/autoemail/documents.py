"""委托方文件管理：公司章程、税号文件、法人证件。

询价前必须三份齐全；缺一份就不发起询价。
出站章程副本按委托方授权盖手写签名（备案原件入库不动，落盘出站副本时盖章）。
"""

import hashlib
import io

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit
from .models import Commission, CommissionDocument

DOC_LABELS = {
    "articles": "公司章程",
    "ein": "税号文件",
    "id": "法人证件",
}
REQUIRED_DOC_TYPES = tuple(DOC_LABELS)

# 章程出站副本的手写签名落点：Organizer Signature 栏打字签名行上方。
# 用顶部原点比例表示（与 fitz/视觉坐标一致），盖章前翻转到 PDF 底部原点。
# 实测（页宽 612 / 页高 792）：打字名行顶部原点 y≈516-528，
# 手写签名压在其上并向上延伸：y≈496-528，x 略宽于打字名。
ARTICLES_SIG_RECT_TOP_RATIO = (0.070, 0.626, 0.360, 0.667)


def missing_documents(session: Session, commission_id: int) -> list[str]:
    present = set(
        session.scalars(
            select(CommissionDocument.doc_type).where(
                CommissionDocument.commission_id == commission_id
            )
        ).all()
    )
    return [DOC_LABELS[doc_type] for doc_type in REQUIRED_DOC_TYPES if doc_type not in present]


def stamp_articles_signature(pdf_bytes: bytes, signature_png: bytes) -> bytes:
    """在公司章程副本的 Organizer Signature 栏盖客户手写签名，返回新 PDF 字节。

    仅用于出站副本；数据库里的备案原件保持原样。坐标按 CA 州务卿
    B5003-9087 版式实测（顶部原点），盖章时翻转为 PDF 底部原点。
    """
    from .signature import stamp_signature_at_rects

    import fitz

    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    page = doc[0]
    w, h = page.rect.width, page.rect.height
    doc.close()
    x0, y0, x1, y1 = ARTICLES_SIG_RECT_TOP_RATIO
    top_rect = (x0 * w, y0 * h, x1 * w, y1 * h)
    # 顶部原点 → 底部原点（reportlab/reportlab 盖章坐标系）
    rect = (top_rect[0], h - top_rect[3], top_rect[2], h - top_rect[1])
    return stamp_signature_at_rects(pdf_bytes, signature_png, [(0, rect)])


def stage_supporting_documents(
    session: Session,
    case,
    commission: Commission,
    out_dir: str,
) -> list[str]:
    """把委托支持文件（公司章程、法人证件）落盘为可发送副本，返回路径。

    章程副本按委托方明确授权盖客户手写签名（Organizer Signature 栏）——
    备案原件存档不动，落盘出站的是签好字的副本。签名图样缺失时原样落盘
    并留审计记录。
    """
    from pathlib import Path

    from .formfill import _load_signature_png_by_name

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths: list[str] = []
    for doc_type in ("articles", "id"):
        doc = session.scalar(
            select(CommissionDocument).where(
                CommissionDocument.commission_id == commission.id,
                CommissionDocument.doc_type == doc_type,
            )
        )
        if doc is None or not doc.content:
            continue
        suffix = Path(doc.filename or f"{doc_type}.bin").suffix or ".bin"
        path = out / f"{case.case_no}_supporting_{doc_type}{suffix}"
        content = doc.content
        stamped_note = None
        if doc_type == "articles" and suffix.lower() == ".pdf":
            png = _load_signature_png_by_name(commission.legal_name)
            if png:
                try:
                    content = stamp_articles_signature(content, png)
                    stamped_note = "出站章程副本已按委托授权盖客户手写签名（备案原件未动）"
                except Exception as exc:  # noqa: BLE001 - 盖章失败按原件出站
                    stamped_note = f"章程副本盖章失败按原件出站：{exc}"
        path.write_bytes(content)
        if stamped_note:
            audit.record(
                session,
                action="commission.articles_stamp",
                actor="system",
                decision="stamped" if "已" in stamped_note else "fallback",
                reasons=[f"委托 #{commission.id} {stamped_note}"],
            )
        paths.append(str(path))
    return paths


def save_document(
    session: Session,
    *,
    commission: Commission,
    doc_type: str,
    filename: str,
    mime: str | None,
    content: bytes,
    actor: str = "human",
) -> CommissionDocument:
    """同一类型重复上传时覆盖旧文件。"""
    if doc_type not in DOC_LABELS:
        raise ValueError(f"不支持的文件类型：{doc_type}")
    if not content:
        raise ValueError("上传文件为空")
    existing = session.scalar(
        select(CommissionDocument).where(
            CommissionDocument.commission_id == commission.id,
            CommissionDocument.doc_type == doc_type,
        )
    )
    if existing is None:
        document = CommissionDocument(
            commission_id=commission.id,
            doc_type=doc_type,
            filename=filename,
            mime=mime,
            size=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            content=content,
            uploaded_by=actor,
        )
        session.add(document)
    else:
        document = existing
        document.filename = filename
        document.mime = mime
        document.size = len(content)
        document.sha256 = hashlib.sha256(content).hexdigest()
        document.content = content
        document.uploaded_by = actor
    session.flush()
    audit.record(
        session,
        action="commission.document_uploaded",
        actor=actor,
        decision=doc_type,
        reasons=[f"委托 #{commission.id} {DOC_LABELS[doc_type]}：{filename}"],
    )
    return document
