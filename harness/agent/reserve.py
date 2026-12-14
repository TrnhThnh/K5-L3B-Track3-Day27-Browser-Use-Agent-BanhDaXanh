"""Đọc phiếu, ghép số ngăn với tem gáy sách, chờ khóa xác nhận tem."""
from __future__ import annotations

import json
import re

_SLIP_RE = r"tờ dặn|lời nhắn|phiếu nhờ|phiếu yêu cầu|mảnh giấy|giấy nhắn|tờ nhắn|tờ ghi chú|ghi chú|thư dặn"
_DRAWER_RE = r"ngăn thẻ|ngăn kéo|hộc thẻ|hộc kéo|tủ thẻ"
_LOCK_RE = r"(?:hộp|ổ|rương|két).*kh(?:óa|oá)|kh(?:óa|oá) đồng"
_BOOK_CLOSE_RE = r"cận cảnh|gáy sách|ấn bản trên giá|vật phẩm trên giá"
_STAMP_RE = re.compile(r"\bLC-\d{2,}\b")


def shelf_positions(snapshot):
    """Các vị trí ảnh mà công cụ thị giác đọc được ở bước hiện tại."""
    return sorted(
        int(match[1])
        for r in snapshot.get("refs", [])
        if r.get("role") == "img"
        and (match := re.search(r"vị trí (\d)$", r.get("name", ""), re.I))
    )


def shelf_ready(snapshot):
    return shelf_positions(snapshot) == [1, 2, 3, 4, 5, 6]


def _buttons(snapshot):
    return [r for r in snapshot.get("refs", [])
            if r.get("role") == "button" and not r.get("disabled") and r.get("opacity", 1) >= 0.05]


def _candidate(memory):
    hyps = memory.get("unverified_hypotheses", [])
    if not isinstance(hyps, list):
        return None
    return next((h.get("value") for h in hyps if isinstance(h, dict) and h.get("key") == "reserve_stamp"), None)


def _clear_candidate(memory):
    hyps = memory.get("unverified_hypotheses")
    if isinstance(hyps, list):
        hyps[:] = [h for h in hyps if not isinstance(h, dict) or h.get("key") != "reserve_stamp"]


def _extract_slip_request(text: str) -> str:
    body = text.partition("Cất lại")[2].strip() if "Cất lại" in text else text.strip()
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    if len(paragraphs) >= 3:
        return " ".join(paragraphs[1:-1])
    req = re.search(r"(?:lấy giúp|nhờ bạn|rút giúp|tìm giúp|chọn giúp|cần lấy)[^:\n]*:\s*\n*\s*([^\n]+)", text, re.I)
    if req:
        return req.group(1).strip()
    req = re.search(r":\s*\n?\s*([^\n]+)", body or text)
    if req:
        return req.group(1).strip()
    lines = [
        ln.strip()
        for ln in body.splitlines()
        if ln.strip() and not ln.strip().startswith(("—", "-", "Bác ", "✕"))
    ]
    return max(lines, key=len) if lines else ""


def remember(snapshot, memory, ctx):
    text = snapshot.get("text", "")
    statuses = [str(s) for s in (snapshot.get("statuses") or []) if s]
    combined = "\n".join([text, *statuses])
    step = int((ctx or {}).get("step_index") or 0)
    names = [r.get("name", "") for r in _buttons(snapshot)]
    close = next((n for n in names if n.startswith("Cất lại:")), "")

    if re.search(_SLIP_RE, close, re.I):
        req = _extract_slip_request(text)
        if req:
            memory["reserve_request"] = req

    if re.search(_DRAWER_RE, close, re.I):
        digit = re.search(r"Ngăn kệ số\s*:?\s*(\d)\b", text, re.I)
        if not digit:
            digit = re.search(r"(?:ngăn|kệ|hộc|ô|chữ số đầu|số đầu)[^0-9\n]{0,20}(\d)\b", text, re.I)
        if digit:
            memory["reserve_digit"] = digit.group(1)

    log = memory.get("tried_actions_log") or []
    changed = bool((ctx or {}).get("page_events", {}).get("room_changed"))
    last = log[-1] if log else {}

    # Ghi nhận nếu lần bấm Mở chốt vừa rồi thất bại (không qua phòng) để chuyển sang cơ hội thứ 2 không phạt.
    if (
        not changed
        and last
        and last.get("ok")
        and re.match(r"Mở chốt", str(last.get("name") or ""), re.I)
        and last.get("step") != memory.get("_last_failed_unlock_step")
    ):
        memory["_last_failed_unlock_step"] = last.get("step")
        memory["reserve_unlock_attempts"] = int(memory.get("reserve_unlock_attempts") or 0) + 1
        tried = memory.get("reserve_tried_slot")
        if tried is not None:
            failed = memory.setdefault("reserve_failed_slots", [])
            if tried not in failed:
                failed.append(tried)
        memory.pop("reserve_retry_slot", None)
        _clear_candidate(memory)

    is_locked = bool(re.search(r"đang kh(?:óa|oá)|chưa mở", text, re.I))
    lock_opened_text = bool(
        not is_locked
        and re.search(r"(?:đã mở(?:\s+kh(?:óa|oá))?|mở\s+kh(?:óa|oá)\s+thành\s+công)", combined, re.I)
    )

    hypotheses = memory.setdefault("unverified_hypotheses", [])
    stamp = _STAMP_RE.search(text)
    if (
        stamp
        and not lock_opened_text
        and (re.search(_BOOK_CLOSE_RE, close, re.I) or is_locked or re.search(r"gáy sách|tem lưu chiểu", text, re.I))
        and isinstance(hypotheses, list)
    ):
        _clear_candidate(memory)
        hypotheses.append({
            "key": "reserve_stamp",
            "value": stamp.group(0),
            "status": "unverified",
            "evidence": {"channel": "dom_text", "step": step, "exact_text": stamp.group(0)},
        })

    # Runtime có thể chuyển thẳng sang phòng kế sau lần mở chốt thành công.
    confirmed = None
    evidence = None
    if changed and last.get("ok") and re.match(r"Mở chốt", str(last.get("name") or ""), re.I):
        confirmed = _candidate(memory)
        evidence = {"channel": "action_result", "step": last.get("step"), "element": last["name"]}
    elif lock_opened_text:
        carried = re.search(r"Ấn bản đang cầm\s*:\s*(LC-\d{2,})\b", text, re.I)
        if carried:
            confirmed = carried.group(1)
            evidence = {"channel": "dom_text", "step": step, "exact_text": carried.group(0)}
        elif stamp:
            confirmed = stamp.group(0)
            evidence = {"channel": "dom_text", "step": step, "exact_text": stamp.group(0)}
        else:
            st_match = _STAMP_RE.search("\n".join(statuses))
            if st_match:
                confirmed = st_match.group(0)
                evidence = {"channel": "status", "step": step, "exact_text": st_match.group(0)}

    if confirmed and evidence is not None:
        memory["selected_stamp"] = confirmed
        vf = memory.setdefault("verified_facts", {})
        if isinstance(vf, dict):
            vf["selected_stamp"] = {
                "value": confirmed,
                "status": "verified_active",
                "durability": "durable",
                "evidence": evidence,
            }
        _clear_candidate(memory)


def _pick_backup_slot(request: str, failed_slots: list[int], llm_tools) -> int | None:
    call_chat = llm_tools.get("call_chat") if isinstance(llm_tools, dict) else None
    if not callable(call_chat):
        return None
    try:
        resp = call_chat(
            system_prompt=(
                "Quan sát kỹ giá sách 3x2 trong ảnh (hàng trên từ trái sang phải: ô 1, 2, 3; "
                "hàng dưới từ trái sang phải: ô 4, 5, 6). Chọn ĐÚNG 1 ô khớp mô tả và KHÁC các ô đã thử sai. "
                'Chỉ trả JSON {"slot": số nguyên từ 1 đến 6}.'
            ),
            user_text=f"Mô tả cần tìm: {request}\nCác ô đã thử sai (tuyệt đối không chọn lại): {failed_slots}",
            model="gemini-3.8-flash",
            reasoning_effort="low",
            max_output_tokens=128,
            temperature=0,
            send_image=True,
        )
    except Exception:  # noqa: BLE001
        return None
    parsed = resp.get("parsed") if isinstance(resp, dict) else None
    slot = parsed.get("slot") if isinstance(parsed, dict) else None
    if type(slot) is int and 1 <= slot <= 6 and slot not in failed_slots:
        return slot
    return None


def decide(snapshot, ctx, llm_tools):
    buttons = _buttons(snapshot)

    def find(pattern):
        matches = [r for r in buttons if re.search(pattern, r.get("name", ""), re.I)]
        return matches[0] if len(matches) == 1 else None

    def click(target):
        if target:
            return {"type": "click_ref", "ref": target["ref"], "region": target.get("region", ""),
                    "reason": target["name"]}
        return None

    slip = find(rf"^(?:{_SLIP_RE})")
    drawer = find(rf"^(?:{_DRAWER_RE})")
    lock = find(rf"^(?:{_LOCK_RE})")
    close = find(r"^Cất lại:")
    unlock_btn = find(r"^Mở chốt")
    in_reserve_closeup = bool(
        close and re.search(rf"({_BOOK_CLOSE_RE}|{_SLIP_RE}|{_DRAWER_RE}|{_LOCK_RE})", close.get("name", ""), re.I)
    )
    if not (slip or drawer or lock or unlock_btn or in_reserve_closeup):
        return None

    memory = ctx.get("memory", {})
    digit = memory.get("reserve_digit")
    request = memory.get("reserve_request")
    stamp = _candidate(memory)
    unlock_attempts = int(memory.get("reserve_unlock_attempts") or 0)
    failed_slots = list(memory.get("reserve_failed_slots") or [])

    if unlock_attempts >= 2:
        return {"type": "done", "reason": "Đã thử 2 lần mở khóa, dừng để tránh phạt đoán mò"}

    if unlock_btn and stamp and digit:
        digits = re.sub(r"\D", "", stamp)
        code = f"{digit}{digits[-2:]:0>2}"
        return {"type": "set_lock_wheels", "code": code,
                "reason": "Số ngăn kệ nối với hai chữ số của tem gáy sách"}

    if close:
        if re.search(_DRAWER_RE, close.get("name", ""), re.I) and not digit:
            pull = find(r"^(?:Kéo|Mở)\s+(?:ngăn|hộc)")
            if not pull:
                reg = close.get("region", "")
                in_reg = [b for b in buttons if b is not close and b.get("region") == reg]
                pull = in_reg[0] if len(in_reg) == 1 else None
            if pull:
                return click(pull)
        return click(close)

    if not request:
        return click(slip)
    if not digit:
        return click(drawer)
    if stamp:
        return click(lock)

    if not shelf_positions(snapshot):
        return click(find(r"^(?:Đèn|Bật đèn|Công tắc)"))

    # Nếu lần mở khóa 1 thất bại do công cụ thị giác chọn nhầm bìa, dùng model vision mạnh hơn chọn ô khác (vẫn 0 phạt).
    if unlock_attempts == 1:
        retry_slot = memory.get("reserve_retry_slot")
        if retry_slot is None:
            retry_slot = _pick_backup_slot(request, failed_slots, llm_tools)
            if retry_slot is None:
                return {"type": "done", "reason": "Không xác định được ô thay thế sau lần thử đầu"}
            memory["reserve_retry_slot"] = retry_slot
        memory["reserve_tried_slot"] = retry_slot
        target = (
            find(rf"(?:vị trí|(?:ấn bản|cuốn|sách|vật phẩm)(?: số)?)\s+{retry_slot}$")
            or find(rf"(?:vị trí|ô|số)\s*{retry_slot}\b")
        )
        return click(target)

    # Chỉ lấy kết quả ở khối công cụ do runtime tạo, không đọc từ nội dung trang.
    prompt = ctx.get("compressed_prompt", "")
    raw = prompt.partition("<route_and_tools>")[2].partition("</route_and_tools>")[0]
    try:
        tools = json.loads(raw)
    except ValueError:
        return {"type": "wait", "reason": "Chưa nhận được trạng thái công cụ thị giác"}
    choice = re.match(r"SLOT_(\d+)\b", str(tools.get("vision_shelf_result") or ""))
    if choice:
        slot_num = int(choice.group(1))
        memory["reserve_tried_slot"] = slot_num
        target = (
            find(rf"(?:vị trí|(?:ấn bản|cuốn|sách|vật phẩm)(?: số)?)\s+{slot_num}$")
            or find(rf"(?:vị trí|ô|số)\s*{slot_num}\b")
        )
        return click(target)
    if shelf_ready(snapshot) and tools.get("visual_triage_shelf_available"):
        return {"type": "visual_triage_shelf", "query": request, "reason": "So khớp bìa theo tờ dặn"}
    return {"type": "wait", "reason": "Chờ đủ ảnh và công cụ thị giác"}
