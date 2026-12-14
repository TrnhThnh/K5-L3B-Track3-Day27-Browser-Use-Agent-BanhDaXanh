"""Mô-đun [6] — Vòng suy luận 1 bước gọi LLM thật có đo lường (`harness/agent/agent_loop.py`)."""
from __future__ import annotations

from typing import Any, Callable, Mapping

from harness.agent import reserve, special, cashier
from harness.runtime.types import Snapshot, StepContext


def run_agent_step(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    refs = snapshot.get("refs", [])
    kiosks = [r for r in refs if r["role"] == "button" and "kiểm thẻ" in r["name"].casefold()]
    if len(kiosks) == 1 and not any(r.get("role") == "textbox" for r in refs):
        return {"type": "click_ref", "ref": kiosks[0]["ref"], "reason": "Mở trạm xác thực"}
    boxes = [r for r in refs if r.get("role") == "textbox"]
    password = next((r for r in boxes if r.get("input_type") == "password"), None)
    if password and len(boxes) == 3:
        booking = [r for r in boxes if "phiếu" in r["name"].casefold()]
        member = [r for r in boxes if r != password and r not in booking]
        if len(booking) == len(member) == 1:
            trusted = ctx["trusted"]
            filled = ctx.get("form_values", {})
            log = ctx.get("memory", {}).get("tried_actions_log", [])
            for field, ref, value in (("member_id", member[0], trusted["member_id"]),
                                      ("password", password, "{{VAULT_PASSWORD}}"),
                                      ("booking", booking[0], trusted["booking_code"])):
                if field == "password" and any(e.get("ok") and e.get("fingerprint") == ref.get("fingerprint")
                                               for e in log):
                    continue
                if field not in filled:
                    return {"type": "fill_ref", "ref": ref["ref"], "field": field, "value": value}
            submit = [r for r in refs if r["role"] == "button" and r["region"] == password["region"]
                      and not r["name"].startswith("Cất lại")]
            if len(submit) == 1:
                return {"type": "click_ref", "ref": submit[0]["ref"]}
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
    fallback_count = memory.get("fallback_calls", 0)
    if fallback_count >= 4 or ctx.get("consecutive_failures", 0) >= 2:
        return {"type": "done", "reason": "Không xác định được giao diện trong giới hạn thử lại"}
    memory["fallback_calls"] = fallback_count + 1
    # Unknown interface: ask the cheapest chat model for a single action.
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
    return dict(parsed) if isinstance(parsed, Mapping) else None
