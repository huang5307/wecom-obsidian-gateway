import re
from typing import Dict, Optional, Tuple

from core.storage.folder_rules import parse_folder_instruction

_LABEL_PREFIX_TOKENS = {
    "目录", "目錄", "文件夹", "文件夾", "资料夹", "資料夾", "分类", "分類", "第",
}


def parse_companion_instruction(text: str, alias_map: Dict) -> Tuple[Optional[str], Optional[str]]:
    """
    Parse a companion instruction into (canonical_folder | None, explicit_title | None).
    Supports natural spoken forms such as "一", "目錄1", "目录 1", "1-信息", "保存到二",
    and "<folder> <custom title>" (e.g. "2 架构笔记", "目录 1 架构笔记").
    """
    if not text:
        return None, None
    raw = text.strip()
    if not raw:
        return None, None

    clean_map = alias_map or {}

    # 1. Whole-string folder instruction (e.g. "1", "一", "目錄1", "1-信息收集", "存到目录二")
    whole_folder = parse_folder_instruction(raw, clean_map)
    if whole_folder:
        return whole_folder, None

    # 2. Split leading folder token + custom title (e.g. "1 架构笔记", "目录1 架构笔记", "2: 笔记")
    parts = re.split(r"[\s:：]+", raw, maxsplit=1)
    first_token = parts[0].strip()
    remaining = parts[1].strip() if len(parts) > 1 else None
    if remaining:
        hit = parse_folder_instruction(first_token, clean_map)
        if hit:
            return hit, remaining

    # 3. Handle spaced two-token folder prefix + title (e.g. "目录 1 架构笔记", "目錄 一 筆記")
    parts3 = re.split(r"[\s:：]+", raw, maxsplit=2)
    if len(parts3) == 3 and parts3[0].strip() in _LABEL_PREFIX_TOKENS:
        prefix_pair = f"{parts3[0].strip()} {parts3[1].strip()}"
        hit = parse_folder_instruction(prefix_pair, clean_map)
        if hit:
            return hit, parts3[2].strip() or None

    # 4. No folder matched -> treat full text as custom title
    return None, raw
