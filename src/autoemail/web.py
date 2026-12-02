"""本地网页审核台：查看 case、草稿、审计和 LLM 统计，并支持草稿编辑/拒绝/批准。

服务默认只监听 127.0.0.1（可设 AUTOEMAIL_WEB_HOST=0.0.0.0 开放给局域网）；批准前会检查 SMTP 配置，避免把草稿误标为失败。
"""
from __future__ import annotations

import html
import json
import sys
import webbrowser
import zlib
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import audit
from .channels.imap import ImapSmtpChannel
from .compliance import format_evidence
from .config import settings
from .db import get_session
from .documents import DOC_LABELS, missing_documents, save_document
from .drafts import approve_draft, edit_draft, reject_draft
from .envfile import update_env
from .feishu_import import import_commission_from_feishu
from .initiate import missing_commission_fields, start_case
from .invoices import mark_paid
from .mailcheck import check_imap, check_smtp
from .reprocess import reprocess_message
from .state import set_auto_mode
from .textutil import normalize_text
from .models import (
    Agent,
    Attachment,
    AuditEvent,
    Case,
    Commission,
    CommissionImport,
    CommissionKnowledge,
    ComplianceRun,
    Draft,
    DRAFT_SENT,
    EmailBlocklist,
    FollowUpTask,
    FOLLOWUP_PENDING,
    FOLLOWUP_RUNNING,
    FormTypeRegistry,
    INVOICE_UNPAID,
    Invoice,
    Message,
    Quote,
    SendLedger,
    Thread,
    utcnow,
)

CSS = """
:root{--bg:#f3f5f9;--card:#fff;--line:#e4e8ef;--text:#1e293b;--muted:#64748b;
--accent:#2563eb;--ok:#059669;--warn:#b45309;--bad:#dc2626;
--side:#0f172a;--radius:12px;--shadow:0 1px 2px rgba(15,23,42,.05),0 1px 3px rgba(15,23,42,.06)}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--text);
font:14px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif}
::selection{background:#bfdbfe}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
/* ---------- 侧边导航 ---------- */
#nav-toggle{display:none}
.sidebar{position:fixed;top:0;left:0;bottom:0;width:232px;background:var(--side);color:#94a3b8;
display:flex;flex-direction:column;z-index:50;transition:transform .2s ease}
.brand{display:flex;align-items:center;gap:11px;padding:18px 16px 15px;border-bottom:1px solid #1e293b;flex:none}
.logo{width:34px;height:34px;border-radius:9px;background:linear-gradient(135deg,#3b82f6,#1d4ed8);
color:#fff;font-weight:700;font-size:16px;display:flex;align-items:center;justify-content:center;flex:none}
.brand-text{display:flex;flex-direction:column;line-height:1.3;min-width:0}
.brand-text b{color:#f1f5f9;font-size:14px;font-weight:650;white-space:nowrap}
.brand-text i{color:#64748b;font-size:11px;font-style:normal}
.sidebar nav{flex:1;overflow-y:auto;padding:6px 12px 16px;scrollbar-width:thin;scrollbar-color:#334155 transparent}
.sidebar nav::-webkit-scrollbar{width:6px}
.sidebar nav::-webkit-scrollbar-thumb{background:#334155;border-radius:3px}
.nav-group{margin-top:16px}
.nav-title{font-size:11px;color:#475569;letter-spacing:.1em;padding:0 10px 6px;font-weight:600}
a.side-link{display:flex;align-items:center;gap:10px;padding:8px 10px;border-radius:8px;color:#94a3b8;
text-decoration:none;font-size:13.5px;margin-bottom:2px;position:relative;transition:background .12s,color .12s}
a.side-link svg{width:16px;height:16px;flex:none;opacity:.9}
a.side-link:hover{background:#1e293b;color:#e2e8f0;text-decoration:none}
a.side-link.active{background:linear-gradient(90deg,rgba(37,99,235,.32),rgba(37,99,235,.1));color:#fff;font-weight:600}
a.side-link.active::before{content:"";position:absolute;left:-12px;top:7px;bottom:7px;width:3px;border-radius:2px;background:#3b82f6}
.side-foot{padding:13px 16px;border-top:1px solid #1e293b;font-size:12px;color:#64748b;display:flex;align-items:center;gap:8px;flex:none}
.gate-dot{width:8px;height:8px;border-radius:50%;background:#10b981;box-shadow:0 0 0 3px rgba(16,185,129,.18);flex:none}
.scrim{display:none;position:fixed;inset:0;background:rgba(15,23,42,.5);z-index:45;border:none;cursor:pointer}
.nav-btn{display:none;position:fixed;top:12px;left:12px;z-index:46;width:40px;height:40px;border-radius:10px;
background:#0f172a;color:#e2e8f0;align-items:center;justify-content:center;box-shadow:var(--shadow);cursor:pointer}
.nav-btn svg{width:20px;height:20px}
main{margin-left:232px;padding:26px 32px 80px}
@media (min-width:1500px){main{padding:26px max(32px,calc((100vw - 232px - 1240px)/2)) 80px}}
/* ---------- 页头 ---------- */
.page-head{display:flex;align-items:flex-end;justify-content:space-between;gap:16px;flex-wrap:wrap;margin:0 0 18px}
.page-head h1{margin:0}
.ph-desc{margin:6px 0 0;color:var(--muted);font-size:13px;max-width:780px}
.ph-desc b{color:var(--text)}
.ph-actions{display:flex;gap:8px;flex:none;align-items:center}
.ph-actions a{text-decoration:none}
.crumbs{font-size:12.5px;color:var(--muted);margin-bottom:10px}
.crumbs a{color:var(--accent);font-weight:500}
.tabs{display:flex;gap:4px;flex-wrap:wrap;margin:0 0 16px;background:var(--card);border:1px solid var(--line);
border-radius:10px;padding:4px;width:max-content;max-width:100%;box-shadow:var(--shadow)}
.tabs a{padding:6px 14px;border-radius:7px;color:var(--muted);font-size:13px;font-weight:500;text-decoration:none;white-space:nowrap}
.tabs a:hover{color:var(--text);background:#f1f5f9;text-decoration:none}
.tabs a.active{background:var(--accent);color:#fff}
.tabs a .count{margin-left:6px;font-size:11px;background:rgba(100,116,139,.16);padding:1px 7px;border-radius:999px;font-variant-numeric:tabular-nums}
.tabs a.active .count{background:rgba(255,255,255,.24);color:#fff}
.jump{margin:0 0 18px;font-size:13px}
.jump a{margin-right:14px}
section{scroll-margin-top:16px}
h1{font-size:22px;font-weight:700;letter-spacing:-.01em;margin:0 0 16px}
h2{font-size:15.5px;font-weight:650;margin:26px 0 10px;scroll-margin-top:16px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:16px 18px;box-shadow:var(--shadow)}
.card .num{font-size:26px;font-weight:700;margin-top:4px;font-variant-numeric:tabular-nums;letter-spacing:-.02em}
.card .label{color:var(--muted);font-size:12.5px;font-weight:500}
table{width:100%;border-collapse:separate;border-spacing:0;background:var(--card);border:1px solid var(--line);
border-radius:var(--radius);overflow:hidden;box-shadow:var(--shadow)}
th,td{text-align:left;padding:10px 13px;border-bottom:1px solid var(--line);vertical-align:top}
th{background:#f8fafc;color:var(--muted);font-weight:600;font-size:12px;white-space:nowrap}
tr:last-child td{border-bottom:none}
tbody tr:hover td{background:#f8fafc}
.muted{color:var(--muted)}
pre{background:#0f172a;color:#e2e8f0;padding:15px 16px;border-radius:10px;overflow:auto;white-space:pre-wrap;
word-break:break-word;font:12.5px/1.6 ui-monospace,Consolas,monospace}
.tag{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:500;background:#eef2ff;color:#3730a3;white-space:nowrap}
.tag.pending,.tag.unpaid{background:#fef3c7;color:#92400e}
.tag.blocked,.tag.failed,.tag.lost{background:#fee2e2;color:#b91c1c}
.tag.sent,.tag.paid{background:#d1fae5;color:#047857}
.tag.rejected,.tag.closed{background:#f1f5f9;color:#475569}
.tag.init{background:#e0f2fe;color:#0369a1}
.tag.quoted,.tag.quoted_out{background:#e0e7ff;color:#4338ca}
.tag.materials_requested,.tag.bond_received{background:#dbeafe;color:#1d4ed8}
.tag.invoiced{background:#fae8ff;color:#86198f}
.tag.filled{background:#fef9c3;color:#854d0e;border:1px solid #fde047}
.kv{display:grid;grid-template-columns:150px 1fr;gap:7px 18px;background:var(--card);border:1px solid var(--line);
border-radius:var(--radius);padding:16px 18px;box-shadow:var(--shadow)}
.kv dt{color:var(--muted);font-size:12.5px}
.kv dd{margin:0;min-width:0;word-break:break-word}
ul.reasons{margin:0;padding-left:18px}
.alert{padding:11px 15px;border-radius:10px;background:#fffbeb;color:#92400e;border:1px solid #fcd34d;margin:12px 0;font-size:13.5px}
.alert.ok{background:#ecfdf5;color:#065f46;border-color:#6ee7b7}
.alert.error{background:#fef2f2;color:#991b1b;border-color:#fca5a5}
form{margin:0 0 18px}
label{display:block;margin:10px 0 5px;color:var(--muted);font-size:12.5px;font-weight:500}
input[type=text],input[type=email],input[type=password],textarea,select{width:100%;padding:8px 11px;
border:1px solid var(--line);border-radius:8px;font:inherit;background:#fff;color:var(--text);
transition:border-color .12s,box-shadow .12s}
input:focus,textarea:focus,select:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px rgba(37,99,235,.13)}
button{padding:8px 16px;border:1px solid transparent;border-radius:8px;background:var(--accent);color:#fff;
font:inherit;font-weight:500;cursor:pointer;transition:background .12s}
button:hover{background:#1d4ed8}
button.danger{background:#dc2626}
button.danger:hover{background:#b91c1c}
button:focus-visible,a:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:6px}
a.btn-mini{display:inline-block;text-decoration:none;border:1px solid var(--line);background:var(--card);color:var(--text);cursor:pointer}
a.btn-mini:hover{text-decoration:none;border-color:var(--accent);color:var(--accent)}
.btn-mini{padding:5px 12px;font-size:12px;border-radius:7px;font-weight:500}
.btn-mini.ghost{background:#fff;color:var(--text);border-color:var(--line)}
.btn-mini.ghost:hover{background:#fff;border-color:var(--accent);color:var(--accent)}
.row{display:flex;gap:16px;flex-wrap:wrap}
.row>div{flex:1 1 220px;min-width:0}
.panel{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:20px;margin-bottom:18px;box-shadow:var(--shadow)}
.panel h3{margin:16px 0 8px;font-size:14px}
textarea{min-height:260px;resize:vertical;font:12.5px/1.6 ui-monospace,Consolas,monospace}
.hero{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;
background:linear-gradient(120deg,#1e3a8a,#2563eb 55%,#3b82f6);border-radius:14px;padding:22px 26px;
color:#fff;margin-bottom:22px;box-shadow:0 6px 20px rgba(37,99,235,.25)}
.hero h1{color:#fff;margin:0;font-size:20px}
.hero p{margin:5px 0 0;color:#bfdbfe;font-size:13px}
.hero button{background:#fff;color:#1d4ed8;font-weight:600;font-size:15px;padding:11px 26px;
border-radius:10px;box-shadow:0 2px 10px rgba(0,0,0,.25)}
.hero button:hover{background:#eff6ff}
a.card{display:block;color:inherit;text-decoration:none;transition:box-shadow .15s,border-color .15s}
a.card:hover{text-decoration:none;box-shadow:0 4px 14px rgba(37,99,235,.14);border-color:var(--accent)}
/* 合规预警页 */
.cmp-card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:16px 18px;margin-bottom:14px;box-shadow:var(--shadow)}
.cmp-card.reject{border-left:4px solid #dc2626}
.cmp-card.review{border-left:4px solid #d97706}
.cmp-card.pass{border-left:4px solid #10b981}
.cmp-head{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px}
.cmp-head .case-no{font-weight:650;font-size:15px}
.cmp-meta{color:var(--muted);font-size:12px;margin-left:auto}
.cmp-rule{display:flex;gap:10px;padding:9px 12px;border-radius:8px;background:#f8fafc;
border:1px solid var(--line);margin-top:8px;font-size:13px;align-items:flex-start}
.cmp-rule .rid{font-family:ui-monospace,Consolas,monospace;font-weight:600;white-space:nowrap}
.cmp-rule .fix{color:var(--muted);margin-top:2px}
.cmp-rule .basis{color:var(--muted);font-size:12px;margin-top:2px}
.sev{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;white-space:nowrap;font-weight:500}
.sev.blocker{background:#fee2e2;color:#991b1b}
.sev.warning{background:#fef3c7;color:#92400e}
.sev.info{background:#e5e7eb;color:#374151}
.origin-chip{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;
background:#eef2ff;color:#3730a3}
.top-rules{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:14px;margin-bottom:18px}
.top-rule{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:12px 16px;font-size:13px;box-shadow:var(--shadow)}
.top-rule .n{font-size:20px;font-weight:700;font-variant-numeric:tabular-nums}
.subtabs{margin:10px 0 16px}
.subtabs a{display:inline-block;padding:4px 12px;border:1px solid var(--line);border-radius:999px;
margin-right:8px;font-size:13px;color:var(--muted);background:var(--card);text-decoration:none}
.subtabs a.active{background:#1d4ed8;color:#fff;border-color:#1d4ed8}
.subtabs a:hover{text-decoration:none;border-color:var(--accent)}
.steps{display:flex;gap:0;background:var(--card);border:1px solid var(--line);border-radius:var(--radius);
padding:16px 12px;margin-bottom:18px;overflow-x:auto;box-shadow:var(--shadow)}
.step{flex:1;min-width:90px;text-align:center;position:relative;color:var(--muted);font-size:12px}
.step .dot{width:26px;height:26px;border-radius:50%;background:#e5e7eb;color:#6b7280;
display:inline-flex;align-items:center;justify-content:center;font-size:13px;margin-bottom:6px;position:relative;z-index:1}
.step:not(:last-child)::after{content:"";position:absolute;top:13px;left:calc(50% + 15px);
width:calc(100% - 30px);height:2px;background:#e5e7eb}
.step.done{color:var(--ok)}
.step.done .dot{background:#d1fae5;color:var(--ok)}
.step.done:not(:last-child)::after{background:#6ee7b7}
.step.now{color:var(--accent);font-weight:600}
.step.now .dot{background:var(--accent);color:#fff}
.wait{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;background:#f0f9ff;color:#0369a1}
.flow{display:flex;gap:12px;margin:0 0 20px;flex-wrap:wrap}
.flow .fstep{flex:1;min-width:210px;background:var(--card);border:1px solid var(--line);border-radius:var(--radius);
padding:14px 16px;box-shadow:var(--shadow)}
.flow .fstep b{display:inline-flex;width:24px;height:24px;border-radius:50%;background:var(--accent);color:#fff;
align-items:center;justify-content:center;margin-right:8px;font-size:13px;vertical-align:middle}
.flow .fstep h4{display:inline;font-size:14px;margin:0;vertical-align:middle}
.flow .fstep p{margin:8px 0 0;font-size:12px;color:var(--muted)}
.stitle{font-size:15px;margin:0 0 12px}
.stitle b{display:inline-flex;width:26px;height:26px;border-radius:50%;background:var(--accent);color:#fff;
align-items:center;justify-content:center;font-size:14px;margin-right:9px;vertical-align:middle}
.doc-ok{color:var(--ok);font-weight:600}
.doc-miss{color:var(--bad);font-weight:600}
.ready{display:inline-block;padding:3px 11px;border-radius:999px;font-size:12px;font-weight:600}
.ready.yes{background:#d1fae5;color:var(--ok)}
.ready.no{background:#fee2e2;color:var(--bad)}
.picker{position:relative}
.picker input[type=text]{width:100%}
.picker-list{display:none;position:absolute;top:calc(100% + 4px);left:0;right:0;max-height:280px;overflow-y:auto;
background:#fff;border:1px solid var(--line);border-radius:8px;z-index:60;box-shadow:0 8px 24px rgba(15,23,42,.14)}
.picker-list.open{display:block}
.picker-item{padding:9px 14px;font-size:13px;cursor:pointer;display:flex;justify-content:space-between;gap:12px}
.picker-item:hover{background:#eff6ff}
.picker-item .pmuted{color:var(--muted);font-size:12px}
.picker-empty{padding:12px 14px;font-size:13px;color:var(--muted)}
.picker input.selected{border-color:var(--ok);background:#f0fdf4}
.comm-group{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);margin-bottom:16px;
overflow:hidden;transition:box-shadow .15s;box-shadow:var(--shadow)}
.comm-group:hover{box-shadow:0 3px 14px rgba(15,23,42,.09)}
.comm-head{display:flex;align-items:center;gap:12px;padding:12px 16px;border-bottom:1px solid var(--line);
background:linear-gradient(180deg,#fbfcfe,#f6f8fb)}
.comm-avatar{width:36px;height:36px;border-radius:9px;display:flex;align-items:center;justify-content:center;
color:#fff;font-weight:700;font-size:14px;flex:none;letter-spacing:.5px}
.comm-name{font-weight:650;font-size:14.5px}
.comm-mail{color:var(--muted);font-size:12px;margin-top:1px}
.comm-meta{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.comm-count{flex:none;font-size:12px;color:var(--accent);background:#eff6ff;border:1px solid #dbeafe;
padding:2px 10px;border-radius:999px;font-weight:600}
.comm-group table{margin:0;border:none;border-radius:0;box-shadow:none}
.comm-group table thead th{background:#fafbfc;border-top:none}
.comm-empty{padding:14px 16px;color:var(--muted);font-size:13px}
details.section{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);margin-bottom:10px;
overflow:hidden;box-shadow:var(--shadow)}
details.section>summary{cursor:pointer;padding:12px 16px;font-weight:600;font-size:14px;list-style:none;display:flex;align-items:center;gap:8px;user-select:none;color:var(--text)}
details.section>summary:hover{background:#f8fafc}
details.section>summary::before{content:"▸";transition:transform .15s;color:var(--muted);font-size:12px}
details.section[open]>summary::before{transform:rotate(90deg)}
details.section>summary .cnt{margin-left:auto;font-size:12px;color:var(--muted);font-weight:500;background:#f1f5f9;padding:1px 9px;border-radius:999px}
details.section .body{padding:0 16px 14px}
details.section .body table{margin:0;border:none;box-shadow:none}
details.section .body table th{background:#fafbfc}
details.section>summary .comm-avatar{width:28px;height:28px;font-size:12px;border-radius:7px;flex:none}
details.section>summary .comm-meta{display:flex;flex-direction:column;min-width:0;flex:1}
details.section>summary .comm-name{font-size:14px;font-weight:650;line-height:1.3}
details.section>summary .comm-mail{font-size:11px;color:var(--muted);font-weight:400}
.comm-list{display:flex;flex-direction:column;gap:10px}
a.comm-card{display:flex;align-items:center;gap:14px;padding:18px 20px;background:var(--card);border:1px solid var(--line);
border-radius:var(--radius);color:inherit;text-decoration:none;transition:box-shadow .15s,border-color .15s;box-shadow:var(--shadow)}
a.comm-card:hover{box-shadow:0 4px 18px rgba(15,23,42,.1);border-color:var(--accent);text-decoration:none}
a.comm-card .comm-avatar{width:46px;height:46px;font-size:16px;flex:none;border-radius:10px}
a.comm-card .comm-meta{display:flex;flex-direction:column;min-width:0;flex:1}
a.comm-card .comm-name{font-size:16px;font-weight:650;color:var(--text);line-height:1.3}
a.comm-card .comm-mail{font-size:12px;color:var(--muted);font-weight:400;margin-top:2px}
a.comm-card .comm-count{flex:none;font-size:12px;color:var(--accent);background:#eff6ff;border:1px solid #dbeafe;padding:3px 12px;border-radius:999px;font-weight:600}
a.comm-card .arrow{flex:none;color:var(--muted);font-size:18px}
tr.has-filled{background:#fefce8}
tr.has-filled:hover td{background:#fef9c3}
.searchbar{display:flex;gap:10px;margin:14px 0;max-width:520px}
.searchbar input{flex:1}
/* ---------- 响应式 ---------- */
@media (max-width:960px){
.sidebar{transform:translateX(-100%);box-shadow:0 0 40px rgba(0,0,0,.35)}
#nav-toggle:checked ~ .sidebar{transform:translateX(0)}
#nav-toggle:checked ~ .scrim{display:block}
.nav-btn{display:inline-flex}
main{margin-left:0;padding:70px 16px 60px}
.steps .step{min-width:76px}
.page-head{align-items:flex-start}
}
"""


def _e(value: object) -> str:
    if value is None:
        return '<span class="muted">—</span>'
    return html.escape(str(value))


def _evidence_note(evidence: object) -> str:
    """合规规则证据 → 可定位后缀（如"（定位：缺失=EIN_LETTER）"）；无证据返回空串。"""
    detail = format_evidence(evidence if isinstance(evidence, dict) else None)
    return f"（定位：{detail}）" if detail else ""


def _fmt_dt(value: datetime | None) -> str:
    if value is None:
        return "—"
    return value.strftime("%Y-%m-%d %H:%M:%S")


def _tag(status: str) -> str:
    return f'<span class="tag {_e(status)}">{_e(status)}</span>'


def _mime_for(name: str) -> str:
    suffix = Path(name).suffix.lower()
    return {
        ".pdf": "application/pdf",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".txt": "text/plain; charset=utf-8",
        ".csv": "text/csv; charset=utf-8",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".xls": "application/vnd.ms-excel",
        ".doc": "application/msword",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".eml": "message/rfc822",
    }.get(suffix, "application/octet-stream")


def _attachment_links(session: Session, message_id: int) -> str:
    """渲染一条邮件记录的附件为可点击链接（含大小）。"""
    rows = session.scalars(
        select(Attachment).where(Attachment.message_id == message_id).order_by(Attachment.id)
    ).all()
    if not rows:
        return '<span class="muted">—</span>'
    parts = []
    for att in rows:
        size = att.size or 0
        parts.append(
            f'<a href="/attachment/{att.id}" target="_blank" title="{_e(att.filename)}">'
            f'{_e(att.filename)}</a> <span class="muted">({_e(_human_size(size))})</span>'
        )
    return "<br>".join(parts)


def _human_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / 1024 / 1024:.1f} MB"


_ICONS = {
    "dashboard": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7.5" height="7.5" rx="1.5"/><rect x="13.5" y="3" width="7.5" height="7.5" rx="1.5"/><rect x="3" y="13.5" width="7.5" height="7.5" rx="1.5"/><rect x="13.5" y="13.5" width="7.5" height="7.5" rx="1.5"/></svg>',
    "stats": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M5 20v-8M12 20V4M19 20v-5"/></svg>',
    "commissions": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 21V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v16"/><path d="M3 21h18"/><path d="M9 7h1.5M13.5 7H15M9 11h1.5M13.5 11H15M9 15h1.5M13.5 15H15"/></svg>',
    "inquiry": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M22 2 11 13"/><path d="M22 2 15 22l-4-9-9-4Z"/></svg>',
    "cases": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/></svg>',
    "drafts": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/></svg>',
    "invoices": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3h12v18l-3-2-3 2-3-2-3 2Z"/><path d="M10 8h4M10 12h4"/></svg>',
    "compliance": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l7 3v5c0 4.6-3 8.4-7 10-4-1.6-7-5.4-7-10V6Z"/><path d="m9 12 2 2 4-4"/></svg>',
    "llm": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12h4l2-7 4 14 2-7h6"/></svg>',
    "settings": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 8h8M18 8h2M4 16h2M12 16h8"/><circle cx="15" cy="8" r="2.2"/><circle cx="9" cy="16" r="2.2"/></svg>',
}

NAV_GROUPS = [
    ("工作台", [
        ("dashboard", "/", "看板"),
        ("stats", "/stats", "检测中台"),
    ]),
    ("业务流程", [
        ("commissions", "/commissions", "委托公司"),
        ("inquiry", "/inquiry", "发起询价"),
        ("cases", "/cases", "Case 案件"),
        ("drafts", "/drafts", "草稿审核"),
        ("invoices", "/invoices", "发票"),
    ]),
    ("质量与系统", [
        ("compliance", "/compliance", "合规预警"),
        ("llm", "/llm", "LLM 观察"),
        ("settings", "/settings", "设置"),
    ]),
]


def _layout(title: str, active: str, content: str) -> str:
    groups = []
    for group_name, items in NAV_GROUPS:
        links = "".join(
            f'<a href="{href}" class="side-link{" active" if key == active else ""}">'
            f"{_ICONS[key]}<span>{label}</span></a>"
            for key, href, label in items
        )
        groups.append(
            f'<div class="nav-group"><div class="nav-title">{group_name}</div>{links}</div>'
        )
    nav_html = "".join(groups)
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_e(title)} · Bond Agent</title><style>{CSS}</style></head>
<body>
<input type="checkbox" id="nav-toggle">
<aside class="sidebar">
<div class="brand"><span class="logo">B</span><span class="brand-text"><b>Bond 邮件 Agent</b><i>人工审核台</i></span></div>
<nav>{nav_html}</nav>
<div class="side-foot"><span class="gate-dot"></span><span>发送前需人工批准</span></div>
</aside>
<label class="scrim" for="nav-toggle" aria-hidden="true"></label>
<main>{content}</main>
<label class="nav-btn" for="nav-toggle" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M4 7h16M4 12h16M4 17h16"/></svg></label>
<script>
// 操作人只需填一次，之后所有表单自动带上
(function() {{
  var saved = localStorage.getItem("autoemail.reviewer") || "";
  document.querySelectorAll('input[name=reviewer]').forEach(function(el) {{
    if (!el.value) el.value = saved;
    el.addEventListener("change", function() {{ localStorage.setItem("autoemail.reviewer", el.value.trim()); }});
  }});
  document.querySelectorAll("form").forEach(function(f) {{
    f.addEventListener("submit", function() {{
      var el = f.querySelector('input[name=reviewer]');
      if (el && el.value.trim()) localStorage.setItem("autoemail.reviewer", el.value.trim());
    }});
  }});
}})();
</script>
</body></html>"""


def _page_header(title: str, desc: str = "", actions: str = "") -> str:
    """统一页头：标题 + 一句话说明 + 右侧动作按钮（title/desc 可含已转义 HTML）。"""
    desc_html = f'<p class="ph-desc">{desc}</p>' if desc else ""
    actions_html = f'<div class="ph-actions">{actions}</div>' if actions else ""
    return (
        '<div class="page-head">'
        f'<div class="ph-main"><h1>{title}</h1>{desc_html}</div>'
        f"{actions_html}</div>"
    )


def _jump_links(items: list[tuple[str, str]]) -> str:
    """页内锚点快速跳转链接组（label, #anchor）。"""
    return "".join(f'<a class="btn-mini ghost" href="#{anchor}">{_e(label)}</a>' for label, anchor in items)


def _table(headers: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return '<p class="muted">暂无数据</p>'
    head = "".join(f"<th>{_e(item)}</th>" for item in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _section(title: str, body: str, count: int | None = None, *, open_: bool = False) -> str:
    """折叠分区：默认收起，open_ 为 True 时展开。count 显示在标题右侧。"""
    open_attr = " open" if open_ else ""
    cnt = f'<span class="cnt">{count}</span>' if count is not None else ""
    return (
        f'<details class="section"{open_attr}>'
        f"<summary>{_e(title)} {cnt}</summary>"
        f'<div class="body">{body}</div>'
        "</details>"
    )


def _filled_case_nos() -> set[str]:
    """扫描 filled_forms 目录，返回有填表产物的 case_no 集合（形如 BOND-2026-0252）。"""
    import re

    filled_dir = Path(settings.filled_forms_dir)
    result: set[str] = set()
    if not filled_dir.is_dir():
        return result
    for item in filled_dir.iterdir():
        if not item.is_file():
            continue
        m = re.match(r"(BOND-\d{4}-\d{4})", item.name)
        if m:
            result.add(m.group(1))
    return result


def _tabs(items: list[tuple[str, str, str, int | None]], current: str) -> str:
    parts = []
    for value, label, href, count in items:
        cls = "active" if value == current else ""
        badge = f'<span class="count">{count}</span>' if count is not None else ""
        parts.append(f'<a class="{cls}" href="{href}">{_e(label)}{badge}</a>')
    return '<div class="tabs">' + "".join(parts) + "</div>"


def _reasons(items: list[str] | None) -> str:
    if not items:
        return '<span class="muted">—</span>'
    return "<ul class='reasons'>" + "".join(f"<li>{_e(item)}</li>" for item in items) + "</ul>"


# case 当前状态 → 当前在等什么（人话），按流程顺序排列
STATE_STEPS = ["init", "quoted_out", "quoted", "materials_requested", "bond_received", "invoiced", "paid"]
STATE_LABELS = {
    "init": "询价未发出",
    "quoted_out": "已发出询价",
    "quoted": "已收到报价",
    "materials_requested": "已索取材料",
    "bond_received": "已收到 Bond",
    "invoiced": "已收到发票",
    "paid": "已付款",
    "closed": "已关闭",
    "lost": "已流失",
}
STATE_WAITING = {
    "init": "等待询价发出（草稿待审或补发）",
    "quoted_out": "等待代理商报价",
    "quoted": "等待确认报价",
    "materials_requested": "等待申请材料往来",
    "bond_received": "等待代理商开发票",
    "invoiced": "等待安排付款",
    "paid": "流程完成",
    "closed": "已结束",
    "lost": "已流失",
}


def _wait_badge(state: str) -> str:
    return f'<span class="wait">{_e(STATE_WAITING.get(state, state))}</span>'


def _steps_bar(state: str) -> str:
    """case 详情页顶部的流程进度条。"""
    if state in ("closed", "lost"):
        return f'<div class="steps"><div class="step done"><span class="dot">✓</span>{_e(STATE_LABELS.get(state, state))}</div></div>'
    current_idx = STATE_STEPS.index(state) if state in STATE_STEPS else 0
    parts = []
    for i, key in enumerate(STATE_STEPS):
        cls = "done" if i < current_idx else ("now" if i == current_idx else "")
        label = STATE_LABELS[key]
        dot = "✓" if i < current_idx else str(i + 1)
        parts.append(f'<div class="step {cls}"><span class="dot">{dot}</span><br>{_e(label)}</div>')
    return '<div class="steps">' + "".join(parts) + "</div>"


# 检测中台：状态卡配色（按语义映射到现有 CSS 变量）
_STATE_CARD_STYLE = {
    "init": "",
    "quoted_out": "",
    "quoted": "color:var(--accent)",
    "materials_requested": "color:var(--accent)",
    "bond_received": "",
    "invoiced": "color:var(--warn)",
    "paid": "color:var(--ok)",
    "closed": "color:var(--muted)",
    "lost": "color:var(--bad)",
    "blocked": "color:var(--bad)",
}


def render_stats(session: Session) -> str:
    """检测中台：全库状态分布一屏总览，数字全部来自实时 SQL 聚合。

    每张状态卡可点击，直接跳到对应的筛选视图；漏斗条给出每个状态占进行中
    case 的比例；今日动作用本地时区当日边界统计当天实际发生的动作。
    """
    now = utcnow()
    # 今日边界按本地时区当日零点（数据库存 UTC，换算后比较）
    local_now = now.astimezone()
    day_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)

    # ── 1) Case 状态总览：全库按状态聚合 ──────────────────────────────
    state_counts = dict(
        session.execute(select(Case.state, func.count()).group_by(Case.state)).all()
    )
    total_cases = sum(state_counts.values())
    active_cases = total_cases - state_counts.get("closed", 0) - state_counts.get("lost", 0)

    state_cards_html = []
    for state in (*STATE_STEPS, "closed", "lost", "blocked"):
        count = state_counts.get(state, 0)
        if count == 0:
            continue  # 只展示有量的状态，空状态不占位
        pct = f"{count / active_cases * 100:.0f}%" if active_cases else "—"
        href = f"/cases?state={state}"
        state_cards_html.append(
            f'<a class="card" href="{href}">'
            f'<div class="label">{_e(STATE_LABELS.get(state, state))}'
            f'<span class="muted" style="font-size:11px"> {_e(state)}</span></div>'
            f'<div class="num" style="{_STATE_CARD_STYLE.get(state, "")}">{count}'
            f'<span class="muted" style="font-size:12px;font-weight:400"> · {pct}</span></div>'
            f'<div class="muted" style="font-size:12px">{_e(STATE_WAITING.get(state, ""))}</div>'
            f"</a>"
        )

    # 状态分布漏斗（占进行中 case 的比例条）
    funnel_rows = []
    for state in STATE_STEPS:
        count = state_counts.get(state, 0)
        if count == 0:
            continue
        width = min(100, max(2, round(count / active_cases * 100))) if active_cases else 2
        funnel_rows.append(
            f'<tr><td style="white-space:nowrap;width:150px">{_e(STATE_LABELS.get(state, state))}'
            f'<span class="muted" style="font-size:11px"> {_e(state)}</span></td>'
            f'<td><div style="background:#eff6ff;border-radius:6px;height:20px;overflow:hidden">'
            f'<div style="background:var(--accent);height:100%;width:{width}%;border-radius:6px"></div>'
            f"</div></td><td style=\"text-align:right;white-space:nowrap\"><b>{count}</b></td></tr>"
        )
    funnel_html = (
        f'<table><thead><tr><th>状态</th><th style="width:60%">占比</th><th style="text-align:right">数量</th></tr></thead>'
        f"<tbody>{''.join(funnel_rows)}</tbody></table>"
        if funnel_rows
        else '<p class="muted">没有进行中的 case</p>'
    )

    # ── 2) 今日动作（本地时区当日零点起） ─────────────────────────────
    sent_today = (
        session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.action == "draft.sent", AuditEvent.ts >= day_start)
        )
        or 0
    )
    # 询价台账 dedupe_key 是 sha256，按 draft_id 关联 initial_inquiry 草稿计数
    initial_today = (
        session.scalar(
            select(func.count())
            .select_from(SendLedger)
            .join(Draft, SendLedger.draft_id == Draft.id)
            .where(SendLedger.sent_at >= day_start, Draft.intent == "initial_inquiry")
        )
        or 0
    )
    inbound_today = (
        session.scalar(
            select(func.count())
            .select_from(Message)
            .where(Message.direction == "in", Message.created_at >= day_start)
        )
        or 0
    )
    blocked_today = (
        session.scalar(
            select(func.count())
            .select_from(EmailBlocklist)
            .where(EmailBlocklist.created_at >= day_start, EmailBlocklist.removed_at.is_(None))
        )
        or 0
    )
    today_cards_html = "".join(
        f'<div class="card"><div class="label">{label}</div><div class="num">{value}</div>'
        f'<div class="muted" style="font-size:12px">{hint}</div></div>'
        for label, value, hint in (
            ("今日发出询价", initial_today, "initial_inquiry 首次询价邮件"),
            ("今日发送总数", sent_today, "全部草稿发送（含询价/回复/催办）"),
            ("今日入站邮件", inbound_today, "收到的代理商/客户邮件"),
            ("今日新增拦截", blocked_today, "退信后加入黑名单的邮箱"),
        )
    )

    # ── 3) 全局待办横切 ───────────────────────────────────────────────
    draft_counts = dict(
        session.execute(select(Draft.status, func.count()).group_by(Draft.status)).all()
    )
    pending_drafts = draft_counts.get("pending", 0) + draft_counts.get("blocked", 0)
    unpaid_invoices = (
        session.scalar(
            select(func.count()).select_from(Invoice).where(Invoice.status == INVOICE_UNPAID)
        )
        or 0
    )
    followup_open = (
        session.scalar(
            select(func.count())
            .select_from(FollowUpTask)
            .where(FollowUpTask.status.in_((FOLLOWUP_PENDING, FOLLOWUP_RUNNING)))
        )
        or 0
    )
    compliance_open = (
        session.scalar(
            select(func.count())
            .select_from(ComplianceRun)
            .where(ComplianceRun.overall.in_(("REJECT", "REVIEW")))
        )
        or 0
    )
    blocked_cases = state_counts.get("blocked", 0)
    todo_cards_html = "".join(
        f'<a class="card" href="{href}"><div class="label">{label}</div>'
        f'<div class="num" style="{style}">{value}</div>'
        f'<div class="muted" style="font-size:12px">{hint}</div></a>'
        for label, value, href, hint, style in (
            ("待审草稿", pending_drafts, "/drafts?status=pending", "需人工批准后发送",
             "color:var(--warn)" if pending_drafts else ""),
            ("未付发票", unpaid_invoices, "/invoices", "等待安排付款",
             "color:var(--warn)" if unpaid_invoices else ""),
            ("跟进任务", followup_open, "/", "到期自动生成催办草稿", ""),
            ("合规预警", compliance_open, "/compliance?status=REJECT", "REJECT/REVIEW 待处理",
             "color:var(--bad)" if compliance_open else ""),
            ("被拦截 Case", blocked_cases, "/cases?state=blocked", "合规闸门暂停发件",
             "color:var(--bad)" if blocked_cases else ""),
        )
    )

    # ── 4) 代理商聚合：每家代理手上的 case 状态分布 ───────────────────
    agent_stats = session.execute(
        select(
            Case.agent_id,
            func.count(Case.id),
            func.sum(func.coalesce(Case.state.notin_(("closed", "lost")), 0)),
        )
        .group_by(Case.agent_id)
        .order_by(func.count(Case.id).desc())
        .limit(20)
    ).all()
    agent_rows = []
    for agent_id, count, active_n in agent_stats:
        agent = session.get(Agent, agent_id)
        agent_rows.append(
            [
                _e(agent.name if agent else f"#{agent_id}"),
                f'<a href="/cases?group=active">{active_n or 0}</a>',
                count,
                count - (active_n or 0),
            ]
        )
    agent_html = (
        _table(["代理商", "进行中", "全部 Case", "已结束"], agent_rows) if agent_rows else '<p class="muted">暂无代理商数据</p>'
    )

    content = f"""
{_page_header(
    "检测中台",
    desc="全库实时统计：每个状态有多少 case、今天实际发生了什么、哪些事卡住了。数字直接来自数据库聚合，无缓存。",
)}
<h2 id="sec-dashboard-state">Case 状态总览 <span class="muted" style="font-size:13px">共 {total_cases} 个 · 进行中 {active_cases} 个</span></h2>
<div class="cards">{"".join(state_cards_html)}</div>

<h2>进行中分布（漏斗）</h2>
{funnel_html}

<h2>今日动作</h2>
<div class="cards">{today_cards_html}</div>

<h2>待办横切</h2>
<div class="cards">{todo_cards_html}</div>

<h2>代理商 TOP 20</h2>
{agent_html}
"""
    return _layout("检测中台", "stats", content)


def render_dashboard(session: Session) -> str:
    draft_counts = dict(
        session.execute(select(Draft.status, func.count()).group_by(Draft.status)).all()
    )
    pending_total = draft_counts.get("pending", 0) + draft_counts.get("blocked", 0)
    unpaid_total = session.scalar(
        select(func.count()).select_from(Invoice).where(Invoice.status == INVOICE_UNPAID)
    ) or 0
    active_total = session.scalar(
        select(func.count()).select_from(Case).where(Case.state.notin_(("closed", "lost")))
    ) or 0

    todo_cards = [
        ("待审草稿", pending_total, "/drafts?status=pending", pending_total > 0),
        ("未付发票", unpaid_total, "/invoices", unpaid_total > 0),
        ("进行中 Case", active_total, "/cases?group=active", False),
    ]
    cards_html = "".join(
        f'<a class="card" href="{href}"><div class="label">{_e(label)}</div>'
        f'<div class="num" style="{"color:var(--warn)" if alert else ""}">{_e(value)}</div></a>'
        for label, value, href, alert in todo_cards
    )

    # 待办 · 草稿：直接列出并内嵌批准，不用跳转
    pending_drafts = session.scalars(
        select(Draft)
        .where(Draft.status.in_(("pending", "blocked")))
        .order_by(Draft.created_at.asc())
        .limit(50)
    ).all()
    draft_todo_rows = []
    for draft in pending_drafts:
        case = session.get(Case, draft.case_id)
        case_link = (
            f'<a href="/cases/{draft.case_id}">{_e(case.case_no if case else draft.case_id)}</a>'
        )
        actions = (
            f'<form method="post" action="/drafts/{draft.id}/approve" style="margin:0;display:inline">'
            f'<input type="hidden" name="confirm" value="yes">'
            f'<input type="text" name="reviewer" placeholder="审核人" style="width:64px" required>'
            f'<button class="btn-mini" onclick="return confirm(\'确认批准并发送该草稿？\')">批准</button></form> '
            f'<a class="btn-mini ghost" href="/drafts/{draft.id}">查看</a>'
        )
        draft_todo_rows.append(
            [case_link, _e(draft.intent), _tag(draft.status), _e(draft.subject), _fmt_dt(draft.created_at), actions]
        )
    draft_todo_html = (
        _table(["Case", "意图", "状态", "主题", "时间", "操作"], draft_todo_rows)
        if draft_todo_rows
        else '<p class="muted">没有待审草稿</p>'
    )

    # 待办 · 发票：列出未付款项，直达回填
    unpaid_rows = []
    for inv in session.scalars(
        select(Invoice).where(Invoice.status == INVOICE_UNPAID).order_by(Invoice.created_at.asc()).limit(50)
    ).all():
        case = session.get(Case, inv.case_id)
        unpaid_rows.append(
            [
                f'<a href="/cases/{inv.case_id}">{_e(case.case_no if case else inv.case_id)}</a>',
                _e(inv.invoice_no or "—"),
                _e(f"{inv.amount} {inv.currency}" if inv.amount is not None else "未识别金额"),
                _e(inv.due_date),
                f'<a class="btn-mini ghost" href="/cases/{inv.case_id}">去回填付款</a>',
            ]
        )
    unpaid_html = (
        _table(["Case", "发票号", "金额", "到期日", "操作"], unpaid_rows)
        if unpaid_rows
        else '<p class="muted">没有待付款发票</p>'
    )

    cases = session.scalars(
        select(Case)
        .where(Case.state.notin_(("closed", "lost")))
        .order_by(Case.last_inbound_at.desc().nullslast(), Case.id.desc())
        .limit(10)
    ).all()
    case_rows = []
    for case in cases:
        commission = session.get(Commission, case.commission_id)
        agent = session.get(Agent, case.agent_id)
        case_rows.append(
            [
                f'<a href="/cases/{case.id}">{_e(case.case_no)}</a>',
                _e(commission.legal_name if commission else "—"),
                _e(agent.name if agent else "—"),
                _tag(case.state),
                _wait_badge(case.state),
                _fmt_dt(case.last_inbound_at),
            ]
        )

    events = session.scalars(
        select(AuditEvent).order_by(AuditEvent.ts.desc(), AuditEvent.id.desc()).limit(10)
    ).all()
    event_rows = [
        [
            _fmt_dt(event.ts),
            _e(event.action),
            _e(event.decision),
            _e("；".join(event.reasons or [])),
        ]
        for event in events
    ]

    content = f"""
<div class="hero">
  <div>
    <h1>Bond 询价台</h1>
    <p>上传委托文件 → 选代理商 → 点一次按钮，之后的代理商回复全部自动处理</p>
  </div>
  <a href="/inquiry"><button type="button">＋ 发起询价</button></a>
</div>
<div class="cards">{cards_html}</div>
<h2 id="drafts-todo">待办 · 草稿 <span class="muted">({pending_total})</span></h2>
{draft_todo_html}
<h2 id="invoices-todo">待办 · 发票 <span class="muted">({unpaid_total})</span></h2>
{unpaid_html}
<h2 id="active-cases">进行中 Case</h2>
{_table(["Case 号", "委托公司", "代理商", "状态", "当前进展", "最新回复"], case_rows)}
<h2 id="recent-audit">最近动态</h2>
{_table(["时间", "动作", "决定", "原因"], event_rows)}
"""
    return _layout("看板", "dashboard", content)


def _render_cases_by_state(session: Session, state: str) -> str:
    """按状态筛选拉平的 case 列表：检测中台状态卡的落地页。

    页签列出所有有量的状态（含当前），表内每行可进 case 详情。
    """
    counts = dict(session.execute(select(Case.state, func.count()).group_by(Case.state)).all())
    states_in_order = [s for s in (*STATE_STEPS, "closed", "lost", "blocked") if counts.get(s)]
    if state not in states_in_order:
        state = states_in_order[0] if states_in_order else "init"
    cases = session.scalars(
        select(Case).where(Case.state == state).order_by(Case.created_at.desc()).limit(500)
    ).all()
    rows = []
    for case in cases:
        agent = session.get(Agent, case.agent_id)
        commission = session.get(Commission, case.commission_id)
        rows.append(
            [
                f'<a href="/cases/{case.id}">{_e(case.case_no)}</a>',
                _e(commission.legal_name if commission else "—"),
                _e(agent.name if agent else "—"),
                _tag(case.state),
                _wait_badge(case.state),
                _e(case.auto_mode),
                _fmt_dt(case.last_inbound_at),
            ]
        )
    table = (
        _table(["Case 号", "委托公司", "代理商", "状态", "当前进展", "自动模式", "最后入站"], rows)
        if rows
        else '<p class="muted">该状态下没有 Case</p>'
    )
    tabs = _tabs(
        [
            (s, STATE_LABELS.get(s, s), f"/cases?state={s}", counts.get(s, 0))
            for s in states_in_order
        ],
        state,
    )
    content = f"""
<p class="crumbs"><a href="/cases">Case 列表</a> / 按状态</p>
{_page_header(
    f"{_e(STATE_LABELS.get(state, state))} <span class=&quot;muted&quot; style=&quot;font-size:14px&quot;>{counts.get(state, 0)} 个</span>",
)}
{tabs}
{table}
"""
    return _layout("Case", "cases", content)


def render_cases(session: Session, group: str = "active", commission_id: int | None = None, state: str | None = None) -> str:
    if state:
        return _render_cases_by_state(session, state)
    palette = ("#2563eb", "#059669", "#b45309", "#7c3aed", "#db2777", "#0e7490", "#4d7c0f")

    # 委托公司专属 case 列表页
    if commission_id is not None:
        commission = session.get(Commission, commission_id)
        if commission is None:
            return _layout("Case", "cases", "<h1>委托不存在</h1>")
        cases = session.scalars(
            select(Case).where(Case.commission_id == commission_id).order_by(Case.created_at.desc())
        ).all()

        # 有填表产物的 case 排最前并高亮
        filled_nos = _filled_case_nos()
        sorted_cases = sorted(cases, key=lambda c: (0 if c.case_no in filled_nos else 1, -(c.id or 0)))
        rows_html = []
        for case in sorted_cases:
            agent = session.get(Agent, case.agent_id)
            is_filled = case.case_no in filled_nos
            row_cls = ' class="has-filled"' if is_filled else ""
            badge = ' <span class="tag filled">已填表</span>' if is_filled else ""
            rows_html.append(
                f'<tr{row_cls}>'
                f'<td><a href="/cases/{case.id}">{_e(case.case_no)}</a>{badge}</td>'
                f'<td>{_e(agent.name if agent else "—")}</td>'
                f'<td>{_tag(case.state)}</td>'
                f'<td>{_wait_badge(case.state)}</td>'
                f'<td>{_e(case.auto_mode)}</td>'
                f'<td>{_fmt_dt(case.last_inbound_at)}</td>'
                f'</tr>'
            )
        filled_count = sum(1 for c in sorted_cases if c.case_no in filled_nos)
        table = (
            '<table id="case-table"><thead><tr>'
            '<th>Case 号</th><th>代理商</th><th>状态</th><th>当前进展</th><th>自动模式</th><th>最后入站</th>'
            '</tr></thead><tbody>'
            + "".join(rows_html)
            + "</tbody></table>"
        )
        content = f"""
<p class="crumbs"><a href="/cases">Case 列表</a> / {_e(commission.legal_name)}</p>
{_page_header(
    _e(commission.legal_name),
    desc=f"共 {len(cases)} 个 Case，其中 {filled_count} 个已有填表产物；可按 Case 号 / 代理商搜索。",
)}
<div class="searchbar">
  <input type="text" id="case-search" placeholder="搜索 Case 号 / 代理商…" oninput="filterCases(this.value)">
</div>
{table}
<script>
function filterCases(q) {{
  q = q.toLowerCase();
  document.querySelectorAll('#case-table tbody tr').forEach(function(tr) {{
    tr.style.display = tr.textContent.toLowerCase().indexOf(q) >= 0 ? '' : 'none';
  }});
}}
</script>
"""
        return _layout(commission.legal_name, "cases", content)

    # 主页面：按委托公司分组的卡片
    total = session.scalar(select(func.count()).select_from(Case)) or 0
    closed = session.scalar(
        select(func.count()).select_from(Case).where(Case.state.in_(("closed", "lost")))
    ) or 0
    active = total - closed

    # 按委托聚合统计（SQL 分组，不受行数上限影响），确保所有委托始终可见
    stat_statement = (
        select(
            Case.commission_id,
            func.count(Case.id),
            func.max(Case.created_at),
            func.sum(func.coalesce(Case.state.notin_(("closed", "lost")), 0)),
        )
        .group_by(Case.commission_id)
    )
    if group == "active":
        stat_statement = stat_statement.having(func.sum(func.coalesce(Case.state.notin_(("closed", "lost")), 0)) > 0)
    elif group == "closed":
        stat_statement = stat_statement.having(func.sum(func.coalesce(Case.state.notin_(("closed", "lost")), 0)) == 0)
    stats = {
        row[0]: {"count": row[1], "latest": row[2], "active_n": row[3] or 0}
        for row in session.execute(stat_statement).all()
    }

    cards = []
    for commission in session.scalars(select(Commission).order_by(Commission.id)).all():
        stat = stats.get(commission.id)
        if stat is None:
            if group != "all":
                continue
            stat = {"count": 0, "latest": None, "active_n": 0}
        name = commission.legal_name
        mailbox = commission.mailbox_email or ""
        initials = "".join(part[0] for part in name.split() if part)[:2].upper() or "—"
        color = palette[zlib.crc32(name.encode()) % len(palette)]
        if group == "active":
            count_label = f"{stat['active_n']} 个 Case"
        else:
            count_label = f"{stat['count']} 个 Case"
        # 最近有动静的委托排前面
        latest_ts = stat["latest"]
        cards.append((latest_ts or datetime.min.replace(tzinfo=timezone.utc), f"""
<a class="comm-card" href="/cases?commission={commission.id}">
  <span class="comm-avatar" style="background:{color}">{_e(initials)}</span>
  <span class="comm-meta">
    <span class="comm-name">{_e(name)}</span>
    <span class="comm-mail">{_e(mailbox) if mailbox else '<span class="muted">未配置发信邮箱</span>'}</span>
  </span>
  <span class="comm-count">{_e(count_label)}</span>
  <span class="arrow">›</span>
</a>"""))

    cards.sort(key=lambda item: item[0], reverse=True)
    cards = [html for _, html in cards]

    tabs = _tabs(
        [
            ("active", "进行中", "/cases?group=active", active),
            ("closed", "已关闭", "/cases?group=closed", closed),
            ("all", "全部", "/cases?group=all", total),
        ],
        group,
    )
    empty = '<div class="comm-group"><div class="comm-empty">当前筛选下没有 Case</div></div>'
    list_html = f'<div class="comm-list">{"".join(cards)}</div>' if cards else empty
    content = f"""
{_page_header(
    "Case 列表",
    desc="按委托公司分组。点进任一委托查看其全部 Case；也可按 <b>进行中 / 已关闭 / 全部</b> 筛选。",
    actions='<a class="btn-mini ghost" href="/commissions">管理委托公司</a>',
)}
{tabs}
{list_html}
"""
    return _layout("Case", "cases", content)


def perform_set_mode(session: Session, case_id: int, form: dict[str, str]) -> tuple[str, str]:
    reviewer = (form.get("reviewer") or "").strip()
    mode = (form.get("mode") or "").strip()
    if not reviewer:
        return "error", "请填写操作人"
    if mode == "on" and form.get("confirm") != "yes":
        return "error", "开启 on 模式前请勾选确认"
    case = session.get(Case, case_id)
    if case is None:
        return "error", f"Case 不存在：{case_id}"
    try:
        changed = set_auto_mode(session, case, mode, actor=reviewer)
    except ValueError as exc:
        return "error", str(exc)
    if not changed:
        return "ok", f"自动模式已经是 {mode}"
    return "ok", f"自动模式已切换为 {mode}"


def perform_invoice_paid(session: Session, case_id: int, form: dict[str, str]) -> tuple[str, str]:
    reviewer = (form.get("reviewer") or "").strip()
    method = (form.get("method") or "").strip()
    reference = (form.get("reference") or "").strip()
    if not reviewer:
        return "error", "请填写操作人"
    if form.get("confirm") != "yes":
        return "error", "回填付款前请勾选确认"
    if method not in {"wire", "ach", "card", "zelle"}:
        return "error", "请选择付款方式"
    if not reference:
        return "error", "请填写付款流水号"
    try:
        invoice_id = int(form.get("invoice_id") or 0)
    except ValueError:
        return "error", "Invoice 不合法"
    invoice = session.get(Invoice, invoice_id)
    if invoice is None or invoice.case_id != case_id:
        return "error", "该 Case 下没有这张 Invoice"
    try:
        changed = mark_paid(session, invoice, method=method, reference=reference, actor=reviewer)
    except ValueError as exc:
        return "error", str(exc)
    if not changed:
        return "ok", f"Invoice #{invoice_id} 已是已付款状态"
    case = session.get(Case, case_id)
    state = case.state if case else "unknown"
    return "ok", f"Invoice #{invoice_id} 已回填付款，Case 状态 {state}"


def perform_convert_form_type(session: Session, case_id: int, form: dict[str, str]) -> tuple[str, str]:
    """新类型表单"计入储备"：字段清单沉淀为格式骨架，类型标记为 converted。"""
    reviewer = (form.get("reviewer") or "").strip()
    if not reviewer:
        return "error", "请填写操作人"
    try:
        registry_id = int(form.get("registry_id") or 0)
    except ValueError:
        return "error", "参数不合法"
    row = session.get(FormTypeRegistry, registry_id)
    if row is None or row.source_case_id != case_id:
        return "error", "储备记录不存在"
    if row.status != "pending":
        return "error", "该类型已处理过"
    from .formfill import register_skeleton_format

    format_id = register_skeleton_format(row.type_id, row.sample_fields or [])
    row.status = "converted"
    row.converted_at = utcnow()
    row.converted_by = reviewer
    session.commit()
    audit.record(
        session,
        action="form.new_type_converted",
        case_id=case_id,
        decision="converted",
        reasons=[
            f"type_id={row.type_id}",
            f"skeleton_format={format_id}",
            f"reviewer={reviewer}",
        ],
    )
    return "ok", f"新类型「{row.name}」已计入储备（骨架格式 {format_id}，映射待人工补充）"


def perform_settings(session: Session, form: dict[str, str], *, env_path: str | None = None) -> tuple[str, str]:
    reviewer = (form.get("reviewer") or "").strip()
    if not reviewer:
        return "error", "请填写操作人"
    try:
        port = int((form.get("smtp_port") or "587").strip())
    except ValueError:
        return "error", "SMTP 端口必须是数字"
    if not 1 <= port <= 65535:
        return "error", "SMTP 端口超出范围"
    try:
        batch_size = int((form.get("daily_inquiry_batch_size") or "20").strip())
    except ValueError:
        return "error", "每日询价批次必须是数字"
    if not 1 <= batch_size <= 200:
        return "error", "每日询价批次需在 1~200 之间"

    plain_fields = (
        "imap_host", "imap_user", "smtp_host", "smtp_user", "from_addr", "wecom_webhook",
        "feishu_app_id",
    )
    updates = {f"AUTOEMAIL_{field.upper()}": (form.get(field) or "").strip() for field in plain_fields}
    updates["AUTOEMAIL_SMTP_PORT"] = str(port)
    updates["AUTOEMAIL_DAILY_INQUIRY_ENABLED"] = "true" if form.get("daily_inquiry_enabled") == "on" else "false"
    updates["AUTOEMAIL_DAILY_INQUIRY_BATCH_SIZE"] = str(batch_size)

    password_fields = (
        ("imap_password", "clear_imap_password", "AUTOEMAIL_IMAP_PASSWORD"),
        ("smtp_password", "clear_smtp_password", "AUTOEMAIL_SMTP_PASSWORD"),
        ("feishu_app_secret", "clear_feishu_app_secret", "AUTOEMAIL_FEISHU_APP_SECRET"),
    )
    for field, clear_key, env_key in password_fields:
        if form.get(clear_key) == "yes":
            updates[env_key] = ""
        elif (form.get(field) or "").strip():
            updates[env_key] = (form.get(field) or "").strip()

    update_env(updates, env_path)

    for field in plain_fields:
        setattr(settings, field, updates[f"AUTOEMAIL_{field.upper()}"])
    settings.smtp_port = port
    settings.daily_inquiry_enabled = updates["AUTOEMAIL_DAILY_INQUIRY_ENABLED"] == "true"
    settings.daily_inquiry_batch_size = batch_size
    for _, _, env_key in password_fields:
        if env_key in updates:
            setattr(settings, env_key.replace("AUTOEMAIL_", "").lower(), updates[env_key])

    audit.record(
        session,
        action="settings.mail_updated",
        actor=reviewer,
        decision="updated",
        reasons=["updated=" + ",".join(sorted(key.replace("AUTOEMAIL_", "").lower() for key in updates))],
    )
    return "ok", "设置已保存到本地 .env；密钥不会回显"


def perform_connection_test() -> tuple[str, str]:
    imap = check_imap()
    smtp = check_smtp()
    parts = []
    if imap.get("ok"):
        parts.append(f"IMAP 正常（收件箱 {imap.get('inbox_messages')} 封，未读 {imap.get('unseen')}）")
    else:
        parts.append(f"IMAP 失败：{imap.get('error')}")
    parts.append("SMTP 正常" if smtp.get("ok") else f"SMTP 未通：{smtp.get('error')}")
    return ("ok" if imap.get("ok") else "error"), "；".join(parts)


def render_settings(*, flash_kind: str | None = None, flash_message: str | None = None) -> str:
    flash = (
        f'<div class="alert {_e(flash_kind)}">{_e(flash_message)}</div>'
        if flash_message
        else ""
    )
    imap_state = (
        '<span class="tag sent">已配置</span>'
        if settings.imap_host and settings.imap_user and settings.imap_password
        else '<span class="tag blocked">未配置</span>'
    )
    smtp_state = (
        '<span class="tag sent">已配置</span>'
        if settings.smtp_host and settings.smtp_user and settings.smtp_password
        else '<span class="tag blocked">未配置</span>'
    )
    imap_hint = "已配置，留空则保持不变" if settings.imap_password else "未配置"
    smtp_hint = "已配置，留空则保持不变" if settings.smtp_password else "未配置"
    feishu_state = (
        '<span class="tag sent">已配置</span>' if settings.feishu_app_secret else '<span class="tag blocked">未配置</span>'
    )
    feishu_hint = "已配置，留空则保持不变" if settings.feishu_app_secret else "未配置"

    content = f"""
<p class="crumbs"><a href="/">看板</a> / 设置</p>
{_page_header(
    "邮箱与通知设置",
    desc="保存后立即生效，同时写入本地 .env（不会进入 Git）。密钥只显示是否已配置，不回显内容。",
)}
{flash}
<div class="panel">
<form method="post" action="/settings">
  <h3 id="sec-account">IMAP 收件 {imap_state}</h3>
  <div class="row">
    <div><label>服务器</label><input type="text" name="imap_host" value="{_e(settings.imap_host)}" placeholder="imap.qq.com"></div>
    <div><label>账号</label><input type="text" name="imap_user" value="{_e(settings.imap_user)}" placeholder="your@qq.com"></div>
  </div>
  <label>授权码 / 密码</label>
  <input type="password" name="imap_password" autocomplete="new-password" placeholder="{_e(imap_hint)}">
  <label><input type="checkbox" name="clear_imap_password" value="yes"> 清除已保存的 IMAP 授权码</label>

  <h3>SMTP 发件 {smtp_state}</h3>
  <div class="row">
    <div><label>服务器</label><input type="text" name="smtp_host" value="{_e(settings.smtp_host)}" placeholder="smtp.qq.com"></div>
    <div><label>端口</label><input type="text" name="smtp_port" value="{settings.smtp_port}"></div>
  </div>
  <div class="row">
    <div><label>账号</label><input type="text" name="smtp_user" value="{_e(settings.smtp_user)}"></div>
    <div><label>发件地址</label><input type="text" name="from_addr" value="{_e(settings.from_addr)}"></div>
  </div>
  <label>授权码 / 密码</label>
  <input type="password" name="smtp_password" autocomplete="new-password" placeholder="{_e(smtp_hint)}">
  <label><input type="checkbox" name="clear_smtp_password" value="yes"> 清除已保存的 SMTP 授权码</label>

  <h3 id="sec-notify">企业微信群机器人</h3>
  <label>Webhook</label>
  <input type="password" name="wecom_webhook" autocomplete="new-password" value="{_e(settings.wecom_webhook)}" placeholder="留空表示不启用">

  <h3>飞书应用（委托资料文档读取）</h3>
  <p class="muted">用于「委托列表」页粘贴飞书链接导入客户资料。需在飞书开放平台创建自建应用并授予云文档阅读权限。</p>
  <div class="row">
    <div><label>App ID</label><input type="text" name="feishu_app_id" value="{_e(settings.feishu_app_id)}" placeholder="cli_xxx"></div>
    <div><label>App Secret {feishu_state}</label>
      <input type="password" name="feishu_app_secret" autocomplete="new-password" placeholder="{_e(feishu_hint)}"></div>
  </div>
  <label><input type="checkbox" name="clear_feishu_app_secret" value="yes"> 清除已保存的 App Secret</label>

  <h3 id="sec-auto">自动询价</h3>
  <label><input type="checkbox" name="daily_inquiry_enabled" value="on"{' checked' if settings.daily_inquiry_enabled else ''}>
    开启每日自动询价（文件齐全的委托每天自动分配代理商发起询价；关闭后只能手动发起）</label>
  <label>每家委托每日询价代理商数量</label>
  <input type="text" name="daily_inquiry_batch_size" value="{settings.daily_inquiry_batch_size}">

  <label>操作人</label>
  <input type="text" name="reviewer" required placeholder="填写你的名字或工号">
  <p><button type="submit">保存设置</button></p>
</form>
</div>
<div class="panel" id="sec-test">
<h3>连接测试</h3>
<p class="muted">只登录，不收取也不发送。会使用已保存的配置。</p>
<form method="post" action="/settings/test">
  <button type="submit">测试 IMAP / SMTP</button>
</form>
</div>
"""
    return _layout("设置", "settings", content)


COMMISSION_FORM_FIELDS = (
    ("legal_name", "公司法定全名"),
    ("entity_type", "公司类型"),
    ("ein", "EIN"),
    ("state_of_inc", "注册州"),
    ("addr_line1", "地址"),
    ("addr_city", "城市"),
    ("addr_state", "州"),
    ("addr_zip", "邮编"),
    ("signer_name", "签署人"),
    ("signer_title", "签署人职务"),
)


def perform_create_commission(session: Session, form: dict[str, str]) -> tuple[str, str]:
    reviewer = (form.get("reviewer") or "").strip()
    if not reviewer:
        return "error", "请填写操作人"
    values = {
        field: (form.get(field) or "").strip() for field, _ in COMMISSION_FORM_FIELDS
    }
    missing = [label for field, label in COMMISSION_FORM_FIELDS if not values[field]]
    if missing:
        return "error", "委托资料不完整，缺少：" + "、".join(missing)
    normalized = normalize_text(values["legal_name"])
    existing = session.scalar(
        select(Commission).where(Commission.legal_name_norm == normalized)
    )
    if existing is not None:
        return "error", f"该委托已存在：#{existing.id} {existing.legal_name}"
    commission = Commission(
        **values,
        legal_name_norm=normalized,
        status="active",
    )
    session.add(commission)
    session.flush()
    audit.record(
        session,
        action="commission.created",
        actor=reviewer,
        case_id=None,
        decision=str(commission.id),
        reasons=[f"新建委托 {commission.legal_name}"],
    )
    return "ok", f"委托 #{commission.id} {commission.legal_name} 已创建，可发起询价"


def perform_upload_document(
    session: Session,
    form: dict[str, str],
    files: dict[str, tuple[str, bytes]],
) -> tuple[str, str]:
    reviewer = (form.get("reviewer") or "").strip()
    if not reviewer:
        return "error", "请填写操作人"
    doc_type = (form.get("doc_type") or "").strip()
    if doc_type not in DOC_LABELS:
        return "error", "请选择文件类型"
    try:
        commission_id = int(form.get("commission_id") or 0)
    except ValueError:
        return "error", "委托不合法"
    commission = session.get(Commission, commission_id)
    if commission is None:
        return "error", f"委托不存在：{commission_id}"
    upload = files.get("file")
    if not upload or not upload[1]:
        return "error", "请选择要上传的文件"
    filename, content = upload
    if len(content) > 20 * 1024 * 1024:
        return "error", "文件超过 20MB"
    try:
        save_document(
            session,
            commission=commission,
            doc_type=doc_type,
            filename=filename,
            mime=None,
            content=content,
            actor=reviewer,
        )
    except ValueError as exc:
        return "error", str(exc)
    return "ok", f"已上传{DOC_LABELS[doc_type]}：{filename}"


def render_commission_signature(
    session: Session,
    commission_id: int,
    *,
    flash_kind: str | None = None,
    flash_message: str | None = None,
) -> str | None:
    """上传客户手写签名的委托专属页。签名图样写入 SignatureAsset（按委托存）。"""
    from .signature import get_signature_asset

    commission = session.get(Commission, commission_id)
    if commission is None:
        return None
    asset = get_signature_asset(session, commission_id)
    flash = (
        f'<div class="alert {_e(flash_kind)}">{_e(flash_message)}</div>'
        if flash_message
        else ""
    )
    if asset is not None:
        current = (
            '<p class="muted">当前已存签名：'
            f'<span class="doc-ok">{_e(asset.filename)}</span>'
            f'（{_e(asset.uploaded_by or "—")} 于 {_e(str(asset.created_at)[:16])} 上传）。'
            "再次上传会覆盖旧图样。</p>"
        )
    else:
        current = '<div class="alert">尚未上传客户签名图样——可先发起询价，签名可随时回来补传。</div>'
    content = f"""
<div class="crumbs"><a href="/commissions">委托列表</a> / 上传签名</div>
{_page_header(
    f"上传客户手写签名 — {_e(commission.legal_name)}",
    desc="签名由客户本人提供，系统不代造；上传后用于该委托后续自动填表产物的署名处（POA / CBP 5106 / 申请表）。",
)}
{flash}
{current}
<div class="panel">
<h3>上传签名图样（客户本人提供，系统不代造）</h3>
<p class="muted">仅支持 png / jpg / webp。签名会盖到该委托后续自动填表产物的署名处。</p>
<form method="post" enctype="multipart/form-data">
  <div class="row">
    <div><label>签名图片</label><input type="file" name="signature" accept="image/png,image/jpeg,image/webp" required></div>
    <div><label>操作人</label><input type="text" name="reviewer" required></div>
  </div>
  <p><button type="submit">上传签名</button></p>
</form>
</div>
"""
    return _layout("上传签名", "commissions", content)


def perform_upload_signature(
    session: Session,
    commission_id: int,
    form: dict[str, str],
    files: dict[str, tuple[str, bytes]],
) -> tuple[str, str]:
    from .signature import save_signature_asset

    commission = session.get(Commission, commission_id)
    if commission is None:
        return "error", "委托不存在"
    reviewer = (form.get("reviewer") or "").strip()
    if not reviewer:
        return "error", "请填写操作人"
    note = (form.get("authorization_note") or "").strip()
    if not note:
        note = "客户本人提供手写签名图样，授权用于海关保函相关表格（POA/CBP 5106/申请表）签署"
    upload = files.get("signature")
    if not upload or not upload[1]:
        return "error", "请选择签名图片"
    filename, content = upload
    if len(content) > 5 * 1024 * 1024:
        return "error", "签名图片超过 5MB"
    suffix = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    mime = {
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "webp": "image/webp",
    }.get(suffix)
    if mime is None:
        return "error", "仅支持 png / jpg / webp 图片"
    try:
        save_signature_asset(
            session,
            commission=commission,
            filename=filename,
            mime=mime,
            content=content,
            actor=reviewer,
            authorization_note=note,
        )
        session.commit()
    except ValueError as exc:
        return "error", f"上传被拒绝：{exc}"
    return "ok", f"已保存 {commission.legal_name} 的客户签名（{filename}）"


def perform_start_inquiry(
    session: Session, form: dict[str, str]
) -> tuple[str, str, int | None]:
    """一键询价：资料不完整就不发起。"""
    reviewer = (form.get("reviewer") or "").strip()
    if not reviewer:
        return "error", "请填写操作人", None
    agent_name = (form.get("agent_name") or "").strip()
    agent_id_raw = (form.get("agent_id") or "").strip()
    agent = None
    if agent_name:
        agent = session.scalar(select(Agent).where(Agent.name == agent_name))
    elif agent_id_raw:
        try:
            agent = session.get(Agent, int(agent_id_raw))
        except ValueError:
            agent = None
    if agent is None:
        return "error", "代理商不存在，请从列表中选择", None
    try:
        commission_id = int(form.get("commission_id") or 0)
    except ValueError:
        return "error", "委托不合法", None
    commission = session.get(Commission, commission_id)
    if commission is None or agent is None:
        return "error", "委托或代理商不存在", None
    missing = missing_commission_fields(commission)
    if missing:
        return "error", "委托资料不完整，缺少：" + "、".join(missing), None
    if form.get("confirm") != "yes":
        return "error", "请先确认委托文件完整", None

    direct_send = form.get("direct_send") == "yes"
    try:
        result = start_case(
            session,
            commission_id=commission.id,
            agent_id=agent.id,
            agent_email=(form.get("agent_email") or "").strip() or None,
            auto_mode="on" if direct_send else "dry_run",
            channel=ImapSmtpChannel() if direct_send else None,
        )
    except ValueError as exc:
        return "error", str(exc), None

    audit.record(
        session,
        action="inquiry.started",
        actor=reviewer,
        case_id=result.case.id,
        draft_id=result.draft.id if result.draft else None,
        decision=result.case.state,
        reasons=[f"委托 {commission.legal_name} → 代理商 {agent.name}"],
    )
    if direct_send and result.send_result is not None and result.send_result.ok:
        return "ok", f"{result.case.case_no} 询价邮件已发送", result.case.id
    if result.draft is not None:
        return "ok", f"{result.case.case_no} 询价草稿 #{result.draft.id} 已生成，待审核", result.case.id
    error = result.send_result.error if result.send_result else "未发送"
    return "error", f"{result.case.case_no} 创建了 case，但发送失败：{error}", result.case.id


def render_inquiry(
    session: Session,
    *,
    flash_kind: str | None = None,
    flash_message: str | None = None,
) -> str:
    commissions = session.scalars(select(Commission).order_by(Commission.id)).all()
    agents = session.scalars(select(Agent).order_by(Agent.id)).all()
    from .models import SignatureAsset

    sig_map = {
        row.commission_id: row
        for row in session.scalars(select(SignatureAsset).order_by(SignatureAsset.id)).all()
    }
    commission_rows = []
    readiness: list[tuple[str, bool, str]] = []  # (公司名, 是否可发起, 缺什么)
    for item in commissions:
        missing_fields = missing_commission_fields(item)
        missing_docs = missing_documents(session, item.id)  # e.g. ["公司章程", ...]
        doc_cells = []
        for label in DOC_LABELS.values():
            ok = label not in missing_docs
            doc_cells.append(f'<span class="{"doc-ok" if ok else "doc-miss"}">{"✓" if ok else "✗"}</span> {_e(label)}')
        company_ok = not missing_fields
        can_start = company_ok and not missing_docs
        missing_desc = "、".join(missing_fields + missing_docs) if not can_start else ""
        sig_asset = sig_map.get(item.id)
        sig_cell = (
            f'<span class="doc-ok">{_e(sig_asset.filename)}</span>'
            if sig_asset else '<span class="doc-miss">未上传</span>'
        )
        commission_rows.append(
            [
                f"#{item.id}",
                _e(item.legal_name),
                _e(item.ein),
                f'<span class="{"doc-ok" if company_ok else "doc-miss"}">{"✓" if company_ok else "✗"}</span> 公司信息',
                "　".join(doc_cells),
                sig_cell,
                f'<span class="ready {"yes" if can_start else "no"}">{"可发起询价" if can_start else "未就绪"}</span>',
            ]
        )
        readiness.append((item.legal_name, can_start, missing_desc))
    document_options = "".join(
        f'<option value="{key}">{_e(label)}</option>' for key, label in DOC_LABELS.items()
    )
    commission_options = "".join(
        f'<option value="{item.id}">{_e(item.legal_name)}</option>' for item in commissions
    )
    agent_names_js = json.dumps([item.name for item in agents]).replace("<", "\\u003c")
    flash = (
        f'<div class="alert {_e(flash_kind)}">{_e(flash_message)}</div>'
        if flash_message
        else ""
    )
    readiness_html = "<ul class='reasons'>" + "".join(
        f"<li>{_e(name)}：<span class='ready {'yes' if ok else 'no'}'>{'可发起询价' if ok else '未就绪'}</span>"
        + (f"<span class='muted'>　缺：{_e(miss)}</span>" if not ok else "")
        + "</li>"
        for name, ok, miss in readiness
    ) + "</ul>" if readiness else '<p class="muted">还没有委托公司，先完成第 1 步。</p>'
    new_commission_form = f"""
<div class="panel">
<h3 class="stitle" id="step-1"><b>1</b>委托公司</h3>
{_table(["ID", "公司", "EIN", "资料", "必要文件", "签名", "状态"], commission_rows)}
<details{' open' if not commissions else ''}>
<summary>{'＋ 新建委托公司' if commissions else '点此填写委托公司信息（第 1 步）'}</summary>
<form method="post" action="/inquiry/commission">
  <div class="row">
    <div><label>公司法定全名</label><input type="text" name="legal_name" required></div>
    <div><label>公司类型</label>
      <select name="entity_type">
        <option value="LLC">LLC</option>
        <option value="Corporation">Corporation</option>
        <option value="Partnership">Partnership</option>
        <option value="Sole Proprietor">Sole Proprietor</option>
      </select>
    </div>
    <div><label>EIN</label><input type="text" name="ein" required></div>
    <div><label>注册州</label><input type="text" name="state_of_inc" required placeholder="DE"></div>
  </div>
  <div class="row">
    <div><label>地址</label><input type="text" name="addr_line1" required></div>
    <div><label>城市</label><input type="text" name="addr_city" required></div>
    <div><label>州</label><input type="text" name="addr_state" required></div>
    <div><label>邮编</label><input type="text" name="addr_zip" required></div>
  </div>
  <div class="row">
    <div><label>签署人</label><input type="text" name="signer_name" required></div>
    <div><label>签署人职务</label><input type="text" name="signer_title" required></div>
    <div><label>操作人</label><input type="text" name="reviewer" required></div>
  </div>
  <p><button type="submit">保存委托</button></p>
</form>
</details>
</div>
"""
    content = f"""
<p class="crumbs"><a href="/commissions">委托公司</a> / 发起询价</p>
{_page_header(
    "发起询价",
    desc="三步走：<b>① 委托公司资料</b> → <b>② 上传三份必要文件</b> → <b>③ 选代理商一键发起</b>。"
         "资料不齐全不会发信，列表里的「可发起询价」徽标即为准入状态。",
)}
{flash}
<div class="flow">
  <div class="fstep"><b>1</b><h4>委托公司</h4><p>公司信息齐全（名称 / EIN / 地址 / 签署人）</p></div>
  <div class="fstep"><b>2</b><h4>上传文件</h4><p>公司章程、税号文件、法人证件，三份缺一不可</p></div>
  <div class="fstep"><b>3</b><h4>发起询价</h4><p>选代理商，点一次按钮，之后全自动</p></div>
</div>
{new_commission_form}
<div class="panel">
<h3 class="stitle" id="step-2"><b>2</b>上传必要文件</h3>
<p class="muted">每种文件传一次即可，重复上传自动覆盖旧文件。齐备情况见第 1 步表格的 ✓ / ✗ 标记。</p>
<form method="post" action="/inquiry/document" enctype="multipart/form-data">
  <div class="row">
    <div><label>委托公司</label><select name="commission_id">{commission_options}</select></div>
    <div><label>文件类型</label><select name="doc_type">{document_options}</select></div>
    <div><label>选择文件</label><input type="file" name="file" required></div>
    <div><label>操作人</label><input type="text" name="reviewer" required></div>
  </div>
  <p><button type="submit">上传文件</button></p>
</form>
</div>
<div class="panel">
<h3 class="stitle"><b>2.5</b>上传客户手写签名</h3>
<p class="muted">签名用于自动填表时盖到署名处；不传不影响发起询价，可稍后补。仅支持 png / jpg / webp。</p>
<form method="post" action="/inquiry/signature" enctype="multipart/form-data">
  <div class="row">
    <div><label>委托公司</label><select name="commission_id">{commission_options}</select></div>
    <div><label>签名图片</label><input type="file" name="signature" accept="image/png,image/jpeg,image/webp" required></div>
    <div><label>操作人</label><input type="text" name="reviewer" required></div>
  </div>
  <p><button type="submit">上传签名</button></p>
</form>
</div>
<div class="panel">
<h3 class="stitle" id="step-3"><b>3</b>发起询价</h3>
{readiness_html}
<p class="muted">在下方列表点选代理商（可输入关键词筛选）；「直接发送」不勾选时只生成草稿、先审后发。</p>
<form method="post" action="/inquiry" id="inquiry-form">
  <div class="row">
    <div><label>委托公司</label><select name="commission_id">{commission_options}</select></div>
    <div class="picker"><label>Bond 代理商（点击选择）</label>
      <input type="text" id="agent-search" placeholder="点开选择，或输入关键词筛选" autocomplete="off">
      <input type="hidden" name="agent_name" id="agent-name">
      <div class="picker-list" id="agent-dropdown"></div>
    </div>
    <div><label>代理商邮箱</label><input type="text" name="agent_email" placeholder="域名需与代理商档案一致；档案只有一个邮箱时可留空"></div>
    <div><label>操作人</label><input type="text" name="reviewer" required></div>
  </div>
  <label><input type="checkbox" name="confirm" value="yes"> 我已核对委托文件完整（公司信息、EIN、地址、签署人齐全）</label>
  <label><input type="checkbox" name="direct_send" value="yes"> 直接发送询价邮件（不勾选则只生成审核草稿）</label>
  <p><button type="submit">开始询价</button></p>
</form>
</div>
<script>
const AGENTS = {agent_names_js};
const search = document.getElementById('agent-search');
const hidden = document.getElementById('agent-name');
const drop = document.getElementById('agent-dropdown');
function pick(name) {{
  hidden.value = name;
  search.value = name;
  search.classList.add('selected');
  drop.classList.remove('open');
}}
function addOption(name) {{
  const d = document.createElement('div');
  d.className = 'picker-item';
  const s = document.createElement('span');
  s.textContent = name;
  d.appendChild(s);
  d.addEventListener('mousedown', e => {{ e.preventDefault(); pick(name); }});
  drop.appendChild(d);
}}
function renderList() {{
  drop.innerHTML = '';
  const q = search.classList.contains('selected') ? '' : search.value.trim().toLowerCase();
  const matches = q ? AGENTS.filter(n => n.toLowerCase().includes(q)) : AGENTS;
  const info = document.createElement('div');
  info.className = 'picker-item';
  info.style.cursor = 'default';
  const sp = document.createElement('span');
  sp.className = 'pmuted';
  sp.textContent = '共 ' + matches.length + ' 家' + (q ? ' 匹配「' + search.value.trim() + '」' : '（输入关键词可筛选）') + (matches.length > 80 ? '，显示前 80 家' : '');
  info.appendChild(sp);
  drop.appendChild(info);
  matches.slice(0, 80).forEach(addOption);
  if (!matches.length) {{
    const e = document.createElement('div');
    e.className = 'picker-empty';
    e.textContent = '没有匹配的代理商，换个关键词试试';
    drop.appendChild(e);
  }}
}}
search.addEventListener('focus', () => {{
  if (search.classList.contains('selected')) return;
  renderList();
  drop.classList.add('open');
}});
search.addEventListener('input', () => {{
  search.classList.remove('selected');
  hidden.value = '';
  renderList();
  drop.classList.add('open');
}});
search.addEventListener('blur', () => setTimeout(() => drop.classList.remove('open'), 150));
document.getElementById('inquiry-form').addEventListener('submit', e => {{
  if (!hidden.value) {{
    e.preventDefault();
    alert('请从列表中选择 Bond 代理商');
    search.focus();
  }}
}});
</script>
"""
    return _layout("发起询价", "inquiry", content)


def render_commissions(
    session: Session,
    *,
    flash_kind: str | None = None,
    flash_message: str | None = None,
) -> str:
    """委托列表：统计所有委托的资料 / 文件 / 询价数据，并提供飞书链接导入入口。"""
    from .daily_inquiry import TERMINAL_STATES as INQUIRY_STOP_STATES
    from .models import SignatureAsset

    commissions = session.scalars(select(Commission).order_by(Commission.id)).all()
    imports = {
        row.commission_id: row
        for row in session.scalars(
            select(CommissionImport).where(CommissionImport.status == "ok").order_by(CommissionImport.id)
        ).all()
    }
    signatures = {
        row.commission_id: row
        for row in session.scalars(select(SignatureAsset).order_by(SignatureAsset.id)).all()
    }
    rows = []
    stats = {"total": len(commissions), "fields_ok": 0, "ready": 0, "paid": 0}
    active_cases_total = 0
    for item in commissions:
        missing_fields = missing_commission_fields(item)
        if not missing_fields:
            stats["fields_ok"] += 1
        cases = session.scalars(select(Case).where(Case.commission_id == item.id)).all()
        active = [c for c in cases if c.state not in INQUIRY_STOP_STATES]
        active_cases_total += len(active)
        missing_docs = missing_documents(session, item.id)
        has_paid = any(c.state == "paid" for c in cases)
        if has_paid:
            stats["paid"] += 1
        can_start = not missing_fields and not missing_docs and not has_paid
        if can_start:
            stats["ready"] += 1
        latest_import = imports.get(item.id)
        link_cell = "—"
        if latest_import is not None:
            link_cell = (
                f'<a href="{_e(latest_import.source_url)}" target="_blank" rel="noopener">飞书文档</a>'
                f'<span class="muted">（{_e(latest_import.created_at.strftime("%m-%d %H:%M"))}）</span>'
            )
        status_cell = (
            '<span class="ready yes">可询价</span>' if can_start
            else '<span class="ready no">已付款·停止询价</span>' if has_paid
            else '<span class="ready no">未就绪</span>'
        )
        sig_asset = signatures.get(item.id)
        sig_cell = (
            f'<span class="doc-ok">{_e(sig_asset.filename)}</span>'
            if sig_asset else '<span class="doc-miss">未上传</span>'
        ) + f' <a href="/commissions/{item.id}/signature">{"重新上传" if sig_asset else "上传"}</a>'
        rows.append(
            [
                f"#{item.id}",
                f'<a href="/cases?commission={item.id}">{_e(item.legal_name)}</a>',
                _e(item.ein or "—"),
                _e(item.state_of_inc or "—"),
                str(len(cases)),
                str(len(active)),
                f'<span class="{"doc-ok" if not missing_docs else "doc-miss"}">{3 - len(missing_docs)}/3</span>',
                f'<span class="{"doc-ok" if not missing_fields else "doc-miss"}">{len(missing_fields)} 项缺失</span>'
                + (f'<span class="muted">（{_e("、".join(missing_fields))}）</span>' if missing_fields else ""),
                status_cell,
                sig_cell,
                link_cell,
            ]
        )
    knowledge_counts = dict(
        session.execute(
            select(CommissionKnowledge.commission_id, func.count()).group_by(CommissionKnowledge.commission_id)
        ).all()
    )
    import_history = session.scalars(
        select(CommissionImport).order_by(CommissionImport.id.desc()).limit(8)
    ).all()
    history_rows = [
        [
            f"#{row.id}",
            f'<a href="/cases?commission={row.commission_id}">#{row.commission_id}</a>' if row.commission_id else "—",
            f'<a href="{_e(row.source_url)}" target="_blank" rel="noopener">{_e(row.doc_title or row.source_url)}</a>',
            "LLM" if row.via == "llm" else "规则",
            f'<span class="tag {"sent" if row.status == "ok" else "failed"}">{"成功" if row.status == "ok" else "失败"}</span>',
            _e(
                row.error
                or (
                    f"填入 {len(row.filled or [])} 项，缺 {len(row.missing or [])} 项"
                    + (
                        f"；知识库 {knowledge_counts.get(row.commission_id, 0)} 条"
                        if row.commission_id in knowledge_counts
                        else ""
                    )
                )
            ),
            _e(row.created_at.strftime("%m-%d %H:%M")),
        ]
        for row in import_history
    ]
    flash = (
        f'<div class="alert {_e(flash_kind)}">{_e(flash_message)}</div>'
        if flash_message
        else ""
    )
    auto_state = (
        '<span class="tag sent">已开启</span>' if settings.daily_inquiry_enabled
        else '<span class="tag blocked">已关闭</span>'
    )
    content = f"""
<p class="crumbs"><a href="/inquiry">发起询价</a> / 委托公司</p>
{_page_header(
    "委托列表",
    desc="所有委托公司的资料、文件与询价状态一目了然。新客户用下面的<b>飞书链接导入</b>，"
         "老客户点公司名直达其 Case 列表；签名上传在 <a href='/inquiry'>发起询价</a> 页第 2.5 步。",
)}
{flash}
<div class="cards">
  <div class="card"><div class="num">{stats['total']}</div><div class="label">委托总数</div></div>
  <div class="card"><div class="num">{stats['fields_ok']}</div><div class="label">资料字段齐全</div></div>
  <div class="card"><div class="num">{stats['ready']}</div><div class="label">可发起询价</div></div>
  <div class="card"><div class="num">{active_cases_total}</div><div class="label">活跃 Case</div></div>
  <div class="card"><div class="num">{stats['paid']}</div><div class="label">已付款（停止询价）</div></div>
</div>
<div class="panel">
<h3 id="feishu-import">粘贴飞书链接，导入新客户资料</h3>
<p class="muted">两种链接都支持：<b>资料文件夹</b>（推荐，整套材料自动下载入库，公司章程 / EIN /
法人证件会直接补齐询价硬性文件，其余按语义分类存档）或<b>飞书文档</b>（纯资料表单，只导入文字字段）。
文件命名建议「公司名——材料名」（如 JA Tendo Foods——公司章程.pdf）。导入只补空缺字段，不会覆盖已有人工数据；
首次使用请先到 <a href="/settings">设置</a> 配置飞书应用凭据。</p>
<form method="post" action="/commissions/feishu">
  <div class="row">
    <div style="flex:3 1 320px"><label>飞书文档链接</label>
      <input type="text" name="feishu_url" required
        placeholder="https://xxx.feishu.cn/docx/… 或 /wiki/…"></div>
    <div><label>操作人</label><input type="text" name="reviewer" required></div>
  </div>
  <p><button type="submit">导入委托</button></p>
</form>
</div>
<h3>委托大表</h3>
{_table(["ID", "公司", "EIN", "注册州", "Case", "活跃", "必要文件", "资料字段", "询价状态", "签名", "飞书来源"], rows)}
<div class="panel">
<h3>自动询价 {auto_state}</h3>
<p class="muted">文件齐全的委托由每日批量询价自动分配代理商（批次与开关在 <a href="/settings">设置</a> 页调整）。</p>
</div>
<div class="panel">
<h3>最近导入记录</h3>
{_table(["#", "委托", "来源文档", "提取方式", "状态", "结果", "时间"], history_rows) if history_rows else '<p class="muted">还没有导入记录。</p>'}
</div>
"""
    return _layout("委托列表", "commissions", content)


def perform_import_feishu(
    session: Session,
    form: dict[str, str],
    *,
    provider=None,
) -> tuple[str, str]:
    reviewer = (form.get("reviewer") or "").strip()
    if not reviewer:
        return "error", "请填写操作人"
    url = (form.get("feishu_url") or "").strip()
    if not url:
        return "error", "请粘贴飞书文档链接"
    try:
        record = import_commission_from_feishu(session, url, reviewer=reviewer, provider=provider)
    except ValueError as exc:
        return "error", str(exc)
    if record.status == "failed":
        return "error", f"导入失败：{record.error}"
    filled = "、".join(record.filled or []) or "无新增字段"
    missing = "、".join(record.missing or [])
    detail = f"填入：{filled}；缺：{missing}" if missing else f"填入：{filled}；资料齐全"
    return "ok", f"委托 #{record.commission_id} 已从飞书文档导入（{detail}）"


def render_case(
    session: Session,
    case_id: int,
    *,
    flash_kind: str | None = None,
    flash_message: str | None = None,
) -> str | None:
    case = session.get(Case, case_id)
    if case is None:
        return None
    commission = session.get(Commission, case.commission_id)
    agent = session.get(Agent, case.agent_id)

    # 填表产物：case 级以 case_no 前缀落盘，批量产物以委托名落盘
    filled_dir = Path(settings.filled_forms_dir)
    filled_files: dict[str, Path] = {}
    if filled_dir.is_dir():
        patterns = [f"{case.case_no}_*"]
        if commission is not None:
            patterns.append(f"{commission.legal_name}_*")
        for pattern in patterns:
            for item in filled_dir.glob(pattern):
                if item.is_file():
                    filled_files[item.name] = item
    filled_rows = []
    for name, item in sorted(filled_files.items()):
        try:
            mtime = datetime.fromtimestamp(item.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        except OSError:
            mtime = "—"
        filled_rows.append(
            [
                f'<a href="/filled/{quote(name)}" target="_blank">{_e(name)}</a>',
                _e(f"{item.stat().st_size} B"),
                _e(mtime),
            ]
        )
    filled_html = (
        _table(["文件名", "大小", "生成时间"], filled_rows)
        if filled_rows
        else '<p class="muted">暂无填表产物（收到代理商表格并自动填充后生成）</p>'
    )

    facts = f"""
{_steps_bar(case.state)}
<dl class="kv">
<dt>当前进展</dt><dd>{_wait_badge(case.state)}</dd>
<dt>委托公司</dt><dd>{_e(commission.legal_name if commission else "—")}</dd>
<dt>代理商</dt><dd>{_e(agent.name if agent else "—")}</dd>
<dt>自动模式</dt><dd>{_e(case.auto_mode)}</dd>
<dt>进入当前状态</dt><dd>{_fmt_dt(case.state_entered_at)}</dd>
<dt>最后入站 / 出站</dt><dd>{_fmt_dt(case.last_inbound_at)} / {_fmt_dt(case.last_outbound_at)}</dd>
<dt>催办次数</dt><dd>{_e(case.followup_count)}</dd>
</dl>
"""

    # 新类型表单储备：LLM 判定为未见过的类型（含新字段结构）→ 提示人工"计入储备"
    registry_rows = session.scalars(
        select(FormTypeRegistry)
        .where(FormTypeRegistry.source_case_id == case.id)
        .order_by(FormTypeRegistry.id.desc())
    ).all()
    pending_registry = [item for item in registry_rows if item.status == "pending"]
    new_type_alert = ""
    if pending_registry:
        blocks = []
        for row in pending_registry:
            blocks.append(f"""
<div class="panel">
<h3>{_e(row.name)}（{_e(row.type_id)}）</h3>
<p class="muted">来自附件 {_e(row.source_filename or "—")}；样本字段 {len(row.sample_fields or [])} 个。
该表格类型此前从未见过（可能含有我们没有的字段结构），确认后计入储备并启动转化流程。</p>
<details><summary>LLM 判定依据</summary><pre>{_e(row.reason or "—")}</pre></details>
<details><summary>样本字段名</summary><pre>{_e(", ".join(row.sample_fields or []))}</pre></details>
<form method="post" action="/cases/{case.id}/form-type/convert">
  <input type="hidden" name="registry_id" value="{row.id}">
  <div class="row"><div><label>操作人</label><input type="text" name="reviewer" required></div></div>
  <p><button type="submit">计入储备</button></p>
</form>
</div>""")
        new_type_alert = (
            '<div class="alert">检测到新类型表单（不是已知类型的新格式，而是没见过的类型），'
            "请确认后计入储备：</div>" + "".join(blocks)
        )
    registry_rows_html = _table(
        ["ID", "类型", "状态", "来源附件", "字段数", "时间"],
        [
            [
                f"#{item.id}",
                _e(f"{item.name}（{item.type_id}）"),
                _tag(item.status),
                _e(item.source_filename or "—"),
                str(len(item.sample_fields or [])),
                _fmt_dt(item.converted_at or item.created_at),
            ]
            for item in registry_rows
        ],
    ) if registry_rows else '<p class="muted">暂无新类型登记</p>'

    messages = session.scalars(
        select(Message)
        .where(Message.thread_id.in_(select(Thread.id).where(Thread.case_id == case.id)))
        .order_by(Message.sent_at.asc(), Message.id.asc())
    ).all()
    message_rows = [
        [
            _e(item.direction),
            _fmt_dt(item.sent_at),
            _e(item.from_addr),
            _e(item.subject),
            f'<details><summary>查看正文</summary><pre>{_e(item.body_text)}</pre></details>',
            _attachment_links(session, item.id),
            # 入站邮件可人工「重新处理」：作废旧草稿、回滚状态后按当前分类器重跑；
            # 已发出过回复的邮件只能「强制重跑」补发更正回复（二次确认）
            (
                f'<form method="post" action="/message/{item.id}/reprocess" style="margin:0;display:inline" '
                f'onsubmit="return confirm(\'重新处理该入站邮件？旧草稿将作废，case 状态会回滚后按当前分类器重跑。\')">'
                f'<button type="submit">重新处理</button></form>'
                f'<form method="post" action="/message/{item.id}/reprocess" style="margin:0;display:inline" '
                f'onsubmit="return confirm(\'强制重跑：该邮件可能已发出过回复，重跑会再补发一封更正回复。确定继续？\')">'
                f'<input type="hidden" name="force" value="1">'
                f'<button type="submit">强制重跑</button></form>'
            )
            if item.direction == "in"
            else "",
        ]
        for item in messages
    ]

    drafts = session.scalars(select(Draft).where(Draft.case_id == case.id).order_by(Draft.id.desc())).all()
    draft_rows = []
    for draft in drafts:
        if draft.status in ("pending", "blocked"):
            actions = (
                f'<form method="post" action="/drafts/{draft.id}/approve" style="margin:0;display:inline">'
                f'<input type="hidden" name="confirm" value="yes">'
                f'<input type="text" name="reviewer" placeholder="审核人" style="width:64px" required>'
                f'<button class="btn-mini" onclick="return confirm(\'确认批准并发送该草稿？\')">批准</button></form> '
                f'<a class="btn-mini ghost" href="/drafts/{draft.id}">查看</a>'
            )
        else:
            actions = f'<a class="btn-mini ghost" href="/drafts/{draft.id}">查看</a>'
        draft_rows.append([
            f'<a href="/drafts/{draft.id}">#{draft.id}</a>',
            _e(draft.intent),
            _tag(draft.status),
            _e(draft.subject),
            _fmt_dt(draft.created_at),
            actions,
        ])

    invoices = session.scalars(select(Invoice).where(Invoice.case_id == case.id)).all()
    invoice_rows = [
        [
            f"#{item.id}",
            _e(item.invoice_no),
            _e(f"{item.amount} {item.currency}" if item.amount is not None else "未识别金额"),
            _e(item.payment_method),
            _e(item.due_date),
            _tag(item.status),
            _e(f"{item.paid_method} / {item.paid_reference}" if item.status == "paid" else None),
            _fmt_dt(item.created_at),
        ]
        for item in invoices
    ]
    unpaid = [item for item in invoices if item.status == INVOICE_UNPAID]
    unpaid_options = "".join(
        f'<option value="{item.id}">#{item.id} '
        f'{_e(item.invoice_no or "无发票号")} / '
        f'{_e(str(item.amount) if item.amount is not None else "未识别金额")} {_e(item.currency)}</option>'
        for item in unpaid
    )
    paid_form = (
        f"""
<div class="panel">
<h3>回填已付款</h3>
<form method="post" action="/cases/{case.id}/invoice-paid">
  <div class="row">
    <div><label>Invoice</label><select name="invoice_id">{unpaid_options}</select></div>
    <div><label>付款方式</label>
      <select name="method">
        <option value="wire">wire（电汇）</option>
        <option value="ach">ach</option>
        <option value="card">card（银行卡）</option>
        <option value="zelle">zelle</option>
      </select>
    </div>
    <div><label>流水号</label><input type="text" name="reference" required></div>
    <div><label>操作人</label><input type="text" name="reviewer" required></div>
  </div>
  <label><input type="checkbox" name="confirm" value="yes"> 我已确认款项已付出，回填后 Case 进入 paid</label>
  <p><button type="submit">回填已付款</button></p>
</form>
</div>
"""
        if unpaid
        else ""
    )

    quotes = session.scalars(
        select(Quote).where(Quote.case_id == case.id).order_by(Quote.id.desc())
    ).all()
    quote_rows = [
        [
            f"#{item.id}",
            _e(f"{item.amount} {item.currency}"),
            _e(", ".join(item.extras or []) or "无"),
            _e(f"{item.total_first_year} USD"),
            _e(item.vs_history_ratio),
            _fmt_dt(item.created_at),
        ]
        for item in quotes
    ]

    followups = session.scalars(
        select(FollowUpTask).where(FollowUpTask.case_id == case.id).order_by(FollowUpTask.id.desc())
    ).all()
    followup_rows = [
        [
            f"#{item.id}",
            _tag(item.status),
            _fmt_dt(item.due_at),
            _e(item.trigger_state),
            _e(f"{item.attempt_count}/{item.max_attempts}"),
        ]
        for item in followups
    ]

    events = session.scalars(
        select(AuditEvent)
        .where(AuditEvent.case_id == case.id)
        .order_by(AuditEvent.ts.desc(), AuditEvent.id.desc())
        .limit(30)
    ).all()
    event_rows = [
        [
            _fmt_dt(event.ts),
            _e(event.action),
            _e(event.decision),
            _e("；".join(event.reasons or [])),
        ]
        for event in events
    ]

    # 合规审查（CBP Bond 规则表）：最新一次运行详情 + 历史运行列表
    runs = session.scalars(
        select(ComplianceRun)
        .where(ComplianceRun.case_id == case.id)
        .order_by(ComplianceRun.id.desc())
        .limit(10)
    ).all()
    run_rows = [
        [
            f"#{item.id}",
            _ORIGIN_LABEL.get(item.origin, item.origin),
            _COMPLIANCE_TAG.get(item.overall, _e(item.overall)),
            f"{item.blocker_count} / {item.warning_count} / {item.info_count}",
            f"规则集 v{item.rule_set_version}",
            _fmt_dt(item.created_at),
        ]
        for item in runs
    ]
    compliance_detail = ""
    if runs:
        latest = runs[0]
        trig_rows = [
            [
                _e(item.get("rule_id")),
                _e(item.get("level")),
                _e(item.get("message")),
                _e((item.get("fix_hint") or "") + _evidence_note(item.get("evidence"))),
                _e(item.get("legal_basis")),
            ]
            for item in (latest.triggered or [])
        ]
        unverified_html = (
            f'<details><summary>输入不可用未判定 {len(latest.unverified)} 条'
            "（多为外部数据源规则：OFAC/Circular 570/SOS 等，接入后自动启用）</summary>"
            f"<pre>{_e('、'.join(latest.unverified))}</pre></details>"
            if latest.unverified
            else ""
        )
        compliance_detail = (
            _table(["规则", "级别", "问题", "修复建议", "依据"], trig_rows)
            if trig_rows
            else '<p class="alert ok">无触发项，文件包通过全部可判定规则</p>'
        ) + unverified_html
    else:
        compliance_detail = '<p class="muted">暂无审查记录（收到附件时自动审查）</p>'
    compliance_html = (
        f"<h3>最新审查结果：{_e(runs[0].overall if runs else '—')}</h3>{compliance_detail}"
        + _table(["运行", "来源", "结论", "阻断/告警/提示", "规则集", "时间"], run_rows)
        if runs
        else compliance_detail
    )

    flash = (
        f'<div class="alert {_e(flash_kind)}">{_e(flash_message)}</div>'
        if flash_message
        else ""
    )

    has_pending_drafts = any(d.status in ("pending", "blocked") for d in drafts)
    has_unpaid = bool(unpaid)

    pending_draft_n = sum(1 for d in drafts if d.status in ("pending", "blocked"))
    if has_pending_drafts or has_unpaid:
        todo = []
        if pending_draft_n:
            todo.append(f"{pending_draft_n} 个草稿待审核")
        if has_unpaid:
            todo.append(f"{len(unpaid)} 张发票待回填付款")
        next_action = '<div class="alert warn"><b>需要你处理：</b>' + "、".join(todo) + "</div>"
    else:
        next_action = (
            '<div class="alert ok"><b>当前状态：</b>'
            f"{_e(STATE_WAITING.get(case.state, case.state))}</div>"
        )

    mode_form = f"""
<form method="post" action="/cases/{case.id}/mode">
  <div class="row">
    <div><label>操作人</label><input type="text" name="reviewer" required></div>
    <div><label>模式</label>
      <select name="mode">
        <option value="off"{" selected" if case.auto_mode == "off" else ""}>off（全人工，只出草稿）</option>
        <option value="dry_run"{" selected" if case.auto_mode == "dry_run" else ""}>dry_run（只出草稿，不发送）</option>
        <option value="on"{" selected" if case.auto_mode == "on" else ""}>on（允许自动发送）</option>
      </select>
    </div>
  </div>
  <label><input type="checkbox" name="confirm" value="yes"> 我确认切换自动模式（on 会允许自动发送）</label>
  <p><button type="submit">保存模式</button></p>
</form>
"""

    sections = "".join([
        _section(
            "草稿",
            _table(["ID", "意图", "状态", "主题", "创建时间", "操作"], draft_rows),
            len(drafts),
            open_=True,
        ),
        _section(
            "邮件",
            _table(["方向", "时间", "发件人", "主题", "正文", "附件", "操作"], message_rows),
            len(messages),
            open_=True,
        ),
        _section(
            "合规审查",
            compliance_html,
            len(runs),
            open_=bool(runs and runs[0].overall == "REJECT"),
        ),
        _section(
            "报价",
            _table(["ID", "报价", "附加费", "首年合计", "历史倍数", "创建时间"], quote_rows),
            len(quotes),
        ),
        _section(
            "Invoice",
            _table(["ID", "发票号", "金额", "方式", "到期日", "状态", "付款回填", "创建时间"], invoice_rows) + paid_form,
            len(invoices),
            open_=has_unpaid,
        ),
        _section("填表产物", filled_html, len(filled_rows)),
        _section("新类型表单储备", registry_rows_html, len(registry_rows), open_=bool(pending_registry)),
        _section(
            "催办任务",
            _table(["ID", "状态", "到期时间", "触发状态", "尝试次数"], followup_rows),
            len(followups),
        ),
        _section(
            "审计",
            _table(["时间", "动作", "决定", "原因"], event_rows),
            len(events),
        ),
        _section("自动模式", mode_form),
    ])

    content = f"""
<p class="crumbs"><a href="/cases">Case 列表</a> / {_e(case.case_no)}</p>
{_page_header(
    _e(case.case_no),
    desc="下方按业务分区展示全部信息；分区可点击折叠/展开，重点关注区已自动展开。",
)}
{flash}
{next_action}
{new_type_alert}
{facts}
{sections}
"""
    return _layout(case.case_no, "cases", content)


def render_drafts(session: Session, status: str = "all") -> str:
    counts = dict(
        session.execute(select(Draft.status, func.count()).group_by(Draft.status)).all()
    )
    total = sum(counts.values())
    statement = select(Draft).order_by(Draft.created_at.desc())
    if status != "all":
        statement = statement.where(Draft.status == status)
    drafts = session.scalars(statement.limit(200)).all()

    rows = []
    for draft in drafts:
        case = session.get(Case, draft.case_id)
        actions = ""
        if draft.status in ("pending", "blocked"):
            actions = (
                f'<form method="post" action="/drafts/{draft.id}/approve" style="margin:0;display:inline">'
                f'<input type="hidden" name="confirm" value="yes">'
                f'<input type="text" name="reviewer" placeholder="审核人" style="width:64px" required>'
                f'<button class="btn-mini" onclick="return confirm(\'确认批准并发送该草稿？\')">批准</button></form> '
                f'<a class="btn-mini ghost" href="/drafts/{draft.id}">查看 / 编辑</a>'
            )
        rows.append(
            [
                f'<a href="/drafts/{draft.id}">#{draft.id}</a>',
                f'<a href="/cases/{draft.case_id}">{_e(case.case_no if case else draft.case_id)}</a>',
                _e(draft.intent),
                _tag(draft.status),
                _e(draft.subject),
                _fmt_dt(draft.created_at),
                actions,
            ]
        )

    tabs = _tabs(
        [
            ("all", "全部", "/drafts", total),
            ("pending", "待审", "/drafts?status=pending", counts.get("pending", 0)),
            ("blocked", "已拦截", "/drafts?status=blocked", counts.get("blocked", 0)),
            ("sent", "已发送", "/drafts?status=sent", counts.get("sent", 0)),
            ("rejected", "已拒绝", "/drafts?status=rejected", counts.get("rejected", 0)),
            ("failed", "失败", "/drafts?status=failed", counts.get("failed", 0)),
        ],
        status,
    )
    content = f"""
{_page_header(
    "草稿审核",
    desc="所有系统生成的回信都在这里先审后发。<b>待审</b>里逐封批准；点「查看 / 编辑」可先改正文再批。",
)}
{tabs}
{_table(["ID", "Case", "意图", "状态", "主题", "创建时间", "操作"], rows)}
"""
    return _layout("草稿", "drafts", content)


def render_invoices(session: Session, status: str = "unpaid") -> str:
    """发票列表页：未付发票直达回填，不再绕道 Case 主页。"""
    counts = dict(
        session.execute(select(Invoice.status, func.count()).group_by(Invoice.status)).all()
    )
    total = sum(counts.values())

    statement = select(Invoice).order_by(Invoice.created_at.desc())
    if status == "unpaid":
        statement = statement.where(Invoice.status == INVOICE_UNPAID)
    elif status != "all":
        statement = statement.where(Invoice.status == status)
    invoices = session.scalars(statement.limit(500)).all()

    rows = []
    for inv in invoices:
        case = session.get(Case, inv.case_id)
        action = (
            f'<a class="btn-mini ghost" href="/cases/{inv.case_id}">去回填付款</a>'
            if inv.status == INVOICE_UNPAID
            else f'<a href="/cases/{inv.case_id}">查看 Case</a>'
        )
        rows.append(
            [
                f'<a href="/cases/{inv.case_id}">{_e(case.case_no if case else inv.case_id)}</a>',
                _e(inv.invoice_no or "—"),
                _e(f"{inv.amount} {inv.currency}" if inv.amount is not None else "未识别金额"),
                _e(inv.payment_method),
                _e(inv.due_date),
                _tag(inv.status),
                _e(inv.paid_reference or None),
                _fmt_dt(inv.created_at),
                action,
            ]
        )

    tabs = _tabs(
        [
            ("unpaid", "未付", "/invoices", counts.get(INVOICE_UNPAID, 0)),
            ("paid", "已付", "/invoices?status=paid", counts.get("paid", 0)),
            ("all", "全部", "/invoices", total),
        ],
        status,
    )
    empty = '<p class="muted">没有符合条件的发票</p>' if not rows else ""
    content = f"""
{_page_header(
    "发票",
    desc="付款由人工确认后回填；<b>未付</b>页签里每行都有「去回填付款」直达按钮。",
)}
{tabs}
{_table(["Case", "发票号", "金额", "付款方式", "到期日", "状态", "付款流水号", "创建时间", "操作"], rows)}
{empty}
"""
    return _layout("发票", "invoices", content)


_COMPLIANCE_TAG = {
    "REJECT": '<span class="tag blocked">REJECT 阻断</span>',
    "REVIEW": '<span class="tag pending">REVIEW 待复核</span>',
    "PASS": '<span class="tag sent">PASS 通过</span>',
}
_ORIGIN_LABEL = {"inbound": "入站审查", "fill": "填表佐证"}
_SEV_LABEL = {"BLOCKER": "阻断", "WARNING": "告警", "INFO": "提示"}
_CMP_CARD_CLASS = {"REJECT": "reject", "REVIEW": "review", "PASS": "pass"}


def render_compliance(session: Session, status: str = "all", origin: str = "all") -> str:
    """合规预警监控台：跨案件汇总全部审查记录（入站审查 + 填表佐证）。"""
    overall_counts = dict(
        session.execute(
            select(ComplianceRun.overall, func.count()).group_by(ComplianceRun.overall)
        ).all()
    )
    total = sum(overall_counts.values())

    statement = select(ComplianceRun).order_by(ComplianceRun.id.desc()).limit(200)
    if status != "all":
        statement = statement.where(ComplianceRun.overall == status)
    runs = session.scalars(statement).all()
    if origin != "all":
        runs = [r for r in runs if r.origin == origin]

    # 案件与委托名映射
    case_map = {
        c.id: c for c in session.query(Case).filter(Case.id.in_({r.case_id for r in runs} or {0})).all()
    }
    commission_names: dict[int, str] = {}
    for case in case_map.values():
        commission = session.get(Commission, case.commission_id)
        commission_names[case.id] = commission.legal_name if commission else "—"

    # 涉及案件数
    involved_cases = len({r.case_id for r in runs})

    # 高频问题 Top：按 rule_id 聚合（仅统计当前筛选范围）
    rule_counter: dict[str, dict] = {}
    for run in runs:
        for item in run.triggered or []:
            rid = item.get("rule_id") or "?"
            entry = rule_counter.setdefault(
                rid, {"count": 0, "level": item.get("level", "INFO"),
                      "message": item.get("message", ""), "cases": set()}
            )
            entry["count"] += 1
            entry["cases"].add(run.case_id)
    top_rules = sorted(rule_counter.items(), key=lambda kv: -kv[1]["count"])[:4]

    # 排序：REJECT 优先，其余按时间倒序
    order = {"REJECT": 0, "REVIEW": 1, "PASS": 2}
    runs_sorted = sorted(runs, key=lambda r: (order.get(r.overall, 3), -r.id))

    cards = []
    for run in runs_sorted[:80]:
        case = case_map.get(run.case_id)
        case_no = case.case_no if case else f"#{run.case_id}"
        trig = run.triggered or []
        rule_rows = []
        for item in trig:
            level = item.get("level", "INFO")
            detail = format_evidence(item.get("evidence"))
            detail_html = f'<div class="fix">定位：{_e(detail)}</div>' if detail else ""
            rule_rows.append(
                f'<div class="cmp-rule">'
                f'<span class="sev {level.lower()}">{_e(_SEV_LABEL.get(level, level))}</span>'
                f'<div><span class="rid">{_e(item.get("rule_id", ""))}</span> '
                f'{_e(item.get("message", ""))}'
                f'<div class="fix">建议：{_e(item.get("fix_hint", ""))}</div>'
                f'{detail_html}'
                f'<div class="basis">依据：{_e(item.get("legal_basis", ""))}</div></div>'
                f'</div>'
            )
        unverified_html = ""
        if run.unverified:
            shown = "、".join(run.unverified[:6])
            more = f" 等 {len(run.unverified)} 条" if len(run.unverified) > 6 else ""
            unverified_html = (
                f'<div class="muted" style="font-size:12px;margin-top:10px">'
                f'未判定 {len(run.unverified)} 条（依赖外部数据源）：{_e(shown)}{_e(more)}</div>'
            )
        cards.append(
            f'<div class="cmp-card {_CMP_CARD_CLASS.get(run.overall, "")}">'
            f'<div class="cmp-head">'
            f'<span class="case-no"><a href="/cases/{run.case_id}">{_e(case_no)}</a></span>'
            f'<span class="muted">{_e(commission_names.get(run.case_id, ""))}</span>'
            f'{_COMPLIANCE_TAG.get(run.overall, _e(run.overall))}'
            f'<span class="origin-chip">{_e(_ORIGIN_LABEL.get(run.origin, run.origin))}</span>'
            f'<span class="cmp-meta">{_fmt_dt(run.created_at)} · 规则集 v{_e(run.rule_set_version)}</span>'
            f'</div>'
            + ("".join(rule_rows) if rule_rows else '<div class="muted">无触发项</div>')
            + unverified_html
            + "</div>"
        )
    if not cards:
        cards.append('<div class="panel muted">当前筛选范围内暂无审查记录</div>')

    tabs = _tabs(
        [
            ("all", "全部", "/compliance", total),
            ("REJECT", "阻断", "/compliance?status=REJECT", overall_counts.get("REJECT", 0)),
            ("REVIEW", "待复核", "/compliance?status=REVIEW", overall_counts.get("REVIEW", 0)),
            ("PASS", "通过", "/compliance?status=PASS", overall_counts.get("PASS", 0)),
        ],
        status,
    )

    origin_items = [
        ("all", "全部来源", "all" if origin == "all" else ""),
        ("inbound", "入站审查", "inbound"),
        ("fill", "填表佐证", "fill"),
    ]
    subparts = []
    for value, label, _ in origin_items:
        cls = "active" if value == origin else ""
        href = f"/compliance?status={status}&origin={value}" if status != "all" else f"/compliance?origin={value}"
        subparts.append(f'<a class="{cls}" href="{href}">{_e(label)}</a>')
    subtabs = '<div class="subtabs">' + "".join(subparts) + "</div>"

    stat_cards = (
        '<div class="cards">'
        f'<div class="card"><div class="label">审查总数</div><div class="num">{total}</div></div>'
        f'<div class="card"><div class="label">REJECT 阻断</div><div class="num" style="color:#dc2626">{overall_counts.get("REJECT", 0)}</div></div>'
        f'<div class="card"><div class="label">REVIEW 待复核</div><div class="num" style="color:#d97706">{overall_counts.get("REVIEW", 0)}</div></div>'
        f'<div class="card"><div class="label">PASS 通过</div><div class="num" style="color:#10b981">{overall_counts.get("PASS", 0)}</div></div>'
        f'<div class="card"><div class="label">涉及案件</div><div class="num">{involved_cases}</div></div>'
        "</div>"
    )

    top_html = ""
    if top_rules:
        cells = []
        for rid, info in top_rules:
            level = info["level"]
            cells.append(
                f'<div class="top-rule">'
                f'<span class="sev {level.lower()}">{_e(_SEV_LABEL.get(level, level))}</span> '
                f'<span class="rid">{_e(rid)}</span>'
                f'<div class="n">{info["count"]} 次 · {len(info["cases"])} 个案件</div>'
                f'<div class="muted">{_e(info["message"][:60])}</div>'
                f'</div>'
            )
        top_html = f'<h3 style="margin:18px 0 10px;font-size:14px">高频问题</h3><div class="top-rules">{"".join(cells)}</div>'

    content = f"""
{_page_header(
    "合规预警",
    desc="合规审查在两个时机自动进行：<b>① 入站审查</b>——委托文件传入时；<b>② 填表佐证</b>——我方自动填表后、发送前。"
         "REJECT 表示存在阻断项，禁止提交担保商 / CBP。",
)}
{stat_cards}
{top_html}
{tabs}
{subtabs}
{"".join(cards)}
"""
    return _layout("合规预警", "compliance", content)


def _smtp_ready() -> bool:
    return bool(settings.smtp_host and settings.smtp_user and settings.smtp_password)


def _parse_addrs(value: str | None) -> list[str]:
    return [item.strip().lower() for item in (value or "").split(",") if item.strip()]


def perform_edit(session: Session, draft_id: int, form: dict[str, str]) -> tuple[str, str]:
    reviewer = (form.get("reviewer") or "").strip()
    if not reviewer:
        return "error", "请填写审核人"
    to_addrs = _parse_addrs(form.get("to"))
    if not to_addrs:
        return "error", "收件人不能为空"
    try:
        draft = edit_draft(
            session,
            draft_id,
            reviewer=reviewer,
            subject=(form.get("subject") or "").strip() or None,
            to_addrs=to_addrs,
            cc_addrs=_parse_addrs(form.get("cc")),
            body=form.get("body") or None,
        )
    except ValueError as exc:
        return "error", str(exc)
    return "ok", f"草稿已保存，当前版本 v{draft.version}"


def perform_reject(session: Session, draft_id: int, form: dict[str, str]) -> tuple[str, str]:
    reviewer = (form.get("reviewer") or "").strip()
    reason = (form.get("reason") or "").strip()
    if not reviewer or not reason:
        return "error", "请填写审核人和拒绝原因"
    try:
        reject_draft(session, draft_id, reviewer=reviewer, reason=reason)
    except ValueError as exc:
        return "error", str(exc)
    return "ok", "草稿已拒绝"


def perform_approve(
    session: Session, draft_id: int, form: dict[str, str], channel: object | None = None
) -> tuple[str, str]:
    reviewer = (form.get("reviewer") or "").strip()
    if not reviewer:
        return "error", "请填写审核人"
    if form.get("confirm") != "yes":
        return "error", "请勾选确认后再批准发送"
    if channel is None:
        if not _smtp_ready():
            return "error", "SMTP 未配置，已取消发送；请先在 .env 填写 SMTP 账号"
        channel = ImapSmtpChannel()
    try:
        result = approve_draft(session, draft_id, reviewer=reviewer, channel=channel)
    except ValueError as exc:
        return "error", str(exc)
    if result.draft.status == "sent":
        return "ok", "已通过发送闸门并发送"
    reasons = "；".join(result.reasons or [])
    return "error", f"未发送，状态 {result.draft.status}" + (f"：{reasons}" if reasons else "")


def render_draft(
    session: Session,
    draft_id: int,
    *,
    flash_kind: str | None = None,
    flash_message: str | None = None,
) -> str | None:
    draft = session.get(Draft, draft_id)
    if draft is None:
        return None
    case = session.get(Case, draft.case_id)

    facts = f"""
<dl class="kv">
<dt>草稿 ID</dt><dd>#{draft.id}</dd>
<dt>Case</dt><dd><a href="/cases/{draft.case_id}">{_e(case.case_no if case else draft.case_id)}</a></dd>
<dt>意图</dt><dd>{_e(draft.intent)}</dd>
<dt>状态</dt><dd>{_tag(draft.status)}</dd>
<dt>收件人</dt><dd>{_e(", ".join(draft.to_addrs or []))}</dd>
<dt>抄送</dt><dd>{_e(", ".join(draft.cc_addrs or []))}</dd>
<dt>命中规则</dt><dd>{_e(", ".join(draft.rule_hits or []))}</dd>
<dt>模型</dt><dd>{_e(draft.model_id)}</dd>
<dt>输入哈希</dt><dd>{_e(draft.input_hash)}</dd>
<dt>创建 / 发送</dt><dd>{_fmt_dt(draft.created_at)} / {_fmt_dt(draft.sent_at)}</dd>
</dl>
"""
    notices = _reasons(draft.notices)
    body = _e(draft.body)
    fields = html.escape(json.dumps(draft.controlled_fields or {}, ensure_ascii=False, indent=2, default=str))
    # 草稿附件：填表产物与支持文件都在 filled_forms 目录，用 /filled/ 直接打开
    draft_attachments = []
    for path_str in list(draft.attachments or []):
        name = Path(path_str).name
        draft_attachments.append(
            f'<a href="/filled/{quote(name)}" target="_blank">{_e(name)}</a>'
        )
    attachments_html = (
        "<h2>附件</h2><ul class='reasons'>" + "".join(f"<li>{a}</li>" for a in draft_attachments) + "</ul>"
        if draft_attachments
        else ""
    )
    edited = (
        f"<h2>人工修改记录</h2><pre>{_e(draft.edited_diff)}</pre>" if draft.edited_diff else ""
    )
    error = f'<h2>发送错误</h2><pre>{_e(draft.send_error)}</pre>' if draft.send_error else ""
    flash = (
        f'<div class="alert {_e(flash_kind)}">{_e(flash_message)}</div>'
        if flash_message
        else ""
    )

    actions = ""
    if draft.status in {"pending", "blocked", "failed"}:
        smtp_hint = (
            ""
            if _smtp_ready()
            else '<div class="alert">SMTP 未配置：可以编辑或拒绝，但批准发送会被拦截。</div>'
        )
        actions = f"""
<h2 id="review">审核操作</h2>
{smtp_hint}
<div class="panel" id="action-edit">
<h3>✏️ 编辑正文</h3>
<form method="post" action="/drafts/{draft.id}/edit">
  <div class="row">
    <div><label>审核人</label><input type="text" name="reviewer" required></div>
    <div><label>收件人（逗号分隔）</label><input type="text" name="to" value="{_e(', '.join(draft.to_addrs or []))}" required></div>
    <div><label>抄送（逗号分隔）</label><input type="text" name="cc" value="{_e(', '.join(draft.cc_addrs or []))}"></div>
  </div>
  <label>主题</label><input type="text" name="subject" value="{_e(draft.subject)}">
  <label>正文</label><textarea name="body">{_e(draft.body)}</textarea>
  <p><button type="submit">保存修改</button></p>
</form>
</div>
<div class="panel" id="action-approve">
<h3>✅ 批准并发送</h3>
<form method="post" action="/drafts/{draft.id}/approve">
  <label>审核人</label><input type="text" name="reviewer" required>
  <label><input type="checkbox" name="confirm" value="yes"> 我已核对收件人、金额和正文，确认发送</label>
  <p><button type="submit">批准并发送</button></p>
</form>
</div>
<div class="panel" id="action-reject">
<h3>❌ 拒绝草稿</h3>
<form method="post" action="/drafts/{draft.id}/reject">
  <label>审核人</label><input type="text" name="reviewer" required>
  <label>拒绝原因</label><input type="text" name="reason" required>
  <p><button type="submit" class="danger">拒绝草稿</button></p>
</form>
</div>
"""

    content = f"""
<div class="crumbs"><a href="/drafts">草稿审核</a> / #{draft.id}</div>
{_page_header(
    f"草稿 #{draft.id}",
    desc="确认正文无误后批准发送；小改动直接在编辑框里改，大改动先用「拒绝」退回。",
    actions=_jump_links([("提示", "notices"), ("受控字段", "fields"), ("审核", "review")]),
)}
{flash}
{facts}
<h2>主题</h2><p>{_e(draft.subject)}</p>
<h2>正文</h2><pre>{body}</pre>
{attachments_html}
<h2 id="notices">提示</h2>{notices}
<h2 id="fields">受控字段</h2><pre>{fields}</pre>
{edited}
{error}
{actions}
"""
    return _layout(f"草稿 #{draft.id}", "drafts", content)


def render_llm(session: Session) -> str:
    stats = audit.llm_stats(session)
    shadow = stats["shadow"]
    rate = "—" if shadow["agree_rate"] is None else f"{shadow['agree_rate'] * 100:.0f}%"
    cards = [
        ("影子对比", shadow["total"]),
        ("一致", shadow["agree"]),
        ("不一致", shadow["disagree"]),
        ("一致率", rate),
        ("兜底次数", stats["fallback"]["total"]),
        ("模型草稿", stats["draft"]["total"]),
    ]
    cards_html = "".join(
        f'<div class="card"><div class="label">{_e(label)}</div><div class="num">{_e(value)}</div></div>'
        for label, value in cards
    )

    pair_rows = [
        [
            _e(pair["deterministic"]),
            _e(pair["llm"]),
            _e(pair["count"]),
            "一致" if pair["agree"] else "不一致",
        ]
        for pair in shadow["pairs"]
    ]

    events = session.scalars(
        select(AuditEvent)
        .where(AuditEvent.action.in_(audit.LLM_ACTIONS))
        .order_by(AuditEvent.ts.desc(), AuditEvent.id.desc())
        .limit(30)
    ).all()
    event_rows = [
        [
            _fmt_dt(event.ts),
            _e(event.action),
            _e(event.decision),
            _e(", ".join(event.rule_ids or [])),
            _e("；".join(event.reasons or [])),
            _e(event.model_id),
            _e(event.latency_ms),
        ]
        for event in events
    ]

    fallback_rows = [[_e(label), _e(count)] for label, count in stats["fallback"]["labels"].items()]
    draft_rows = [[_e(label), _e(count)] for label, count in stats["draft"]["decisions"].items()]

    content = f"""
{_page_header(
    "LLM 观察",
    desc="模型只做影子对比，不改判意图、不直接发信。一致率偏低说明规则需要补强——看下方「不一致」分布找原因。",
)}
{cards_html}
<h2>影子对比分布</h2>
{_table(["确定性判断", "模型判断", "次数", "结果"], pair_rows)}
<h2>意图兜底</h2>
{_table(["模型标签", "次数"], fallback_rows)}
<h2>模型草稿建议</h2>
{_table(["结果", "次数"], draft_rows)}
<h2>最近 LLM 审计</h2>
{_table(["时间", "动作", "决定", "规则", "原因", "模型", "耗时 ms"], event_rows)}
"""
    return _layout("LLM", "llm", content)


def perform_reprocess_message(session: Session, message_id: int, *, force: bool = False) -> tuple[str, str, str]:
    """重新处理入站邮件；返回 (flash 类型, flash 文案, 重定向路径)。"""
    stored = session.get(Message, message_id)
    case_id = None
    if stored is not None:
        thread_row = session.get(Thread, stored.thread_id)
        case_id = thread_row.case_id if thread_row else None
    base = f"/cases/{case_id}" if case_id else "/cases"
    try:
        summary = reprocess_message(session, message_id, actor="web", force=force)
    except ValueError as exc:
        return "error", str(exc), base
    text = f"重新处理完成：{summary['old_intent']} → {summary['new_intent']}"
    if summary.get("draft_status"):
        text += f"，新草稿 {summary['draft_status']}"
    return "ok", text, base


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlsplit(self.path)
        path = parsed.path
        # 填表产物下载：/filled/<filename> 直接回 PDF，不走 HTML 渲染
        if path.startswith("/filled/"):
            self._serve_filled(path.split("/", 2)[-1])
            return
        # 邮件附件下载：/attachment/<id>（入站从 .eml 解出，出站从 storage_key 路径读）
        if path.startswith("/attachment/"):
            try:
                attachment_id = int(path.split("/", 2)[-1])
            except ValueError:
                self.send_error(404, "Not found")
                return
            self._serve_attachment(attachment_id)
            return
        query = parse_qs(parsed.query)
        flash_kind = (query.get("kind") or [None])[0]
        flash_message = (query.get("msg") or [None])[0]
        status = 200
        session = get_session()
        try:
            if path == "/":
                body = render_dashboard(session)
            elif path == "/stats":
                body = render_stats(session)
            elif path == "/commissions":
                body = render_commissions(
                    session,
                    flash_kind=flash_kind,
                    flash_message=flash_message,
                )
            elif path.startswith("/commissions/") and path.endswith("/signature"):
                try:
                    commission_id = int(path.rstrip("/").split("/")[2])
                except (ValueError, IndexError):
                    commission_id = -1
                body = render_commission_signature(
                    session,
                    commission_id,
                    flash_kind=flash_kind,
                    flash_message=flash_message,
                )
                status = 200 if body else 404
                if body is None:
                    body = _layout("未找到", "commissions", "<h1>委托不存在</h1>")
            elif path == "/inquiry":
                body = render_inquiry(
                    session,
                    flash_kind=flash_kind,
                    flash_message=flash_message,
                )
            elif path == "/cases":
                group = (query.get("group") or ["active"])[0]
                commission_param = (query.get("commission") or [None])[0]
                try:
                    commission_id = int(commission_param) if commission_param else None
                except ValueError:
                    commission_id = None
                body = render_cases(
                    session,
                    group,
                    commission_id=commission_id,
                    state=(query.get("state") or [None])[0],
                )
            elif path.startswith("/cases/"):
                try:
                    case_id = int(path.rstrip("/").rsplit("/", 1)[1])
                except ValueError:
                    case_id = -1
                body = render_case(
                    session,
                    case_id,
                    flash_kind=flash_kind,
                    flash_message=flash_message,
                )
                status = 200 if body else 404
                if body is None:
                    body = _layout("未找到", "cases", "<h1>Case 不存在</h1>")
            elif path == "/drafts":
                body = render_drafts(session, (query.get("status") or ["all"])[0])
            elif path == "/invoices":
                body = render_invoices(session, (query.get("status") or ["unpaid"])[0])
            elif path == "/compliance":
                body = render_compliance(
                    session,
                    (query.get("status") or ["all"])[0],
                    (query.get("origin") or ["all"])[0],
                )
            elif path.startswith("/drafts/"):
                try:
                    draft_id = int(path.rstrip("/").rsplit("/", 1)[1])
                except ValueError:
                    draft_id = -1
                body = render_draft(
                    session,
                    draft_id,
                    flash_kind=flash_kind,
                    flash_message=flash_message,
                )
                status = 200 if body else 404
                if body is None:
                    body = _layout("未找到", "drafts", "<h1>草稿不存在</h1>")
            elif path == "/llm":
                body = render_llm(session)
            elif path == "/settings":
                body = render_settings(flash_kind=flash_kind, flash_message=flash_message)
            else:
                status = 404
                body = _layout("未找到", "", "<h1>页面不存在</h1>")
        finally:
            session.close()

        self._respond(status, body)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlsplit(self.path)
        parts = [item for item in parsed.path.split("/") if item]
        is_settings = parsed.path == "/settings"
        is_settings_test = parsed.path == "/settings/test"
        is_inquiry = parsed.path == "/inquiry"
        is_new_commission = parsed.path == "/inquiry/commission"
        is_document_upload = parsed.path == "/inquiry/document"
        is_inquiry_signature = parsed.path == "/inquiry/signature"
        is_feishu_import = parsed.path == "/commissions/feishu"
        is_signature_upload = (
            len(parts) == 3
            and parts[0] == "commissions"
            and parts[2] == "signature"
        )
        is_draft_action = (
            len(parts) == 3
            and parts[0] == "drafts"
            and parts[2] in {"edit", "reject", "approve"}
        )
        is_case_mode = len(parts) == 3 and parts[0] == "cases" and parts[2] == "mode"
        is_invoice_paid = (
            len(parts) == 3 and parts[0] == "cases" and parts[2] == "invoice-paid"
        )
        is_form_type_convert = (
            len(parts) == 4
            and parts[0] == "cases"
            and parts[2] == "form-type"
            and parts[3] == "convert"
        )
        is_message_reprocess = (
            len(parts) == 3 and parts[0] == "message" and parts[2] == "reprocess"
        )
        if not (
            is_settings
            or is_settings_test
            or is_inquiry
            or is_new_commission
            or is_document_upload
            or is_inquiry_signature
            or is_feishu_import
            or is_signature_upload
            or is_draft_action
            or is_case_mode
            or is_invoice_paid
            or is_form_type_convert
            or is_message_reprocess
        ):
            self._respond(404, _layout("未找到", "", "<h1>页面不存在</h1>"))
            return
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != self.headers.get("Host"):
            self._respond(403, _layout("拒绝", "", "<h1>拒绝跨站请求</h1>"))
            return

        form, files = self._read_request()
        session = get_session()
        try:
            if is_settings:
                kind, message = perform_settings(session, form)
                location = f"/settings?kind={quote(kind)}&msg={quote(message)}"
            elif is_settings_test:
                kind, message = perform_connection_test()
                location = f"/settings?kind={quote(kind)}&msg={quote(message)}"
            elif is_inquiry:
                kind, message, case_id = perform_start_inquiry(session, form)
                base = f"/cases/{case_id}" if case_id else "/inquiry"
                location = f"{base}?kind={quote(kind)}&msg={quote(message)}"
            elif is_new_commission:
                kind, message = perform_create_commission(session, form)
                location = f"/inquiry?kind={quote(kind)}&msg={quote(message)}"
            elif is_document_upload:
                kind, message = perform_upload_document(session, form, files)
                location = f"/inquiry?kind={quote(kind)}&msg={quote(message)}"
            elif is_feishu_import:
                kind, message = perform_import_feishu(session, form)
                location = f"/commissions?kind={quote(kind)}&msg={quote(message)}"
            elif is_signature_upload:
                try:
                    commission_id = int(parts[1])
                except ValueError:
                    commission_id = -1
                kind, message = perform_upload_signature(session, commission_id, form, files)
                location = f"/commissions/{commission_id}/signature?kind={quote(kind)}&msg={quote(message)}"
            elif is_inquiry_signature:
                try:
                    commission_id = int(form.get("commission_id") or 0)
                except ValueError:
                    commission_id = -1
                kind, message = perform_upload_signature(session, commission_id, form, files)
                location = f"/inquiry?kind={quote(kind)}&msg={quote(message)}"
            else:
                try:
                    item_id = int(parts[1])
                except ValueError:
                    self._respond(404, _layout("未找到", "", "<h1>记录不存在</h1>"))
                    return
                if is_message_reprocess:
                    kind, message, base = perform_reprocess_message(
                        session, item_id, force=(form.get("force") == "1")
                    )
                elif is_case_mode:
                    kind, message = perform_set_mode(session, item_id, form)
                elif is_invoice_paid:
                    kind, message = perform_invoice_paid(session, item_id, form)
                elif is_form_type_convert:
                    kind, message = perform_convert_form_type(session, item_id, form)
                elif parts[2] == "edit":
                    kind, message = perform_edit(session, item_id, form)
                elif parts[2] == "reject":
                    kind, message = perform_reject(session, item_id, form)
                else:
                    kind, message = perform_approve(session, item_id, form)
                if not is_message_reprocess:
                    base = (
                        f"/cases/{item_id}"
                        if is_case_mode or is_invoice_paid or is_form_type_convert
                        else f"/drafts/{item_id}"
                    )
                location = f"{base}?kind={quote(kind)}&msg={quote(message)}"
        finally:
            session.close()

        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _read_request(self) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
        content_type = self.headers.get("Content-Type", "")
        if not content_type.lower().startswith("multipart/form-data"):
            return self._read_form(), {}
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 20 * 1024 * 1024:
            return {}, {}
        body = self.rfile.read(length)
        raw = (
            b"Content-Type: "
            + content_type.encode("utf-8")
            + b"\r\nMIME-Version: 1.0\r\n\r\n"
            + body
        )
        message = BytesParser(policy=policy.default).parsebytes(raw)
        fields: dict[str, str] = {}
        files: dict[str, tuple[str, bytes]] = {}
        for part in message.walk():
            if part.is_multipart():
                continue
            name = part.get_param("name", header="content-disposition")
            if not name:
                continue
            filename = part.get_filename()
            payload = part.get_payload(decode=True) or b""
            if filename:
                files[name] = (filename, payload)
            else:
                fields[name] = payload.decode("utf-8", errors="replace")
        return fields, files

    def _read_form(self) -> dict[str, str]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 512 * 1024:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        parsed = parse_qs(raw, keep_blank_values=True)
        return {key: values[0] for key, values in parsed.items()}

    def _serve_attachment(self, attachment_id: int) -> None:
        """下载邮件附件。出站邮件附件落盘为 storage_key；入站附件从原始 .eml 解出。"""
        session = get_session()
        try:
            att = session.get(Attachment, attachment_id)
        finally:
            session.close()
        if att is None:
            self.send_error(404, "Attachment not found")
            return

        data: bytes | None = None
        filename = att.filename or "attachment.bin"
        # 1) 出站附件：storage_key 指向落盘文件
        if att.storage_key:
            p = Path(att.storage_key)
            if p.is_file():
                data = p.read_bytes()
        # 2) 入站附件：从原始 .eml 里按 sha256（兜底文件名）解出
        if data is None:
            from .ingest.parse import parse_email_bytes

            session = get_session()
            try:
                msg_row = session.get(Message, att.message_id)
            finally:
                session.close()
            if msg_row is not None and (msg_row.raw_path or "").strip():
                raw_path = Path(msg_row.raw_path)
                if raw_path.is_file():
                    try:
                        parsed = parse_email_bytes(raw_path.read_bytes(), channel="eml")
                    except Exception:  # noqa: BLE001
                        parsed = None
                    if parsed is not None:
                        for item in parsed.attachments:
                            if att.sha256 and item.sha256 == att.sha256:
                                data = item.content
                                break
                        if data is None:
                            for item in parsed.attachments:
                                if item.filename == att.filename:
                                    data = item.content
                                    break
        if data is None:
            self.send_error(404, "Attachment content unavailable")
            return

        mime = att.mime or _mime_for(filename)
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", f'inline; filename="{Path(filename).name}"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _serve_filled(self, filename: str) -> None:
        # 先 URL 解码（空格/中文会被编码成 %20/%XX），再只取文件名防路径穿越
        name = Path(unquote(filename)).name
        base = Path(settings.filled_forms_dir)
        file_path = base / name
        if name in {"", ".", ".."} or not file_path.is_file():
            self.send_error(404, "File not found")
            return
        data = file_path.read_bytes()
        suffix = file_path.suffix.lower()
        mime = {
            ".pdf": "application/pdf",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
            ".gif": "image/gif",
            ".txt": "text/plain; charset=utf-8",
        }.get(suffix, "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header(
            "Content-Disposition", f'inline; filename="{name}"'
        )
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _respond(self, status: int, body: str) -> None:
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:
        return


def serve(port: int = 8787, open_browser: bool = True, host: str = "127.0.0.1") -> None:
    # 输出重定向到文件时 stdout 可能是 cp1252，打印中文会崩，统一改成 UTF-8
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    shown = host if host != "0.0.0.0" else f"<本机IP>({host})"
    url = f"http://{shown}:{port}/"
    print(f"只读看板已启动：{url}（Ctrl+C 停止）")
    if open_browser:
        webbrowser.open(f"http://127.0.0.1:{port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        server.server_close()
