"""发送前签名强制检查（最高优先级）：出站 PDF 里凡有空签名域一律补盖客户手写签名。

硬性规则（用户指令：签名以最高权限办理）：
- send_draft 在任何发送路径（自动/人工批准）调 evaluate 之前执行本检查；
- 对每份出站 PDF 扫描 acroform 签名域：字段名含 sign/signature 且值为空，
  立即盖委托方签名图样后覆盖原文件，不依赖填表时的映射是否正确；
- 政府备案原件（州务卿章程等）没有可填签名域，天然跳过，不会被篡改；
- 无签名图样或域定位失败时不阻塞发送（保持原有留空行为），但写入 notice。

设计：与 formfill 的填表期盖章互补——填表期靠映射规则，本检查是发送前兜底，
即使映射漏了/错了签名域，出站前也会被强制补上。
"""

import io
from pathlib import Path

from sqlalchemy.orm import Session

from .models import SignatureAsset


# 签名域字段名特征（大小写不敏感）
SIGN_FIELD_TOKENS = ("sign", "sig_", "_sig", "signature")


def find_empty_signature_fields(pdf_bytes: bytes) -> list[str]:
    """扫描 PDF 的 acroform，返回值为空的签名域完整名列表。

    只认文本域（签名是打字域的表格）：值非空视为已署名（打字名也算已填，
    不再覆盖）；值为空且字段名含签名特征才列入。
    """
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf_bytes))
    fields = reader.get_fields() or {}
    empty: list[str] = []
    for name, field in fields.items():
        lowered = name.lower()
        if not any(tok in lowered for tok in SIGN_FIELD_TOKENS):
            continue
        if field.get("/FT") == "/Sig":
            continue  # 数字签名字段不碰
        value = field.get("/V")
        text = "" if value is None else str(value).strip()
        if not text or text == "/Off":
            empty.append(name)
    return empty


def enforce_signatures(session: Session, draft) -> dict:
    """发送前强制检查草稿全部 PDF 附件的签名域并补盖。返回操作报告。

    逐份处理：有空签名域 → 取委托签名图样 → stamp_signature 覆盖原文件。
    报告 {文件名: {"empty_fields": [...], "stamped": bool, "reason": str}}。
    """
    from .signature import stamp_signature

    report: dict[str, dict] = {}
    attachment_paths = [Path(p) for p in (draft.attachments or [])]
    pdfs = [p for p in attachment_paths if p.suffix.lower() == ".pdf" and p.is_file()]
    if not pdfs:
        return report

    commission_id = getattr(draft, "case", None) and getattr(draft.case, "commission_id", None)
    if commission_id is None:
        from .models import Case

        case = session.get(Case, draft.case_id)
        commission_id = case.commission_id if case else None
    asset = None
    if commission_id is not None:
        asset = session.scalar(
            select(SignatureAsset)
            .where(SignatureAsset.commission_id == commission_id)
            .order_by(SignatureAsset.id.desc())
        )
    png_bytes = asset.content if asset is not None else None

    for path in pdfs:
        try:
            pdf_bytes = path.read_bytes()
            empty_fields = find_empty_signature_fields(pdf_bytes)
        except Exception:  # noqa: BLE001 - 损坏 PDF 不阻塞发送流程
            report[path.name] = {"empty_fields": [], "stamped": False, "reason": "PDF 解析失败，跳过检查"}
            continue
        if not empty_fields:
            continue
        entry = {"empty_fields": empty_fields, "stamped": False, "reason": ""}
        if png_bytes is None:
            entry["reason"] = "委托无签名图样，签名域保持留空"
        else:
            try:
                new_bytes, missing = stamp_signature(pdf_bytes, png_bytes, empty_fields)
                path.write_bytes(new_bytes)
                entry["stamped"] = True
                entry["reason"] = "已补盖客户签名"
                if missing:
                    entry["reason"] += f"（{len(missing)} 个域坐标未定位）"
            except Exception as exc:  # noqa: BLE001
                entry["reason"] = f"盖章失败：{exc}"
        report[path.name] = entry
    return report


from sqlalchemy import select  # noqa: E402  (置于顶部会导致循环导入，放底部)
