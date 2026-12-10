"""Deterministic HTML extraction for the spider.

No model is involved here: the same bytes always produce the same title,
text, metadata, tables, timestamp and hash. Keeping this pure makes findings
checkable.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Dict, Iterable, List, Optional, Sequence
from urllib.parse import urljoin

from marketpulse.spider.policies import looks_like_paywall, normalize_url, prompt_injection_flags

SKIP_TAGS = {"script", "style", "noscript", "svg", "template", "canvas"}
BOILERPLATE_TAGS = {"nav", "header", "footer", "aside", "form"}
BLOCK_TAGS = {
    "p", "div", "section", "article", "li", "br", "tr", "h1", "h2", "h3", "h4",
    "h5", "h6", "table", "blockquote", "pre", "header", "footer", "main", "nav",
}
MAX_TEXT = 400_000
MAX_TABLES = 10
MAX_TABLE_ROWS = 200
MAX_LINKS = 200

_WHITESPACE = re.compile(r"[ \t\r\f\v]+")
_TABLE_NOISE = re.compile(r"(?:^|[-_\s])(layout|nav|menu|cookie|footer|header|banner|advert|promo)(?:$|[-_\s])", re.I)
_NUMERIC_CELL = re.compile(r"\d")
_BLANK_LINES = re.compile(r"\n{2,}")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])")
NOISE_MARKERS = re.compile(
    r"(view full report|more from|read more|related articles?|advertisement|sign up|subscribe|all rights reserved|"
    r"share this article|summary show|skip to main|cookie policy|enable javascript|follow us on)",
    re.IGNORECASE,
)
PROMOTIONAL_MARKERS = re.compile(
    r"(\btrade\s+\d+\+?\s+cryptos?\b|\b1%\s+flat fee\b|\bno hidden (?:charges|fees)\b|"
    r"\bopen (?:an|your) account\b|\bstart trading\b|\bdownload the app\b|\bget the app\b|"
    r"\bsponsored\b|\bterms(?: and conditions)? apply\b|\bjoin\b.{0,60}\breaders\b|"
    r"\bdata-driven insights\b)",
    re.IGNORECASE,
)


@dataclass
class ExtractedPage:
    url: str
    final_url: str
    title: str
    description: str
    text: str
    published_at: Optional[str] = None
    tables: List[Dict[str, Any]] = field(default_factory=list)
    links: List[Dict[str, str]] = field(default_factory=list)
    content_hash: str = ""
    injection_flags: List[str] = field(default_factory=list)
    paywall_marker: Optional[str] = None


def _table_headers(cells: Sequence[str]) -> List[str]:
    headers: List[str] = []
    seen: Dict[str, int] = {}
    for index, raw in enumerate(cells):
        name = _WHITESPACE.sub(" ", raw or "").strip().strip(":")
        if not name:
            name = "Column {}".format(index + 1)
        key = name.casefold()
        seen[key] = seen.get(key, 0) + 1
        if seen[key] > 1:
            name = "{} ({})".format(name, seen[key])
        headers.append(name[:200])
    return headers


def _fit_cells(cells: Sequence[str], width: int) -> List[str]:
    fitted = list(cells[:width])
    fitted.extend([""] * (width - len(fitted)))
    return fitted


def _is_financial_table(headers: Sequence[str], rows: Sequence[Dict[str, str]]) -> bool:
    """Keep tables that carry figures; navigation/layout tables have none."""
    if len(headers) < 2 or not rows:
        return False
    numeric_columns = set()
    numeric_cells = 0
    for row in rows:
        for header, value in row.items():
            if _NUMERIC_CELL.search(value or ""):
                numeric_cells += 1
                numeric_columns.add(header)
    return numeric_cells >= 2 and (len(numeric_columns) >= 2 or len(rows) >= 2)


class _Parser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title_parts: List[str] = []
        self.text_parts: List[str] = []
        self.article_parts: List[str] = []
        self.main_parts: List[str] = []
        self._article_depth = 0
        self._main_depth = 0
        self._boilerplate_depth = 0
        self.meta: Dict[str, str] = {}
        self.structured: List[Dict[str, Any]] = []
        self.tables: List[Dict[str, Any]] = []
        self.time_value: Optional[str] = None
        self._skip_depth = 0
        self._hidden_depth = 0
        self._in_title = False
        self._in_jsonld = False
        self._jsonld_buffer: List[str] = []
        self._table: Optional[Dict[str, Any]] = None
        self._nested_table_depth = 0
        self._table_bad = False
        self._table_row: List[str] = []
        self._table_row_has_header = False
        self._table_cell: Optional[List[str]] = None
        self._table_cell_is_header = False
        self._in_caption = False
        self._in_tfoot = False
        self.links: List[Dict[str, str]] = []
        self._anchor_href: Optional[str] = None
        self._anchor_text: List[str] = []
        self._anchor_label = ""

    def _add_separator(self, value: str) -> None:
        self.text_parts.append(value)
        if self._article_depth:
            self.article_parts.append(value)
        if self._main_depth:
            self.main_parts.append(value)

    def _start_table(self, attributes: Dict[str, str]) -> None:
        if self._table is not None:
            self._nested_table_depth += 1
            return
        identity = "{} {}".format(attributes.get("class", ""), attributes.get("id", ""))
        self._table_bad = (
            attributes.get("role", "").lower() == "presentation"
            or bool(_TABLE_NOISE.search(identity))
        )
        self._table = {"caption": [], "headers": [], "rows": [], "pending": [], "footnotes": []}
        self._table_row = []
        self._table_row_has_header = False
        self._table_cell = None
        self._in_caption = False
        self._in_tfoot = False

    def _start_cell(self, is_header: bool) -> None:
        if self._table is None or self._nested_table_depth:
            return
        if self._table_cell is not None:
            self._finish_cell()
        self._table_cell = []
        self._table_cell_is_header = is_header
        self._table_row_has_header = self._table_row_has_header or is_header
        self._add_separator(" ")

    def _finish_cell(self) -> None:
        if self._table is None or self._table_cell is None:
            return
        cell = _WHITESPACE.sub(" ", " ".join(self._table_cell)).strip()
        self._table_row.append(cell)
        self._table_cell = None
        self._add_separator(" ")

    def _finish_row(self) -> None:
        if self._table is None or self._nested_table_depth:
            return
        self._finish_cell()
        cells = self._table_row or []
        self._table_row = []
        has_header = self._table_row_has_header
        self._table_row_has_header = False
        if not cells:
            return
        if self._in_tfoot:
            footnote = _WHITESPACE.sub(" ", " ".join(cells)).strip()
            if footnote:
                self._table["footnotes"].append(footnote)
            return
        if self._table_bad:
            return
        if has_header:
            if not self._table["headers"]:
                headers = _table_headers(cells)
                self._table["headers"] = headers
                for pending in self._table["pending"]:
                    self._table["rows"].append(_fit_cells(pending, len(headers)))
                self._table["pending"] = []
            return
        if not self._table["headers"]:
            if len(self._table["pending"]) < MAX_TABLE_ROWS:
                self._table["pending"].append(cells)
            return
        if len(self._table["rows"]) < MAX_TABLE_ROWS:
            self._table["rows"].append(_fit_cells(cells, len(self._table["headers"])))

    def _finish_table(self) -> None:
        if self._table is None:
            return
        if self._nested_table_depth:
            self._nested_table_depth -= 1
            return
        table = self._table
        self._table = None
        self._in_tfoot = False
        self._in_caption = False
        if self._table_bad:
            return
        headers = table["headers"]
        rows = table["rows"]
        if len(headers) < 2 or not rows:
            return
        normalized_rows = []
        for cells in rows:
            row = dict(zip(headers, _fit_cells(cells, len(headers))))
            if any(value for value in row.values()):
                normalized_rows.append(row)
        if not _is_financial_table(headers, normalized_rows):
            return
        caption = _WHITESPACE.sub(" ", " ".join(table["caption"])).strip()
        if len(self.tables) < MAX_TABLES:
            self.tables.append(
                {
                    "caption": caption,
                    "headers": list(headers),
                    "rows": normalized_rows,
                    "footnotes": list(table["footnotes"]),
                }
            )

    def handle_starttag(self, tag: str, attrs: List[tuple]) -> None:
        tag = tag.lower()
        attributes = {k.lower(): (v or "") for k, v in attrs}
        if self._hidden_depth:
            self._hidden_depth += 1
            return
        if attributes.get("aria-hidden", "").lower() == "true" or "hidden" in attributes:
            self._hidden_depth = 1
            return
        if tag == "title":
            self._in_title = True
        if tag in SKIP_TAGS:
            if tag == "script" and "ld+json" in attributes.get("type", "").lower():
                self._in_jsonld = True
                self._jsonld_buffer = []
                return
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag == "a" and self._anchor_href is None:
            href = (attributes.get("href") or "").strip()
            if href:
                self._anchor_href = href
                self._anchor_text = []
                self._anchor_label = (
                    attributes.get("aria-label") or attributes.get("title") or ""
                ).strip()
        if tag == "table":
            self._start_table(attributes)
        elif self._table is not None and not self._nested_table_depth:
            if tag == "caption":
                self._in_caption = True
            elif tag == "tfoot":
                self._in_tfoot = True
            elif tag in ("thead", "tbody"):
                self._in_tfoot = False
            elif tag == "tr":
                self._finish_row()
                self._table_row = []
                self._table_row_has_header = False
            elif tag in ("td", "th"):
                self._start_cell(tag == "th")
        if tag in BOILERPLATE_TAGS:
            self._boilerplate_depth += 1
        if tag == "article":
            self._article_depth += 1
        if tag == "main" or attributes.get("role", "").lower() == "main":
            self._main_depth += 1
        if tag == "body":
            self.text_parts.append("\n")
        elif tag in BLOCK_TAGS:
            if self._article_depth:
                self.article_parts.append("\n")
            if self._main_depth:
                self.main_parts.append("\n")
        if tag == "meta":
            key = (attributes.get("property") or attributes.get("name") or "").lower()
            content = attributes.get("content") or ""
            if key and content and key not in self.meta:
                self.meta[key] = content.strip()[:2000]
        elif tag == "time" and not self.time_value:
            value = attributes.get("datetime") or ""
            if value:
                self.time_value = value.strip()[:80]
        elif tag in BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._hidden_depth:
            self._hidden_depth -= 1
            return
        if tag == "a" and self._anchor_href is not None:
            anchor_text = _WHITESPACE.sub(" ", " ".join(self._anchor_text)).strip()
            anchor_text = anchor_text or self._anchor_label
            if anchor_text and len(self.links) < MAX_LINKS:
                self.links.append({"href": self._anchor_href, "text": anchor_text[:200]})
            self._anchor_href = None
            self._anchor_text = []
            self._anchor_label = ""
        if tag == "title":
            self._in_title = False
        if tag == "script" and self._in_jsonld:
            self._in_jsonld = False
            raw = "".join(self._jsonld_buffer).strip()
            if raw:
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict):
                    self.structured.append(parsed)
                elif isinstance(parsed, list):
                    self.structured.extend(item for item in parsed if isinstance(item, dict))
            return
        if tag in SKIP_TAGS:
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if tag == "caption" and self._table is not None:
            self._in_caption = False
        elif tag in ("td", "th") and self._table is not None and not self._nested_table_depth:
            self._finish_cell()
        elif tag == "tr" and self._table is not None and not self._nested_table_depth:
            self._finish_row()
        elif tag == "tfoot" and self._table is not None:
            self._in_tfoot = False
        elif tag == "table":
            self._finish_table()
        if tag in BOILERPLATE_TAGS and self._boilerplate_depth:
            self._boilerplate_depth -= 1
        if tag == "article" and self._article_depth:
            self._article_depth -= 1
        if tag == "main" and self._main_depth:
            self._main_depth -= 1
        if tag in BLOCK_TAGS:
            self.text_parts.append("\n")
            if self._article_depth:
                self.article_parts.append("\n")
            if self._main_depth:
                self.main_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
            return
        if self._in_jsonld:
            self._jsonld_buffer.append(data)
            return
        if self._skip_depth or not data:
            return
        if self._anchor_href is not None:
            self._anchor_text.append(data)
        if self._boilerplate_depth:
            return
        if self._hidden_depth:
            return
        if self._in_caption and self._table is not None:
            self._table["caption"].append(data)
        if self._table_cell is not None:
            self._table_cell.append(data)
        self.text_parts.append(data)
        if self._article_depth:
            self.article_parts.append(data)
        if self._main_depth:
            self.main_parts.append(data)


def _clean_text(parts: Iterable[str]) -> str:
    raw = "".join(parts)
    raw = raw.replace("\xa0", " ")
    lines = []
    for line in raw.split("\n"):
        line = _WHITESPACE.sub(" ", line).strip()
        if line:
            lines.append(line)
    text = "\n".join(lines)
    text = _BLANK_LINES.sub("\n", text)
    return text[:MAX_TEXT].strip()


def _jsonld_date(structured: Sequence[Dict[str, Any]]) -> Optional[str]:
    for node in structured:
        for key in ("datePublished", "dateModified", "uploadDate"):
            value = node.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:80]
    return None


def extract_html(html: str, url: str, final_url: Optional[str] = None) -> ExtractedPage:
    parser = _Parser()
    try:
        parser.feed(html or "")
        parser.close()
    except Exception:  # HTMLParser is forgiving; keep whatever was parsed.
        pass

    body_text = _clean_text(parser.text_parts)
    article_text = _clean_text(parser.article_parts)
    main_text = _clean_text(parser.main_parts)
    # Some publishers put the real story in <main> and use several small
    # <article> cards for navigation/sidebars. Prefer the article text only
    # when it is not clearly a subset of the main document.
    if len(main_text) >= 600 and len(main_text) >= len(article_text) * 1.5:
        text = main_text
    elif len(article_text) >= 300:
        text = article_text
    elif len(main_text) >= 300:
        text = main_text
    else:
        text = body_text
    title = _WHITESPACE.sub(" ", " ".join(parser.title_parts)).strip()[:400]
    if not title:
        title = (parser.meta.get("og:title") or parser.meta.get("twitter:title") or "").strip()[:400]
    # Publishers append social/icon labels to <title>; strip obvious tails.
    title = re.split(r"\s+(?:X icon|Facebook icon|Instagram icon|LinkedIn icon)\b", title)[0].strip()
    description = (
        parser.meta.get("og:description")
        or parser.meta.get("description")
        or parser.meta.get("twitter:description")
        or ""
    ).strip()[:1200]
    published = (
        parser.meta.get("article:published_time")
        or parser.meta.get("datepublished")
        or parser.meta.get("date")
        or parser.meta.get("og:updated_time")
        or parser.time_value
        or _jsonld_date(parser.structured)
    )
    resolved_url = final_url or url
    links: List[Dict[str, str]] = []
    seen_links = set()
    for item in parser.links:
        href = item.get("href") or ""
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        absolute = normalize_url(urljoin(resolved_url, href))
        if not absolute.startswith(("http://", "https://")) or absolute in seen_links:
            continue
        seen_links.add(absolute)
        links.append({"url": absolute, "text": item.get("text") or ""})
        if len(links) >= MAX_LINKS:
            break
    digest = hashlib.sha256(
        ("\n".join([title, text])).encode("utf-8", errors="ignore")
    ).hexdigest()
    return ExtractedPage(
        url=url,
        final_url=resolved_url,
        title=title,
        description=description,
        text=text,
        published_at=published,
        tables=parser.tables,
        links=links,
        content_hash=digest,
        injection_flags=prompt_injection_flags(text),
        paywall_marker=looks_like_paywall(text),
    )


def extract_sentences(
    text: str,
    keywords: Sequence[str],
    *,
    limit: int = 6,
    max_chars: int = 420,
    require_number: bool = False,
    keep_lines: bool = False,
) -> List[str]:
    """Pick deterministic evidence sentences by keyword score.

    Scoring prefers keyword hits, digits and reasonably short sentences. Ties
    keep document order so re-running a mission produces the same quotes.
    ``keep_lines`` treats each stored line as a boundary, so a headline and the
    summary below it are never welded into one quote.
    """
    lowered_keywords = [k.lower() for k in keywords if k]
    body = text or ""
    chunks = body.split("\n") if keep_lines else [body.replace("\n", " ")]
    sentences = [sentence for chunk in chunks for sentence in _SENTENCE_SPLIT.split(chunk)]
    scored = []
    for index, sentence in enumerate(sentences):
        cleaned = _WHITESPACE.sub(" ", sentence).strip()
        if len(cleaned) < 40 or len(cleaned) > max_chars * 2:
            continue
        if NOISE_MARKERS.search(cleaned):
            continue
        lowered = cleaned.lower()
        hits = sum(1 for keyword in lowered_keywords if keyword in lowered)
        has_number = bool(re.search(r"\d", cleaned))
        if hits == 0 and not (require_number and has_number):
            continue
        if require_number and not has_number:
            continue
        score = hits * 2 + (1 if has_number else 0) - min(len(cleaned) / 800.0, 1.0)
        scored.append((score, index, cleaned[:max_chars]))
    scored.sort(key=lambda item: (-item[0], item[1]))
    picked = [item[2] for item in scored[:limit]]
    # Restore document order for readability.
    order = {sentence: index for _, index, sentence in scored[:limit]}
    picked.sort(key=lambda sentence: order.get(sentence, 0))
    return picked


def extract_lede(
    text: str, title: str = "", max_chars: int = 420, *, prefer_sentence: bool = False
) -> str:
    """Return the first substantive article paragraph, without nav/byline noise.

    News pages often place the headline, a summary and a byline before the body.
    Taking the first long, non-navigation paragraph is a far better quote than
    scoring every sentence on the whole page. With ``prefer_sentence`` (seed
    evidence), promotional blurbs are skipped and a punctuated paragraph is
    preferred over a headline; otherwise the first qualifying paragraph is
    returned as before.
    """
    title_key = re.sub(r"[^a-z0-9 ]+", " ", (title or "").lower())
    fallback = ""
    for raw_line in (text or "").split("\n"):
        line = _WHITESPACE.sub(" ", raw_line).strip()
        if len(line) < 60 or len(line.split()) < 8:
            continue
        if NOISE_MARKERS.search(line):
            continue
        if prefer_sentence and PROMOTIONAL_MARKERS.search(line):
            continue
        if line.lower().startswith(("by ", "published ", "updated ", "photo ", "image ")):
            continue
        line_key = re.sub(r"[^a-z0-9 ]+", " ", line.lower())
        if title_key and (title_key in line_key or line_key in title_key):
            continue
        sentences = _SENTENCE_SPLIT.split(line)
        lede = " ".join(sentences[:2]).strip()
        if not prefer_sentence:
            return lede[:max_chars].strip()
        if re.search(r"[.!?][\"'”’)\]]?$", lede):
            return lede[:max_chars].strip()
        if not fallback:
            fallback = lede[:max_chars].strip()
    return fallback


def sentence_spans(text: str) -> List[Dict[str, Any]]:
    """Split stored text into sentences with exact character offsets.

    Uses the same splitter as ``extract_sentences`` within each stored line,
    and treats line breaks as boundaries too. Article text keeps its headline,
    byline and lede on separate lines; without that, a headline with no final
    period would swallow the lede into one display sentence.
    """
    body = text or ""
    spans: List[Dict[str, Any]] = []
    if not body.strip():
        return spans

    def add(start: int, end: int) -> None:
        raw = body[start:end]
        if not raw.strip():
            return
        lead = len(raw) - len(raw.lstrip())
        trail = len(raw.rstrip())
        spans.append(
            {
                "text": raw.strip(),
                "start": start + lead,
                "end": start + trail,
            }
        )

    for line in re.finditer(r"[^\n]+", body):
        line_start, line_end = line.span()
        segment = body[line_start:line_end]
        cursor = 0
        for match in _SENTENCE_SPLIT.finditer(segment):
            add(line_start + cursor, line_start + match.start())
            cursor = match.end()
        add(line_start + cursor, line_end)
    return spans


def reading_view(
    text: str,
    quotes: Sequence[Dict[str, Any]],
    *,
    window: int = 1200,
) -> Dict[str, Any]:
    """Project stored text and stored quotes into a readable window.

    Nothing is extracted here: a quote is only marked when it exists verbatim
    in the stored page text. Quotes that cannot be located (metadata, RSS
    snippets, table formulas) are returned in ``outside`` so the UI can list
    them instead of silently dropping them.
    """
    body = text or ""
    spans = sentence_spans(body)
    located: List[Dict[str, Any]] = []
    for item in quotes or []:
        quote = str((item or {}).get("quote") or "").strip()
        if not quote:
            continue
        position = body.find(quote)
        located.append(
            {
                "finding_id": (item or {}).get("finding_id"),
                "quote": quote,
                "start": position,
                "end": position + len(quote) if position >= 0 else -1,
            }
        )

    if not spans:
        return {
            "text": "",
            "offset": 0,
            "truncated": bool(body.strip()),
            "sentences": [],
            "sentence_count": 0,
            "picked_count": len(located),
            "matched_count": 0,
            "outside": [
                {"finding_id": item["finding_id"], "quote": item["quote"]}
                for item in located
            ],
        }

    anchor = next((item for item in located if item["start"] >= 0), None)
    first = 0
    if anchor is not None:
        for index, span in enumerate(spans):
            if span["end"] > anchor["start"]:
                first = index
                break

    start_index = max(0, first - 1)
    end_index = first + 1
    offset = spans[start_index]["start"]
    # Sentence boundaries win over the character budget: a window may exceed
    # ``window`` by one sentence, never by a partial one.
    while end_index < len(spans) and spans[end_index - 1]["end"] - offset < window:
        end_index += 1
    window_end = spans[end_index - 1]["end"]

    sentences: List[Dict[str, Any]] = []
    matched: List[Any] = []
    for index in range(start_index, end_index):
        span = spans[index]
        picked: List[Any] = []
        for item in located:
            if item["start"] < 0:
                continue
            if item["start"] < span["end"] and item["end"] > span["start"]:
                if item["finding_id"] not in picked:
                    picked.append(item["finding_id"])
                if item["finding_id"] not in matched:
                    matched.append(item["finding_id"])
        sentences.append(
            {
                "text": span["text"],
                "start": span["start"] - offset,
                "end": span["end"] - offset,
                "picked": picked,
            }
        )

    outside = [
        {"finding_id": item["finding_id"], "quote": item["quote"]}
        for item in located
        if item["start"] < offset or item["start"] >= window_end
    ]
    return {
        "text": body[offset:window_end],
        "offset": offset,
        "truncated": offset > 0 or window_end < len(body),
        "sentences": sentences,
        "sentence_count": len(spans),
        "picked_count": len(located),
        "matched_count": len(matched),
        "outside": outside,
    }