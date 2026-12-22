import html as html_module
import re
from datetime import datetime
from typing import Any

from bs4 import BeautifulSoup, Comment, NavigableString, Tag
from markdownify import MarkdownConverter

ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u200e\u200f\ufeff\u2060]")
HIDDEN_STYLE_RE = re.compile(
    r"(?:^|;)\s*(?:"
    r"display\s*:\s*none"
    r"|visibility\s*:\s*hidden"
    r"|opacity\s*:\s*0(?:\.0+)?"
    r"|font-size\s*:\s*0(?:px|em|rem|%)?"
    r"|height\s*:\s*0(?:px|em|rem|%)?"
    r"|width\s*:\s*0(?:px|em|rem|%)?"
    r")\s*(?:;|$)",
    re.IGNORECASE,
)

CAPTCHA_URL_MARKERS = ("wappoc_appmsgcaptcha", "/mp/verify", "verify_user")
CAPTCHA_TEXT_MARKERS = ("当前环境异常，完成验证后即可继续访问", "环境异常")


def is_wechat_captcha_page(html: str, final_url: str = "") -> bool:
    """Detect WeChat anti-bot verification pages so we never save garbage notes."""
    url_l = (final_url or "").lower()
    if any(m in url_l for m in CAPTCHA_URL_MARKERS):
        return True
    if not html:
        return False
    if "当前环境异常，完成验证后即可继续访问" in html:
        return True
    if "wappoc_appmsgcaptcha" in html:
        return True
    if re.search(r"<title[^>]*>\s*环境异常\s*</title>", html):
        return True
    return False

BLOCK_TAGS = {
    "p", "div", "section", "article", "header", "footer", "main", "aside",
    "h1", "h2", "h3", "h4", "h5", "h6",
    "ul", "ol", "li", "dl", "dt", "dd",
    "blockquote", "pre", "table", "thead", "tbody", "tfoot", "tr",
    "figure", "figcaption", "hr",
}

INLINE_CONTAINERS = {
    "p", "h1", "h2", "h3", "h4", "h5", "h6",
    "li", "th", "td", "a", "strong", "b", "em", "i", "span", "u", "s", "del",
}

JUNK_SELECTORS = [
    "script", "style", "noscript", "template", "iframe", "svg",
    ".code-snippet__line-index",
    "#js_bottom_ad_area",
    "#js_pc_qr_code",
    "#js_tags_preview_toast",
    "#js_novel_bottom",
    ".qr_code_pc",
    ".qr_code_pc_inner",
    ".rich_media_area_extra",
    ".rich_media_tool",
    ".reward_area",
    ".original_panel_tool",
    ".wx_follow_nickname",
    ".mp-common-profile",
    ".mp-common-mpaudio",
    ".mp-common-miniprogram",
    ".js_product_loop_content",
]

PROMO_TEXT_KEYWORDS = (
    "在小说阅读器",
    "沉浸阅读",
    "点击上方蓝字",
    "扫码关注",
    "长按二维码",
    "长按识别二维码",
    "关注我们",
)

CODE_PLACEHOLDER_PREFIX = "WECHATCODEBLOCKPLACEHOLDER"
IMG_PLACEHOLDER_PREFIX = "WECHATIMGPLACEHOLDER"


def strip_zero_width(text: str) -> str:
    if not text:
        return ""
    return ZERO_WIDTH_RE.sub("", text)


def _clean_single_line(text: str) -> str:
    text = strip_zero_width(text).replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _normalize_img_url(raw_url: str) -> str:
    if not raw_url:
        return ""
    url = raw_url.strip()
    if url.startswith("//"):
        url = "https:" + url
    if url.startswith(("http://", "https://")):
        return url
    return ""


def _detect_code_lang(node: Tag) -> str:
    lang = (node.get("data-lang") or "").strip()
    if lang:
        return re.sub(r"[^a-zA-Z0-9_+#.-]+", "", lang.lower())
    for parent in (node, node.parent if isinstance(node.parent, Tag) else None):
        if not parent:
            continue
        for cls in parent.get("class") or []:
            m = re.match(r"^(?:language|lang)-([a-zA-Z0-9_+#.-]+)$", cls, re.IGNORECASE)
            if m:
                return m.group(1).lower()
    code_child = node.find("code")
    if code_child:
        lang = (code_child.get("data-lang") or "").strip()
        if lang:
            return re.sub(r"[^a-zA-Z0-9_+#.-]+", "", lang.lower())
        for cls in code_child.get("class") or []:
            m = re.match(r"^(?:language|lang)-([a-zA-Z0-9_+#.-]+)$", cls, re.IGNORECASE)
            if m:
                return m.group(1).lower()
    return ""


def _extract_code_text(pre_node: Tag) -> str:
    for line_idx in pre_node.select(".code-snippet__line-index"):
        line_idx.decompose()

    # Handle WeChat's <pre><code>line1</code><code>line2</code></pre>
    direct_codes = [c for c in pre_node.find_all("code", recursive=False)]
    if len(direct_codes) > 1:
        lines = []
        for code_el in direct_codes:
            for br in code_el.find_all("br"):
                br.replace_with("\n")
            line_text = strip_zero_width(code_el.get_text()).replace("\xa0", " ")
            lines.append(line_text.rstrip("\r\n"))
        return "\n".join(lines).strip("\n")

    for br in pre_node.find_all("br"):
        br.replace_with("\n")
    text = strip_zero_width(pre_node.get_text()).replace("\xa0", " ")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text.strip("\n")


def extract_wechat_metadata(html: str, soup: BeautifulSoup | None = None, fallback_title: str = "") -> dict[str, str]:
    if soup is None:
        soup = BeautifulSoup(html, "lxml")

    title = ""
    # 1. #activity-name (WeChat article heading)
    node = soup.select_one("#activity-name")
    if node:
        title = _clean_single_line(node.get_text())
    # 2. og:title
    if not title:
        meta = soup.find("meta", attrs={"property": "og:title"})
        if meta and meta.get("content"):
            cand = _clean_single_line(html_module.unescape(meta["content"]))
            if cand and "参数错误" not in cand:
                title = cand
    # 3. <title>
    if not title and soup.title:
        cand = _clean_single_line(soup.title.get_text())
        if cand and "参数错误" not in cand:
            title = cand
    if not title:
        title = _clean_single_line(fallback_title) or "未命名网页"

    author = ""
    for sel in ("#js_name", "a#js_name", "span.rich_media_meta_nickname"):
        el = soup.select_one(sel)
        if el:
            cand = _clean_single_line(el.get_text())
            if cand:
                author = cand
                break
    if not author:
        for attr in ({"property": "og:article:author"}, {"name": "author"}):
            meta = soup.find("meta", attrs=attr)
            if meta and meta.get("content"):
                cand = _clean_single_line(html_module.unescape(meta["content"]))
                if cand:
                    author = cand
                    break
    if not author:
        m = re.search(r'var\s+nickname\s*=\s*htmlDecode\(\s*["\']([^"\']+)["\']\s*\)', html)
        if not m:
            m = re.search(r'var\s+nickname\s*=\s*["\']([^"\']+)["\']', html)
        if m:
            author = _clean_single_line(html_module.unescape(m.group(1)))

    published = ""
    pub_el = soup.select_one("#publish_time, em#publish_time")
    if pub_el:
        published = _clean_single_line(pub_el.get_text())
    if not published:
        meta = soup.find("meta", attrs={"property": "article:published_time"})
        if meta and meta.get("content"):
            published = _clean_single_line(meta["content"])
    if not published:
        m = re.search(r'\b(?:var\s+ct|oriCreateTime|create_time)\s*=\s*["\']?(\d{10})["\']?', html)
        if m:
            try:
                published = datetime.fromtimestamp(int(m.group(1))).strftime("%Y-%m-%d %H:%M")
            except (OSError, ValueError):
                published = ""

    return {"title": title, "author": author, "published": published}


class WeChatMarkdownConverter(MarkdownConverter):
    def convert_div(self, el, text, parent_tags=None, **kwargs):
        if "_inline" in (parent_tags or set()):
            return text
        if not text or not text.strip():
            return ""
        return f"\n\n{text.strip()}\n\n"

    def convert_section(self, el, text, parent_tags=None, **kwargs):
        if "_inline" in (parent_tags or set()):
            return text
        if not text or not text.strip():
            return ""
        return f"\n\n{text.strip()}\n\n"

    def convert_code(self, el, text, parent_tags=None, **kwargs):
        if "pre" in (parent_tags or set()):
            return text
        cleaned = strip_zero_width(text).replace("\xa0", " ").strip()
        if not cleaned:
            return ""
        # Use double backticks if inline code contains a backtick
        if "`" in cleaned:
            return f"`` {cleaned} ``"
        return f"`{cleaned}`"


def _has_block_children(tag: Tag) -> bool:
    for child in tag.children:
        if isinstance(child, Tag) and child.name in BLOCK_TAGS:
            return True
    return False


def _node_is_empty(tag: Tag) -> bool:
    if tag.find(["img", "table", "hr", "pre"]):
        return False
    text = strip_zero_width(tag.get_text()).replace("\xa0", " ").strip()
    if text:
        return False
    return True


def _strip_inline_marker_spaces(soup_root: Tag) -> None:
    for tag in soup_root.find_all(["strong", "b", "em", "i"]):
        if not tag.contents:
            tag.decompose()
            continue
        text_all = strip_zero_width(tag.get_text()).replace("\xa0", " ")
        if not text_all.strip() and not tag.find(["img"]):
            tag.unwrap()
            continue
        # Move leading whitespace outside the inline tag (avoid duplicate spaces)
        first = tag.contents[0]
        if isinstance(first, NavigableString):
            stripped = str(first).lstrip(" \t\r\n\xa0")
            lead = str(first)[: len(str(first)) - len(stripped)]
            if lead:
                prev = tag.previous_sibling
                prev_ends_ws = isinstance(prev, NavigableString) and str(prev).endswith((" ", "\t", "\n"))
                if not prev_ends_ws:
                    tag.insert_before(" ")
                first.replace_with(stripped)
        # Move trailing whitespace outside the inline tag (avoid duplicate spaces)
        if tag.contents:
            last = tag.contents[-1]
            if isinstance(last, NavigableString):
                stripped = str(last).rstrip(" \t\r\n\xa0")
                trail = str(last)[len(stripped):]
                if trail:
                    nxt = tag.next_sibling
                    nxt_starts_ws = isinstance(nxt, NavigableString) and str(nxt).startswith((" ", "\t", "\n"))
                    if not nxt_starts_ws:
                        tag.insert_after(" ")
                    last.replace_with(stripped)


def _format_fenced_code(lang: str, code: str) -> str:
    fence = "```"
    while fence in code:
        fence += "`"
    header = f"{fence}{lang}" if lang else fence
    return f"{header}\n{code}\n{fence}"


def _clean_markdown_text(text: str) -> str:
    text = strip_zero_width(text).replace("\xa0", " ")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Put placeholders on their own paragraph line so they never stick to text
    text = re.sub(
        rf"[ \t]*({IMG_PLACEHOLDER_PREFIX}_\d+__)[ \t]*",
        r"\n\n\1\n\n",
        text,
    )
    text = re.sub(
        rf"[ \t]*({CODE_PLACEHOLDER_PREFIX}_\d+__)[ \t]*",
        r"\n\n\1\n\n",
        text,
    )
    lines = [line.rstrip() for line in text.split("\n")]
    cleaned = "\n".join(lines)
    # Collapse 3+ newlines into at most one blank line
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _unescape_js_string(value: str) -> str:
    """Decode common WeChat JS string escapes (\\x26, \\x0a, \\u0026, \\/) and HTML entities."""
    if not value:
        return ""
    s = value.replace("\\/", "/").replace('\\"', '"').replace("\\'", "'")
    s = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), s)
    s = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), s)
    # Handle double-escaped HTML entities inside WeChat meta/JS fields
    for _ in range(2):
        unesc = html_module.unescape(s)
        if unesc == s:
            break
        s = unesc
    return s


def _extract_image_detail_article(html: str, soup: BeautifulSoup, fallback_title: str = "") -> dict[str, Any]:
    """
    Parse WeChat '小绿书 / 图文笔记' (t=pages/image_detail) pages where images live
    inside JS picture_page_info_list rather than <img> tags in #js_content.
    """
    block_match = re.search(r"picture_page_info_list\s*=\s*\[(.*?)\]\s*(?:;|,|\n)", html, re.DOTALL)
    raw_urls: list[str] = []
    if block_match:
        block = block_match.group(1)
        for m in re.finditer(r"cdn_url\s*:\s*(?:JsDecode\()?\s*['\"]([^'\"]+)['\"]", block):
            u = _normalize_img_url(_unescape_js_string(m.group(1)))
            if u and u not in raw_urls:
                raw_urls.append(u)
        # Fallback for quoted JSON keys: "cdn_url": "https://..."
        if not raw_urls:
            for m in re.finditer(r'"(?:cdn_url|url)"\s*:\s*"(https?:[^"]+qpic\.cn[^"]*)"', block):
                u = _normalize_img_url(_unescape_js_string(m.group(1)))
                if u and u not in raw_urls:
                    raw_urls.append(u)

    if not raw_urls:
        return {"is_wechat": False}

    meta = extract_wechat_metadata(html, soup=soup, fallback_title=fallback_title)

    # Extract caption / description from JS msg_desc or og:description
    caption = ""
    m_desc = re.search(r'var\s+msg_desc\s*=\s*(?:htmlDecode\()?\s*["\']([^"\']*)["\']', html)
    if m_desc:
        caption = _unescape_js_string(m_desc.group(1))
    if not caption:
        for attr in ({"property": "og:description"}, {"name": "description"}):
            meta_el = soup.find("meta", attrs=attr)
            if meta_el and meta_el.get("content"):
                caption = _unescape_js_string(str(meta_el["content"]))
                break

    # Strip embedded HTML tags (e.g. wx_topic_link anchors) while keeping inner hashtag text
    if "<" in caption and ">" in caption:
        caption = BeautifulSoup(caption, "lxml").get_text()
    caption = strip_zero_width(caption).replace("\r\n", "\n").replace("\r", "\n")
    caption = re.sub(r"\n{3,}", "\n\n", caption).strip()

    images: list[dict[str, str]] = []
    md_parts: list[str] = []
    if caption:
        md_parts.append(caption)
    for idx, img_url in enumerate(raw_urls):
        placeholder = f"{IMG_PLACEHOLDER_PREFIX}_{idx}__"
        images.append({"placeholder": placeholder, "url": img_url})
        md_parts.append(placeholder)

    return {
        "is_wechat": True,
        "title": meta["title"],
        "author": meta["author"],
        "published": meta["published"],
        "markdown": _clean_markdown_text("\n\n".join(md_parts)),
        "images": images,
        "code_blocks": [],
    }


def extract_wechat_article(html: str, fallback_title: str = "") -> dict[str, Any]:
    """
    Parse a WeChat Official Account article HTML document into structured metadata,
    Markdown body with image/code placeholders, ordered image URLs, and code blocks.
    Also handles WeChat '小绿书 / 图文笔记' (picture_page_info_list) carousel posts.
    """
    if not html:
        return {"is_wechat": False}

    soup = BeautifulSoup(html, "lxml")
    if "picture_page_info_list" in html and (
        "image_detail" in html or soup.find(id="js_content") is None
    ):
        img_detail = _extract_image_detail_article(html, soup=soup, fallback_title=fallback_title)
        if img_detail.get("is_wechat"):
            return img_detail

    if 'id="js_content"' not in html:
        return {"is_wechat": False}

    content = soup.find(id="js_content")
    if content is None:
        return {"is_wechat": False}

    meta = extract_wechat_metadata(html, soup=soup, fallback_title=fallback_title)

    # Remove HTML comments
    for comment in content.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()

    # Remove known junk / ad / QR / line-number elements
    for selector in JUNK_SELECTORS:
        for bad in content.select(selector):
            bad.decompose()

    # Remove hidden descendants (never remove #js_content itself)
    for el in list(content.find_all(True)):
        if el is content or el.attrs is None:
            continue
        if el.has_attr("hidden") or str(el.get("aria-hidden", "")).lower() == "true":
            el.decompose()
            continue
        style = str(el.get("style") or "")
        if style and HIDDEN_STYLE_RE.search(style):
            # Guard against stripping containers that actually hold content via visibility:hidden
            if "visibility" in style.lower() and not HIDDEN_STYLE_RE.search(
                re.sub(r"(?:^|;)\s*visibility\s*:\s*hidden\s*(?=;|$)", ";", style, flags=re.IGNORECASE)
            ):
                if len(strip_zero_width(el.get_text()).strip()) > 30 or el.find("img"):
                    continue
            el.decompose()

    # Remove small promo / QR / recommendation blurbs without risking main content
    for el in list(content.find_all(["p", "section", "div", "span", "h1", "h2", "h3", "h4", "h5", "h6"])):
        if el is content or el.attrs is None:
            continue
        if el.find(["table", "pre", "ul", "ol", "blockquote"]):
            continue
        txt = _clean_single_line(el.get_text())
        if txt and len(txt) <= 80 and any(kw in txt for kw in PROMO_TEXT_KEYWORDS):
            if not el.find("img"):
                el.decompose()

    # 1. Extract code blocks BEFORE markdownify so formatting & indentation stay intact
    code_blocks: list[tuple[str, str]] = []
    # WeChat code-snippet wrapper first
    for wrapper in list(content.select(".code-snippet__fix")):
        if wrapper.attrs is None:
            continue
        pre = wrapper.find("pre") or wrapper
        lang = _detect_code_lang(pre) or _detect_code_lang(wrapper)
        code_text = _extract_code_text(pre)
        if not code_text:
            wrapper.decompose()
            continue
        placeholder = f"{CODE_PLACEHOLDER_PREFIX}_{len(code_blocks)}__"
        code_blocks.append((lang, code_text))
        p_tag = soup.new_tag("p")
        p_tag.string = placeholder
        wrapper.replace_with(p_tag)

    # Remaining plain <pre> blocks
    for pre in list(content.find_all("pre")):
        if pre.attrs is None:
            continue
        lang = _detect_code_lang(pre)
        code_text = _extract_code_text(pre)
        if not code_text:
            pre.decompose()
            continue
        placeholder = f"{CODE_PLACEHOLDER_PREFIX}_{len(code_blocks)}__"
        code_blocks.append((lang, code_text))
        p_tag = soup.new_tag("p")
        p_tag.string = placeholder
        pre.replace_with(p_tag)

    # 2. Restore lazy-loaded images (data-src) in exact document order using placeholders
    images: list[dict[str, str]] = []
    for img in list(content.find_all("img")):
        if img.attrs is None:
            continue
        raw_src = (
            img.get("data-src")
            or img.get("data-original")
            or img.get("data-backup-src")
            or img.get("data-croporisrc")
            or img.get("src")
            or ""
        )
        img_url = _normalize_img_url(str(raw_src))
        # Skip invalid / data URI / 1x1 tracking spacers
        if not img_url:
            img.decompose()
            continue
        if str(img.get("width", "")).strip() == "1" and str(img.get("height", "")).strip() == "1":
            img.decompose()
            continue
        placeholder = f"{IMG_PLACEHOLDER_PREFIX}_{len(images)}__"
        images.append({"placeholder": placeholder, "url": img_url})
        img.replace_with(NavigableString(f"\n\n{placeholder}\n\n"))

    # 3. Clean tables & list items so GFM tables / lists stay clean
    for li in content.find_all("li"):
        for inner in list(li.find_all(["p", "section"])):
            if inner.attrs is None or _has_block_children(inner):
                continue
            inner.unwrap()

    for cell in content.find_all(["th", "td"]):
        for br in cell.find_all("br"):
            br.replace_with(" ")
        for inner in list(cell.find_all(["p", "section", "div"])):
            if inner.attrs is None:
                continue
            inner.append(NavigableString(" "))
            inner.unwrap()

    # 4. Normalize nested <section> tags bottom-up for reliable paragraph breaks
    for section in reversed(list(content.find_all("section"))):
        if section.attrs is None:
            continue
        if _node_is_empty(section):
            section.decompose()
            continue
        parent = section.parent
        if isinstance(parent, Tag) and parent.name in INLINE_CONTAINERS:
            if not _has_block_children(section):
                section.unwrap()
                continue
        if _has_block_children(section):
            section.name = "div"
        else:
            section.name = "p"

    # Remove empty divs
    for div in reversed(list(content.find_all("div"))):
        if div is content or div.attrs is None:
            continue
        if _node_is_empty(div):
            div.decompose()

    # 5. Trim whitespace inside <strong>/<b>/<em>/<i> for valid CommonMark/Obsidian rendering
    _strip_inline_marker_spaces(content)

    # 6. Convert HTML -> Markdown with markdownify
    converter = WeChatMarkdownConverter(
        heading_style="ATX",
        bullets="-",
        strong_em_symbol="*",
        escape_asterisks=False,
        escape_underscores=False,
        newline_style="backslash",
    )
    raw_md = converter.convert_soup(content)
    cleaned_md = _clean_markdown_text(raw_md)

    return {
        "is_wechat": True,
        "title": meta["title"],
        "author": meta["author"],
        "published": meta["published"],
        "markdown": cleaned_md,
        "images": images,
        "code_blocks": code_blocks,
    }


def finalize_wechat_markdown(
    body_md: str,
    code_blocks: list[tuple[str, str]],
    image_replacements: list[tuple[str, str]],
) -> str:
    """Restore image links and fenced code blocks, then normalize blank lines."""
    result = body_md
    for placeholder, replacement in image_replacements:
        result = result.replace(placeholder, replacement)
    for idx, (lang, code) in enumerate(code_blocks):
        placeholder = f"{CODE_PLACEHOLDER_PREFIX}_{idx}__"
        result = result.replace(placeholder, _format_fenced_code(lang, code))
    result = strip_zero_width(result)
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result.strip()


def parse_wechat_to_markdown(html: str) -> tuple[bool, str]:
    """Backwards-compatible helper returning (is_wechat, markdown_body)."""
    try:
        parsed = extract_wechat_article(html)
        if not parsed.get("is_wechat"):
            return False, ""
        image_replacements = [
            (img["placeholder"], f"![]({img['url']})") for img in parsed["images"]
        ]
        md = finalize_wechat_markdown(
            parsed["markdown"],
            parsed["code_blocks"],
            image_replacements,
        )
        return True, md
    except Exception:
        return False, ""
