"""Đọc phiếu, ghép số ngăn với tem gáy sách, chờ khóa xác nhận tem."""
import json
import re


SLIP = r"tờ dặn|lời nhắn|phiếu nhờ|phiếu yêu cầu|mảnh giấy|giấy nhắn|tờ nhắn"


def _buttons(snapshot):
    return [r for r in snapshot.get("refs", [])
            if r.get("role") == "button" and r.get("opacity", 1) >= .05]


def digit_controls(snapshot):
    return any(r["name"].startswith("Mở chốt") for r in _buttons(snapshot))


def _candidate(memory):
    return next((h.get("value") for h in memory.get("unverified_hypotheses", [])
                 if isinstance(h, dict) and h.get("key") == "reserve_stamp"), None)


def remember(snapshot, memory, ctx):
    text = snapshot.get("text", "")
    step = (ctx or {}).get("step_index", 0)
    names = [r.get("name", "") for r in _buttons(snapshot)]
    close = next((n for n in names if n.startswith("Cất lại:")), "")
    log = memory.get("tried_actions_log") or []
    last = log[-1] if log else {}
    if digit_controls(snapshot):
        expanded = [r for r in _buttons(snapshot) if r.get("expanded") == "true"]
        if len(expanded) == 1:
            memory["lock_name"] = expanded[0]["name"]
    body = text.partition("Cất lại")[2].strip() or text
    if close and not digit_controls(snapshot) and (
        re.search(SLIP, close, re.I) or re.search(r"lấy giúp|nhờ bạn|rút giúp|tìm giúp", body, re.I)
    ):
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        if len(lines) > 1:
            description = lines[1:-1] if len(lines) >= 3 else lines[1:]
            memory["reserve_request"] = " ".join(description)
        elif ":" in body:
            memory["reserve_request"] = body.partition(":")[2].strip()
    digit = re.search(r"Ngăn kệ số\s*:\s*(\d)\b", text, re.I)
    if digit and close:
        memory["reserve_digit"] = digit[1]

    hypotheses = memory.setdefault("unverified_hypotheses", [])
    stamp = re.search(r"\bLC-\d{2}\b", text)
    inspected = re.search(r"vị trí\s+(\d+)\s*LC-\d{2}\b", text, re.I)
    if close and inspected:
        memory["inspected_slot"] = int(inspected[1])
    if stamp and close and (inspected or re.search("cận cảnh|gáy sách|ấn bản trên giá", close, re.I)) and isinstance(hypotheses, list):
        hypotheses[:] = [h for h in hypotheses if not isinstance(h, dict) or h.get("key") != "reserve_stamp"]
        hypotheses.append({
            "key": "reserve_stamp", "value": stamp[0], "status": "unverified",
            "evidence": {"channel": "dom_text", "step": step, "exact_text": stamp[0]},
        })

    # Runtime có thể chuyển thẳng sang phòng kế sau lần mở chốt thành công.
    changed = (ctx or {}).get("page_events", {}).get("room_changed")
    # A click can succeed while the combination is rejected. Never promote that stamp.
    if (not changed and last.get("ok") and last.get("name", "").startswith("Mở chốt")
            and digit_controls(snapshot) and _candidate(memory)):
        rejected = memory.setdefault("rejected_slots", [])
        slot = memory.get("inspected_slot") or memory.get("chosen_slot")
        if slot and slot not in rejected:
            rejected.append(slot)
        memory["review_shelf"] = True
        hypotheses[:] = [h for h in hypotheses if not isinstance(h, dict) or h.get("key") != "reserve_stamp"]
    confirmed = None
    if changed and last.get("ok") and re.match("Mở chốt", last.get("name", ""), re.I):
        confirmed = _candidate(memory)
        evidence = {"channel": "action_result", "step": last.get("step"), "element": last["name"]}
    carried = re.search(r"Ấn bản đang cầm\s*:\s*(LC-\d{2})\b", text, re.I)
    if carried and re.search(r"Hộp kh(?:óa|oá) đồng\s*:\s*đã mở", text, re.I):
        confirmed = carried[1]
        evidence = {"channel": "dom_text", "step": step, "exact_text": carried[0]}
    if confirmed:
        memory["selected_stamp"] = confirmed
        memory.setdefault("verified_facts", {})["selected_stamp"] = {
            "value": confirmed, "status": "verified_active", "durability": "durable",
            "evidence": evidence,
        }
        if isinstance(hypotheses, list):
            hypotheses[:] = [h for h in hypotheses if not isinstance(h, dict) or h.get("key") != "reserve_stamp"]


def decide(snapshot, ctx, llm_tools):
    buttons = _buttons(snapshot)

    def find(pattern):
        matches = [r for r in buttons if re.search(pattern, r.get("name", ""), re.I)]
        return matches[0] if len(matches) == 1 else None

    def click(target):
        if target:
            return {"type": "click_ref", "ref": target["ref"], "region": target.get("region", ""),
                    "reason": target["name"]}
        return {"type": "wait", "reason": "Chờ nút duy nhất xuất hiện"}

    slip = find(rf"^(?:{SLIP})")
    drawer = find(r"^(?:Ngăn thẻ|Ngăn kéo|Hộc thẻ|Hộc kéo)")
    lock = find(r"^(?:Hộp|Ổ|Rương|Két).*kh(?:óa|oá)")
    close = find(r"^Cất lại:")
    images = [r for r in snapshot.get("refs", []) if r.get("role") == "img"
              and re.search(r"vị trí \d$", r.get("name", ""))]
    props = [r for r in buttons if r.get("region") == "Căn phòng"
             and not re.search(r"^(cửa|cổng)\b", r["name"], re.I)]
    panels = [r for r in props if r.get("expanded") in ("true", "false")]
    is_shelf_room = len(panels) == 3 and len(props) == 4
    if not (is_shelf_room or slip or drawer or lock or images or find(r"^Kéo ngăn thẻ|^Mở chốt") or
            find(r"^Cất lại: (Cận cảnh ấn bản|Tờ dặn|Ngăn thẻ)")):
        return None

    memory = ctx.get("memory", {})
    digit = memory.get("reserve_digit")
    request = memory.get("reserve_request")
    stamp = _candidate(memory)
    rejected = memory.get("rejected_slots", [])
    if len(rejected) >= 2:
        return {"type": "done", "reason": "Hai lựa chọn đã bị từ chối, dừng để tránh đoán mã"}
    if digit_controls(snapshot) and stamp and digit:
        code = digit + stamp[-2:]
        # Use the visible digits, including after a rejected attempt.
        wheels = dict(re.findall(r'status "Bánh số ([123])":\s*"?(\d)', snapshot.get("ax_tree", "")))
        if len(wheels) != 3:
            return {"type": "set_lock_wheels", "code": code, "reason": "Ghép số ngăn với mã tem"}
        for i, target in enumerate(code, 1):
            delta = (int(target) - int(wheels[str(i)])) % 10
            if delta:
                direction = "tăng" if delta <= 5 else "giảm"
                return click(find(rf"^Bánh số {i}: {direction}$"))
        return click(find(r"^Mở chốt"))
    if close:
        return click(find(r"^Kéo ngăn thẻ") or close)
    if not request:
        return click(slip) if slip else None
    if not digit:
        return click(drawer) if drawer else None
    if stamp:
        if not lock and memory.get("lock_name"):
            lock = find("^" + re.escape(memory["lock_name"]) + "$")
        return click(lock) if lock else None
    if not images:
        lamp = find(r"^(?:Đèn|Bật đèn|Công tắc)")
        if not lamp and is_shelf_room:
            lamp = next(r for r in props if r not in panels)
        return click(lamp) if lamp else None
    # Chỉ lấy kết quả ở khối công cụ do runtime tạo, không đọc từ nội dung trang.
    prompt = ctx.get("compressed_prompt", "")
    raw = prompt.partition("<route_and_tools>")[2].partition("</route_and_tools>")[0]
    try:
        tools = json.loads(raw)
    except ValueError:
        return {"type": "wait", "reason": "Chưa nhận được trạng thái công cụ thị giác"}
    choice = re.match(r"SLOT_(\d+)\b", tools.get("vision_shelf_result", ""))
    if memory.pop("review_shelf", False) and rejected:
        return {"type": "visual_triage_shelf",
                "query": request + f"\nLoại SLOT_{rejected[-1]} vì khóa đã bác bỏ. So lại từng chi tiết trên các ảnh còn lại.",
                "reason": "Kiểm tra lại ảnh sau khi khóa từ chối"}
    if choice:
        slot = int(choice[1])
        if slot in rejected:
            if memory.get("shelf_checked") or not llm_tools.get("call_chat"):
                return {"type": "done", "reason": "Không có lựa chọn mới được xác minh"}
            memory["shelf_checked"] = True
            answer = llm_tools["call_chat"](
                system_prompt='Đọc kệ 2 hàng 3 cột theo thứ tự trái sang phải, trên xuống dưới. '
                              'Trả JSON {"slot": số từ 1 đến 6}, 0 nếu không rõ. Không chọn ô đã bị loại.',
                user_text=f"{request}\nCác ô đã bị loại: {rejected}", send_image=True,
                reasoning_effort="none", max_output_tokens=80)
            parsed = answer.get("parsed")
            slot = parsed.get("slot") if isinstance(parsed, dict) else None
            if type(slot) is not int or slot not in range(1, 7) or slot in rejected:
                return {"type": "done", "reason": "Ảnh không đủ rõ để chọn lại"}
        memory["chosen_slot"] = slot
        return click(find(rf"vị trí {slot}$"))
    if len(images) == 6 and tools.get("visual_triage_shelf_available"):
        return {"type": "visual_triage_shelf", "query": request, "reason": "So khớp bìa theo tờ dặn"}
    return {"type": "wait", "reason": "Chờ đủ ảnh và công cụ thị giác"}
