"""Beautiful Telegram rendering: safe Markdown -> HTML, blocks, emoji headers."""
import html
import logging
import re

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
    body = markdown_to_html(text)
    if not block:
        return body
    header = HEADER if first else HEADER_NEXT
    if len(body) > 3400:
        return f"{header}\n{body}"
    return f"{header}\n<blockquote>{body}</blockquote>"


def plain(text: str) -> str:
    text = _FENCE.sub(lambda m: m.group(2).strip("\n"), text or "")
    text = _INLINE.sub(r"\1", text)
    text = _BOLD.sub(r"\1", text)
    text = _STRIKE.sub(r"\1", text)
    text = _LINK.sub(r"\1 (\2)", text)
    text = _HEADING.sub(r"\1", text)
    return text


async def _send(method, text: str, first: bool, **kwargs) -> bool:
    kwargs.pop("parse_mode", None)
    try:
        await method(render(text, first=first), parse_mode=ParseMode.HTML, **kwargs)
        return True
    except BadRequest as e:
        if "Message is not modified" in str(e):
            return True
        logger.warning(f"[UI] HTML отклонён Telegram: {e}")
    except Exception as e:
        logger.warning(f"[UI] HTML-отправка не удалась: {e}")
    try:
        await method(plain(text), **kwargs)
        return True
    except BadRequest as e:
        if "Message is not modified" in str(e):
            return True
        logger.error(f"[UI] plain-отправка отклонена: {e}")
    except Exception as e:
        logger.error(f"[UI] plain-отправка не удалась: {e}")
    return False


async def reply(update, text: str, **kwargs) -> bool:
    first = kwargs.pop("first", True)
    if update is None or getattr(update, "message", None) is None:
        return False
    return await _send(update.message.reply_text, text, first, **kwargs)


async def send(update, text: str, brand: bool = True, **kwargs):
    """Send and return the Message (for later edit_text), with HTML fallback."""
    if update is None or getattr(update, "message", None) is None:
        return None
    kwargs.pop("parse_mode", None)
    try:
        return await update.message.reply_text(
            render(text, block=brand), parse_mode=ParseMode.HTML, **kwargs
        )
    except Exception as e:
        logger.warning(f"[UI] send HTML не удался: {e}")
    try:
        return await update.message.reply_text(plain(text), **kwargs)
    except Exception as e:
        logger.error(f"[UI] send plain не удался: {e}")
        return None


async def edit(message, text: str, first: bool = True, **kwargs) -> bool:
    if message is None or not hasattr(message, "edit_text"):
        return False
    return await _send(message.edit_text, text, first, **kwargs)
