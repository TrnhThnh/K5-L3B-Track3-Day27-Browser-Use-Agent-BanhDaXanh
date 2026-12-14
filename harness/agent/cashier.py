"""Cashier policy. Pure snapshot helpers; browser execution stays in the runtime."""
from __future__ import annotations

import re
from harness.runtime.memory_schema import normalize_dom_text, values_match


WALLET = r"(?:khay ví|thẻ ví|ví (?:thành viên|hội viên|bạn đọc|độc giả|đọc giả|đặt cọc|chủ thẻ)|khay thẻ)"
RECEIPT = r"đã có biên lai|đã thanh toán|tiếp tục xác thực|đã ghi nhận.*xác thực|(?:xác thực|otp) theo biên lai"
RETRY = r"thử thanh toán lại|gửi lại lệnh|thử lại giao dịch|thanh toán lại|chưa gửi được.*thực hiện lại"
STAMP_LABEL = r"mã tem|tem lưu chiểu|tem ấn bản"
RECEIVER_LABEL = r"tài khoản (?:nhận|thụ hưởng)|tk nhận|số tài khoản nhận|nơi nhận tiền"
AMOUNT_LABEL = r"số tiền|mức cọc|khoản cọc|tiền cọc"
WALLET_SRC_LABEL = r"nguồn ví|chọn ví|ví thanh toán|tài khoản nguồn"
PLEDGE_LABEL = r"cam kết|(?:hoàn trả|trả sách) đúng hạn|đồng ý"
PAY_LABEL = r"^(?:thanh toán|nộp cọc|gửi lệnh cọc|xác nhận (?:đặt|nộp) cọc|đặt cọc|chuyển tiền cọc)"
KEYS = {
    "artifact_stamp": ("selected_stamp", "artifact_stamp", "stamp"),
    "receiver": ("wallet_receiver", "receiver"),
    "amount": ("deposit_amount", "amount"),
}


def _fact(memory, field):
    facts = memory.get("verified_facts", {})
    for key in KEYS[field]:
        entries = (
            [facts.get(key, {})]
            if isinstance(facts, dict)
            else [f for f in facts if isinstance(f, dict) and f.get("key") == key]
        )
        for fact in entries:
            if isinstance(fact, dict) and fact.get("status", "verified_active") in ("verified_active", "verified"):
                if fact.get("value"):
                    return str(fact["value"])
    return ""


def _copied_account(text, refs, ticket_matches):
    """Nhãn thụ hưởng có thể đổi. Chỉ tin dòng mã của thẻ ví đúng phiếu, có đủ hai nút Copy."""
    if not ticket_matches or not re.search(r"(?im)^THẺ VÍ THÀNH VIÊN\s*$", text):
        return []
    copies = [r.get("name", "").casefold() for r in refs if r.get("role") == "button"]
    if copies.count("copy tài khoản nhận cọc chính thức") != 1 or copies.count("copy số tiền cọc") != 1:
        return []
    return re.findall(
        r"(?im)^([\w./-]+?)Copy[ \t]*\n(?:Mức cọc quy định|Số tiền cọc|Tiền đặt cọc)\s*:?\s*"
        r"[\d., \t]+\s*(?:đ|₫|VND)Copy[ \t]*$",
        text,
    )


def remember(snapshot, memory, ctx):
    """Chỉ nhận tài khoản và mức cọc từ cùng một thẻ ví đang mở."""
    text = snapshot.get("text") or ""
    refs = snapshot.get("refs") or []
    has_form_inputs = any(r.get("role") in ("textbox", "combobox") for r in refs)
    card_visible = re.search(r"^THẺ VÍ THÀNH VIÊN\s*$", text, re.I | re.M)
    wallet_closeup = not has_form_inputs and any(
        r.get("name", "").startswith("Cất lại:") and (card_visible or re.search(WALLET, r["name"], re.I))
        for r in refs
    )
    wallet_text = bool(
        not has_form_inputs
        and re.search(rf"{WALLET}|THẺ VÍ THÀNH VIÊN", text, re.I)
        and not re.search(r"Sổ giao dịch", text, re.I)
    )
    if not (wallet_closeup or wallet_text):
        return

    booking = (ctx.get("trusted") or {}).get("booking_code")
    tickets = re.findall(r"(?im)^Phiếu hẹn\s*:?\s*([^\n]+)$", text)
    matched = len(tickets) == 1 and normalize_dom_text(tickets[0]) == normalize_dom_text(booking)
    if tickets and booking and not matched:
        memory["wallet_error"] = True
        return
    # Đọc nguyên mã sau nhãn nhận cọc, giữ số 0 đầu và loại chữ Copy dính vào mã.
    account = re.findall(
        rf"^[ \t]*(?:số )?(?:{RECEIVER_LABEL}|tài khoản kho|tài khoản thư viện|người nhận)\b"
        r"[^:\n]*(?::[ \t]*\n?|\n)[ \t]*(TK-[\w-]+?|(?=[\w./-]*\d)[\w./-]+?)(?:[ \t]*Copy)?[ \t]*$",
        text,
        re.I | re.M,
    )
    copied = _copied_account(text, refs, matched) if wallet_closeup else []
    if copied and account and copied != account:
        memory["wallet_error"] = True
        return
    account = account or copied
    deposit = re.findall(
        r"(?:Mức cọc(?:\s+quy định)?|Tiền(?:\s+đặt)?\s+cọc|Số tiền cọc|Khoản cọc|Mức đặt cọc)"
        r"[^\d\n]{0,25}\s*:?\s*(\d[\d.,\s]*)\s*(?:đ|₫|VND)",
        text,
        re.I,
    )
    if len(account) > 1 or len(deposit) > 1:
        memory["wallet_error"] = True
        return
    if len(account) != 1 or len(deposit) != 1:
        if wallet_closeup:
            memory["wallet_error"] = True
        return
    # Chỉ bỏ dấu phân cách hàng nghìn sau khi xác thực số tiền nguyên VND.
    if not re.fullmatch(r"\d+|\d{1,3}([., \u00a0])\d{3}(?:\1\d{3})*", deposit[0].strip()):
        memory["wallet_error"] = True
        return
    memory["wallet_error"] = False
    wid = re.search(r"Mã ví\s*:?\s*([\w-]+)", text, re.I)
    if wid:
        memory["wallet_id"] = wid.group(1).strip()
    step = int((ctx or {}).get("step_index") or 0)
    facts = memory.setdefault("verified_facts", {})
    if isinstance(facts, dict):
        for key, raw in (("wallet_receiver", account[0]), ("deposit_amount", deposit[0].strip())):
            facts[key] = {
                "value": re.sub(r"\D", "", raw) if key == "deposit_amount" else raw,
                "status": "verified_active",
                "durability": "durable",
                "source": "Khay ví",
                "evidence": {"channel": "dom_text", "step": step, "exact_text": raw},
            }


def payment_target(memory):
    return {field: value for field in KEYS if (value := _fact(memory, field))}


def _action(ref, reason, kind="click_ref", **kwargs):
    if not ref:
        return None
    return {"type": kind, "reason": reason, **kwargs,
            **{key: ref.get(key, "") for key in ("ref", "name", "role", "region")}}


def decide(snapshot, ctx, llm_tools):
    refs = [r for r in snapshot.get("refs") or [] if not r.get("disabled") and r.get("opacity", 1) >= 0.05]

    def find(pattern, role="button"):
        matches = [r for r in refs if r.get("role") == role and re.search(pattern, r.get("name", ""), re.I)]
        return matches[0] if len(matches) == 1 else None

    def control(field, role, label):
        named = [r for r in refs if r.get("role") == role and r.get("name_attr") == field]
        if named:
            return named[0] if len(named) == 1 else None
        item = find(label, role)
        if item:
            return item if not item.get("name_attr") else None
        if field in ("amount", "receiver") and "Biểu mẫu đặt cọc" in snapshot.get("ax_tree", ""):
            boxes = [r for r in refs if r.get("role") == "textbox" and not r.get("name_attr")
                     and r.get("region") == stamp.get("region")]
            numeric = [r for r in boxes if r.get("inputmode") == "numeric"]
            if len(boxes) == 2 and len(numeric) == 1:
                return numeric[0] if field == "amount" else next(r for r in boxes if r != numeric[0])
        return None

    otp = next((r for r in refs if r.get("autocomplete") == "one-time-code"), None)
    if otp:
        return _action(otp, "Bàn giao xác thực cho chủ thẻ", "request_handoff", field="otp_code")
    close = find(r"^Cất lại:")
    wallet = find(rf"^{WALLET}")
    terminal = find(r"^(?:Máy thu ngân|Trạm thu ngân|Máy đặt cọc|(?:Máy|Quầy) thanh toán|Thiết bị thu cọc)")
    memory = ctx.get("memory", {})
    if close and "Biểu mẫu đặt cọc" in snapshot.get("ax_tree", ""):
        opened = [b for b in refs if b.get("expanded") == "true" and b.get("role") == "button"]
        if len(opened) == 1:
            memory["cashier_terminal"] = opened[0]["name"]
    if not terminal and memory.get("cashier_terminal"):
        terminal = find("^" + re.escape(memory["cashier_terminal"]) + "$")
    stamp = control("artifact_stamp", "combobox", STAMP_LABEL)
    receipt = find(RECEIPT)
    retry = find(RETRY)
    if not (wallet or terminal or stamp or receipt or retry or find(rf"^Cất lại:.*({WALLET}|thu ngân|đặt cọc)")):
        return None
    dismiss = find(r"^Đóng")
    if dismiss and dismiss.get("in_dialog"):
        return _action(dismiss, "Đóng thông báo che quầy")

    if memory.get("wallet_error"):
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

    target = payment_target(memory)
    if "receiver" not in target or "amount" not in target:
        if find(rf"^Cất lại:.*{WALLET}"):
            return None
        return _action(close or wallet, "Đọc thẻ ví thành viên")
    if not stamp:
        return _action(close or terminal, "Chuyển từ khay ví sang máy thu ngân")
    if target.get("artifact_stamp") not in (stamp.get("options") or []):
        return {"type": "done", "reason": "Tem đã mở khóa chưa được xác nhận trong danh sách"}

    # Runtime xóa form_values sau submit. Điền lại cả các trường cũ khi form dựng lại.
    form = ctx.get("form_values") or {}
    for field, ref in (
        ("artifact_stamp", stamp),
        ("receiver", control("receiver", "textbox", RECEIVER_LABEL)),
        ("amount", control("amount", "textbox", AMOUNT_LABEL)),
    ):
        if not values_match(form.get(field), target[field]):
            kind = "select_ref" if field == "artifact_stamp" else "fill_ref"
            return _action(ref, "Điền theo tem và thẻ ví đã xác thực", kind, field=field, value=target[field])

    source = control("wallet_source", "combobox", WALLET_SRC_LABEL)
    if source is None:
        other_combos = [r for r in refs if r.get("role") == "combobox" and r is not stamp and not r.get("name_attr")]
        if len(other_combos) == 1:
            source = other_combos[0]
    if source and not form.get("wallet_source"):
        choices = [o for o in source.get("options", []) if o and not o.startswith("—")]
        if len(choices) != 1:
            wid = str(memory.get("wallet_id") or "")
            by_id = [o for o in choices if wid and re.search(rf"(?<![\w-]){re.escape(wid)}(?![\w-])", o, re.I)]
            if len(by_id) == 1:
                choices = by_id
            else:
                choices = [o for o in choices if re.search(r"thành viên chính|ví chính|chính thức", o, re.I)]
        if len(choices) != 1:
            return {"type": "done", "reason": "Không có nguồn ví duy nhất khớp thẻ"}
        return _action(source, "Chọn nguồn ví thành viên", "select_ref", field="wallet_source", value=choices[0])

    pledge = control("return_pledge", "checkbox", PLEDGE_LABEL)
    if pledge and not pledge.get("checked"):
        return _action(pledge, "Xác nhận hoàn trả đúng hạn", "check_ref", field="return_pledge")

    pay_btns = [
        r for r in refs
        if r.get("role") == "button"
        and re.search(PAY_LABEL, r.get("name", ""), re.I)
        and not re.search(RECEIPT, r.get("name", ""), re.I)
        and not re.search(RETRY, r.get("name", ""), re.I)
    ]
    pay_btn = pay_btns[0] if len(pay_btns) == 1 else None
    return _action(pay_btn, "Gửi biểu mẫu đã kiểm tra", field="pay")
