"""Mô-đun [5] — Nén & tổ chức ngữ cảnh gửi cho LLM ở mỗi bước (`harness/agent/compress_context.py`)."""
from __future__ import annotations

import json
import re
from typing import Any, Mapping

from harness.runtime.types import Snapshot, StepContext

_JSON_TAGS = ("delegation", "progress_log", "verified_facts", "route_and_tools")
_MAX_TRIED_LOG = 8


def _compact_tag(text: str, tag: str, *, trim_progress: bool = False) -> str:
    pattern = re.compile(rf"(<{tag}>\s*)(.*?)(\s*</{tag}>)", re.S)

    def _repl(match: re.Match[str]) -> str:
        raw = match.group(2).strip()
        try:
            data = json.loads(raw)
        except ValueError:
            return match.group(0)
        if trim_progress and isinstance(data, dict):
            log = data.get("tried_actions_log")
            if isinstance(log, list) and len(log) > _MAX_TRIED_LOG:
                data = {**data, "tried_actions_log": log[-_MAX_TRIED_LOG:]}
        compact = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        return f"<{tag}>\n{compact}\n</{tag}>"

    return pattern.sub(_repl, text, count=1)


def _compact_refs_block(text: str) -> str:
    marker = "interactive_refs:\n"
    idx = text.find(marker)
    if idx < 0:
        return text
    end = text.find("</current_snapshot>", idx)
    if end < 0:
        return text
    raw = text[idx + len(marker):end].strip()
    try:
        refs = json.loads(raw)
    except ValueError:
        return text
    compact = json.dumps(refs, ensure_ascii=False, separators=(",", ":"))
    return text[:idx + len(marker)] + compact + "\n" + text[end:]


def compress_context(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    default_prompt: str,
) -> str:
    """Compact JSON blocks and trim long action history while preserving instructions, labels and evidence."""
    out = default_prompt
    for tag in _JSON_TAGS:
        out = _compact_tag(out, tag, trim_progress=(tag == "progress_log"))
    out = _compact_refs_block(out)
    compressed = "\n".join(line.strip() for line in out.splitlines() if line.strip())
    return (compressed or default_prompt)[:60000]
