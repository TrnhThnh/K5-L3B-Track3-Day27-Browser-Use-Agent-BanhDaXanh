"""Mô-đun [4] — Định tuyến 5 model Gemini, cắt khối `SKILL.md` & bật thị giác kệ ảnh (`harness/agent/router.py`)."""
from __future__ import annotations

import re

from harness.runtime.models_catalog import cheapest_chat_model
from harness.runtime.types import ModelRoute, Snapshot, StepContext

_MUC_LUC_RE = re.compile(r"ngăn thẻ|hộc thẻ|kh(?:óa|oá) đồng|tờ dặn|mở chốt|bánh số|giá trưng bày", re.I)
_THU_NGAN_RE = re.compile(r"khay ví|thẻ ví|thu ngân|thanh toán|đặt cọc|nộp cọc|biên lai|sổ giao dịch|otp", re.I)
_TIEN_SANH_RE = re.compile(r"kiểm thẻ|mật khẩu|đăng nhập|check-?in", re.I)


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


def select_model(snapshot: Snapshot, ctx: StepContext) -> ModelRoute:
    refs = snapshot.get("refs", [])
    names = " ".join(f"{r.get('name', '')} {r.get('region', '')}" for r in refs)
    shelf = shelf_ready(snapshot)
    has_otp = any(r.get("autocomplete") == "one-time-code" for r in refs)
    has_password = any(r.get("input_type") == "password" for r in refs)

    if shelf or _MUC_LUC_RE.search(names):
        context = "muc_luc"
    elif has_otp or _THU_NGAN_RE.search(names):
        context = "thu_ngan"
    elif has_password or _TIEN_SANH_RE.search(names):
        context = "tien_sanh"
    else:
        context = "bao_quan"

    memory = ctx.get("memory") or {}
    fallback_calls = int(memory.get("fallback_calls") or 0)
    failures = int(ctx.get("consecutive_failures") or 0)
    has_alerts = bool(snapshot.get("alerts"))
    budget_ok = float(ctx.get("budget_remaining_usd", 0.35)) > 0.03

    escalate = budget_ok and (failures >= 1 or fallback_calls >= 2 or (has_alerts and context in ("thu_ngan", "bao_quan")))
    model = "gemini-3.5-flash-lite" if escalate else cheapest_chat_model()
    effort = "low" if escalate else "none"
    max_tokens = 512 if escalate else 384

    return {
        "model": model,
        "reasoning_effort": effort,
        "max_output_tokens": max_tokens,
        "temperature": 0,
        "send_image": False,
        "use_visual_decision": shelf,
        "context_id": context,
        "subgoal": context,
        "reason": (
            "Kệ ảnh cần công cụ thị giác"
            if shelf
            else ("Nâng bậc suy luận cho tình huống phức tạp/cảnh báo" if escalate else "Đối chiếu nhãn và bằng chứng DOM")
        ),
    }
