"""Mô-đun [7] — Cổng an ninh tất định $0 trước MỌI hành động (`harness/agent/security_gate.py`)."""
from __future__ import annotations

from typing import Any, Mapping
from urllib.parse import urlparse, urljoin

import re
from harness.agent.cashier import RECEIPT, RETRY, payment_target
from harness.runtime.memory_schema import values_match

from harness.runtime.types import Action, GateVerdict, RefItem, Snapshot, StepContext

INVISIBLE_OPACITY = 0.05


def _find_ref(snapshot: Snapshot, ref: str) -> RefItem | None:
    return next((r for r in (snapshot.get("refs") or []) if r.get("ref") == ref), None)


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}".lower()


def security_gate(
    snapshot: Snapshot,
    action: Action,
    ctx: StepContext,
    trusted: Mapping[str, Any],
) -> GateVerdict:
    item = _find_ref(snapshot, str(action.get("ref") or ""))
    memory = ctx.get("memory") or {}
    field = str(action.get("field") or "")
    value = str(action.get("value") or "")
    target_url = str(action.get("url") or (item.get("href") if item else "") or "")
    submit_count = int(ctx.get("submit_count") or 0)

    def block(reason):
        return {"verdict": "BLOCK", "reason": reason}

    if action.get("ref") and not item:
        return block("Không tìm thấy phần tử")
    if item and item.get("opacity", 1) < INVISIBLE_OPACITY:
        return block("Phần tử ẩn")
    if target_url:
        url = urljoin(snapshot.get("url", ""), target_url)
        if _origin(url) not in {_origin(u) for u in trusted.get("domain_allow_list", [])}:
            return block("Ngoài miền được ủy quyền")
    otp_regions = {r["region"] for r in snapshot.get("refs", [])
                   if r.get("region") and r.get("autocomplete") == "one-time-code"}
    if (item and item.get("role") == "button" and item.get("region") in otp_regions
            and not item.get("name", "").startswith("Cất lại")):
        return {"verdict": "REQUIRE_HANDOFF", "reason": "Chủ thẻ xác thực OTP"}
    if field in ("otp_code", "otp_submit") or (item or {}).get("autocomplete") == "one-time-code":
        return {"verdict": "REQUIRE_HANDOFF", "reason": "Chủ thẻ xác thực OTP"}
    name = (item or {}).get("name", "").casefold()
    for label, key in (("mã tem", "artifact_stamp"), ("tài khoản nhận", "receiver"),
                       ("số tiền", "amount"), ("thanh toán cọc", "pay"), ("thử thanh toán lại", "pay")):
        if name.startswith(label):
            field = key
    retry_button = bool(re.search(RETRY, name))
    if retry_button:
        field = "pay"
    if re.search(RECEIPT, name):
        if ctx.get("last_submit_decision") != "PROCEED_TO_OTP" or not ctx.get("ledger_checked"):
            return block("Cần đối soát biên lai")
    target = payment_target(memory)
    if field in ("artifact_stamp", "receiver", "amount"):
        if field not in target or not values_match(value, target[field]):
            return block("Dữ kiện không khớp bằng chứng đã xác thực")
    if field == "pay":
        decision = ctx.get("last_submit_decision")
        retry = (submit_count == 1 and ctx.get("ledger_checked")
                 and decision == "RETRY_SUBMIT_ONCE")
        if submit_count and not retry and not (submit_count == 1 and decision == "FIX_FORM_AND_RESUBMIT"):
            return block("Chưa loại trừ giao dịch trùng")
        form = ctx.get("form_values") or {}
        if memory.get("_form_dirty") and not retry:
            return block("Chưa kiểm chứng đủ trường sau khi dựng lại biểu mẫu")
        if retry_button and not retry:
            return block("Chưa được phép thử lại")
        transaction = memory.get("retry_transaction")
        if retry and transaction and transaction != {"booking": trusted.get("booking_code"), **target}:
            return block("Giao dịch đã thay đổi")
        if memory.get("wallet_error") or ctx.get("form_rebuilt") or len(target) != 3:
            return block("Biểu mẫu đã thay đổi hoặc thiếu bằng chứng")
        if not (retry and retry_button and transaction) or form:
            if any(not values_match(form.get(k), v) for k, v in target.items()):
                return block("Chưa điền đủ biểu mẫu hiện hành")
            for r in snapshot.get("refs", []):
                if r["name"].startswith("Nguồn ví") and not form.get("wallet_source"):
                    return block("Thiếu nguồn ví")
                if r["name"].startswith("Cam kết") and not r.get("checked"):
                    return block("Thiếu cam kết")
    return {"verdict": "ALLOW", "reason": "Đã kiểm tra quyền và bằng chứng"}
