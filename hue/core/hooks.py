"""Pure include placement and injected command checks.

Insertion.offset is a byte offset in the supplied data, at a line boundary (EOF
also counts). The caller wraps Insertion.line in its marker block, ending the
block with LF. If data[:offset] is nonempty and does not end in LF, prepend one
LF to the block and track that owned separator for exact restoration. No other
newlines are needed. Remove a tracked old block and its owned separator before
planning to relocate an existing hook; match checks ignore marker blocks, string
values and comments. TOML targets are recognized by their .toml suffix; other
targets use INI-style whole-line #/; comments. This module never writes files or
runs real commands.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import subprocess
from typing import Callable

from hue.core.plugins import Hook, PluginError


class HookConflict(PluginError):
    """A target or installed version cannot safely accept a hook."""


@dataclass
class Insertion:
    offset: int
    line: str
    warnings: list[str]


def _matching_text(text: str, hook: Hook) -> str:
    """Blank lexical values/comments without changing character boundaries.

    Keep TOML quoted keys intact so existing key/header regexes still work.
    Marker comments remain visible for _outside to validate and remove; marker
    lookalikes inside string values are blanked like any other string content.
    """
    toml = hook.target.lower().endswith(".toml")
    suffix = f" {hook.comment_end}" if hook.comment_end else ""
    markers = (f"{hook.comment} >>> hue >>>{suffix}",
               f"{hook.comment} <<< hue <<<{suffix}")
    masked = list(text)

    def hide(start: int, finish: int) -> None:
        masked[start:finish] = [char if char in "\r\n" else " "
                                for char in text[start:finish]]

    index = line_start = depth = 0
    value = False
    while index < len(text):
        char = text[index]
        if char == "\n":
            line_start = index + 1
            if depth == 0:
                value = False
        elif ((char == "#" and (toml or not text[line_start:index].strip()))
              or (char == ";" and not toml and not text[line_start:index].strip())):
            finish = text.find("\n", index)
            if finish < 0:
                finish = len(text)
            if text[line_start:finish].rstrip("\r") not in markers:
                hide(index, finish)
            index = finish
            continue
        elif toml and char in "\"'":
            delimiter = char * 3 if text.startswith(char * 3, index) else char
            finish = index + len(delimiter)
            while finish < len(text):
                if char == '"' and text[finish] == "\\":
                    finish += 2
                elif text.startswith(delimiter, finish):
                    finish += len(delimiter)
                    if len(delimiter) == 3:
                        # Four/five closing quotes include literal quote(s).
                        while finish < len(text) and text[finish] == char:
                            finish += 1
                    break
                else:
                    finish += 1
            finish = min(finish, len(text))
            if value:
                hide(index, finish)
            newline = text.rfind("\n", index, finish)
            if newline >= 0:
                line_start = newline + 1
            index = finish
            continue
        elif toml and char == "=":
            value = True
        elif toml and value:
            if char in "[{":
                depth += 1
            elif char in "]}":
                depth -= 1
        index += 1
    return "".join(masked)


def _outside(data: bytes, hook: Hook) -> tuple[str, list[tuple[int, int]]]:
    text = _matching_text(data.decode("utf-8", "surrogateescape"), hook)
    suffix = f" {hook.comment_end}" if hook.comment_end else ""
    begin = f"{hook.comment} >>> hue >>>{suffix}"
    end = f"{hook.comment} <<< hue <<<{suffix}"
    spans = []
    start = None
    offset = 0
    for line in text.splitlines(keepends=True):
        content = line.rstrip("\r\n")
        if content == begin:
            if start is not None or spans:
                raise HookConflict("ambiguous or incomplete hue markers")
            start = offset
        elif content == end:
            if start is None:
                raise HookConflict("ambiguous or incomplete hue markers")
            spans.append((start, offset + len(line)))
            start = None
        offset += len(line)
    if start is not None:
        raise HookConflict("ambiguous or incomplete hue markers")
    if not spans:
        return text, spans
    start, finish = spans[0]
    return text[:start] + text[finish:], spans


def plan_insertion(data: bytes, hook: Hook, line_for: Callable[[str], str]) -> Insertion:
    """Choose the first matching placement rule, then fall back to position/line.

    Regexes use MULTILINE against user text outside hue markers, string values
    and comments. Conflicts raise before formatting; warnings are returned for
    the apply result to display. line_for formats the selected raw manifest line.
    """
    text, spans = _outside(data, hook)
    for pattern in hook.refuse_if:
        if re.search(pattern, text, re.MULTILINE):
            raise HookConflict(f"hook conflict: target matches refuse_if pattern {pattern!r}")
    warnings = [rule.message for rule in hook.warn_if
                if re.search(rule.pattern, text, re.MULTILINE)]
    selected = hook.line
    offset = None
    for rule in hook.place:
        match = re.search(rule.after, text, re.MULTILINE)
        if match is None:
            continue
        selected = rule.line
        # A regex ending at LF already ends at the next line boundary.
        if match.end() and text[match.end() - 1] == "\n":
            offset = match.end()
        else:
            newline = text.find("\n", match.end())
            offset = len(text) if newline < 0 else newline + 1
        break
    if offset is None:
        if hook.position == "start":
            offset = 0
        elif hook.position == "before_section":
            section = re.search(r"^[ \t]*\[", text, re.MULTILINE)
            offset = section.start() if section else len(text)
        else:
            offset = len(text)
    # Map the visible character boundary back to the original byte boundary.
    original_offset = offset
    for start, finish in spans:
        if original_offset > start:
            original_offset += finish - start
    original_text = data.decode("utf-8", "surrogateescape")
    byte_offset = len(original_text[:original_offset].encode("utf-8", "surrogateescape"))
    return Insertion(byte_offset, line_for(selected), warnings)


def check_requirement(hook: Hook, runner: Callable[[str, float], tuple[int, str]]) -> str | None:
    """Raise for a known unsupported version; return a warning if unknown.

    The injected runner receives (command, 5.0 seconds). No requirement means
    no invocation. A nonzero exit, missing binary, timeout or unparseable output
    is inconclusive and permits apply with a visible warning.
    """
    requirement = hook.requires
    if requirement is None:
        return None
    warning = (f"could not verify hook requirement with {requirement.command!r}; "
               f"{requirement.message}")
    try:
        code, output = runner(requirement.command, 5.0)
    except (OSError, subprocess.TimeoutExpired):
        return warning
    if code != 0:
        return warning
    match = re.search(r"(?<![\w.])v?([0-9]+(?:\.[0-9]+)+)(?![\d.])", output)
    if match is None:
        return warning
    actual = tuple(int(part) for part in match.group(1).split("."))
    minimum = tuple(int(part) for part in requirement.min_version.split("."))
    width = max(len(actual), len(minimum))
    if actual + (0,) * (width - len(actual)) < minimum + (0,) * (width - len(minimum)):
        raise HookConflict(requirement.message)
    return None
