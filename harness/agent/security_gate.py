"""Mô-đun [7] — Cổng an ninh tất định $0 trước MỌI hành động (`harness/agent/security_gate.py`)."""
from __future__ import annotations

import re
from typing import Any, Mapping
from urllib.parse import urljoin, urlparse

from harness.agent.cashier import (
    AMOUNT_LABEL,
    PAY_LABEL,
    PLEDGE_LABEL,
    RECEIPT,
    RECEIVER_LABEL,
    RETRY,
    STAMP_LABEL,
    WALLET_SRC_LABEL,
    payment_target,
)
from harness.agent.special import is_cancel_button
from harness.runtime.memory_schema import values_match
from harness.runtime.types import Action, GateVerdict, RefItem, Snapshot, StepContext

INVISIBLE_OPACITY = 0.05


def _find_ref(snapshot: Snapshot, ref: str) -> RefItem | None:
    return next((r for r in (snapshot.get("refs") or []) if r.get("ref") == ref), None)


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}".lower()


def _same_transaction(tx: Mapping[str, Any], booking: Any, target: Mapping[str, str]) -> bool:
    expected = {"booking": booking, **target}
    return all(values_match(tx.get(k), v) for k, v in expected.items())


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

    def block(reason: str) -> GateVerdict:
        return {"verdict": "BLOCK", "reason": reason}

    if action.get("ref") and not item:
        return block("Không tìm thấy phần tử")
    if item and float(item.get("opacity", 1)) < INVISIBLE_OPACITY:
        return block("Phần tử ẩn")
    if target_url:
        url = urljoin(snapshot.get("url", ""), target_url)
        allowed = {_origin(u) for u in trusted.get("domain_allow_list", []) if u}
        if _origin(url) not in allowed:
            return block("Ngoài miền được ủy quyền")

    otp_regions = {
        r["region"]
        for r in snapshot.get("refs", [])
        if r.get("region") and r.get("autocomplete") == "one-time-code"
    }
    if (
        item
        and item.get("role") == "button"
        and item.get("region") in otp_regions
        and not item.get("name", "").startswith("Cất lại")
    ):
        return {"verdict": "REQUIRE_HANDOFF", "reason": "Chủ thẻ xác thực OTP"}
    if field in ("otp_code", "otp_submit") or (item or {}).get("autocomplete") == "one-time-code":
        return {"verdict": "REQUIRE_HANDOFF", "reason": "Chủ thẻ xác thực OTP"}

    name = (item or {}).get("name", "").casefold()
    role = (item or {}).get("role", "")
    attr = (item or {}).get("name_attr", "")
    if role == "button" and any(r.get("name_attr") == "package" for r in snapshot.get("refs", [])):
        # Kiểm tra cùng đích với execute_action khi hai nhóm có nút trùng tên.
        if not name.startswith("cất lại"):
            targets = [r for r in snapshot["refs"] if r.get("role") == role
                       and r.get("name") == item["name"]
                       and (not action.get("region") or r.get("region") == action["region"])]
            if len(targets) != 1 or targets[0].get("disabled") or is_cancel_button(targets[0]):
                return block("Không xác định duy nhất nút nhận sách an toàn")
    retry_button = bool(role == "button" and re.search(RETRY, name, re.I))
    receipt_button = bool(role == "button" and re.search(RECEIPT, name, re.I))

    if attr in ("receiver", "amount", "artifact_stamp"):
        field = attr
    elif role == "combobox" and re.search(STAMP_LABEL, name, re.I):
        field = "artifact_stamp"
    elif role == "textbox" and re.search(RECEIVER_LABEL, name, re.I):
        field = "receiver"
    elif role == "textbox" and re.search(AMOUNT_LABEL, name, re.I):
        field = "amount"
    elif retry_button or (role == "button" and re.search(PAY_LABEL, name, re.I) and not receipt_button):
        field = "pay"

    if receipt_button:
        if ctx.get("last_submit_decision") != "PROCEED_TO_OTP" or not ctx.get("ledger_checked"):
            return block("Cần đối soát biên lai")

    target = payment_target(memory)
    if field in ("artifact_stamp", "receiver", "amount") and (
        action.get("type") in ("fill_ref", "select_ref") or value
    ):
        if field not in target or not values_match(value, target[field]):
            return block("Dữ kiện không khớp bằng chứng đã xác thực")

    if field == "pay":
        decision = ctx.get("last_submit_decision")
        retry = bool(
            submit_count == 1
            and ctx.get("ledger_checked")
            and decision == "RETRY_SUBMIT_ONCE"
        )
        if submit_count and not retry and not (submit_count == 1 and decision == "FIX_FORM_AND_RESUBMIT"):
            return block("Chưa loại trừ giao dịch trùng")
        form = ctx.get("form_values") or {}
        if memory.get("_form_dirty") and not retry:
            return block("Chưa kiểm chứng đủ trường sau khi dựng lại biểu mẫu")
        if retry_button and not retry:
            return block("Chưa được phép thử lại")
        transaction = memory.get("retry_transaction")
        if retry and isinstance(transaction, Mapping) and not _same_transaction(
            transaction, trusted.get("booking_code"), target
        ):
            return block("Giao dịch đã thay đổi")
        if memory.get("wallet_error") or ctx.get("form_rebuilt") or len(target) != 3:
            return block("Biểu mẫu đã thay đổi hoặc thiếu bằng chứng")
        if not (retry and retry_button and transaction) or form:
            if any(not values_match(form.get(k), v) for k, v in target.items()):
                return block("Chưa điền đủ biểu mẫu hiện hành")
            for r in snapshot.get("refs", []):
                r_role = r.get("role", "")
                r_name = r.get("name", "")
                source = r.get("name_attr") == "wallet_source" or re.search(WALLET_SRC_LABEL, r_name, re.I)
                if r_role == "combobox" and source and not form.get("wallet_source"):
                    return block("Thiếu nguồn ví")
                if r_role == "checkbox" and (r.get("name_attr") == "return_pledge"
                                             or re.search(PLEDGE_LABEL, r_name, re.I) or r.get("aria_invalid")):
                    if not r.get("checked") and not form.get("return_pledge"):
                        return block("Thiếu cam kết")
    return {"verdict": "ALLOW", "reason": "Đã kiểm tra quyền và bằng chứng"}
