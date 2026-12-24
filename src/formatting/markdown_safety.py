"""Markdown safety utilities and URL sanitization for Telegram formatting."""

import re
from urllib.parse import urlparse

URL_REGEX = re.compile(
    r"(?:\[)?(https?://[^\s)\]]+)(?:\]\()?|(?:\bhttps?://[^\s)\]]+)", re.IGNORECASE
)
_INLINE_BOLD_RE = re.compile(r"(?<!\*)\*([^\s*\n](?:[^*\n]*[^\s*\n])?)\*(?!\*)")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")


def extract_and_clean_urls(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Extract raw or malformed URLs from text and return cleaned prose and named links."""
    links: list[tuple[str, str]] = []

    def _replace(match: re.Match) -> str:
        url = match.group(1) or match.group(0)
        url = url.rstrip(")].,;\"'")
        parsed = urlparse(url)
        netloc = parsed.netloc.lower()

        if "drive.google.com" in netloc:
            label = "Google Drive Folder"
        elif "forms.gle" in netloc or ("docs.google.com" in netloc and "forms" in parsed.path):
            label = "Google Form"
        elif "codetantra" in netloc:
            label = "CodeTantra Portal"
        elif "github.com" in netloc:
            label = "GitHub Repository"
        else:
            label = "Submission Link"

        links.append((label, url))
        return f"🔗 [{label}]({url})"

    cleaned_text = URL_REGEX.sub(_replace, text)

    # Clean up broken brackets or trailing syntax debris
    cleaned_text = re.sub(r"\[\s*🔗", "🔗", cleaned_text)
    cleaned_text = re.sub(r"\(\s*🔗", "🔗", cleaned_text)
    cleaned_text = re.sub(r"\s{2,}", " ", cleaned_text).strip()

    return cleaned_text, links


def escape_markdown_underscores(text: str) -> str:
    """Escape unescaped underscores outside code spans and link targets.

    Prevents Telegram 400 Bad Request entity parse failures while preserving
    code spans (`code_var`), multi-line code blocks, and markdown link URLs ([label](url)).
    """
    if not text or "_" not in text:
        return text

    # Split by inline code spans and code blocks: ```...``` or `...`
    # Capturing group preserves delimiters at odd indexes
    code_parts = re.split(r"(```[\s\S]*?```|`[^`\n]*`)", text)
    for i in range(len(code_parts)):
        # Even indexes are outside of code spans
        if i % 2 == 0:
            part = code_parts[i]
            # Split by markdown links: [label](url)
            link_parts = re.split(r"(\[[^\]]*\]\([^\)]*\))", part)
            for j in range(len(link_parts)):
                if j % 2 == 1:
                    # Link: [label](url) -> escape underscores in label only
                    m = re.match(r"^(\[[^\]]*\])(\([^\)]*\))$", link_parts[j])
                    if m:
                        label = re.sub(r"(?<!\\)_", r"\_", m.group(1))
                        link_parts[j] = label + m.group(2)
                else:
                    # Plain text: escape unescaped underscores
                    link_parts[j] = re.sub(r"(?<!\\)_", r"\_", link_parts[j])
            code_parts[i] = "".join(link_parts)
    return "".join(code_parts)


def _unwrap_code_in_bold(text: str) -> str:
    """Unwrap inline backticks nested inside legacy Markdown *bold* spans."""
    if "*" not in text or "`" not in text:
        return text
    parts = re.split(r"(```[\s\S]*?```)", text)
    for i in range(0, len(parts), 2):
        parts[i] = _INLINE_BOLD_RE.sub(
            lambda m: "*" + _INLINE_CODE_RE.sub(r"\1", m.group(1)) + "*",
            parts[i],
        )
    return "".join(parts)


def sanitize_markdown(text: str) -> str:
    """Balance asterisks, backticks, and fix malformed markdown syntax to prevent Telegram 400."""
    if not text:
        return ""

    # Fix unclosed markdown links: e.g. "[https://... (" -> clean url
    text = re.sub(r"\[(https?://[^\s\]]+)\]\(?", r"\1", text)

    # Unwrap inline code spans nested inside legacy Markdown *bold* spans
    text = _unwrap_code_in_bold(text)

    # Fix unbalanced single backticks
    backtick_count = text.count("`")
    if backtick_count % 2 != 0:
        text += "`"

    # Fix unbalanced asterisks (double or single)
    # Check bold asterisks first
    bold_tokens = text.count("**")
    if bold_tokens % 2 != 0:
        text += "**"

    # Escape unescaped underscores outside code spans
    text = escape_markdown_underscores(text)

    return text
