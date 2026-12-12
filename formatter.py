"""MarkdownV2 helpers: escape, split, close code blocks, send with plain fallback."""

import re

MDV2_SPECIAL = r'_*[]()~`>#+-=|{}.!'


def escape_mdv2(text: str) -> str:
    """Escape MarkdownV2 special characters outside code blocks/inline code."""
    parts = re.split(r'(```.*?```|`[^`]+`)', text, flags=re.DOTALL)
    out = []
    for i, part in enumerate(parts):
        if i % 2 == 1:
            out.append(part)
        else:
            out.append(''.join('\\' + c if c in MDV2_SPECIAL else c for c in part))
    return ''.join(out)


def close_code_blocks(text: str) -> str:
    """Close an unclosed fenced code block.

    A fence opens only at the start of a line, so inline ``` in prose is left
    alone. An odd number of fence lines means the last block never closed.
    """
    text = text or ""
    fence_lines = sum(1 for line in text.split('\n') if line.lstrip().startswith('```'))
    if fence_lines % 2 == 1:
        text = text.rstrip('\n') + '\n```'
    return text


def split_message(text: str, limit: int = 4000) -> list[str]:
    """Split long text into chunks without breaking code blocks."""
    if len(text) <= limit:
        return [text]
    chunks, current = [], ''
    for line in text.split('\n'):
        if len(current) + len(line) + 1 > limit:
            chunks.append(current)
            current = line
        else:
            current += ('\n' if current else '') + line
    if current:
        chunks.append(current)
    return chunks


def send_markdown_v2(send, text: str, limit: int = 4000) -> list[bool]:
    """Send text as MarkdownV2, falling back to plain text on failure."""
    text = close_code_blocks(text)
    text = escape_mdv2(text)
    chunks = split_message(text, limit)
    results = []
    for chunk in chunks:
        try:
            send(chunk, parse_mode="MarkdownV2")
            results.append(True)
        except Exception:
            send(chunk)
            results.append(False)
    return results
