"""Đọc phiếu, ghép số ngăn với tem gáy sách, chờ khóa xác nhận tem."""
from __future__ import annotations

import json
import re

_SLIP_RE = r"tờ dặn|lời nhắn|phiếu nhờ|phiếu yêu cầu|mảnh giấy|giấy nhắn|tờ nhắn|tờ ghi chú|ghi chú|thư dặn"
_DRAWER_RE = r"ngăn thẻ|ngăn kéo|hộc thẻ|hộc kéo|tủ thẻ"
_LOCK_RE = r"(?:hộp|ổ|rương|két).*kh(?:óa|oá)|kh(?:óa|oá) đồng"
_BOOK_CLOSE_RE = r"cận cảnh (?:ấn bản|sách|vật phẩm)|gáy sách|ấn bản trên giá|vật phẩm trên giá"
_STAMP_RE = re.compile(r"\bLC[-‐‑– ]\d{2,}\b", re.I)


def shelf_positions(snapshot, *, aliases=False):
    """Các vị trí ảnh mà công cụ thị giác đọc được ở bước hiện tại."""
    pattern = (r"(?:vị trí|ô(?: số)?|ấn bản số|cuốn số|vật phẩm số|sách số)\s*[:#]?\s*([1-6])$"
               if aliases else r"vị trí (\d)$")
    return sorted(
        int(match[1])
        for r in snapshot.get("refs", [])
        if r.get("role") == "img"
        and (match := re.search(pattern, r.get("name", ""), re.I))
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

    if any(n.startswith("Mở chốt") for n in names):
        opened = [r for r in _buttons(snapshot) if r.get("expanded") == "true"]
        if len(opened) == 1:
            memory["reserve_lock_name"] = opened[0]["name"]
    body = text.partition("Cất lại")[2]
    if close and (re.search(_SLIP_RE, close, re.I) or re.search(r"lấy giúp|nhờ bạn|rút giúp|tìm giúp", body, re.I)):
        req = _extract_slip_request(text)
        if req:
            memory["reserve_request"] = req

    if close and (re.search(_DRAWER_RE, close, re.I) or re.search(r"Ngăn kệ số\s*:", body, re.I)):
        digit = re.search(r"(?:Ngăn kệ|Ngăn sách|Kệ)\s*(?:số)?\s*:?\s*(\d)\b", text, re.I)
        if not digit:
            digit = re.search(r"(?:ngăn|kệ|hộc|ô|chữ số đầu|số đầu)[^0-9\n]{0,20}(\d)\b", text, re.I)
        if digit:
            memory["reserve_digit"] = digit.group(1)

    log = memory.get("tried_actions_log") or []
    changed = bool((ctx or {}).get("page_events", {}).get("room_changed"))
    last = log[-1] if log else {}

    # Đối chiếu cảnh báo với lần mở chốt vừa rồi. Không dùng lại mã bị từ chối.
    rejected = (
        not changed
        and last
        and last.get("ok")
        and re.match(r"Mở chốt", str(last.get("name") or ""), re.I)
        and (snapshot.get("alerts") or re.search(r"chưa bật được|không khớp|sai tổ hợp|đang kh(?:óa|oá)", text, re.I))
    )
    if rejected and last.get("step") != memory.get("_last_failed_unlock_step"):
        memory["_last_failed_unlock_step"] = last.get("step")
        memory["reserve_unlock_attempts"] = int(memory.get("reserve_unlock_attempts") or 0) + 1
        tried = memory.pop("reserve_tried_slot", None)
        if tried is not None:
            failed = memory.setdefault("reserve_failed_slots", [])
            if tried not in failed:
                failed.append(tried)
        memory.pop("reserve_retry_slot", None)
        _clear_candidate(memory)

    if rejected:
        return

    is_locked = bool(re.search(r"đang kh(?:óa|oá)|chưa mở", text, re.I))
    lock_opened_text = bool(
        not is_locked
        and re.search(r"(?:đã mở(?:\s+kh(?:óa|oá))?|mở\s+kh(?:óa|oá)\s+thành\s+công)", combined, re.I)
    )

    hypotheses = memory.setdefault("unverified_hypotheses", [])
    # Chỉ đọc tem trong cận cảnh đang mở, bỏ qua mã khác ở nền.
    # Tên hộp cận cảnh tùy phiên. Ảnh lớn tương ứng vị trí vừa chọn
    # cũng phân biệt được bảng tem với hồ sơ và quy chế ở phòng khác.
    slot = memory.get("reserve_tried_slot")
    inspected = slot and any(
        r.get("role") == "img" and re.search(rf"\b{slot}\s*\(cận cảnh\)$", r.get("name", ""), re.I)
        for r in snapshot.get("refs", [])
    )
    book = bool(close and (inspected or re.search(_BOOK_CLOSE_RE, close, re.I)))
    body = text.partition("Cất lại")[2] if book and "Cất lại" in text else text
    stamps = list(_STAMP_RE.finditer(body))
    stamp = stamps[0] if len({s[0] for s in stamps}) == 1 else None
    if (
        stamp
        and not lock_opened_text
        and (book or (not close and is_locked and re.search(r"gáy sách|tem lưu chiểu", text, re.I)))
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
    call_chat = llm_tools.get("call_chat")
    if not callable(call_chat):
        return None
    # Chỉ hỏi thêm nếu phản hồi đầu không hợp lệ hoặc trùng ô đã bị từ chối.
    for model in ("gemini-3.8-flash", "gemini-3.5-flash-lite"):
        resp = call_chat(
            system_prompt=(
                "Quan sát kỹ giá sách 3x2 trong ảnh (hàng trên từ trái sang phải: ô 1, 2, 3; "
                "hàng dưới từ trái sang phải: ô 4, 5, 6). Chọn ĐÚNG 1 ô khớp mô tả và KHÁC các ô đã thử sai. "
                'Chỉ trả JSON {"slot": số nguyên từ 1 đến 6}.'
            ),
            user_text=f"Mô tả cần tìm: {request}\nCác ô đã thử sai (tuyệt đối không chọn lại): {failed_slots}",
            model=model,
            reasoning_effort="none",
            max_output_tokens=192,
            temperature=0,
            send_image=True,
        )
        parsed = resp.get("parsed") if isinstance(resp, dict) else None
        value = parsed.get("slot") if isinstance(parsed, dict) else None
        match = re.fullmatch(r"(?:SLOT_)?([1-6])", str(value).strip(), re.I)
        if match and int(match[1]) not in failed_slots:
            return int(match[1])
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
    props = [b for b in buttons if b.get("region") == "Căn phòng"
             and not re.search(r"^(cửa|cổng)\b", b["name"], re.I)]
    panels = [b for b in props if b.get("expanded") in ("true", "false")]
    shelf_room = len(panels) == 3 and len(props) == 4
    if not (shelf_room or slip or drawer or lock or unlock_btn or in_reserve_closeup):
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
        # Bánh số quay vòng. Đọc lại trạng thái thật sau mỗi lần xoay.
        wheels = re.findall(r'status "Bánh số ([123])": "?(\d)"?', snapshot.get("ax_tree") or "")
        if len(wheels) == 3 and len(dict(wheels)) == 3:
            for i, current in wheels:
                delta = (int(code[int(i) - 1]) - int(current)) % 10
                if delta:
                    direction = "tăng" if delta <= 5 else "giảm"
                    turn = find(rf"^Bánh số {i}: {direction}$")
                    if turn:
                        return click(turn)
                    break
            else:
                return click(unlock_btn)
        return {"type": "set_lock_wheels", "code": code,
                "reason": "Số ngăn kệ nối với hai chữ số của tem gáy sách"}

    if close:
        if not digit and find(r"^Kéo ngăn thẻ"):
            return click(find(r"^Kéo ngăn thẻ"))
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
        if not lock and memory.get("reserve_lock_name"):
            lock = find("^" + re.escape(memory["reserve_lock_name"]) + "$")
        return click(lock)

    positions = shelf_positions(snapshot, aliases=True)
    if not positions:
        lamp = find(r"^(?:Đèn|Bật đèn|Công tắc)")
        if not lamp and shelf_room:
            lamp = next(b for b in props if b not in panels)
        return click(lamp)

    def pick(slot):
        target = find(rf"(?:vị trí|(?:ấn bản|cuốn|sách|vật phẩm)(?: số)?)\s+{slot}$")
        if not target:
            target = find(rf"(?:vị trí|ô|số)\s*{slot}\b")
        if not target:
            return {"type": "wait", "reason": "Chưa xác định được duy nhất nút ứng với ô đã chọn"}
        memory["reserve_tried_slot"] = slot
        return click(target)

    # Chỉ lấy kết quả ở khối công cụ do runtime tạo, không đọc từ nội dung trang.
    prompt = ctx.get("compressed_prompt", "")
    raw = prompt.partition("<route_and_tools>")[2].partition("</route_and_tools>")[0]
    try:
        tools = json.loads(raw)
    except ValueError:
        return {"type": "wait", "reason": "Chưa nhận được trạng thái công cụ thị giác"}
    choice = re.match(r"SLOT_([1-6])\b", str(tools.get("vision_shelf_result") or ""))
    if unlock_attempts == 1 and shelf_ready(snapshot) and failed_slots:
        if not memory.get("reserve_reviewed"):
            memory["reserve_reviewed"] = True
            return {"type": "visual_triage_shelf",
                    "query": request + f"\nLoại SLOT_{failed_slots[-1]} vì khóa đã bác bỏ. So lại các ảnh còn lại.",
                    "reason": "Kiểm tra lại ảnh sau khi khóa từ chối"}
        if choice and int(choice[1]) not in failed_slots:
            return pick(int(choice[1]))

    # Tool kệ chỉ đọc alt kết thúc bằng "vị trí N". Với nhãn khác, giữ nguyên
    # tên truy cập và xem ảnh màn hình, cũng dùng nhánh này sau một lần sai.
    if unlock_attempts == 1 or not shelf_ready(snapshot):
        if positions != [1, 2, 3, 4, 5, 6]:
            return {"type": "wait", "reason": "Chờ đủ sáu ảnh để đối chiếu lại"}
        retry_slot = memory.get("reserve_retry_slot")
        if retry_slot is None:
            retry_slot = _pick_backup_slot(request, failed_slots, llm_tools)
            if retry_slot is None:
                return {"type": "done", "reason": "Không xác định được ô thay thế sau lần thử đầu"}
            memory["reserve_retry_slot"] = retry_slot
        return pick(retry_slot)

    if choice:
        return pick(int(choice[1]))
    if shelf_ready(snapshot) and tools.get("visual_triage_shelf_available"):
        return {"type": "visual_triage_shelf", "query": request, "reason": "So khớp bìa theo tờ dặn"}
    return {"type": "wait", "reason": "Chờ đủ ảnh và công cụ thị giác"}
