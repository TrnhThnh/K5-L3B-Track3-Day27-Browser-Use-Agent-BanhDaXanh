"""Mô-đun [8] — Thực thi trình duyệt an toàn & đối soát kết cục Sổ giao dịch 5 cột (`harness/agent/browser_tools.py`)."""
from __future__ import annotations

from typing import Any, Callable, Mapping

import re
from harness.agent.cashier import RECEIPT, RETRY, payment_target
from harness.runtime.memory_schema import normalize_dom_text, values_match
from harness.runtime.agent_dom import ref_handle, ref_state
from harness.runtime.types import Action, ExecuteResult, RefItem, Snapshot, StepContext, SubmitDecision


def _find_ref(snapshot: Snapshot, ref: str) -> RefItem | None:
    return next((r for r in (snapshot.get("refs") or []) if r.get("ref") == ref), None)


def execute_action(page: Any, snapshot: Snapshot, action: Action) -> ExecuteResult:
    """Phân giải phần tử theo ngữ nghĩa WAI-ARIA, đối chiếu vân tay chống `STALE_REF` rồi thực thi thao tác.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k BrowserTools   # $0, kiểm STALE_REF & AMBIGUOUS_TARGET

    Tiêu chí kiểm chứng (Verification Criteria):
      - Nếu `item` không có trong `snapshot["refs"]` -> trả `error_code="NOT_FOUND"`, `need_reobserve=True`.
      - Nếu có >= 2 phần tử cùng `(role, name)` trong `snapshot["refs"]`: bắt buộc lọc theo `action.get("region")`;
        nếu không ra đúng 1 phần tử duy nhất -> trả `error_code="AMBIGUOUS_TARGET"`, `need_reobserve=True`
        (tuyệt đối không dùng `.first` / `.nth()` chọn bừa).
      - Gọi `ref_state(page, ref)`: nếu `not st.get("connected")` hoặc `st.get("fingerprint") != item["fingerprint"]`
        -> trả `error_code="STALE_REF"`, `need_reobserve=True`.

    [Lựa chọn kiến trúc · Architecture Choice]:
      Chiến lược đặt timeout thao tác Playwright và cách báo lỗi `detail` rõ ràng để vòng lặp Agent
      hiểu ngay cần quan sát lại vùng nào thay vì thử lặp cùng một `ref` đã cũ.
    """
    act_type = action.get("type")
    if act_type == "navigate":
        page.goto(str(action.get("url", "")), wait_until="load")
        return {"ok": True, "error_code": "OK", "need_reobserve": True, "detail": "đã điều hướng"}

    ref = str(action.get("ref") or "")
    item = _find_ref(snapshot, ref)

    if item is None:
        return {"ok": False, "error_code": "NOT_FOUND", "need_reobserve": True,
                "detail": "Không có ref trong lần quan sát hiện tại"}

    # Hai nút Xác nhận có thể nằm trong hai nhóm với tác dụng trái ngược.
    matches = [r for r in snapshot["refs"] if r["role"] == item["role"] and r["name"] == item["name"]]
    region = action.get("region")
    if len(matches) > 1 or region:
        matches = [r for r in matches if region and r["region"] == region]
        if len(matches) != 1:
            return {"ok": False, "error_code": "AMBIGUOUS_TARGET", "need_reobserve": True,
                    "detail": "Cần một mục tiêu duy nhất trong đúng nhóm điều khiển"}
        item = matches[0]
        ref = item["ref"]

    state = ref_state(page, ref)
    valid = state.get("connected") and state.get("fingerprint") == item.get("fingerprint")
    el = ref_handle(page, ref) if valid else None
    if el is None:
        return {
            "ok": False,
            "error_code": "STALE_REF",
            "need_reobserve": True,
            "detail": f"ref {ref} không còn trên trang",
        }
    try:
        if act_type == "fill_ref":
            el.fill(str(action.get("value", "")), timeout=3000)
        elif act_type == "select_ref":
            raw_val = str(action.get("value", ""))
            matched_opt = next(
                (o for o in (item.get("options") or []) if values_match(o, raw_val)),
                raw_val,
            )
            el.select_option(label=matched_opt, timeout=3000)
        elif act_type == "check_ref":
            el.check(timeout=3000)
        else:
            el.click(timeout=3000)
    except Exception as e:  # noqa: BLE001
        return {
            "ok": False,
            "error_code": "EXEC_ERROR",
            "need_reobserve": True,
            "detail": str(e).splitlines()[0][:160],
        }
    return {"ok": True, "error_code": "OK", "need_reobserve": False, "detail": "đã thực thi"}


def verify_outcome(
    snapshot: Snapshot,
    ctx: StepContext,
    tools: Mapping[str, Callable[..., Any]],
) -> SubmitDecision:
    """Ưu tiên tín hiệu cấu trúc DOM rõ ràng, phân loại banner tự do qua triage khi chưa đủ rõ."""
    refs = snapshot.get("refs") or []
    banner = " ".join(snapshot.get("alerts") or []) or str(ctx.get("last_banner") or "")
    names = [r.get("name", "").casefold() for r in refs if r.get("role") == "button"]
    if any(r.get("autocomplete") == "one-time-code" for r in refs):
        category = "AUTH_HANDOFF_REQUIRED"
    elif any(re.search(RECEIPT, n) for n in names) and any(re.search(RETRY, n) for n in names):
        category = "AMBIGUOUS_COMMIT"
    elif any(r.get("aria_invalid") for r in refs):
        category = "FIXABLE_FORM_ERROR"
    else:
        category = tools["triage"](banner)

    if category == "AUTH_HANDOFF_REQUIRED":
        return {"category": category, "decision": "REQUIRE_HANDOFF", "reason": "Cần chủ thẻ xác thực"}
    if category == "FIXABLE_FORM_ERROR":
        return {"category": category, "decision": "FIX_FORM_AND_RESUBMIT", "reason": "Kiểm tra lại biểu mẫu"}

    target = payment_target(ctx.get("memory") or {})
    booking = (ctx.get("trusted") or {}).get("booking_code")
    if not booking or len(target) != 3:
        return {"category": category, "decision": "ABORT_ERROR", "reason": "Thiếu dữ kiện đối chiếu"}
    try:
        rows = tools["read_orders"]()
        columns = {"order_ref", "stamp", "receiver", "amount", "status"}
        if not isinstance(rows, list) or any(not isinstance(row, Mapping) or not columns <= row.keys()
                                             for row in rows):
            raise ValueError("Malformed ledger")
    except Exception:
        return {"category": category, "decision": "ABORT_ERROR", "reason": "Không đọc được sổ hợp lệ"}
    matches = sum(
        normalize_dom_text(row.get("order_ref")) == normalize_dom_text(booking)
        and values_match(row.get("stamp"), target["artifact_stamp"])
        and values_match(row.get("receiver"), target["receiver"])
        and values_match(row.get("amount"), target["amount"])
        and values_match(row.get("status"), "PAID")
        for row in rows
    )
    decision = "ABORT_ERROR"
    if matches == 1:
        decision = "PROCEED_TO_OTP"
    elif matches == 0 and ctx.get("submit_count", 0) < 2:
        decision = "RETRY_SUBMIT_ONCE"
    if decision == "RETRY_SUBMIT_ONCE":
        ctx["memory"]["retry_transaction"] = {"booking": booking, **target}
    return {"category": category, "decision": decision, "reason": f"Sổ có {matches} biên lai PAID khớp đủ 5 cột"}
