"""Beautiful Telegram rendering: safe Markdown -> HTML, blocks, emoji headers."""
import html
import logging
import re

from formatter import close_code_blocks

try:
    from telegram.constants import ParseMode
    from telegram.error import BadRequest
except ImportError:  # pragma: no cover - tests without telegram
    class ParseMode:
        HTML = "HTML"

    class BadRequest(Exception):
        pass

logger = logging.getLogger("MATIN.UI")

HEADER = "🎨 <b>MATIN</b> · <i>ответ</i>\n━━━━━━━━━━━━━━━━"
HEADER_NEXT = "🎨 <b>MATIN</b> · <i>продолжение</i>\n━━━━━━━━━━━━━━━━"

SAFE_LIMIT = 4000  # Telegram hard limit is 4096: leave room for markup overhead

_FENCE = re.compile(r"```([A-Za-z0-9_+.-]*)\n?(.*?)```", re.DOTALL)
_INLINE = re.compile(r"`([^`\n]+)`")
_BOLD = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
_LINK = re.compile(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)")
_HEADING = re.compile(r"^#{1,6}\s+(.+)$", re.MULTILINE)
_STRIKE = re.compile(r"~~(.+?)~~", re.DOTALL)


def _inline(text: str) -> str:
    text = _INLINE.sub(lambda m: f"<code>{m.group(1)}</code>", text)
    text = _BOLD.sub(r"<b>\1</b>", text)
    text = _STRIKE.sub(r"<s>\1</s>", text)
    text = _LINK.sub(r'<a href="\2">\1</a>', text)
    text = _HEADING.sub(lambda m: f"<b>{m.group(1)}</b>", text)
    return text


def markdown_to_html(text: str) -> str:
    """Convert a small, safe Markdown subset to Telegram HTML."""
    text = text or ""
    out = []
    pos = 0
    for match in _FENCE.finditer(text):
        out.append(_inline(html.escape(text[pos:match.start()], quote=False)))
        code = html.escape(match.group(2).strip("\n"), quote=False)
        out.append(f"<pre>{code}</pre>")
        pos = match.end()
    out.append(_inline(html.escape(text[pos:], quote=False)))
    return "".join(out)


def render(text: str, first: bool = True, block: bool = True) -> str:
    body = markdown_to_html(close_code_blocks(text))
    if not block:
        return body
    header = HEADER if first else HEADER_NEXT
    if len(body) > 3400:
        return f"{header}\n{body}"
    return f"{header}\n<blockquote>{body}</blockquote>"


def _fits(text: str, limit: int) -> bool:
    return len(render(text, first=True)) <= limit


def _hard_split(chunk: str, limit: int) -> list[str]:
    """Cut a single oversized line so every piece still renders within limit."""
    out = []
    while not _fits(chunk, limit) and len(chunk) > 1:
        lo, hi, best = 1, len(chunk), 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if _fits(chunk[:mid], limit):
                best = mid
                lo = mid + 1
            else:
                hi = mid - 1
        out.append(chunk[:best])
        chunk = chunk[best:]
    out.append(chunk)
    return out


def split_for_telegram(text: str, limit: int = SAFE_LIMIT) -> list[str]:
    """Close an unclosed ``` fence, then split the source so every rendered
    piece fits Telegram's 4096-symbol message limit."""
    text = close_code_blocks(text or "")
    if _fits(text, limit):
        return [text]

    chunks: list[str] = []
    current: list[str] = []
    for line in text.split("\n"):
        if current and not _fits("\n".join(current + [line]), limit):
            chunks.append("\n".join(current))
            current = [line]
        else:
            current.append(line)
    if current:
        chunks.append("\n".join(current))

    out: list[str] = []
    for chunk in chunks:
        pieces = _hard_split(chunk, limit) if not _fits(chunk, limit) else [chunk]
        # every piece must leave its own fences balanced: Telegram would
        # otherwise swallow the rest of the piece into one giant <pre>
        out.extend(close_code_blocks(piece) for piece in pieces)
    return out or [text]


def plain(text: str) -> str:
    text = _FENCE.sub(lambda m: m.group(2).strip("\n"), text or "")
    text = _INLINE.sub(r"\1", text)
    text = _BOLD.sub(r"\1", text)
    text = _STRIKE.sub(r"\1", text)
    text = _LINK.sub(r"\1 (\2)", text)
    text = _HEADING.sub(r"\1", text)
    return text


def _is_not_modified(error: Exception) -> bool:
    return "not modified" in str(error).lower()


async def _send_one(method, html_text: str, plain_text: str, **kwargs) -> bool:
    """Send one already-sized chunk: HTML first, plain text as the fallback."""
    kwargs.pop("parse_mode", None)
    try:
        await method(html_text, parse_mode=ParseMode.HTML, **kwargs)
        return True
    except BadRequest as e:
        if _is_not_modified(e):
            return True
        logger.warning(f"[UI] HTML отклонён Telegram: {e}")
    except Exception as e:
        logger.warning(f"[UI] HTML-отправка не удалась: {e}")
    try:
        await method(plain_text, **kwargs)
        return True
    except BadRequest as e:
        if _is_not_modified(e):
            return True
        logger.error(f"[UI] plain-отправка отклонена: {e}")
    except Exception as e:
        logger.error(f"[UI] plain-отправка не удалась: {e}")
    return False


async def _send(method, text: str, first: bool, **kwargs) -> bool:
    sent = False
    for i, chunk in enumerate(split_for_telegram(text)):
        ok = await _send_one(
            method,
            render(chunk, first=first and i == 0),
            plain(chunk),
            **kwargs,
        )
        sent = ok or sent
    return sent


async def reply(update, text: str, **kwargs) -> bool:
    first = kwargs.pop("first", True)
    if update is None or getattr(update, "message", None) is None:
        return False
    return await _send(update.message.reply_text, text, first, **kwargs)


async def send(update, text: str, brand: bool = True, **kwargs):
    """Send and return the Message (for later edit_text), with HTML fallback.

    Long answers are split: this call returns the head message, the tail is
    sent as follow-ups in the same chat.
    """
    if update is None or getattr(update, "message", None) is None:
        return None
    kwargs.pop("parse_mode", None)
    chunks = split_for_telegram(text)
    head = chunks[0]
    message = None
    try:
        message = await update.message.reply_text(
            render(head, block=brand), parse_mode=ParseMode.HTML, **kwargs
        )
    except Exception as e:
        logger.warning(f"[UI] send HTML не удался: {e}")
        try:
            message = await update.message.reply_text(plain(head), **kwargs)
        except Exception as e:
            logger.error(f"[UI] send plain не удался: {e}")

    for extra in chunks[1:]:
        await _send_one(
            update.message.reply_text,
            render(extra, first=False, block=brand),
            plain(extra),
            **kwargs,
        )
    return message


async def edit(message, text: str, first: bool = True, **kwargs) -> bool:
    if message is None or not hasattr(message, "edit_text"):
        return False
    chunks = split_for_telegram(text)
    head = chunks[0]
    ok = await _send_one(
        message.edit_text, render(head, first=first), plain(head), **kwargs
    )
    reply = getattr(message, "reply_text", None)
    for extra in chunks[1:]:
        if reply is None:
            break
        await _send_one(
            reply, render(extra, first=False), plain(extra), **kwargs
        )
    return ok
