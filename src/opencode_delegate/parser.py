"""Safely parse an OpenCode JSONL stream.

OpenCode has emitted several stream shapes over time: complete message parts,
delta events, step summaries, and plain text.  This module accepts all of them
without trusting the input.  Malformed JSON never raises: the line is retained
as plain assistant text so a partially corrupt stream still yields useful
output.

The public result is intentionally small and stable::

    {
      "text": "...",            # lossless transcript, blocks separated by \\n\\n
      "compact_text": "...",    # final step only, when several steps exist
      "cost": 0.0,
      "tokens": {"input": 0, "output": 0, "cached": 0, "reasoning": 0},
      "steps": 0,
      "tool_calls": 0,
      "stream_bytes": 0,
    }
"""

from __future__ import annotations

import json
import os
from collections import OrderedDict
from typing import Any, Iterable

__all__ = ["parse_stream"]

_NON_ASSISTANT_ROLES = frozenset({"user", "system", "tool"})
_NON_TEXT_PARTS = frozenset(
    {
        "tool",
        "tool_use",
        "tool-use",
        "tool_result",
        "tool_result_part",
        "tool-call",
        "tool-call-result",
        "tool_call",
        "step-start",
        "step_start",
        "step-finish",
        "step_finish",
        "snapshot",
        "patch",
        "file",
        "reasoning",
    }
)
_STEP_TYPES = frozenset({"step_finish", "step-finish"})
_TOOL_TYPES = frozenset(
    {"tool", "tool_use", "tool-use", "tool_call", "tool-call"}
)
_ZERO_TOKENS = {"input": 0, "output": 0, "cached": 0, "reasoning": 0}


def _as_int(value: Any) -> int:
    try:
        if isinstance(value, bool):
            return int(value)
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _as_float(value: Any) -> float:
    try:
        if isinstance(value, bool):
            return float(value)
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _first_int(source: dict[str, Any], *keys: str) -> int:
    for key in keys:
        if key in source and source[key] is not None:
            return _as_int(source[key])
    return 0


def _first_float(source: dict[str, Any], *keys: str) -> float:
    for key in keys:
        if key in source and source[key] is not None:
            return _as_float(source[key])
    return 0.0


def _usage(obj: Any) -> tuple[dict[str, int] | None, float | None]:
    """Extract ``(tokens, cost)`` from a loosely-shaped event object."""
    if not isinstance(obj, dict):
        return None, None

    tokens_obj: Any = obj.get("tokens")
    if not isinstance(tokens_obj, dict):
        tokens_obj = obj.get("usage")
    if not isinstance(tokens_obj, dict):
        tokens_obj = None

    tokens: dict[str, int] | None = None
    if tokens_obj is not None:
        cache = tokens_obj.get("cache")
        cached = 0
        if isinstance(cache, dict):
            cached = _first_int(cache, "read", "cached", "cache_read")
        if not cached:
            cached = _first_int(tokens_obj, "cached", "cache_read", "cached_tokens")
        tokens = {
            "input": _first_int(
                tokens_obj, "input", "prompt", "prompt_tokens", "input_tokens"
            ),
            "output": _first_int(
                tokens_obj,
                "output",
                "completion",
                "completion_tokens",
                "output_tokens",
            ),
            "cached": cached,
            "reasoning": _first_int(
                tokens_obj, "reasoning", "reasoning_tokens", "thinking_tokens"
            ),
        }

    cost: float | None = None
    for key in ("cost", "total_cost", "totalCost"):
        if key in obj and obj[key] is not None:
            cost = _as_float(obj[key])
            break
    if cost is None and isinstance(obj.get("usage"), dict):
        cost = _first_float(obj["usage"], "cost", "total_cost")

    return tokens, cost


def _merge_tokens(target: dict[str, int], tokens: dict[str, int]) -> None:
    for key in ("input", "output", "cached", "reasoning"):
        target[key] = target.get(key, 0) + tokens.get(key, 0)


def _role_is_assistant(obj: dict[str, Any]) -> bool:
    role = obj.get("role")
    if isinstance(role, str) and role.lower() in _NON_ASSISTANT_ROLES:
        return False
    return True


def _add_text(
    parts: "OrderedDict[str, str]",
    loose: list[str],
    text: Any,
    *,
    part_id: str | None = None,
    delta: Any = None,
) -> None:
    if part_id:
        if delta is not None:
            parts[part_id] = parts.get(part_id, "") + str(delta)
        elif text is not None:
            parts[part_id] = str(text)
        return

    if delta is not None:
        loose.append(str(delta))
    elif text is not None:
        value = str(text)
        if value:
            loose.append(value)


def _consume_part(
    part: Any,
    event: dict[str, Any],
    parts: "OrderedDict[str, str]",
    loose: list[str],
) -> None:
    if not isinstance(part, dict):
        return
    if not _role_is_assistant(part):
        return

    part_type = str(part.get("type") or "").lower()
    has_text = part.get("text") is not None
    has_delta = event.get("delta") is not None or part.get("delta") is not None
    if part_type in _NON_TEXT_PARTS and not has_text and not has_delta:
        return

    part_id = (
        part.get("id")
        or part.get("partID")
        or part.get("partId")
        or event.get("partID")
        or event.get("partId")
    )
    delta = event.get("delta")
    if delta is None:
        delta = part.get("delta")
    _add_text(
        parts,
        loose,
        part.get("text"),
        part_id=str(part_id) if part_id else None,
        delta=delta,
    )


def _consume_content(
    obj: Any,
    parts: "OrderedDict[str, str]",
    loose: list[str],
    *,
    default_role: str | None = None,
) -> None:
    if not isinstance(obj, dict):
        return
    role = obj.get("role", default_role)
    if isinstance(role, str) and role.lower() in _NON_ASSISTANT_ROLES:
        return

    content = obj.get("content")
    if isinstance(content, str):
        _add_text(parts, loose, content)
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, str):
                _add_text(parts, loose, block)
            elif isinstance(block, dict):
                block_type = str(block.get("type") or "").lower()
                if block_type in _NON_TEXT_PARTS:
                    continue
                if block.get("text") is not None:
                    _add_text(
                        parts,
                        loose,
                        block.get("text"),
                        part_id=(
                            str(block.get("id")) if block.get("id") else None
                        ),
                    )


def _event_objects(event: dict[str, Any]) -> Iterable[dict[str, Any]]:
    """Yield the objects in an event that may carry usage numbers."""
    yield event
    for key in ("part", "message", "info", "properties", "usage", "data"):
        value = event.get(key)
        if isinstance(value, dict):
            yield value
    properties = event.get("properties")
    if isinstance(properties, dict):
        for key in ("part", "message", "info", "usage", "data"):
            value = properties.get(key)
            if isinstance(value, dict):
                yield value


def _collect_usage(
    event: dict[str, Any],
    message_usage: dict[str, tuple[dict[str, int], float]],
    step_usage: dict[str, tuple[dict[str, int], float]],
    anonymous_usage: list[tuple[dict[str, int], float]],
) -> None:
    event_type = str(event.get("type") or "").lower()
    properties = event.get("properties")
    props = properties if isinstance(properties, dict) else {}
    part = event.get("part")
    if not isinstance(part, dict) and isinstance(props.get("part"), dict):
        part = props["part"]
    message = event.get("message")
    if not isinstance(message, dict) and isinstance(props.get("message"), dict):
        message = props["message"]
    info = props.get("info")
    if not isinstance(info, dict):
        info = event.get("info")

    message_id = (
        event.get("messageID")
        or event.get("messageId")
        or props.get("messageID")
        or props.get("messageId")
        or (message or {}).get("id")
        or (info or {}).get("id")
        or (part or {}).get("messageID")
    )
    part_type = str((part or {}).get("type") or "").lower()
    is_step = event_type in _STEP_TYPES or part_type in _STEP_TYPES
    step_id = (
        event.get("stepID")
        or props.get("stepID")
        or (part or {}).get("id")
        or message_id
        if is_step
        else None
    )

    for obj in _event_objects(event):
        tokens, cost = _usage(obj)
        if tokens is None and cost is None:
            continue
        merged_tokens = tokens or dict(_ZERO_TOKENS)
        merged_cost = cost or 0.0
        if step_id:
            step_usage[str(step_id)] = (merged_tokens, merged_cost)
        elif message_id:
            message_usage[str(message_id)] = (merged_tokens, merged_cost)
        else:
            anonymous_usage.append((merged_tokens, merged_cost))


def _sum_usage(
    values: Iterable[tuple[dict[str, int], float]],
) -> tuple[dict[str, int], float]:
    tokens = dict(_ZERO_TOKENS)
    cost = 0.0
    for item_tokens, item_cost in values:
        _merge_tokens(tokens, item_tokens)
        cost += item_cost
    return tokens, cost


def _compose_text(
    parts: "OrderedDict[str, str]",
    part_step: dict[str, int],
    loose: list[str],
    loose_step: list[int],
) -> tuple[str, str]:
    """Return ``(lossless, compact)`` text.

    Distinct part blocks are separated by a blank line.  When the stream has
    more than one step, ``compact`` keeps only the final step's text so the
    orchestrator reads the conclusion instead of the whole work log.
    """
    blocks = [(part_step.get(key, 0), value) for key, value in parts.items()]
    full = "\n\n".join(value for _, value in blocks if value)
    loose_text = "\n".join(item for item in loose if item)
    if loose_text:
        full = f"{full}\n\n{loose_text}" if full else loose_text

    steps = {step for step, value in blocks if value}
    final_step = max(steps) if steps else 0
    if len(steps) > 1:
        compact = "\n\n".join(
            value for step, value in blocks if value and step == final_step
        )
        if not compact:
            compact = full
    else:
        compact = full
    if loose_text and not compact:
        compact = loose_text
    return full, compact


def parse_stream(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Parse an OpenCode JSONL stream file into bounded, safe values.

    The function never raises for unreadable input.  A missing file produces
    zeroed values, which lets the executor distinguish "no output" without a
    crash.
    """
    path = os.fspath(path)
    try:
        stream_bytes = os.path.getsize(path)
    except OSError:
        stream_bytes = 0

    parts: "OrderedDict[str, str]" = OrderedDict()
    part_step: dict[str, int] = {}
    loose: list[str] = []
    loose_step: list[int] = []
    message_usage: dict[str, tuple[dict[str, int], float]] = {}
    step_usage: dict[str, tuple[dict[str, int], float]] = {}
    anonymous_usage: list[tuple[dict[str, int], float]] = []
    step_ids: set[str] = set()
    tool_ids: set[str] = set()
    steps = 0
    tool_calls = 0
    step_index = 0

    try:
        handle = open(path, "r", encoding="utf-8", errors="replace")
    except OSError:
        handle = None

    if handle is not None:
        with handle:
            for raw_line in handle:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    # Some OpenCode versions print a plain final answer.
                    loose.append(raw_line.rstrip("\n"))
                    continue
                if not isinstance(event, dict):
                    if isinstance(event, str):
                        loose.append(event)
                    continue

                _collect_usage(
                    event, message_usage, step_usage, anonymous_usage
                )

                event_type = str(event.get("type") or "").lower()
                properties = event.get("properties")
                props = properties if isinstance(properties, dict) else {}
                part = event.get("part")
                if not isinstance(part, dict) and isinstance(props.get("part"), dict):
                    part = props["part"]
                part_type = str((part or {}).get("type") or "").lower()
                step_event = event_type in _STEP_TYPES or part_type in _STEP_TYPES
                tool_event = event_type in _TOOL_TYPES or part_type in _TOOL_TYPES

                if step_event:
                    step_key = (
                        event.get("stepID")
                        or props.get("stepID")
                        or (part or {}).get("id")
                        or event.get("id")
                    )
                    if step_key is None or str(step_key) not in step_ids:
                        if step_key is not None:
                            step_ids.add(str(step_key))
                        steps += 1
                if tool_event:
                    tool_key = (
                        (part or {}).get("id")
                        or event.get("id")
                        or event.get("toolID")
                        or props.get("toolID")
                    )
                    if tool_key is None or str(tool_key) not in tool_ids:
                        if tool_key is not None:
                            tool_ids.add(str(tool_key))
                        tool_calls += 1

                if not _role_is_assistant(event):
                    if step_event:
                        step_index += 1
                    continue

                if part is not None:
                    _consume_part(part, event, parts, loose)

                props_delta = props.get("delta")
                if (
                    props_delta is not None
                    and event.get("delta") is None
                    and not (isinstance(part, dict) and part.get("delta") is not None)
                ):
                    part_id = (
                        event.get("partID")
                        or props.get("partID")
                        or (part or {}).get("id")
                    )
                    _add_text(
                        parts,
                        loose,
                        None,
                        part_id=str(part_id) if part_id else None,
                        delta=props_delta,
                    )

                if event_type in {"text", "message.part.delta", "part.delta"}:
                    event_delta = event.get("delta")
                    part_delta = (
                        part.get("delta") if isinstance(part, dict) else None
                    )
                    delta = event_delta if event_delta is not None else part_delta
                    text = event.get("text")
                    if text is None and part is None:
                        text = props.get("text")
                    # Full part text and properties-level deltas were already
                    # consumed above; only handle the remaining top-level forms.
                    if delta is not None or (text is not None and part is None):
                        part_id = (
                            event.get("partID")
                            or props.get("partID")
                            or (part or {}).get("id")
                        )
                        _add_text(
                            parts,
                            loose,
                            text,
                            part_id=str(part_id) if part_id else None,
                            delta=delta,
                        )

                for key in ("message", "info"):
                    value = event.get(key)
                    if isinstance(value, dict) and value is not part:
                        _consume_content(value, parts, loose)
                if isinstance(props.get("message"), dict):
                    _consume_content(props["message"], parts, loose)
                if isinstance(props.get("info"), dict):
                    _consume_content(props["info"], parts, loose)

                # A generic assistant object with top-level content.
                if event.get("content") is not None and event_type not in {
                    "text",
                    "message.part.delta",
                    "part.delta",
                }:
                    _consume_content(event, parts, loose)

                for key in parts:
                    part_step.setdefault(key, step_index)
                while len(loose_step) < len(loose):
                    loose_step.append(step_index)
                if step_event:
                    step_index += 1

    for key in parts:
        part_step.setdefault(key, step_index)
    while len(loose_step) < len(loose):
        loose_step.append(step_index)

    if message_usage:
        tokens, cost = _sum_usage(message_usage.values())
    elif step_usage:
        tokens, cost = _sum_usage(step_usage.values())
    elif anonymous_usage:
        tokens, cost = anonymous_usage[-1]
    else:
        tokens, cost = dict(_ZERO_TOKENS), 0.0

    text, compact_text = _compose_text(parts, part_step, loose, loose_step)

    return {
        "text": text,
        "compact_text": compact_text,
        "cost": float(cost),
        "tokens": tokens,
        "steps": int(steps),
        "tool_calls": int(tool_calls),
        "stream_bytes": int(stream_bytes),
    }
