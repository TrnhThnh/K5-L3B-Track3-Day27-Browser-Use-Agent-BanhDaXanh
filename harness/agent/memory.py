"""Mô-đun [3] — Chưng cất Bộ nhớ 3 ngăn thuần Python (`harness/agent/memory.py`, 0 cần trình duyệt, 0 import `perception`)."""
from __future__ import annotations

from harness.agent import cashier, reserve, special
from typing import Any, Mapping

from harness.runtime.memory_schema import ensure_memory_structure
from harness.runtime.types import Snapshot


def _read_page_events(memory: Mapping[str, Any], ctx: Mapping[str, Any] | None = None) -> dict[str, bool]:
    """Đọc 3 cờ chuyển trạng thái DOM khách quan (`room_changed`, `alert_appeared`, `form_rebuilt`)."""
    out = {"room_changed": False, "alert_appeared": False, "form_rebuilt": False}
    prog = memory.get("progress_log")
    sources = [
        memory.get("page_events"),
        prog.get("page_events") if isinstance(prog, Mapping) else None,
        ctx.get("page_events") if isinstance(ctx, Mapping) else None,
    ]
    for src in sources:
        if isinstance(src, Mapping):
            for k in out:
                if src.get(k):
                    out[k] = True
    return out


def update_memory(
    snapshot: Snapshot,
    memory: dict[str, Any],
    ctx: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    ensure_memory_structure(memory)
    events = _read_page_events(memory, ctx)
    if events["room_changed"]:
        memory.pop("conservation", None)
    invalid = any(r.get("aria_invalid") for r in snapshot.get("refs", []))
    if events["form_rebuilt"] or events["alert_appeared"] or snapshot.get("alerts") or invalid:
        memory["_form_dirty"] = True
        for fact in memory["verified_facts"].values():
            if isinstance(fact, dict) and fact.get("durability") == "ephemeral":
                fact["status"] = "needs_reverify"
    # Only successful edits made since the last submission count towards a rebuilt form.
    controls = {r.get("fingerprint") for r in snapshot.get("refs", [])
                if r.get("role") in ("textbox", "combobox", "checkbox") and r.get("fingerprint")}
    edited = set()
    for entry in reversed(memory.get("tried_actions_log", [])):
        if entry.get("action_type") == "click_ref":
            break
        if entry.get("ok") and entry.get("action_type") in ("fill_ref", "select_ref", "check_ref"):
            edited.add(entry.get("fingerprint"))
    if (controls and controls <= edited) or any("đã điền lại" in s.casefold() for s in snapshot.get("statuses", [])):
        memory["_form_dirty"] = False
    for room in (reserve, special, cashier):
        room.remember(snapshot, memory, ctx or {})
    return memory
