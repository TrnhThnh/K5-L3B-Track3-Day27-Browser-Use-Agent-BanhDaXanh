"""Mô-đun [2] — Quan sát DOM & Cây WAI-ARIA thuần túy (`harness/agent/perception.py`, 0 phụ thuộc `memory`)."""
from __future__ import annotations

from typing import Any

from harness.runtime.agent_dom import aria_tree, collect_raw, wait_dom_settled
from harness.runtime.types import MAX_SNAPSHOT_CHARS, RefItem, Snapshot

# Ngưỡng opacity dưới mức này được xem là phần tử tàng hình (bẫy giao diện ẩn khỏi mắt người dùng)
INVISIBLE_OPACITY = 0.05


def observe_page(page: Any, seq: int) -> Snapshot:
    """Capture a stable, visible set of controls before assigning actions."""
    snap_id = f"s{seq}"
    raw: dict[str, Any] = {}
    for attempt in range(4):
        wait_dom_settled(page, quiet_ms=65, timeout_ms=3000 if attempt < 2 else 4500)
        raw = collect_raw(page, snap_id)
        if not (raw.get("busy") or raw.get("pending_fetch")):
            break

    refs: list[RefItem] = []
    for it in raw.get("items") or []:
        if float(it.get("opacity", 1)) < INVISIBLE_OPACITY:
            continue
        item: RefItem = {
            "ref": it["ref"],
            "role": it["role"],
            "name": it["accessible_name"],
            "name_attr": it.get("name_attr", ""),
            "inputmode": it.get("inputmode", ""),
            "expanded": it.get("expanded", ""),
            "region": it["region"],
            "in_dialog": it["in_dialog"],
            "tag": it["tag"],
            "input_type": it["input_type"],
            "native_id": it["native_id"],
            "autocomplete": it["autocomplete"],
            "aria_invalid": it["aria_invalid"],
            "described_by": it["described_by"],
            "options": it["options"],
            "checked": it["checked"],
            "href": it["href"],
            "src": it["src"],
            "opacity": it["opacity"],
            "bbox": it["bbox"],
            "fingerprint": it["fingerprint"],
        }
        if it.get("disabled"):
            item["disabled"] = True  # type: ignore[typeddict-unknown-key]
        refs.append(item)

    return {
        "snapshot_id": snap_id,
        "refs": refs,
        "text": str(raw.get("text") or "")[:MAX_SNAPSHOT_CHARS],
        "ax_tree": aria_tree(page),
        "alerts": list(raw.get("alerts") or []),
        "statuses": list(raw.get("statuses") or []),
        "url": str(raw.get("url") or ""),
    }
