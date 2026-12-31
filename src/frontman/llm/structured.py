import json
import re

_CODE_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*\n?(.*?)```", re.DOTALL)


def _find_balanced_slice(text: str, start_idx: int) -> str | None:
    open_ch = text[start_idx]
    close_ch = "}" if open_ch == "{" else "]"
    depth = 0
    in_string = False
    escaped = False

    for idx in range(start_idx, len(text)):
        ch = text[idx]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue

        if ch == '"':
            in_string = True
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[start_idx : idx + 1]
    return None


def _extract_balanced_json(text: str) -> str | None:
    first_balanced: str | None = None
    for idx, ch in enumerate(text):
        if ch not in "{[":
            continue
        candidate = _find_balanced_slice(text, idx)
        if candidate is None:
            continue
        if first_balanced is None:
            first_balanced = candidate
        try:
            json.loads(candidate)
            return candidate
        except json.JSONDecodeError:
            continue
    return first_balanced


def extract_json_payload(raw_text: str) -> str:
    stripped = raw_text.strip()
    if not stripped:
        return ""

    if stripped[0] in "{[":
        try:
            json.loads(stripped)
            return stripped
        except json.JSONDecodeError:
            pass

    for match in _CODE_FENCE_RE.finditer(stripped):
        fenced = match.group(1).strip()
        if not fenced:
            continue
        extracted = _extract_balanced_json(fenced)
        if extracted is not None:
            return extracted
        return fenced

    extracted = _extract_balanced_json(stripped)
    if extracted is not None:
        return extracted
    return stripped
