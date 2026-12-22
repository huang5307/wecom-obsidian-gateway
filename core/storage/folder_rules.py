"""Single source of truth for directory whitelist and natural-language folder routing."""

import re
from typing import Dict, Optional, Tuple

DEFAULT_FOLDER = "9-稍后处理"

ALLOWED_FOLDERS: Tuple[str, ...] = (
    "1-信息收集",
    "2-价值信息",
    "3-设计实施",
    "4-商务管理",
    "5-生活随笔",
    "6-内容记录",
    "9-稍后处理",
)

ALLOWED_FOLDER_SET = frozenset(ALLOWED_FOLDERS)

# Canonical spoken / shorthand synonyms for each whitelisted folder.
# Covers Arabic & full-width digits, Chinese numerals, Simplified & Traditional Chinese, and common aliases.
_FOLDER_SYNONYMS: Dict[str, Tuple[str, ...]] = {
    "1-信息收集": (
        "1", "一", "1-信息收集", "1-信息", "信息收集", "信息蒐集",
        "信息", "資訊", "资讯", "收集", "蒐集",
    ),
    "2-价值信息": (
        "2", "二", "2-价值信息", "2-价值", "2-價值", "价值信息",
        "價值資訊", "價值信息", "价值", "價值",
    ),
    "3-设计实施": (
        "3", "三", "3-设计实施", "3-设计", "3-設計", "3-实施", "3-實施",
        "设计实施", "設計實施", "设计", "設計", "实施", "實施",
    ),
    "4-商务管理": (
        "4", "四", "4-商务管理", "4-商务", "4-商務", "4-管理",
        "商务管理", "商務管理", "商务", "商務", "管理",
    ),
    "5-生活随笔": (
        "5", "五", "5-生活随笔", "5-生活", "5-随笔", "5-隨筆",
        "生活随笔", "生活隨筆", "生活", "随笔", "隨筆",
    ),
    "6-内容记录": (
        "6", "六", "6-内容记录", "6-内容", "6-內容", "6-记录", "6-記錄",
        "内容记录", "內容記錄", "内容", "內容", "记录", "記錄",
    ),
    "9-稍后处理": (
        "9", "九", "9-稍后处理", "9-稍後處理", "9-稍后", "9-稍後",
        "稍后处理", "稍後處理", "稍后", "稍後", "稍后再看", "稍後再看",
        "收件箱", "临时", "臨時", "暂存", "暫存", "待处理", "待處理",
        "inbox", "later",
    ),
}

_NUMBER_TO_FOLDER: Dict[str, str] = {
    "1": "1-信息收集", "一": "1-信息收集",
    "2": "2-价值信息", "二": "2-价值信息",
    "3": "3-设计实施", "三": "3-设计实施",
    "4": "4-商务管理", "四": "4-商务管理",
    "5": "5-生活随笔", "五": "5-生活随笔",
    "6": "6-内容记录", "六": "6-内容记录",
    "9": "9-稍后处理", "九": "9-稍后处理",
}

_SYNONYM_MAP: Dict[str, str] = {}
for _target, _terms in _FOLDER_SYNONYMS.items():
    for _term in _terms:
        _SYNONYM_MAP[_term.lower()] = _target

_FULLWIDTH_TRANS = str.maketrans({
    "０": "0", "１": "1", "２": "2", "３": "3", "４": "4",
    "５": "5", "６": "6", "７": "7", "８": "8", "９": "9",
    "－": "-", "—": "-", "–": "-", "＿": "-", "_": "-",
    "　": " ",
})

_PREFIX_RE = re.compile(
    r"^(?:请|請|帮我|幫我)?\s*"
    r"(?:保存到|归档到|歸檔到|归档至|歸檔至|转存到|轉存到|存到|放到|移到|存入|放入|归到|歸到|存|放)?\s*"
    r"(?:目录|目錄|文件夹|文件夾|资料夹|資料夾|分类|分類|第)?\s*"
)
_SUFFIX_RE = re.compile(
    r"\s*(?:目录|目錄|文件夹|文件夾|资料夹|資料夾|号|號)?\s*"
    r"(?:吧|啊|呀|哦|谢谢|謝謝|[。!！?？])*$"
)
_LEADING_NOISE_RE = re.compile(r"^[\s/\\•·\-*#>\u200b\ufeff\U00010000-\U0010ffff\u2600-\u27bf\ufe0f]+")
_TRAILING_NOISE_RE = re.compile(r"[\s/\u200b\ufeff]+$")
_NUM_SEP_LABEL_RE = re.compile(r"^([1234569一二三四五六九])[\s\-:：]*([\u4e00-\u9fa5a-zA-Z]+)$")
_INVALID_MARKERS = ("{", "}", "..", "\\")


def _normalize_candidate(raw: str) -> str:
    text = raw.translate(_FULLWIDTH_TRANS)
    text = _LEADING_NOISE_RE.sub("", text)
    text = _TRAILING_NOISE_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _exact_lookup(token: str, alias_map: Optional[Dict[str, str]] = None) -> Optional[str]:
    if not token:
        return None
    low = token.lower()
    compact = re.sub(r"\s+", "", low)

    if low in _SYNONYM_MAP:
        return _SYNONYM_MAP[low]
    if compact in _SYNONYM_MAP:
        return _SYNONYM_MAP[compact]

    if alias_map:
        for cand in (token, low, compact):
            target = alias_map.get(cand)
            if target in ALLOWED_FOLDER_SET:
                return target

    # Match "<number>[sep]<label>" only when both resolve to the SAME folder
    m = _NUM_SEP_LABEL_RE.match(token)
    if m:
        num_folder = _NUMBER_TO_FOLDER.get(m.group(1))
        label_folder = _SYNONYM_MAP.get(m.group(2).lower())
        if num_folder and label_folder and num_folder == label_folder:
            return num_folder

    return None


def parse_folder_instruction(raw: Optional[str], alias_map: Optional[Dict[str, str]] = None) -> Optional[str]:
    """
    Parse a user command into one of the 7 canonical folder names.
    Returns None if empty, unsafe (e.g. '{instruction}', '../'), or not a folder instruction.
    """
    if not raw or not isinstance(raw, str):
        return None
    if any(marker in raw for marker in _INVALID_MARKERS):
        return None

    cleaned = _normalize_candidate(raw)
    if not cleaned:
        return None

    # 1. Direct lookup (handles "1", "一", "1-信息收集", "1-信息", "信息收集", custom aliases)
    hit = _exact_lookup(cleaned, alias_map)
    if hit:
        return hit

    # 2. Strip conversational prefix / suffix ("目錄一", "保存到目录 1", "放到 3 吧", "第2目录")
    stripped = _PREFIX_RE.sub("", cleaned)
    stripped = _SUFFIX_RE.sub("", stripped).strip()
    if stripped and stripped != cleaned:
        hit = _exact_lookup(stripped, alias_map)
        if hit:
            return hit

    # 3. Also handle "<number> 目录" or "<label> 分类" where suffix alone should be stripped
    suffix_only = _SUFFIX_RE.sub("", cleaned).strip()
    if suffix_only and suffix_only != cleaned:
        hit = _exact_lookup(suffix_only, alias_map)
        if hit:
            return hit

    return None


def sanitize_default_folder(raw: Optional[str]) -> str:
    """Ensure the configured default folder is strictly inside the 7-folder whitelist."""
    if raw and isinstance(raw, str) and raw.strip().strip("/") in ALLOWED_FOLDER_SET:
        return raw.strip().strip("/")
    return DEFAULT_FOLDER


def resolve_target_folder(
    raw: Optional[str],
    default_folder: str = DEFAULT_FOLDER,
    alias_map: Optional[Dict[str, str]] = None,
) -> Tuple[str, str]:
    """
    Resolve a raw folder instruction strictly against ALLOWED_FOLDERS.
    Falls back to sanitized default_folder (default: '9-稍后处理') when unspecified or invalid.
    """
    safe_default = sanitize_default_folder(default_folder)
    if not raw or not isinstance(raw, str) or not raw.strip():
        return safe_default, "default_unspecified"
    matched = parse_folder_instruction(raw, alias_map=alias_map)
    if matched:
        return matched, "matched"
    return safe_default, "fallback_default"
