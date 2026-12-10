import re
from dataclasses import dataclass
from functools import lru_cache

import tiktoken

_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")


@lru_cache(maxsize=1)
def _get_encoding() -> tiktoken.Encoding:
    return tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str) -> int:
    """Count BPE tokens using tiktoken cl100k_base."""
    if not text:
        return 0
    return len(_get_encoding().encode(text))


@dataclass(frozen=True)
class _MarkdownSection:
    headings: tuple[str, ...]
    body: str


@dataclass(frozen=True)
class _Block:
    text: str
    is_code: bool
    fence_lang: str = ""


def _split_by_headings(markdown: str) -> list[_MarkdownSection]:
    """Split Markdown by #, ##, and ### headings while ignoring code fences."""
    lines = markdown.splitlines()
    sections: list[_MarkdownSection] = []
    heading_stack: dict[int, str] = {}
    current_headings: tuple[str, ...] = ()
    buffer: list[str] = []
    active_fence_char: str | None = None
    active_fence_len = 0

    def _flush() -> None:
        body = "\n".join(buffer).strip()
        if body:
            sections.append(_MarkdownSection(headings=current_headings, body=body))
        buffer.clear()

    for line in lines:
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            marker_char = marker[0]
            marker_len = len(marker)
            if active_fence_char is None:
                active_fence_char = marker_char
                active_fence_len = marker_len
            elif marker_char == active_fence_char and marker_len >= active_fence_len:
                active_fence_char = None
                active_fence_len = 0
            buffer.append(line)
            continue

        if active_fence_char is None:
            heading_match = _HEADING_RE.match(line)
            if heading_match:
                _flush()
                level = len(heading_match.group(1))
                title = heading_match.group(2).strip()
                heading_stack[level] = f"{'#' * level} {title}"
                for deeper in [k for k in heading_stack if k > level]:
                    del heading_stack[deeper]
                current_headings = tuple(
                    heading_stack[lvl] for lvl in sorted(heading_stack)
                )
                continue

        buffer.append(line)

    _flush()
    return sections


def _parse_blocks(body: str) -> list[_Block]:
    """Split a Markdown section body into atomic prose and fenced-code blocks."""
    lines = body.splitlines()
    blocks: list[_Block] = []
    prose_lines: list[str] = []
    code_lines: list[str] = []
    active_fence_char: str | None = None
    active_fence_len = 0
    active_fence_lang = ""

    def _flush_prose() -> None:
        text = "\n".join(prose_lines).strip()
        prose_lines.clear()
        if not text:
            return
        for para in re.split(r"\n{2,}", text):
            cleaned = para.strip()
            if cleaned:
                blocks.append(_Block(text=cleaned, is_code=False))

    for line in lines:
        fence_match = _FENCE_RE.match(line)
        if active_fence_char is None:
            if fence_match:
                _flush_prose()
                marker = fence_match.group(1)
                active_fence_char = marker[0]
                active_fence_len = len(marker)
                active_fence_lang = fence_match.group(2).strip()
                code_lines = [line]
            else:
                prose_lines.append(line)
        else:
            code_lines.append(line)
            if (
                fence_match
                and fence_match.group(1)[0] == active_fence_char
                and len(fence_match.group(1)) >= active_fence_len
                and not fence_match.group(2).strip()
            ):
                blocks.append(
                    _Block(
                        text="\n".join(code_lines),
                        is_code=True,
                        fence_lang=active_fence_lang,
                    )
                )
                code_lines = []
                active_fence_char = None
                active_fence_len = 0
                active_fence_lang = ""

    if code_lines:
        blocks.append(
            _Block(
                text="\n".join(code_lines),
                is_code=True,
                fence_lang=active_fence_lang,
            )
        )
    _flush_prose()
    return blocks


def _split_oversized_prose(text: str, max_tokens: int, overlap_tokens: int) -> list[str]:
    """Split a single prose block that exceeds max_tokens by token boundaries."""
    enc = _get_encoding()
    tokens = enc.encode(text)
    if len(tokens) <= max_tokens:
        return [text]

    step = max(1, max_tokens - overlap_tokens)
    parts: list[str] = []
    for start in range(0, len(tokens), step):
        window = tokens[start : start + max_tokens]
        decoded = enc.decode(window).strip()
        if decoded:
            parts.append(decoded)
        if start + max_tokens >= len(tokens):
            break
    return parts


def _split_oversized_code(block: _Block, max_tokens: int) -> list[str]:
    """Split an oversized fenced code block by lines, re-wrapping fences cleanly."""
    lines = block.text.splitlines()
    if len(lines) <= 2:
        return [block.text]

    open_fence = f"```{block.fence_lang}".rstrip()
    close_fence = "```"
    inner_lines = lines[1:-1] if lines[-1].strip().startswith(("```", "~~~")) else lines[1:]

    chunks: list[str] = []
    current: list[str] = []
    for line in inner_lines:
        candidate_lines = [open_fence, *current, line, close_fence]
        if current and count_tokens("\n".join(candidate_lines)) > max_tokens:
            chunks.append("\n".join([open_fence, *current, close_fence]))
            current = [line]
        else:
            current.append(line)

    if current:
        chunks.append("\n".join([open_fence, *current, close_fence]))
    return chunks


def _tail_overlap(text: str, overlap_tokens: int) -> str:
    """Return up to the last overlap_tokens from prose text."""
    if overlap_tokens <= 0 or not text:
        return ""
    enc = _get_encoding()
    tokens = enc.encode(text)
    if len(tokens) <= overlap_tokens:
        return text
    return enc.decode(tokens[-overlap_tokens:]).strip()


def _format_chunk(heading_prefix: str, body: str) -> str:
    return f"{heading_prefix}\n\n{body}" if heading_prefix else body


def _chunk_section(
    section: _MarkdownSection,
    *,
    target_tokens: int,
    max_tokens: int,
    overlap_tokens: int,
) -> list[str]:
    """Chunk a single Markdown section into token-bounded chunks."""
    heading_prefix = "\n".join(section.headings)
    # Include separator + small BPE boundary margin so formatted chunks stay <= max_tokens.
    prefix_tokens = count_tokens(f"{heading_prefix}\n\n") + 2 if heading_prefix else 0
    effective_max = max(64, max_tokens - prefix_tokens)

    blocks = _parse_blocks(section.body)
    section_chunks: list[str] = []
    current_blocks: list[_Block] = []

    def _flush_current() -> None:
        if not current_blocks:
            return
        joined = "\n\n".join(b.text for b in current_blocks)
        section_chunks.append(_format_chunk(heading_prefix, joined))
        current_blocks.clear()

    for block in blocks:
        if count_tokens(_format_chunk(heading_prefix, block.text)) > max_tokens:
            _flush_current()
            if block.is_code:
                parts = _split_oversized_code(block, effective_max)
            else:
                parts = _split_oversized_prose(
                    block.text,
                    effective_max,
                    min(overlap_tokens, effective_max // 2),
                )
            section_chunks.extend(_format_chunk(heading_prefix, part) for part in parts)
            continue

        if not current_blocks:
            current_blocks.append(block)
            continue

        current_text = "\n\n".join(b.text for b in current_blocks)
        candidate_text = f"{current_text}\n\n{block.text}"
        current_total = count_tokens(_format_chunk(heading_prefix, current_text))
        candidate_total = count_tokens(_format_chunk(heading_prefix, candidate_text))
        soft_limit = target_tokens if current_total >= target_tokens else max_tokens

        if candidate_total <= soft_limit and candidate_total <= max_tokens:
            current_blocks.append(block)
            continue

        last_prose = next((b.text for b in reversed(current_blocks) if not b.is_code), "")
        _flush_current()

        if not block.is_code and last_prose and overlap_tokens > 0:
            tail = _tail_overlap(last_prose, overlap_tokens)
            if tail and count_tokens(_format_chunk(heading_prefix, f"{tail}\n\n{block.text}")) <= max_tokens:
                current_blocks.append(_Block(text=tail, is_code=False))
        current_blocks.append(block)

    _flush_current()
    return section_chunks


def chunk_markdown(
    markdown: str,
    *,
    target_tokens: int = 500,
    max_tokens: int = 600,
    overlap_tokens: int = 60,
) -> list[str]:
    """Split lesson Markdown by headings first, then into token-bounded chunks.

    Fenced code blocks are kept intact whenever they fit within max_tokens.
    """
    if target_tokens < 1 or max_tokens < target_tokens:
        raise ValueError("Require 1 <= target_tokens <= max_tokens")
    if overlap_tokens < 0 or overlap_tokens >= target_tokens:
        raise ValueError("Require 0 <= overlap_tokens < target_tokens")

    normalized = re.sub(r"\r\n?", "\n", markdown).strip()
    if not normalized:
        return []

    chunks: list[str] = []
    for section in _split_by_headings(normalized):
        chunks.extend(
            _chunk_section(
                section,
                target_tokens=target_tokens,
                max_tokens=max_tokens,
                overlap_tokens=overlap_tokens,
            )
        )
    return chunks
