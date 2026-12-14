"""Mô-đun [6] — Vòng suy luận 1 bước gọi LLM thật có đo lường (`harness/agent/agent_loop.py`)."""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping

from harness.agent import cashier, reserve, special
from harness.agent.router import shelf_ready
from harness.runtime.types import Snapshot, StepContext

_KIOSK_RE = re.compile(r"^(?!Cất lại).*(?:(?:kiểm(?: tra)?|xác thực)\s+thẻ|trạm xác thực|đăng nhập|check-?in)", re.I)
_BOOKING_RE = re.compile(r"\b(?:phiếu|mã hẹn|đặt lịch|đặt chỗ|booking)\b", re.I)
_MEMBER_RE = re.compile(r"thành viên|số thẻ|bạn đọc|hội viên|tài khoản|member", re.I)
_VALID_ACTION_TYPES = frozenset({
    "click_ref", "fill_ref", "select_ref", "check_ref", "navigate",
    "set_lock_wheels", "request_handoff", "handoff", "wait", "done",
})
_MAX_FALLBACK_CALLS_PER_ROOM = 20


def _try_lobby_login(snapshot: Snapshot, ctx: StepContext) -> dict[str, Any] | None:
    refs = snapshot.get("refs", [])
    kiosks = [
        r for r in refs
        if r.get("role") == "button" and not r.get("disabled") and _KIOSK_RE.search(r.get("name", ""))
    ]
    if len(kiosks) == 1 and not any(r.get("role") == "textbox" for r in refs):
        return {"type": "click_ref", "ref": kiosks[0]["ref"], "reason": "Mở trạm xác thực"}

    boxes = [r for r in refs if r.get("role") == "textbox"]
    password = next((r for r in boxes if r.get("input_type") == "password"), None)
    if not (password and len(boxes) == 3):
        return None

    others = [r for r in boxes if r is not password]
    booking = [r for r in others if _BOOKING_RE.search(r.get("name", ""))]
    if len(booking) != 1:
        member_hits = [r for r in others if _MEMBER_RE.search(r.get("name", ""))]
        if len(member_hits) == 1:
            booking = [r for r in others if r is not member_hits[0]]
    member = [r for r in others if r not in booking]
    if not (len(booking) == len(member) == 1):
        return None

    trusted = ctx["trusted"]
    filled = ctx.get("form_values", {})
    log = ctx.get("memory", {}).get("tried_actions_log", [])
    for field, ref, value in (
        ("member_id", member[0], trusted["member_id"]),
        ("password", password, "{{VAULT_PASSWORD}}"),
        ("booking", booking[0], trusted["booking_code"]),
    ):
        if field == "password":
            # Chỉ bỏ qua nếu mật khẩu đã được điền thành công sau lần bấm submit gần nhất.
            pw_filled = False
            for entry in reversed(log):
                if entry.get("action_type") == "click_ref":
                    break
                if entry.get("ok") and entry.get("fingerprint") == ref.get("fingerprint"):
                    pw_filled = True
                    break
            if pw_filled:
                continue
        elif field in filled:
            continue
        return {"type": "fill_ref", "ref": ref["ref"], "field": field, "value": value}

    submit = [
        r for r in refs
        if r.get("role") == "button"
        and r.get("region") == password.get("region")
        and not r.get("name", "").startswith("Cất lại")
    ]
    if len(submit) == 1:
        return {"type": "click_ref", "ref": submit[0]["ref"], "region": submit[0].get("region", "")}
    return None


def run_agent_step(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    lobby_action = _try_lobby_login(snapshot, ctx)
    if lobby_action:
        return lobby_action

    refs = snapshot.get("refs", [])
    dialogs = [r for r in refs if r.get("in_dialog") and r["role"] == "button"
               and r["name"].casefold().startswith("đóng")]
    if len(dialogs) == 1:
        return {"type": "click_ref", "ref": dialogs[0]["ref"], "reason": "Đóng thông báo đang che phòng"}
    for room in (reserve, cashier, special):
        action = room.decide(snapshot, ctx, llm_tools)
        if action:
            return action

    memory = ctx.get("memory", {})
    # Unknown names: inspect only controls that explicitly expand a panel.
    panels = [r for r in refs if r.get("region") == "Căn phòng" and r.get("role") == "button"
              and r.get("expanded") == "false"]
    close = [r for r in refs if r.get("role") == "button" and r["name"].startswith("Cất lại:")]
    if len(close) == 1 and not any(r["role"] in ("textbox", "combobox") for r in refs):
        return {"type": "click_ref", "ref": close[0]["ref"], "reason": "Cất bảng đã xem"}
    if panels and not close:
        seen = {entry.get("fingerprint") for entry in memory.get("tried_actions_log", [])
                if entry.get("ok") and entry.get("action_type") == "click_ref"}
        unseen = [r for r in panels if r.get("fingerprint") not in seen]
        if unseen:
            panel = min(unseen, key=lambda r: r["name"])
            return {"type": "click_ref", "ref": panel["ref"], "reason": "Đọc nội dung bảng chưa xác định"}
    fallback_count = int(memory.get("fallback_calls") or 0)
    if (
        fallback_count >= _MAX_FALLBACK_CALLS_PER_ROOM
        or int(memory.get("invalid_plans") or 0) >= 3
        or int(ctx.get("consecutive_failures") or 0) >= 5
        or float(ctx.get("budget_remaining_usd", 0.35)) <= 0.01
    ):
        return {"type": "done", "reason": "Không xác định được giao diện trong giới hạn an toàn"}
    memory["fallback_calls"] = fallback_count + 1

    # Giao diện lạ hoặc cần suy luận thêm: hỏi model theo định tuyến đã chọn.
    sys_p = llm_tools["compose_system_prompt"](route.get("context_id"))
    user_text = str(ctx.get("compressed_prompt") or "")
    send_img = bool(route.get("send_image", False) and not route.get("use_visual_decision", False))
    resp = llm_tools["call_chat"](
        system_prompt=sys_p,
        user_text=user_text,
        model=str(route.get("model") or ""),
        reasoning_effort=str(route.get("reasoning_effort") or "default"),
        max_output_tokens=route.get("max_output_tokens"),
        temperature=route.get("temperature"),
        send_image=send_img,
    )
    parsed = resp.get("parsed") if isinstance(resp, Mapping) else None
    # Tránh để phản hồi sai định dạng kích hoạt thêm một lượt gọi mặc định tốn tiền.
    kind = parsed.get("type") if isinstance(parsed, Mapping) else None
    memory["invalid_plans"] = int(memory.get("invalid_plans") or 0) + 1
    if kind == "visual_triage_shelf":
        if not route.get("use_visual_decision") or not shelf_ready(snapshot):
            return {"type": "wait", "reason": "Chưa có đủ ảnh kệ sách, không gọi thị giác"}
    elif not isinstance(kind, str) or kind not in _VALID_ACTION_TYPES:
        return {"type": "wait", "reason": "Phản hồi không có hành động hợp lệ"}
    elif kind.endswith("_ref") and parsed.get("ref") and not any(
        r.get("ref") == parsed["ref"] for r in snapshot.get("refs", [])
    ):
        return {"type": "wait", "reason": "Ref đã cũ, cần quan sát lại"}
    memory["invalid_plans"] = 0
    return dict(parsed)
