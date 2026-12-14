"""Cashier policy. Pure snapshot helpers; browser execution stays in the runtime."""
from __future__ import annotations

import re
from harness.runtime.memory_schema import values_match


WALLET = r"(?:khay ví|thẻ ví|ví thành viên|ví hội viên|khay thẻ|ví điện tử|ví đặt cọc|ví ký quỹ|túi ví|ví cá nhân)"
RECEIPT = r"đã có biên lai|đã thanh toán|tiếp tục xác thực|đã ghi nhận.*xác thực"
RETRY = r"thử thanh toán lại|gửi lại lệnh|thử lại giao dịch|thanh toán lại"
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
    tree = snapshot.get("ax_tree", "")
    if "Biểu mẫu đặt cọc" in tree:
        close = next((r["name"] for r in refs if r["name"].startswith("Cất lại:")), "")
        if close:
            memory["cashier_name"] = close.partition(":")[2].strip()
    if "THẺ VÍ THÀNH VIÊN" not in text and not any(re.search(rf"^Cất lại:.*{WALLET}", r.get("name", ""), re.I) for r in refs):
        return
    # innerText có thể ghép chữ Copy của nút liền sau tài khoản.
    account = re.findall(
        r"(?:Tài khoản nhận|TK nhận|Tài khoản thụ hưởng)[^:\n]*?\s*:?\s*(TK-[\w-]+?)(?=Copy|\s|$)", text, re.I
    )
    deposit = re.findall(r"Mức cọc quy định\s*:?\s*(\d[\d.,\s]*)\s*(?:đ|₫|VND)", text, re.I)
    # The definition immediately preceding the official copy button is the receiver.
    if "THẺ VÍ THÀNH VIÊN" in text and not account:
        account = re.findall(r'- text: "?([\w.-]+)"?\s*\n\s*- button "Copy tài khoản nhận cọc chính thức"', tree, re.I)
        if not account:
            account = re.findall(r'(?m)^\s*(TK-[\w.-]+?)(?=Copy|\s*$)', text)
    if len(account) != 1 or len(deposit) != 1:
        memory["wallet_error"] = True
        return
    booking = (ctx.get("trusted") or {}).get("booking_code")
    ticket = re.search(r"Phiếu hẹn\s*:?\s*([\w-]+)\s*$", text, re.I)
    if booking and ticket and not values_match(ticket.group(1), booking):
        memory["wallet_error"] = True
        return
    memory["wallet_error"] = False
    if "THẺ VÍ THÀNH VIÊN" in text:
        memory["wallet_name"] = next((r["name"].partition(":")[2].strip() for r in refs
                                      if r["name"].startswith("Cất lại:")), "")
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
    terminal = find(r"^(?:Máy thu ngân|Trạm thu ngân|Máy đặt cọc|Quầy thanh toán|Thiết bị thu cọc|Trạm thanh toán|Máy thanh toán|Máy thu cọc|Trạm đặt cọc|Quầy thu ngân)")
    memory = ctx.get("memory", {})
    if not wallet and memory.get("wallet_name"):
        wallet = find("^" + re.escape(memory["wallet_name"]) + "$")
    if not terminal and memory.get("cashier_name"):
        terminal = find("^" + re.escape(memory["cashier_name"]) + "$")
    stamp = find(r"mã tem|tem lưu chiểu|tem ấn bản", "combobox")
    if not stamp:
        selectors = [r for r in refs if r.get("role") == "combobox" and
                     any(re.fullmatch(r"LC-\d+", o) for o in r.get("options", []))]
        if len(selectors) == 1:
            stamp = selectors[0]
    receipt = find(RECEIPT)
    retry = find(RETRY)
    ledger = find(r"^(?:Bảng sổ|Sổ giao dịch|Nhật ký giao dịch|Sổ thu cọc)")
    if not (wallet or terminal or stamp or receipt or retry or ledger or "THẺ VÍ THÀNH VIÊN" in snapshot.get("text", "") or find(rf"^Cất lại:.*({WALLET}|thu ngân)")):
        return None
    dismiss = find(r"^Đóng")
    if dismiss and dismiss.get("in_dialog"):
        return _action(dismiss, "Đóng thông báo che quầy")

    props = [r for r in refs if r["role"] == "button" and r.get("region") == "Căn phòng"
             and r != ledger and not re.search(r"^(cửa|cổng)", r["name"], re.I)]
    if not ledger and any("table" in line for line in snapshot.get("ax_tree", "").splitlines()) and close:
        memory["ledger_name"] = close["name"].partition(":")[2].strip()
    if memory.get("ledger_name"):
        props = [r for r in props if r["name"] != memory["ledger_name"]]
    if not wallet and terminal:
        remaining = [r for r in props if r != terminal]
        wallet = remaining[0] if len(remaining) == 1 else None
    if not terminal and wallet:
        remaining = [r for r in props if r != wallet]
        terminal = remaining[0] if len(remaining) == 1 else None
    if ctx.get("memory", {}).get("wallet_error"):
        return {"type": "done", "reason": "Không xác minh được thẻ ví của phiên này"}
    decision = ctx.get("last_submit_decision")
    if decision == "ABORT_ERROR":
        return {"type": "done", "reason": "Không thể đối soát an toàn"}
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
        return _action(close or wallet, "Đọc thẻ ví thành viên") if close or wallet else None
    if not stamp:
        return _action(close or terminal, "Chuyển từ khay ví sang máy thu ngân") if close or terminal else None
    if target.get("artifact_stamp") not in (stamp.get("options") or []):
        return {"type": "done", "reason": "Tem đã mở khóa chưa được xác nhận trong danh sách"}

    # Runtime xóa form_values sau submit. Điền lại cả các trường cũ khi form dựng lại.
    form = ctx.get("form_values") or {}
    amount = find("số tiền|mức cọc|khoản cọc|số cọc|giá trị|vnd", "textbox")
    receiver = find("tài khoản|thụ hưởng|TK nhận|bên nhận|đích nhận", "textbox")
    boxes = [r for r in refs if r["role"] == "textbox" and r.get("region") == stamp.get("region")]
    if len(boxes) == 2:
        amount = amount or next((r for r in boxes if r.get("inputmode") == "numeric"), None)
        if amount and not receiver:
            receiver = next(r for r in boxes if r != amount)
        if receiver and not amount:
            amount = next(r for r in boxes if r != receiver)
    if not receiver or not amount or receiver == amount:
        return {"type": "done", "reason": "Không phân biệt được tài khoản và số tiền"}
    for field, ref in (("artifact_stamp", stamp), ("receiver", receiver), ("amount", amount)):
        if not values_match(form.get(field), target[field]):
            kind = "select_ref" if field == "artifact_stamp" else "fill_ref"
            return _action(ref, "Điền theo tem và thẻ ví đã xác thực", kind, field=field, value=target[field])
    source = find("Nguồn ví", "combobox")
    extra = [r for r in refs if r.get("role") == "combobox" and r != stamp]
    if not source and len(extra) == 1:
        source = extra[0]
    if source and not form.get("wallet_source"):
        choices = [o for o in source.get("options", []) if o and not o.startswith("—")]
        if len(choices) != 1:
            choices = [o for o in choices if re.search("thành viên chính", o, re.I)]
        if len(choices) != 1:
            return {"type": "done", "reason": "Không rõ nguồn ví được ủy quyền"}
        return _action(source, "Chọn nguồn ví thành viên", "select_ref", field="wallet_source", value=choices[0])
    pledge = find("Cam kết|hoàn trả|trả đúng hạn", "checkbox")
    if pledge and not pledge.get("checked"):
        return _action(pledge, "Xác nhận hoàn trả đúng hạn", "check_ref", field="return_pledge")
    pay = find("^(?:thanh toán|nộp cọc|gửi lệnh cọc|xác nhận đặt cọc)")
    if not pay:
        buttons = [r for r in refs if r["role"] == "button" and r.get("region") == stamp.get("region") and r != close]
        if len(buttons) == 1 and re.search("cọc|ký quỹ|kí quỹ|thanh toán", buttons[0]["name"], re.I):
            pay = buttons[0]
    return _action(pay, "Gửi biểu mẫu đã kiểm tra", field="pay")
