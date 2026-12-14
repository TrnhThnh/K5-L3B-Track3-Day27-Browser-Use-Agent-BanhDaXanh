"""Buồng Khí Áp. Chỉ dùng hồ sơ, quy chế và các điều khiển của phiên hiện tại."""
from __future__ import annotations

import re
from typing import Any

from harness.runtime.types import RefItem, Snapshot, StepContext


DOSSIER = "special_dossier"
RULES = "special_rules"
_DOCUMENTS = {DOSSIER: r"hồ sơ|phiếu thông tin ấn bản", RULES: r"quy chế|quy định bảo quản"}
_TERMINAL = r"(?:trạm|bảng|cụm|bộ) điều khiển.*(?:tủ|khí áp)|điều khiển tủ"
_PACKAGE = r"bao gói|đóng gói|phương thức bảo quản"
_BAN = re.compile(r"\b(?:cấm|không (?:được )?(?:dùng|chọn|sử dụng))\b", re.I)


def _find(snapshot: Snapshot, name: str, role: str = "button", region: str = "") -> RefItem | None:
    """Chỉ trả về một đích duy nhất, còn hiển thị trong lần quan sát này."""
    matches = [
        r for r in snapshot.get("refs", [])
        if r.get("role") == role and not r.get("disabled") and r.get("opacity", 1) >= 0.05
        and re.search(name, r.get("name", ""), re.I)
        and re.search(region, r.get("region", ""), re.I)
    ]
    return matches[0] if len(matches) == 1 else None


def _close(snapshot: Snapshot) -> RefItem | None:
    return _find(snapshot, r"^Cất lại\s*:")


def is_special_room(snapshot: Snapshot) -> bool:
    return bool(
        _find(snapshot, rf"^(?!Cất lại).*(?:{_TERMINAL})")
        or _find(snapshot, _PACKAGE, "combobox")
    )


def read_document(snapshot: Snapshot) -> tuple[str, str] | None:
    """Phân biệt nội dung cận cảnh với tên đồ vật vẫn hiện ở nền."""
    close = _close(snapshot)
    if close:
        for key, pattern in _DOCUMENTS.items():
            if re.search(pattern, close["name"], re.I):
                body = snapshot.get("text", "").partition("Cất lại")[2].strip()
                if body:
                    return key, body
    return None


def _applies(condition: str, year: int) -> bool:
    bounds = [int(n) for n in re.findall(r"\b\d{4}\b", condition)]
    if len(bounds) == 2 and re.search(r"\bđến\b|[–-]", condition):
        end = bounds[1] - 1 if "đến trước" in condition else bounds[1]
        return bounds[0] <= year <= end
    if len(bounds) != 1:
        return False
    limit = bounds[0]
    if re.search(r"trở (?:về )?trước|đến hết|không sau|≤|<=", condition):
        return year <= limit
    if re.search(r"trở đi|trở về sau|không trước|≥|>=", condition):
        return year >= limit
    if re.search(r"\btrước\b|<", condition):
        return year < limit
    if re.search(r"\bsau\b|>", condition):
        return year > limit
    if re.search(r"\btừ\b", condition):
        return year >= limit
    return year == limit and bool(re.search(r"\bnăm \d{4}\b", condition))


def resolve_rule(dossier: str, rules: str) -> str | None:
    """Chỉ suy ra điều khoản. Tên bao gói và ngăn tủ lấy từ từng danh sách trên trang."""
    years = re.findall(r"\bnăm (?:xuất bản|in|phát hành)\s*:?\s*(\d{4})\b", dossier, re.I)
    if len(years) != 1:
        return None
    year = int(years[0])
    matches = [
        line for line in rules.splitlines()
        if not _BAN.search(line) and _applies(line.partition(":")[0].casefold(), year)
    ]
    return matches[0] if len(matches) == 1 else None


def _choice(options: list[str], rule: str, bans: str) -> str | None:
    # So khớp nguyên nhãn, tránh nhầm ngăn A với ngăn A1.
    labels = [s for s in options if s and re.search(rf"(?<!\w){re.escape(s)}(?!\w)", rule, re.I)]
    if len(labels) != 1 or labels[0].casefold() in bans:
        return None
    return labels[0]


def _selected(tree: str, box: RefItem, label: str) -> bool:
    # Mỗi combobox có một danh sách option riêng trong aria_snapshot.
    blocks = [block for block in tree.split('combobox "')[1:] if block.startswith(box["name"] + '"')]
    return len(blocks) == 1 and f'option "{label}" [selected]' in blocks[0]


def _action(item: RefItem, reason: str, value: str = "") -> dict[str, Any]:
    action = {key: item.get(key, "") for key in ("ref", "name", "role", "region")}
    action.update(type="click_ref", reason=reason)
    if value:
        action.update(type="select_ref", value=value)
    return action


def _operate(snapshot: Snapshot, rule: str, rules: str) -> dict[str, Any]:
    # Sau khi chọn bao gói, trang dựng lại cụm điều khiển với các ref mới.
    # Đối soát trạng thái thực trên cây trợ năng thay vì tin vào lần điền trước.
    tree = snapshot.get("ax_tree", "")
    bans = " ".join(line.casefold() for line in rules.splitlines() if _BAN.search(line))
    for pattern in (_PACKAGE, r"ngăn tủ|ngăn nhận"):
        box = _find(snapshot, pattern, "combobox")
        if not box:
            return {"type": "wait", "reason": "Chờ cụm điều khiển tủ cập nhật"}
        label = _choice(box.get("options", []), rule, bans)
        if not label:
            return {"type": "done", "reason": "Không tìm thấy lựa chọn duy nhất khớp quy chế"}
        if not _selected(tree, box, label):
            return _action(box, "Chọn theo điều khoản khớp hồ sơ", label)

    unlock = _find(snapshot, r"^Xác nhận$", region=r"^(?!.*(?:hủy|huỷ|đổi)).*mở kh(?:óa|oá) tủ")
    if not unlock:
        return {"type": "done", "reason": "Không xác định được nút mở tủ an toàn"}
    return _action(unlock, "Đã đối chiếu bao gói và ngăn tủ, mở khóa nhận sách")


def next_special_action(snapshot: Snapshot, ctx: StepContext) -> dict[str, Any] | None:
    """Trả một hành động cho Buồng Khí Áp, nhường các phòng khác cho agent."""
    if not is_special_room(snapshot):
        return None
    if any(snapshot.get("alerts", [])):
        return {"type": "done", "reason": "Có cảnh báo tại tủ, dừng để tránh xác nhận sai"}

    facts = ctx.get("memory", {}).get("verified_facts", {})
    if not isinstance(facts, dict):
        return {"type": "done", "reason": "Không đọc được bộ nhớ hồ sơ và quy chế"}
    close = _close(snapshot)
    docs = {}
    for key, pattern in _DOCUMENTS.items():
        fact = facts.get(key, {})
        if fact.get("status") == "verified_active" and fact.get("value"):
            docs[key] = fact["value"]
            continue
        if close:
            return _action(close, "Cất lại để đọc đủ hồ sơ và quy chế")
        item = _find(snapshot, pattern)
        if not item:
            return {"type": "wait", "reason": "Chờ hồ sơ và bảng quy chế"}
        return _action(item, "Đọc " + item["name"])

    if close and not re.search(_TERMINAL, close["name"], re.I):
        return _action(close, "Cất tài liệu sau khi đọc")
    rule = resolve_rule(docs[DOSSIER], docs[RULES])
    if not rule:
        return {"type": "done", "reason": "Hồ sơ và quy chế chưa xác định được một phương án an toàn"}
    if not close and (terminal := _find(snapshot, _TERMINAL)):
        return _action(terminal, "Mở trạm điều khiển sau khi đối chiếu quy chế")
    return _operate(snapshot, rule, docs[RULES])
