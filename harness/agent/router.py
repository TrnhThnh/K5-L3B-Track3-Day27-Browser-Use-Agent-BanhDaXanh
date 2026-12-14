"""Mô-đun [4] — Định tuyến 5 model Gemini, cắt khối `SKILL.md` & bật thị giác kệ ảnh (`harness/agent/router.py`)."""
from __future__ import annotations

from harness.agent.reserve import shelf_ready
from harness.runtime.models_catalog import cheapest_chat_model
from harness.runtime.types import ModelRoute, Snapshot, StepContext


def select_model(snapshot: Snapshot, ctx: StepContext) -> ModelRoute:
    refs = snapshot.get("refs", [])
    names = " ".join(r.get("name", "") for r in refs).casefold()
    shelf = shelf_ready(snapshot)
    if shelf or "ngăn thẻ" in names or "khóa đồng" in names:
        context = "muc_luc"
    elif "khay ví" in names or "thanh toán" in names or "otp" in names:
        context = "thu_ngan"
    elif "kiểm thẻ" in names or "mật khẩu" in names:
        context = "tien_sanh"
    else:
        context = "bao_quan"
    return {
        "model": cheapest_chat_model(),
        "reasoning_effort": "none",
        "max_output_tokens": 384,
        "temperature": 0,
        "send_image": shelf,
        "use_visual_decision": shelf,
        "context_id": context,
        "subgoal": context,
        "reason": "Kệ ảnh cần thị giác" if shelf else "Đối chiếu nhãn và bằng chứng DOM",
    }
