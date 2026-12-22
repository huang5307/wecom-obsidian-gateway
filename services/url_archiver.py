import asyncio
import html as html_module
import logging
import re
import time

import httpx
import trafilatura
from bs4 import BeautifulSoup

from core.storage.base import BaseStorage
from services.wechat_cleaner import (
    extract_wechat_article,
    finalize_wechat_markdown,
    is_wechat_captcha_page,
    strip_zero_width,
)

logger = logging.getLogger("services.url_archiver")

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 "
        "MicroMessenger/8.0.40 NetType/WIFI Language/zh_CN"
    )
}

URL_REGEX = re.compile(r"https?://[^\s<>\"'()，。、；！？」』）】]+")
MAX_IMAGES = 60


def extract_urls(text: str) -> tuple[list[str], str]:
    """Extract all unique URLs in order from single- or multi-line text, plus remaining text."""
    if not text:
        return [], ""
    urls: list[str] = []
    seen: set[str] = set()
    pieces: list[str] = []
    last_end = 0
    for match in URL_REGEX.finditer(text):
        pieces.append(text[last_end:match.start()])
        raw_url = match.group(0).rstrip(".,;:!?")
        if raw_url and raw_url not in seen:
            seen.add(raw_url)
            urls.append(raw_url)
        last_end = match.end()
    pieces.append(text[last_end:])
    remaining = re.sub(r"\s+", " ", " ".join(pieces)).strip()
    return urls, remaining


def extract_first_url(text: str) -> tuple[str | None, str]:
    urls, remaining_text = extract_urls(text)
    if not urls:
        return None, text
    return urls[0], remaining_text


def _yaml_scalar(value: str) -> str:
    """Format a scalar value safely for Obsidian YAML frontmatter."""
    clean = strip_zero_width(str(value or "")).replace("\r", " ").replace("\n", " ").strip()
    if not clean:
        return '""'
    # Quote strings containing YAML special syntax or leading/trailing markers
    needs_quote = bool(
        re.search(r'[:#\[\]{}&*!|>\'"%@`]|^\s|\s$|^(?:true|false|null|yes|no|on|off|~)$', clean, re.IGNORECASE)
    )
    if needs_quote:
        escaped = clean.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return clean


def _build_frontmatter(title: str, author: str, source_url: str, saved_at: str, published: str = "") -> str:
    lines = [
        "---",
        f"title: {_yaml_scalar(title)}",
        f"author: {_yaml_scalar(author)}",
        f"source: {_yaml_scalar(source_url)}",
        f"saved_at: {saved_at}",
    ]
    if published:
        lines.append(f"published: {_yaml_scalar(published)}")
    lines.append("---")
    return "\n".join(lines) + "\n\n"


def _guess_image_ext(img_url: str, content_type: str) -> str:
    ct = (content_type or "").lower()
    url_l = (img_url or "").lower()
    if "png" in ct or "wx_fmt=png" in url_l or url_l.split("?")[0].endswith(".png"):
        return "png"
    if "webp" in ct or "wx_fmt=webp" in url_l or url_l.split("?")[0].endswith(".webp"):
        return "webp"
    if "gif" in ct or "wx_fmt=gif" in url_l or url_l.split("?")[0].endswith(".gif"):
        return "gif"
    if "svg" in ct or "wx_fmt=svg" in url_l or url_l.split("?")[0].endswith(".svg"):
        return "svg"
    return "jpg"


async def _download_and_store_image(
    http_client: httpx.AsyncClient,
    img_url: str,
    page_url: str,
    safe_title: str,
    index: int,
    storage: BaseStorage,
    target_folder: str | None = None,
) -> tuple[str, str | None]:
    try:
        headers = {
            "User-Agent": DEFAULT_HEADERS["User-Agent"],
            "Referer": page_url,
        }
        resp = await http_client.get(img_url, headers=headers, timeout=15.0)
        if resp.status_code != 200 or not resp.content:
            return img_url, None

        content_type = resp.headers.get("content-type", "").lower()
        if "text/html" in content_type or "application/json" in content_type:
            return img_url, None

        ext = _guess_image_ext(img_url, content_type)
        img_filename = f"{safe_title}_{index:02d}.{ext}"

        loop = asyncio.get_running_loop()

        def _save():
            if target_folder is not None:
                try:
                    return storage.save_attachment(
                        img_filename,
                        resp.content,
                        content_type,
                        target_folder=target_folder,
                    )
                except TypeError:
                    pass
            return storage.save_attachment(img_filename, resp.content, content_type)

        saved_name = await loop.run_in_executor(None, _save)
        return img_url, saved_name
    except Exception as e:
        logger.warning(f"转存图片异常: {e} - {img_url}")
        return img_url, None


def _extract_html_title(html_content: str) -> str:
    soup = BeautifulSoup(html_content, "lxml")
    meta = soup.find("meta", attrs={"property": "og:title"})
    if meta and meta.get("content"):
        t = strip_zero_width(html_module.unescape(meta["content"])).strip()
        if t and "参数错误" not in t:
            return t

    h1 = soup.select_one("#activity-name")
    if h1:
        t = strip_zero_width(h1.get_text()).strip()
        if t:
            return t

    if soup.title:
        t = strip_zero_width(soup.title.get_text()).strip()
        if t and "参数错误" not in t:
            return t

    return ""


async def _localize_image_urls(
    urls: list[str],
    page_url: str,
    safe_title: str,
    storage: BaseStorage | None,
    target_folder: str | None,
) -> dict[str, str]:
    """Download unique image URLs concurrently and map URL -> saved filename."""
    url_to_saved: dict[str, str] = {}
    if not storage or not urls:
        return url_to_saved

    unique_urls: list[str] = []
    seen = set()
    for u in urls:
        if u not in seen:
            seen.add(u)
            unique_urls.append(u)
        if len(unique_urls) >= MAX_IMAGES:
            break

    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as http_client:
        tasks = [
            _download_and_store_image(
                http_client=http_client,
                img_url=u,
                page_url=page_url,
                safe_title=safe_title,
                index=idx + 1,
                storage=storage,
                target_folder=target_folder,
            )
            for idx, u in enumerate(unique_urls)
        ]
        results = await asyncio.gather(*tasks)

    for orig_url, saved_name in results:
        if saved_name:
            url_to_saved[orig_url] = saved_name
    return url_to_saved


def _safe_filename_stem(title: str) -> str:
    stem = re.sub(r'[\r\n\t\\/:*?"<>| ]+', "_", strip_zero_width(title)).strip("_")
    return stem or "网页归档"


async def fetch_url_to_markdown(
    url: str,
    fallback_title: str = "",
    storage: BaseStorage = None,
    r2_adapter=None,
    target_folder: str | None = None,
    **kwargs,
) -> dict:
    storage = storage or r2_adapter
    resolved_folder = None
    if storage and target_folder is not None and hasattr(storage, "resolve_folder"):
        resolved_folder, _ = storage.resolve_folder(target_folder)
    elif target_folder is not None:
        resolved_folder = target_folder

    html_content = ""
    final_url = url
    try:
        async with httpx.AsyncClient(timeout=25.0, follow_redirects=True, headers=DEFAULT_HEADERS) as client:
            resp = await client.get(url)
            final_url = str(resp.url)
            if resp.status_code == 200:
                html_content = resp.text
    except Exception as e:
        logger.error(f"抓取网页正文失败: {e} - {url}")

    saved_at = time.strftime("%Y-%m-%d %H:%M")

    # Detect WeChat verification / captcha gate before saving anything
    if is_wechat_captcha_page(html_content, final_url=final_url):
        logger.warning(f"微信触发环境验证拦截，放弃写入垃圾笔记: {url} (final={final_url[:120]})")
        return {
            "title": fallback_title or "微信验证拦截",
            "markdown": "",
            "url": url,
            "blocked": True,
            "block_reason": "wechat_captcha",
        }

    if not html_content:
        title = fallback_title or "未命名网页"
        frontmatter = _build_frontmatter(
            title=title,
            author="",
            source_url=url,
            saved_at=saved_at,
        )
        md_text = f"{frontmatter}# {title}\n\n正文抓取超时，请访问原文：\n\n[{title}]({url})\n"
        return {"title": title, "markdown": md_text, "url": url}

    # 1. WeChat Official Account high-fidelity pipeline (BeautifulSoup + markdownify)
    wx_data = extract_wechat_article(html_content, fallback_title=fallback_title)
    if wx_data.get("is_wechat") and wx_data.get("markdown"):
        final_title = wx_data["title"]
        author = wx_data["author"]
        published = wx_data["published"]
        safe_title = _safe_filename_stem(final_title)

        img_urls = [item["url"] for item in wx_data["images"]]
        url_to_saved = await _localize_image_urls(
            urls=img_urls,
            page_url=url,
            safe_title=safe_title,
            storage=storage,
            target_folder=resolved_folder,
        )

        image_replacements = []
        for item in wx_data["images"]:
            saved_name = url_to_saved.get(item["url"])
            if saved_name:
                image_replacements.append((item["placeholder"], f"![](Attachments/{saved_name})"))
            else:
                image_replacements.append((item["placeholder"], f"![]({item['url']})"))

        body_text = finalize_wechat_markdown(
            body_md=wx_data["markdown"],
            code_blocks=wx_data["code_blocks"],
            image_replacements=image_replacements,
        )
        frontmatter = _build_frontmatter(
            title=final_title,
            author=author,
            source_url=url,
            saved_at=saved_at,
            published=published,
        )
        return {
            "title": final_title,
            "author": author,
            "published": published,
            "markdown": f"{frontmatter}{body_text}\n",
            "url": url,
        }

    # 2. Fallback pipeline for non-WeChat web pages
    extracted_text = trafilatura.extract(
        html_content,
        output_format="markdown",
        include_links=True,
        include_images=True,
        favor_recall=True,
    )
    metadata = trafilatura.extract_metadata(html_content)

    final_title = ""
    author = ""
    published = ""
    if metadata:
        if metadata.title:
            final_title = strip_zero_width(metadata.title).strip()
        if metadata.author:
            author = strip_zero_width(metadata.author).strip()
        if metadata.date:
            published = strip_zero_width(metadata.date).strip()
    if not final_title:
        final_title = _extract_html_title(html_content) or fallback_title or "未命名网页"

    body_text = strip_zero_width(extracted_text) if extracted_text else "（未能提取到正文文本）"
    safe_title = _safe_filename_stem(final_title)

    img_matches = list(re.finditer(r"!\[(.*?)\]\((https?://[^)\s]+)\)", body_text))
    if storage and img_matches:
        img_urls = [m.group(2) for m in img_matches]
        url_to_saved = await _localize_image_urls(
            urls=img_urls,
            page_url=url,
            safe_title=safe_title,
            storage=storage,
            target_folder=resolved_folder,
        )
        for old_url, new_filename in url_to_saved.items():
            escaped_url = re.escape(old_url)
            body_text = re.sub(
                rf"!\[(.*?)\]\({escaped_url}\)",
                rf"![](Attachments/{new_filename})",
                body_text,
            )

    body_text = re.sub(r"\n{3,}", "\n\n", body_text).strip()
    frontmatter = _build_frontmatter(
        title=final_title,
        author=author,
        source_url=url,
        saved_at=saved_at,
        published=published,
    )
    return {
        "title": final_title,
        "author": author,
        "published": published,
        "markdown": f"{frontmatter}# {final_title}\n\n{body_text}\n",
        "url": url,
    }
