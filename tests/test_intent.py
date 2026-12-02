from datetime import date
from datetime import date
from decimal import Decimal

from autoemail.channels.base import NormalizedMessage
from autoemail.intent import classify_message, extract_payment_info
from autoemail.channels.base import NormalizedAttachment


def message(body: str, subject: str = "Invoice 1042", attachments=None):
    return NormalizedMessage(
        channel="eml",
        channel_msg_id="m1",
        from_addr="toni@a1surety.com",
        subject=subject,
        body_text=body,
        attachments=attachments or [],
        dedupe_hash="intent-hash",
    )


def test_extracts_invoice_payment_details():
    result = extract_payment_info(
        message(
            "Amount due: $750.00\nDue date: 12/01/2026\nPayment method: Zelle to billing@a1surety.com"
        )
    )
    assert result is not None
    assert result.amount == Decimal("750.00")
    assert result.currency == "USD"
    assert result.due_date == date(2026, 12, 1)
    assert result.payment_method == "zelle"
    assert result.confidence >= 0.9


def test_invoice_attachment_is_payment_signal():
    attachment = NormalizedAttachment(
        filename="invoice-100.pdf", mime="application/pdf", content=b"pdf", sha256="abc", doc_type="invoice"
    )
    result = classify_message(message("Please find attached.", attachments=[attachment]))
    assert result.label == "invoice"
    assert result.payment is not None
    assert result.confidence >= 0.6


def test_non_payment_email_is_not_invoice():
    result = classify_message(message("Yes, we can write the continuous bond for $750." , subject="Bond quote"))
    assert result.label == "quote_reply"
    assert result.payment is None


def test_unknown_payment_method_is_preserved():
    result = extract_payment_info(message("Invoice total: $600. Please remit payment."))
    assert result is not None
    assert result.payment_method == "unknown"
    assert result.amount == Decimal("600")


def _a(filename, doc_type):
    return NormalizedAttachment(
        filename=filename, mime="application/pdf", content=b"%PDF", sha256="x", doc_type=doc_type
    )


def test_bond_application_attachments_are_form_request_not_invoice():
    """代理商发来申请表格（POA/CBP5106/Bond Application），签名含 'accept payment via'，
    应识别为 form_request 而非 invoice。"""
    body = (
        "Our annual bond fee is $650 per year.\n"
        "We will need the following when getting a new POA:\n"
        "1. POA signed with a pen\n"
        "2. CBP form 5106 completed (skip section 3)\n"
        "3. Photo ID of signor\n"
        "4. Business Registration Document\n\n"
        "We accept payment via PayCargo at https://app.paycargo.com/..."
    )
    result = classify_message(
        message(
            body,
            subject="RE: [BOND-2026-0252] Inquiry - Continuous Customs Bond",
            attachments=[
                _a("ECC - Power of Attorney + Guide (EN) 2026.pdf", "poa"),
                _a("ECC - CBP Form 5106 + Guide (EN) 2026.pdf", "application"),
                _a("ECC - Continuous Bond Application + Guide (EN) 2026.pdf", "application"),
            ],
        )
    )
    assert result.label == "form_request"
    assert result.payment is None


def test_blank_forms_with_request_body_are_form_request_not_bond_delivered():
    """Acora 案例（BOND-2026-0192）回归：代理回复附空白表格（附件名含
    "Customs Bond Application"，历史 doc_type 误存为 bond），正文列明要我们
    填写的材料清单——必须判 form_request，绝不能判 bond_delivered。"""
    body = (
        "Thank you for reaching out about this bond. We so appreciate the opportunity "
        "to work with you.\n\n"
        "In order to proceed, the forms and other information we would need are:\n"
        "- Customs Bond application thoroughly completed and signed.\n"
        "- Breakdown of ownership percentage for the company\n"
        "- Personal Financial Statement for all owners and spouses (if married)\n"
        "- Current business financial statement (balance sheet and income statement)\n"
        "- Please confirm if the goods being imported are subject to any "
        "anti-dumping and/or countervailing duties."
    )
    result = classify_message(
        message(
            body,
            subject="RE: [BOND-2026-0192] Inquiry - Continuous Customs Bond",
            attachments=[
                _a("CA Shea.Customs Bond Application.pdf", "bond"),
                _a("Personal Financial Form.xlsx", "application"),
            ],
        )
    )
    assert result.label == "form_request"


def test_form_request_extracts_material_checklist():
    """form_request 应识别出代理商要求的具体材料清单（申请表/财务/股权/AD-CVD/个人财务）。"""
    body = (
        "In order to proceed, the forms and other information we would need are:\n"
        "- Customs Bond application thoroughly completed and signed.\n"
        "- Breakdown of ownership percentage for the company\n"
        "- Personal Financial Statement for all owners and spouses\n"
        "- Current business financial statement (balance sheet and income statement)\n"
        "- Please confirm if the goods are subject to any anti-dumping and/or countervailing duties."
    )
    result = classify_message(
        message(
            body,
            subject="RE: [BOND-2026-0192] Inquiry - Continuous Customs Bond",
            attachments=[_a("CA Shea.Customs Bond Application.pdf", "bond")],
        )
    )
    assert result.label == "form_request"
    materials = result.slots.get("materials", [])
    assert "application" in materials
    assert "personal_financial" in materials
    assert "financial_statement" in materials
    assert "ownership" in materials
    assert "ad_cvd" in materials


def test_complete_and_return_attached_application_is_form_request():
    """BondExchange 案例（BOND-2026-0646）回归：祈使句 "Complete and return the
    attached application"（无 please）+ 附件名含 bond，必须判 form_request 而非
    bond_delivered。"""
    body = (
        "Thank you for your request for a $50k Continuous Customs Import Bond. "
        "To proceed with your quote please provide the following information:\n"
        "Complete and return the attached application\n"
        "2026 income statement and balance sheet\n"
        "Advise on ownership breakdown if more than one\n"
        "Are the goods imported by the principal subject to antidumping or countervailing duties?"
    )
    result = classify_message(
        message(
            body,
            subject="Re: [BOND-2026-0646] Inquiry - Continuous Customs Bond",
            attachments=[_a("Bond Application.pdf", "bond")],
        )
    )
    assert result.label == "form_request"
    materials = result.slots.get("materials", [])
    assert "application" in materials
    assert "financial_statement" in materials
    assert "ownership" in materials
    assert "ad_cvd" in materials


def test_bond_attachment_without_executed_signal_not_bond_delivered():
    """附件 doc_type=bond 但正文无「已签发/交付」信号 → 不判 bond_delivered。

    这是误判根因修复：空白申请表文件名常含 bond（如 "Customs Bond.pdf"），
    只有正文明确表示 executed/issued bond 才算「Bond 已送达」。
    """
    result = classify_message(
        message(
            "Please see the attached document.",
            subject="Re: [BOND-2026-0646] bond application",
            attachments=[_a("Continuous Bond.pdf", "bond")],
        )
    )
    assert result.label != "bond_delivered"


def test_delivered_bond_without_request_body_still_bond_delivered():
    """真正交付 Bond 的邮件（无填表要求正文）仍应判 bond_delivered。"""
    result = classify_message(
        message(
            "Please find attached the executed continuous bond for your records.",
            subject="Bond copy for Sunrise Home Goods",
            attachments=[_a("Continuous_Bond_0427.pdf", "bond")],
        )
    )
    assert result.label == "bond_delivered"


def test_need_attached_application_is_form_request_even_with_bond_attachment():
    """Surety One 案例（BOND-2026-0214）回归：正文 "we will need the attached
    application"（含重复 will need 的笔误）+ 空白 bond.pdf 附件——必须判
    form_request，不能因为附件名含 bond 就判 bond_delivered。"""
    body = (
        "Thank you for your interest in our bonding company's support of this "
        "need, Chanrathana.\n\n"
        "In order to quote you we will need will need the attached application "
        "and the items at the bottom of page three. ALL required items listed "
        "on the application must be submitted or the application will be declined."
    )
    result = classify_message(
        message(
            body,
            subject="Re: [BOND-2026-0214] Inquiry - Continuous Customs Bond",
            attachments=[
                _a("bond.pdf", "bond"),
                _a("cbp5106.pdf", "application"),
                _a("poa.pdf", "poa"),
            ],
        )
    )
    assert result.label == "form_request"


def test_accept_payment_via_is_not_payment_signal():
    """签名里的付款方式说明不应触发发票判定。"""
    result = extract_payment_info(
        message(
            "Our annual bond fee is $650 per year.\n\nWe accept payment via PayCargo.",
            subject="RE: Inquiry",
        )
    )
    assert result is None


def test_signature_paycargo_link_is_not_invoice():
    """BOND-2026-1737 回归：代理反问"你从哪拿到我们的信息"，签名里有
    "To make payments click below: PayCargo 链接"——正文无任何收款动作，
    绝不能判成 invoice 并伪造一张 $5000 发票。"""
    body = (
        "Hello\n\n"
        "Please let us know where you obtained our information\n\n"
        "Thank You\n\n"
        "Gerald R.\n"
        "J.J. BOLL ASSOCIATES, INC.\n"
        "To make payments click below:\n"
        "https://shared.outlook.inky.com/link?domain=paycargo\n"
        "** J.J. BOLL ASSOCIATES A WELL-ESTABLISHED C-TPAT CERTIFIED COMPANY **"
    )
    result = extract_payment_info(message(body, subject="Re: [BOND-2026-1737] Inquiry"))
    assert result is None
    assert classify_message(message(body, subject="Re: [BOND-2026-1737] Inquiry")).label == "unclear"


def test_advisory_pay_your_invoice_by_due_date_is_not_invoice():
    """BOND-2026-1280 回归：代理报价信（$100 服务费 + $600 连续保证金），
    页脚 ADVISORIES 里有 "Pay your Invoice by the Due Date" 条款——
    这是报价，不是发票。"""
    body = (
        "Hello Cynthia,\n\n"
        "Our service for applying for a continuous bond application: $100.00 (non-refundable).\n"
        "Continuous Bond: $600 for one year, $900 for two years.\n\n"
        "ADVISORIES:\n"
        "- Pay your Invoice by the Due Date: It is very important that you pay our "
        "invoices by the due date. Unless otherwise explicitly agreed in writing...\n"
        "- Checks as a Payment Method: Starting June 01, 2022, CBS will no longer "
        "accept checks as a payment method.\n"
    )
    result = extract_payment_info(message(body, subject="Re: [BOND-2026-1280] Inquiry"))
    assert result is None
    assert classify_message(message(body, subject="Re: [BOND-2026-1280] Inquiry")).label == "quote_reply"


def test_quote_amount_sums_service_fee_and_one_year_premium():
    """BOND-2026-1280 回归（报价金额根修）：Robert 邮件报价拆成
    "$100 服务费 + $600 一年保费（$900 两年档）"——首年总支出必须是
    100 + 600 = 700，绝不能只取第一项 $100，也不能把两年档 $900 计入。"""
    body = (
        "Hello Cynthia,\n\n"
        "Our service for applying for a continuous bond application: $100.00 "
        "(non-refundable).\n"
        "Continuous Bond: $600 for one year, $900 for two years.\n\n"
        "Processing Time: 1-5 business days.\n"
    )
    result = classify_message(message(body, subject="Re: [BOND-2026-1280] Inquiry"))
    assert result.label == "quote_reply"
    assert result.slots["amount"] == Decimal("700")
    assert result.slots["currency"] == "USD"


def test_quote_amount_two_year_option_only_not_counted():
    """只有两年档报价行时不计入首年支出（退回全文兜底取值）。"""
    body = "Our two year term: $900 for two years.\nPlease advise."
    result = classify_message(message(body, subject="Re: [BOND-2026-0142] Quote"))
    assert result.label == "quote_reply"
    # 两年档不是首年支出，兜底取全文第一个带符号金额也会拿到 900——
    # 但该行有 bond/fee 类关键词吗？没有 → 走 _find_amount 兜底
    assert result.slots["amount"] == Decimal("900")


def test_premium_only_quote_still_single_amount():
    """常规单金额报价（premium $750）不受求和逻辑影响。"""
    result = classify_message(
        message("Yes, we can write the continuous bond for $750.", subject="Bond quote")
    )
    assert result.label == "quote_reply"
    assert result.slots["amount"] == Decimal("750")


def test_quote_amount_ignores_bond_limit_captures_premium():
    """BOND-2026-4642 回归（报价解析根修）：正文先给 Bond 面额
    "$50,000 continuous Customs bond"（保额，不是保费），真正的保费与
    "premium" 跨行（"...it usually falls at $495."）——必须剔除面额、跨行捞回
    $495，而不是把 $50,000 当成报价（此前误算 $50,000 → 超审批线 block）。"""
    body = (
        "Hello,\n\n"
        "We can help with a $50,000 continuous Customs bond for your company.\n"
        "The exact premium depends on the surety.\n"
        "It usually falls at $495.\n"
    )
    result = classify_message(message(body, subject="Re: [BOND-2026-4642] Inquiry"))
    assert result.label == "quote_reply"
    assert result.slots["amount"] == Decimal("495")


def test_quote_amount_reads_bare_fee_number():
    """BOND-2026-4621 回归：保费被写成无 "$" 的光数字（"a continuous bond fee
    of 500(50K limit)"）也要识别为报价 500，不能因为缺 $ 就漏取金额。"""
    body = (
        "Option 1: Annual / Continuous Bond - valid for 1 year of shipping "
        "and a continuous bond fee of 500(50K limit).\n"
    )
    result = classify_message(message(body, subject="Re: [BOND-2026-4621] Inquiry"))
    assert result.label == "quote_reply"
    assert result.slots["amount"] == Decimal("500")


def test_quote_amount_options_mutually_exclusive_not_summed():
    """BOND-2026-4621 回归（方案互斥根修）：报价信给出 Option 1 年度连续保函
    与 Option 2 单次保函（含 ISF/加急等条件费）——两方案互斥，不能求和；
    首年支出应取 Option 1 的 $500，而不是 500+65+75+35=675。"""
    body = (
        "Dear Jennifer\n\n"
        "Customs Bond:\n"
        "Option 1: Annual / Continuous Bond - This is valid for 1 year of "
        "shipping and a continuous bond fee of 500(50K limit)\n"
        "Option 2: A Single Entry bond - This is valid for 1 shipment and the "
        "single entry fee is computed based on duty charges and commercial "
        "value. (Commercial Value + Duties x 0.65 / 100), min $65. In addition, "
        "ISF bond of $75 will apply in order to file ISF for this shipment.\n\n"
        "Advancement Fee: $35 (if we need to advance destination charges).\n"
    )
    result = classify_message(message(body, subject="Re: [BOND-2026-4621] Inquiry"))
    assert result.label == "quote_reply"
    assert result.slots["amount"] == Decimal("500")


def test_quote_reply_detects_questions():
    """报价信里对方提出的问题必须被检测出来（供草稿逐题作答）。"""
    body = (
        "Our service for applying for a continuous bond application: $100.00.\n"
        "Continuous Bond: $600 for one year.\n\n"
        "Yes, before proceeding, can you please help me with the following:\n"
        "- the beneficial ownership of your company, and the US status of its owners?\n"
        "- what kind of articles does your company import?\n"
        "- has your company previously applied for a continuous bond with another "
        "broker or surety before contacting us?\n"
    )
    result = classify_message(message(body, subject="Re: [BOND-2026-1280] Inquiry"))
    assert result.label == "quote_reply"
    questions = result.slots["questions"]
    assert "ownership" in questions
    assert "trade_profile" in questions
    assert "existing_bond" in questions


def test_wire_fraud_warning_in_signature_is_not_invoice():
    """BOND-2026-0752 回归：代理要求补充商品信息，签名防诈骗提示里有
    "do not send wire/ACH to any account number other than what we have
    listed directly on our invoice ... sending payment"——不是发票。"""
    body = (
        "Dear Amanuel,\n\n"
        "Please advise the commodity you are considering importing.\n"
        "Does the USA Importer have any USA employees or a USA presence?\n\n"
        "Sincerely,\n"
        "Bill Marston\n"
        "-Please do not send wire/ ACH to any account number other than what we have "
        "listed directly on our invoice. We will never send an email asking to send "
        "a wire to a new account. Please call to verify when sending payment-"
    )
    result = extract_payment_info(message(body, subject="RE: [BOND-2026-0752] Inquiry"))
    assert result is None
    assert classify_message(message(body, subject="RE: [BOND-2026-0752] Inquiry")).label == "unclear"


def test_premium_quote_with_payment_expectation_is_quote_reply():
    """BOND-2026-0713 回归：代理报价 "$50,000 bond premium is $500 + $75 filing
    fee + $250 setup fee ... We expect payment before filing with USCBP"——
    "we expect payment" 是付款预期不是收款动作，这是报价信。"""
    body = (
        "Good Morning,\n\n"
        "Thank you for your interest in our company. Just to be clear, we are a "
        "Customs Broker & a Freight Forwarding Company but we can assist you in "
        "obtaining your continuous bond. Before we can proceed,\n"
        "Can you please send us the following information for verification purposes: "
        "Articles of Formation, IRS EIN letter (CP575), W-9, principal ID, and the "
        "list of officers in your organization. To provide this service, we require "
        "a Power of Attorney authorizing us to file for your bond. The premium for a "
        "$50,000.00 bond is $500.00, plus a $75.00 filing fee and a $250.00 new "
        "customer setup fee. Approval from the Surety Company will probably take "
        "7-10 days once we submit the application. Once approved, we will file the "
        "bond with USCBP, usually within 24 hrs. We expect payment before filing "
        "with USCBP. Let us know if you have any questions.\n"
    )
    result = extract_payment_info(message(body, subject="Re: [BOND-2026-0713] Inquiry"))
    assert result is None
    assert classify_message(message(body, subject="Re: [BOND-2026-0713] Inquiry")).label in (
        "quote_reply",
        "form_request",
    )


def test_real_invoice_body_still_detected():
    """真发票正文（amount due / remit）仍必须识别为 invoice，不因收紧规则而漏判。"""
    result = extract_payment_info(
        message(
            "Please find attached our invoice.\nAmount due: $750.00\n"
            "Due date: 12/01/2026\nPlease remit payment via Zelle."
        )
    )
    assert result is not None
    assert result.amount == Decimal("750.00")


def test_total_due_with_amount_is_invoice():
    """极简发票正文只有 "Total due: $x" 一句也能兜底命中。"""
    result = extract_payment_info(message("Total due: $600.00", subject="Invoice"))
    assert result is not None
    assert result.amount == Decimal("600.00")


def test_link_form_requirement_goes_to_manual_review():
    """链接式填表需求（DocuSign/在线门户）：系统绝不代填，整单报请人工处理。

    铁律：对方不给可填附件、而是要求"点击链接在线填表"时，任何意图分支都不得
    自动处理——必须产出 link_form_manual 意图，生成人工处理草稿并推群提醒。
    """
    body = (
        "Thank you for your interest. To proceed, please complete the bond "
        "application online via the secure portal below:\n"
        "https://forms.example.com/bond-application/12345\n"
        "Once submitted, we will review within 1-2 business days."
    )
    result = classify_message(message(body, subject="Re: [BOND-2026-2001] Inquiry"))
    assert result.label == "link_form_manual"
    assert result.confidence >= 0.85
    assert "https://forms.example.com/bond-application/12345" in str(result.slots.get("url"))


def test_link_form_docusign_envelope_is_manual():
    """DocuSign 签署链接同样必须转人工。"""
    body = (
        "Please sign and complete the application electronically via DocuSign: "
        "https://na.docusign.net/Signing/EmailSign.aspx?t=abc123"
    )
    result = classify_message(message(body, subject="Application for signature"))
    assert result.label == "link_form_manual"


def test_attachment_based_form_request_not_flagged_as_link_form():
    """正常"填好附件表格寄回"路径不受影响：无在线填表动作语句时不误伤。"""
    body = (
        "In order to proceed, the forms and other information we would need are:\n"
        "- Customs Bond application thoroughly completed and signed.\n"
        "Please complete and return the attached application."
    )
    result = classify_message(
        message(
            body,
            subject="Re: [BOND-2026-0192] Inquiry",
            attachments=[_a("Customs Bond Application.pdf", "application")],
        )
    )
    assert result.label == "form_request"


def test_link_form_detection_requires_action_phrase():
    """只有 URL 出现在签名/付款说明里（无"在线填表"动作语句）不触发转人工。"""
    from autoemail.intent import detect_link_form_requirement

    body = "Our annual bond fee is $650.\nWe accept payment via PayCargo at https://app.paycargo.com/x"
    assert detect_link_form_requirement(body, "Re: Inquiry") is False


def test_link_form_manual_not_auto_sent():
    """link_form_manual 草稿绝不自动发送：auto_send 白名单必须排除该意图。"""
    from autoemail.state import AUTO_REPLY_INTENTS

    assert "link_form_manual" not in AUTO_REPLY_INTENTS
    # 生成草稿的意图集合包含它（会产出人工待办草稿供审核）
    from autoemail.drafts import SUPPORTED_INTENTS

    assert "link_form_manual" in SUPPORTED_INTENTS


def test_materials_already_provided_by_agent_is_not_form_request():
    """回归 f2a：对方在邮件里说"表格已填好随函附回"（他们交材料给我们），
    绝不能反向判成"我们要求对方填表"（form_request）。

    事故根因（草稿 #937/#938）：_FORM_REQUEST_BODY_RE 只看"材料关键词"，
    不区分"谁交材料"，导致把代理商交回的完整材料误判成我们索要材料，
    生成一封反向索要的复读草稿。
    """
    # 场景 1：completed and enclosed —— 对方已填好并附上
    result = classify_message(
        message(
            "Please find the completed application enclosed. "
            "We have also attached the signed POA.",
            subject="Re: [BOND-2026-0142] Bond application",
            attachments=[_a("Bond_Application_filled.pdf", "application")],
        )
    )
    assert result.label != "form_request", f"对方已交材料却被判成 {result.label}"

    # 场景 2：attached the completed application
    result = classify_message(
        message(
            "Attached is the completed application form for your review.",
            subject="Re: [BOND-2026-0142] Bond application",
        )
    )
    assert result.label != "form_request"

    # 场景 3：find attached + 空白申请表附件（无填表要求正文）→ 不判 form_request
    result = classify_message(
        message(
            "Please find attached.",
            subject="Re: [BOND-2026-0142] Bond application",
            attachments=[_a("Bond_Application.pdf", "application")],
        )
    )
    assert result.label != "form_request"

    # 反向保障：对方"要求我们填表"的正常 form_request 不受影响
    result = classify_message(
        message(
            "Please complete and return the attached application.",
            subject="Re: [BOND-2026-0142] Bond application",
            attachments=[_a("Bond_Application_blank.pdf", "application")],
        )
    )
    assert result.label == "form_request"
