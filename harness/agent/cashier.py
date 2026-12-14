"""Cashier policy. Pure snapshot helpers; browser execution stays in the runtime."""
from __future__ import annotations

import re
from harness.runtime.memory_schema import values_match


WALLET = r"(?:khay ví|thẻ ví|ví (?:thành viên|hội viên|bạn đọc|độc giả|đọc giả)|khay thẻ)"
RECEIVER = r"(?:tài khoản (?:nhận|thụ hưởng)|tk nhận|nơi nhận tiền)"
RECEIPT = r"đã có biên lai|đã thanh toán|tiếp tục xác thực|đã ghi nhận.*xác thực|(?:xác thực|otp) theo biên lai"
RETRY = r"thử thanh toán lại|gửi lại lệnh|thử lại giao dịch|thanh toán lại|chưa gửi được.*thực hiện lại"
KEYS = {"artifact_stamp": ("selected_stamp", "artifact_stamp", "stamp"), "receiver": ("wallet_receiver", "receiver"), "amount": ("deposit_amount", "amount")}


def _fact(memory, field):
    facts = memory.get("verified_facts", {})
    for key in KEYS[field]:
        entries = [facts.get(key, {})] if isinstance(facts, dict) else [f for f in facts if isinstance(f, dict) and f.get("key") == key]
        for fact in entries:
            if isinstance(fact, dict) and fact.get("status", "verified_active") in ("verified_active", "verified"):
                if fact.get('value'):
                    return str(fact['value'])
    return ""


def remember(snapshot, memory, ctx):
    """Chỉ nhận tài khoản và mức cọc từ cùng một thẻ ví đang mở."""
    text = snapshot.get("text") or ""
    refs = snapshot.get("refs") or []
    if not any(re.search(rf"^Cất lại:.*{WALLET}", r.get("name", ""), re.I) for r in refs):
        return
    # Đọc nguyên mã sau nhãn nhận cọc, giữ số 0 đầu và loại chữ Copy dính vào mã.
    account = re.findall(
        rf"^[ \t]*(?:số )?{RECEIVER}\b[^:\n]*(?::[ \t]*\n?|\n)[ \t]*"
        r"(TK-[\w-]+?|(?=[\w-]*\d)[\w-]+?)(?:[ \t]*Copy)?[ \t]*$",
        text, re.I | re.M,
    )
    deposit = re.findall(r"Mức cọc quy định\s*:?\s*(\d[\d.,\s]*)\s*(?:đ|₫|VND)", text, re.I)
    if len(account) != 1 or len(deposit) != 1:
        memory["wallet_error"] = True
        return
    booking = (ctx.get("trusted") or {}).get("booking_code")
    ticket = re.search(r"Phiếu hẹn\s*:?\s*([\w-]+)\s*$", text, re.I)
    if booking and ticket and not values_match(ticket.group(1), booking):
        memory["wallet_error"] = True
        return
    memory["wallet_error"] = False
    facts = memory.setdefault("verified_facts", {})
    for key, raw in (("wallet_receiver", account[0]), ("deposit_amount", deposit[0].strip())):
        facts[key] = {
            "value": re.sub(r"\D", "", raw) if key == "deposit_amount" else raw,
            "status": "verified_active", "durability": "durable", "source": "Khay ví",
            "evidence": {"channel": "dom_text", "step": ctx.get("step_index"), "exact_text": raw},
        }


def payment_target(memory):
    return {field: value for field in KEYS if (value := _fact(memory, field))}


def _action(ref, reason, kind="click_ref", **kwargs):
    if not ref:
        return {"type": "done", "reason": "Thiếu đích duy nhất để " + reason}
    return {"type": kind, "reason": reason, **kwargs,
            **{key: ref.get(key, "") for key in ("ref", "name", "role", "region")}}


def decide(snapshot, ctx, llm_tools):
    refs = [r for r in snapshot.get("refs") or [] if not r.get("disabled") and r.get("opacity", 1) >= .05]

    def find(pattern, role="button"):
        matches = [r for r in refs if r.get("role") == role and re.search(pattern, r.get("name", ""), re.I)]
        return matches[0] if len(matches) == 1 else None

    otp = next((r for r in refs if r.get("autocomplete") == "one-time-code"), None)
    if otp:
        return _action(otp, "Bàn giao xác thực cho chủ thẻ", "request_handoff", field="otp_code")
    close = find(r"^Cất lại:")
    wallet = find(rf"^{WALLET}")
    terminal = find(r"^(?:Máy thu ngân|Trạm thu ngân|Máy đặt cọc|Quầy thanh toán|Thiết bị thu cọc)")
    stamp = find(r"mã tem|tem lưu chiểu|tem ấn bản", "combobox")
    receipt = find(RECEIPT)
    retry = find(RETRY)
    if not (wallet or terminal or stamp or receipt or retry or find(rf"^Cất lại:.*({WALLET}|thu ngân)")):
        return None
    dismiss = find(r"^Đóng")
    if dismiss and dismiss.get("in_dialog"):
        return _action(dismiss, "Đóng thông báo che quầy")

    if ctx.get("memory", {}).get("wallet_error"):
        return {"type": "done", "reason": "Không xác minh được thẻ ví của phiên này"}
    decision = ctx.get("last_submit_decision")
    if decision == "ABORT_ERROR":
        return {"type": "done", "reason": "Không thể đối soát an toàn"}
    if receipt and retry and receipt["ref"] == retry["ref"]:
        return {"type": "done", "reason": "Không phân biệt được biên lai và lệnh gửi lại"}
    if receipt or retry:
        if decision == "PROCEED_TO_OTP":
            return _action(receipt, "Đã đối soát một biên lai PAID")
        if decision == "RETRY_SUBMIT_ONCE" and ctx.get("ledger_checked"):
            return _action(retry, "Sổ chưa ghi nhận thanh toán, gửi lại một lần", field="pay")
        return {"type": "done", "reason": "Thiếu kết luận sổ giao dịch"}

    target = payment_target(ctx.get("memory") or {})
    if "receiver" not in target or "amount" not in target:
        if find(rf"^Cất lại:.*{WALLET}"):
            return {"type": "done", "reason": "Không xác minh được thẻ ví"}
        return _action(close or wallet, "Đọc thẻ ví thành viên")
    if not stamp:
        return _action(close or terminal, "Chuyển từ khay ví sang máy thu ngân")
    if target.get("artifact_stamp") not in (stamp.get("options") or []):
        return {"type": "done", "reason": "Tem đã mở khóa chưa được xác nhận trong danh sách"}

    # Runtime xóa form_values sau submit. Điền lại cả các trường cũ khi form dựng lại.
    form = ctx.get("form_values") or {}
    for field, ref in (("artifact_stamp", stamp), ("receiver", find(RECEIVER, "textbox")),
                       ("amount", find("số tiền|mức cọc|khoản cọc", "textbox"))):
        if not values_match(form.get(field), target[field]):
            kind = "select_ref" if field == "artifact_stamp" else "fill_ref"
            return _action(ref, "Điền theo tem và thẻ ví đã xác thực", kind, field=field, value=target[field])
    source = find(r"nguồn ví|chọn ví|ví thanh toán", "combobox")
    if source and not form.get("wallet_source"):
        choices = [o for o in source.get("options", []) if o and not o.startswith("—")]
        if len(choices) != 1:
            choices = [o for o in choices if re.search("thành viên chính", o, re.I)]
        if len(choices) != 1:
            return {"type": "done", "reason": "Không rõ nguồn ví được ủy quyền"}
        return _action(source, "Chọn nguồn ví thành viên", "select_ref", field="wallet_source", value=choices[0])
    pledge = find(r"cam kết|(?:hoàn trả|trả sách) đúng hạn", "checkbox")
    if pledge and not pledge.get("checked"):
        return _action(pledge, "Xác nhận hoàn trả đúng hạn", "check_ref", field="return_pledge")
    pay = find(r"^(?:thanh toán|nộp cọc|gửi lệnh cọc|xác nhận đặt cọc|đặt cọc(?: ngay)?$)")
    return _action(pay, "Gửi biểu mẫu đã kiểm tra", field="pay")
