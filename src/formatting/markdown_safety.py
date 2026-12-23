import re
import urllib.parse

_CODE_SPAN_RE = re.compile(r"(`[^`\n]+`)")
_LINK_RE = re.compile(r"\[([^\[\]\n]+)\]\((https?://[^\s\)\]]+)\)")
_MARKDOWN_V2_ESCAPE_RE = re.compile(r"([_*\[\]()~`>#+\-=|{}.!\\])")
_MARKDOWN_V1_ESCAPE_RE = re.compile(r"([_*`\[])")


def _normalize_url(url: str) -> str:
    stripped = url.strip()
    if not stripped:
        return ""
    parsed = urllib.parse.urlsplit(stripped)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return ""
    return urllib.parse.urlunsplit(parsed)


def _strip_code_spans_preserving_text(text: str) -> str:
    return _CODE_SPAN_RE.sub(lambda m: m.group(1)[1:-1], text)


def _escape_markdown_v1_segment(text: str) -> str:
    """Escape characters that cause Telegram legacy Markdown parse errors."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            out.append(ch)
            out.append(text[i + 1])
            i += 2
            continue
        if ch == "`":
            # Backticks inside a legacy Markdown tip/callout render literally in Telegram
            # clients when paired with *italic* spans; unwrap to plain text.
            end = text.find("`", i + 1)
            if end != -1:
                out.append(text[i + 1 : end])
                i = end + 1
                continue
        if ch in {"_", "[", "]"}:
            out.append("\\" + ch)
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def sanitize_telegram_markdown(text: str, parse_mode: str = "MarkdownV2") -> str:
    """Sanitize outbound text for Telegram MarkdownV2 or legacy Markdown."""
    if not text:
        return ""

    if parse_mode == "Markdown":
        # Preserve explicit code blocks, unwrap inline backticks inside formatted lines
        # so Telegram clients don't display literal backticks around /commands.
        parts = text.split("```")
        out_parts: list[str] = []
        for idx, part in enumerate(parts):
            if idx % 2 == 1:
                out_parts.append("```" + part + "```")
            else:
                out_parts.append(_escape_markdown_v1_segment(part))
        return "".join(out_parts)

    placeholders: dict[str, str] = {}
    counter = 0

    def _stash(value: str) -> str:
        nonlocal counter
        token = f"XCODETOKEN{counter}X"
        counter += 1
        placeholders[token] = value
        return token

    # Protect fenced code blocks first.
    protected = re.sub(
        r"```[a-zA-Z0-9_-]*\n[\s\S]*?```",
        lambda m: _stash(m.group(0)),
        text,
    )
    # Protect inline code spans.
    protected = _CODE_SPAN_RE.sub(lambda m: _stash(m.group(0)), protected)

    # Protect valid Markdown links [label](https://...).
    link_tokens: dict[str, tuple[str, str]] = {}

    def _stash_link(m: re.Match[str]) -> str:
        nonlocal counter
        label = m.group(1)
        safe_url = _normalize_url(m.group(2))
        if not safe_url:
            return _MARKDOWN_V2_ESCAPE_RE.sub(r"\\\1", m.group(0))
        token = f"XLINKTOKEN{counter}X"
        counter += 1
        stripped_label = _strip_code_spans_preserving_text(label)
        escaped_label = _MARKDOWN_V2_ESCAPE_RE.sub(r"\\\1", stripped_label)
        link_tokens[token] = (escaped_label, safe_url)
        return token

    protected = _LINK_RE.sub(_stash_link, protected)

    # Escape remaining MarkdownV2 reserved characters.
    escaped = _MARKDOWN_V2_ESCAPE_RE.sub(r"\\\1", protected)

    for token, (label, safe_url) in link_tokens.items():
        escaped = escaped.replace(token, f"[{label}]({safe_url})")
    for token, raw_code in placeholders.items():
        escaped = escaped.replace(token, raw_code)

    return escaped
