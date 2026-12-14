"""Đọc phiếu, ghép số ngăn với tem gáy sách, chờ khóa xác nhận tem."""
import json
import re


_SLIP = r"(?:Tờ dặn|Lời nhắn|Phiếu nhờ|Phiếu yêu cầu|Mảnh giấy|Giấy nhắn|Tờ nhắn|Tờ ghi chú)"


def shelf_positions(snapshot):
    """Các vị trí ảnh mà công cụ thị giác đọc được ở bước hiện tại."""
    return sorted(int(match[1]) for r in snapshot.get("refs", [])
                  if r.get("role") == "img"
                  and (match := re.search(r"vị trí (\d)$", r.get("name", ""), re.I)))


def shelf_ready(snapshot):
    return shelf_positions(snapshot) == [1, 2, 3, 4, 5, 6]


def _buttons(snapshot):
    return [r for r in snapshot.get("refs", [])
            if r.get("role") == "button" and r.get("opacity", 1) >= .05]


def _candidate(memory):
    return next((h.get("value") for h in memory.get("unverified_hypotheses", [])
                 if isinstance(h, dict) and h.get("key") == "reserve_stamp"), None)


def remember(snapshot, memory, ctx):
    text = snapshot.get("text", "")
    step = (ctx or {}).get("step_index", 0)
    names = [r.get("name", "") for r in _buttons(snapshot)]
    close = next((n for n in names if n.startswith("Cất lại:")), "")
    if re.match(r"^Cất lại:\s*" + _SLIP, close, re.I):
        # Tờ nhắn gồm tiêu đề, mô tả, chữ ký. Tiêu đề không nhất thiết kết thúc bằng dấu hai chấm.
        body = text.partition("Cất lại")[2].strip()
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
        if len(paragraphs) >= 3:
            memory["reserve_request"] = " ".join(paragraphs[1:-1])
        elif request := re.search(r":\s*([^\n]+)", body or text):
            memory["reserve_request"] = request[1].strip()
    digit = re.search(r"Ngăn kệ số\s*:\s*(\d)\b", text, re.I)
    if digit and re.search("ngăn|hộc", close, re.I):
        memory["reserve_digit"] = digit[1]

    hypotheses = memory.setdefault("unverified_hypotheses", [])
    stamp = re.search(r"\bLC-\d{2}\b", text)
    if stamp and re.search("cận cảnh|gáy sách|ấn bản trên giá", close, re.I) and isinstance(hypotheses, list):
        hypotheses[:] = [h for h in hypotheses if not isinstance(h, dict) or h.get("key") != "reserve_stamp"]
        hypotheses.append({
            "key": "reserve_stamp", "value": stamp[0], "status": "unverified",
            "evidence": {"channel": "dom_text", "step": step, "exact_text": stamp[0]},
        })

    # Runtime có thể chuyển thẳng sang phòng kế sau lần mở chốt thành công.
    log = memory.get("tried_actions_log") or []
    changed = (ctx or {}).get("page_events", {}).get("room_changed")
    last = log[-1] if log else {}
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

    slip = find("^" + _SLIP)
    drawer = find(r"^(?:Ngăn thẻ|Ngăn kéo|Hộc thẻ|Hộc kéo)")
    lock = find(r"^(?:Hộp|Ổ|Rương|Két).*kh(?:óa|oá)")
    close = find(r"^Cất lại:")
    if not (slip or drawer or lock or find(r"^Mở chốt") or
            find(r"^Cất lại: (Cận cảnh ấn bản|Tờ dặn|Ngăn thẻ)")):
        return None

    memory = ctx.get("memory", {})
    digit = memory.get("reserve_digit")
    request = memory.get("reserve_request")
    stamp = _candidate(memory)
    if find(r"^Mở chốt") and stamp and digit:
        log = memory.get("tried_actions_log") or []
        if log and log[-1].get("ok") and log[-1].get("name", "").startswith("Mở chốt"):
            return {"type": "done", "reason": "Khóa chưa mở, không lặp lại mã vừa thử"}
        return {"type": "set_lock_wheels", "code": digit + stamp[-2:],
                "reason": "Số ngăn kệ nối với hai chữ số của tem gáy sách"}
    if close:
        return click(find(r"^Kéo ngăn thẻ") or close)
    if not request:
        return click(slip) if slip else None
    if not digit:
        return click(drawer) if drawer else None
    if stamp:
        return click(lock)
    if not shelf_positions(snapshot):
        return click(find(r"^(?:Đèn|Bật đèn|Công tắc)"))
    # Chỉ lấy kết quả ở khối công cụ do runtime tạo, không đọc từ nội dung trang.
    prompt = ctx.get("compressed_prompt", "")
    raw = prompt.partition("<route_and_tools>")[2].partition("</route_and_tools>")[0]
    try:
        tools = json.loads(raw)
    except ValueError:
        return {"type": "wait", "reason": "Chưa nhận được trạng thái công cụ thị giác"}
    choice = re.match(r"SLOT_(\d+)\b", tools.get("vision_shelf_result", ""))
    if choice:
        # Chỉ chọn đúng số công cụ thị giác trả về, không dựa vào thứ tự DOM.
        target = find(rf"(?:vị trí|(?:ấn bản|cuốn|sách|vật phẩm)(?: số)?)\s+{choice[1]}$")
        if not target:
            return {"type": "done", "reason": "Không xác định được duy nhất nút ứng với vị trí đã chọn"}
        return click(target)
    if shelf_ready(snapshot) and tools.get("visual_triage_shelf_available"):
        return {"type": "visual_triage_shelf", "query": request, "reason": "So khớp bìa theo tờ dặn"}
    return {"type": "wait", "reason": "Chờ đủ ảnh và công cụ thị giác"}
