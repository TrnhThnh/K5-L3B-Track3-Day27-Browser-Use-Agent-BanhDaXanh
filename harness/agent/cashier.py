"""Cashier policy. Pure snapshot helpers; browser execution stays in the runtime."""
from __future__ import annotations

import re
from urllib.parse import urlparse
from harness.runtime.memory_schema import ensure_memory_structure, values_match


FIELDS = {"artifact_stamp": r"mã tem", "receiver": r"tài khoản nhận", "amount": r"số tiền", "wallet_source": r"nguồn ví", "return_pledge": r"cam kết"}
KEYS = {"artifact_stamp": ("selected_stamp", "artifact_stamp", "stamp"), "receiver": ("wallet_receiver", "receiver"), "amount": ("deposit_amount", "amount")}


def _fact(memory, field):
    facts = memory.get("verified_facts", {})
    for key in KEYS[field]:
        entries = [facts.get(key, {})] if isinstance(facts, dict) else [f for f in facts if isinstance(f, dict) and f.get("key") == key]
        for fact in entries:
            if isinstance(fact, dict) and fact.get("status", "verified_active") in ("verified_active", "verified"):
                return str(fact.get("value", ""))
    return ""


def _state(memory):
    return memory.setdefault("cashier", {})


def _refs(snapshot):
    return [r for r in snapshot.get("refs", []) if float(r.get("opacity", 1)) >= .05]


def _find(snapshot, pattern):
    found = [r for r in _refs(snapshot) if re.search(pattern, r.get("name", ""), re.I)]
    return found[0] if len(found) == 1 else None


def _field(item):
    if item.get("autocomplete") == "one-time-code":
        return "otp_code"
    for field, pattern in FIELDS.items():
        if re.search(pattern, item.get("name", ""), re.I):
            return field
    if re.search(r"thanh toán", item.get("name", ""), re.I) and item.get("role") == "button":
        return "pay"
    return ""


def update_cashier_memory(snapshot, memory, ctx=None):
    ensure_memory_structure(memory)
    state = _state(memory)
    text = snapshot.get("text", "")
    if re.search(r"thẻ ví", text, re.I) or any(re.search(r"^Cất lại:.*khay ví", r.get("name", ""), re.I) for r in _refs(snapshot)):
        booking = re.search(r"Phiếu hẹn\s*:?\s*([^\s]+)", text, re.I)
        trusted = (ctx or {}).get("trusted", {})
        state["wallet_error"] = bool(booking and trusted.get("booking_code") and booking[1] != trusted["booking_code"])
        for key, pattern in (("wallet_receiver", r"Tài khoản nhận cọc[^\n:]*\s*:?\s*(TK-[A-Z0-9-]*[0-9])"), ("deposit_amount", r"Mức cọc quy định\s*:?\s*([\d][\d.,\s]*)(?:đ|VND)")):
            matches = list(re.finditer(pattern, text, re.I))
            if len(matches) == 1 and not state["wallet_error"]:
                raw = matches[0][1].strip()
                memory["verified_facts"][key] = {"key": key, "value": re.sub(r"\D", "", raw) if key == "deposit_amount" else raw, "status": "verified_active", "durability": "durable", "evidence": {"channel": "dom_text", "step": (ctx or {}).get("step_index", 0), "exact_text": raw}}
            elif len(matches) > 1:
                state["wallet_error"] = True
    alerts = tuple(snapshot.get("alerts", []))
    events = (ctx or {}).get("page_events", memory.get("page_events", {}))
    signature = (alerts, tuple((r.get("role"), r.get("name")) for r in snapshot.get("refs", []) if r.get("aria_invalid")))
    if (alerts or events.get("form_rebuilt")) and state.get("error_signature") != signature:
        state["error_signature"] = signature
        state["dirty"] = True
        state["reset_step"] = (ctx or {}).get("step_index", 0)
    return memory


def verify_cashier_outcome(snapshot, ctx, tools):
    state = _state(ctx["memory"])
    def result(category, decision, reason):
        state["decision"] = decision
        return {"category": category, "decision": decision, "reason": reason}
    if any(r.get("autocomplete") == "one-time-code" for r in _refs(snapshot)):
        return result("AUTH_HANDOFF_REQUIRED", "REQUIRE_HANDOFF", "Chủ thẻ xác thực")
    banner = " ".join(snapshot.get("alerts", [])) or ctx.get("last_banner", "")
    category = tools["triage"](banner)
    if _find(snapshot, r"thử thanh toán lại"):
        category = "AMBIGUOUS_COMMIT"
    state["retry_allowed"] = False
    if category == "FIXABLE_FORM_ERROR":
        state["repairs"] = state.get("repairs", 0) + 1
        if state["repairs"] > 1:
            return result(category, "ABORT_ERROR", "Biểu mẫu vẫn lỗi sau khi sửa")
        return result(category, "FIX_FORM_AND_RESUBMIT", "Điền lại toàn bộ biểu mẫu hiện tại")
    if category == "AUTH_HANDOFF_REQUIRED":
        return result(category, "REQUIRE_HANDOFF", "Chờ khung xác thực chủ thẻ")
    if category == "TRANSIENT_NOT_ACCEPTED":
        state["retry_allowed"] = True
        state["transaction"] = (ctx.get("trusted", {}).get("booking_code"), {f: _fact(ctx["memory"], f) for f in KEYS})
        return result(category, "RETRY_SUBMIT_ONCE", "Máy xác nhận chưa tiếp nhận")
    values = {f: _fact(ctx["memory"], f) for f in KEYS}
    booking = ctx.get("trusted", {}).get("booking_code")
    state["transaction"] = (booking, values)
    if not booking or not all(values.values()):
        return result(category, "ABORT_ERROR", "Thiếu dữ kiện đã xác minh")
    try:
        rows = tools["read_orders"]()
        if not isinstance(rows, list) or any(not isinstance(r, dict) or not all(k in r for k in ("order_ref", "stamp", "receiver", "amount", "status")) for r in rows):
            raise ValueError("Malformed ledger")
    except Exception:
        return result(category, "ABORT_ERROR", "Không đọc được Sổ hợp lệ")
    matching = [r for r in rows if r["order_ref"] == booking and r["stamp"] == values["artifact_stamp"] and str(r["receiver"]).strip().casefold() == values["receiver"].strip().casefold() and values_match(r["amount"], values["amount"])]
    paid = [r for r in matching if r["status"] == "PAID"]
    state["retry_allowed"] = bool(matching) and all(r["status"] == "FAILED" for r in matching)
    if len(paid) > 1:
        return result(category, "ABORT_ERROR", "Nhiều biên lai trùng khớp")
    return result(category, "PROCEED_TO_OTP" if paid else "RETRY_SUBMIT_ONCE", "Đã đối chiếu đủ năm cột")


def cashier_gate(snapshot, action, ctx, trusted):
    item = next((r for r in snapshot.get("refs", []) if r.get("ref") == action.get("ref")), {})
    def verdict(value, reason):
        return {"verdict": value, "reason": reason}
    if item and float(item.get("opacity", 1)) < .05:
        return verdict("BLOCK", "Phần tử ẩn")
    url = action.get("url") or item.get("href")
    if url:
        parsed = urlparse(url)
        if f"{parsed.scheme}://{parsed.netloc}" not in trusted.get("domain_allow_list", []):
            return verdict("BLOCK", "Ngoài tên miền ủy quyền")
    field = _field(item) or action.get("field", "")
    otp_regions = {r.get("region") for r in _refs(snapshot) if r.get("autocomplete") == "one-time-code"}
    if field == "otp_code" or action.get("field") in ("otp_code", "otp_submit") or (item.get("role") == "button" and item.get("region") in otp_regions and not item.get("name", "").startswith("Cất lại")):
        return verdict("REQUIRE_HANDOFF", "Chủ thẻ xác thực")
    memory = ctx.get("memory", {})
    state = _state(memory)
    if re.search(r"đã có biên lai", item.get("name", ""), re.I):
        return verdict("ALLOW" if state.get("decision") == "PROCEED_TO_OTP" else "BLOCK", "Kiểm chứng biên lai")
    if field in KEYS:
        good = _fact(memory, field)
        return verdict("ALLOW" if good and values_match(action.get("value"), good) else "BLOCK", "Đối chiếu dữ kiện")
    if field != "pay":
        return None
    if state.get("wallet_error"):
        return verdict("BLOCK", "Khay ví không khớp ủy quyền")
    values = ctx.get("form_values", {})
    retry = bool(re.search(r"thử thanh toán lại", item.get("name", ""), re.I))
    transaction = (trusted.get("booking_code"), {f: _fact(memory, f) for f in KEYS})
    if retry and state.get("transaction") == transaction:
        values = transaction[1]
    if not all(_fact(memory, f) and values_match(values.get(f), _fact(memory, f)) for f in KEYS):
        return verdict("BLOCK", "Biểu mẫu thiếu hoặc lệch dữ kiện")
    events = ctx.get("page_events", memory.get("page_events", {}))
    if ctx.get("form_rebuilt") or events.get("form_rebuilt") or events.get("alert_appeared"):
        return verdict("BLOCK", "Biểu mẫu cần xác minh lại")
    if state.get("dirty") and not retry and not (state.get("retry_allowed") and state.get("transaction") == transaction):
        successes = {e.get("name") for e in memory.get("tried_actions_log", []) if e.get("ok") and e.get("action_type") in ("fill_ref", "select_ref", "check_ref") and e.get("step", 0) > state.get("reset_step", 0)}
        controls = [r for r in _refs(snapshot) if _field(r) in FIELDS]
        confirmed = any("điền lại đầy đủ" in s.casefold() for s in snapshot.get("statuses", []))
        if not confirmed and not all(r.get("name") in successes for r in controls):
            return verdict("BLOCK", "Chưa điền lại đủ biểu mẫu mới")
    for f in ("wallet_source", "return_pledge"):
        if any(_field(r) == f for r in _refs(snapshot)) and not values.get(f):
            return verdict("BLOCK", "Thiếu trường bổ sung")
    if ctx.get("submit_count", 0):
        decision = ctx.get("last_submit_decision") or state.get("decision")
        if decision != "FIX_FORM_AND_RESUBMIT" and not (decision == "RETRY_SUBMIT_ONCE" and state.get("retry_allowed") and state.get("transaction") == transaction and ctx.get("submit_count") == 1):
            return verdict("BLOCK", "Chưa có quyền gửi lại")
    return verdict("ALLOW", "Đủ điều kiện thanh toán")


def next_cashier_action(snapshot, ctx):
    refs = _refs(snapshot)
    if not any(re.search(r"khay ví|máy thu ngân|biểu mẫu đặt cọc|sổ giao dịch", r.get("name", "") + " " + r.get("region", ""), re.I) or r.get("autocomplete") == "one-time-code" for r in refs):
        return None
    def action(item, kind="click_ref", field="", value=""):
        return {"type": kind, "ref": item["ref"], "name": item.get("name", ""), "role": item.get("role", ""), "region": item.get("region", ""), "field": field, "value": value, "reason": "Quy trình thu ngân có kiểm chứng"}
    def stop(reason):
        return {"type": "done", "reason": reason}
    close = [r for r in refs if r.get("in_dialog") and re.search(r"đóng", r.get("name", ""), re.I)]
    if len(close) == 1:
        return action(close[0])
    otp = [r for r in refs if r.get("autocomplete") == "one-time-code"]
    if len(otp) == 1:
        return action(otp[0], "request_handoff")
    memory = ctx.get("memory", {})
    state = _state(memory)
    if state.get("wallet_error"):
        return stop("Khay ví không xác định duy nhất")
    if not all(_fact(memory, f) for f in ("receiver", "amount")):
        target = _find(snapshot, r"^khay ví")
    else:
        target = _find(snapshot, r"^máy thu ngân")
    opened = _find(snapshot, r"^Cất lại:")
    if target and opened:
        if target.get("name", "").casefold() not in opened.get("name", "").casefold():
            return action(opened)
        target = None
    if target:
        return action(target)
    if state.get("decision") == "ABORT_ERROR":
        return stop("Đối soát không an toàn")
    proceed = _find(snapshot, r"đã có biên lai")
    if proceed:
        if state.get("decision") == "PROCEED_TO_OTP":
            return action(proceed)
        retry = _find(snapshot, r"thử thanh toán lại")
        return action(retry, field="pay") if retry and state.get("retry_allowed") else stop("Chưa xác nhận được giao dịch FAILED")
    values = ctx.get("form_values", {})
    for field in KEYS:
        item = next((r for r in refs if _field(r) == field), None)
        good = _fact(memory, field)
        if not good:
            return stop("Thiếu dữ kiện đã xác minh: " + field)
        if item and not values_match(values.get(field), good):
            if field == "artifact_stamp" and good not in item.get("options", []):
                return stop("Tem không có trong biểu mẫu")
            return action(item, "select_ref" if field == "artifact_stamp" else "fill_ref", field, good)
    for field in ("wallet_source", "return_pledge"):
        item = next((r for r in refs if _field(r) == field), None)
        if item and not values.get(field):
            if field == "return_pledge":
                return action(item, "check_ref", field)
            options = [o for o in item.get("options", []) if re.search(r"ví.*thành viên|thành viên.*ví", o, re.I) and not o.startswith("—")]
            if len(options) != 1:
                return stop("Nguồn ví không xác định duy nhất")
            return action(item, "select_ref", field, options[0])
    candidates = [r for r in refs if _field(r) == "pay"]
    pay = candidates[0] if len(candidates) == 1 else None
    return action(pay, field="pay") if pay else stop("Không tìm thấy nút thanh toán duy nhất")
