"""把聊天指令里的原始文本拆成参数。"""

from __future__ import annotations

import re

from .links import extract_url

URL_TAIL_STRIP = " \t\r\n,，;；:：。.、"


def strip_command(raw: str, command_name: str) -> str:
    """从原始消息里去掉指令名，保留后面的全部文本。"""

    text = str(raw or "").strip()
    if not text:
        return ""
    index = text.find(command_name)
    if index == -1:
        return text
    return text[index + len(command_name) :].strip()


def split_trailing_count(text: str, *, default: int, maximum: int) -> tuple[str, int]:
    """把结尾的 1~maximum 数字拆成数量，其余保留为文本。"""

    value = str(text or "").strip()
    match = re.search(r"^(.*\S)\s+(\d{1,2})$", value, re.DOTALL)
    if match:
        count = int(match.group(2))
        if 1 <= count <= maximum:
            return match.group(1).strip(), count
    return value, default


def parse_search_args(raw: str, *, default: int = 8, maximum: int = 15) -> tuple[str, int]:
    text = str(raw or "").strip()
    if not text:
        raise ValueError("用法：/小红书搜索 <关键词> [数量]")
    keyword, count = split_trailing_count(text, default=default, maximum=maximum)
    if not keyword:
        raise ValueError("关键词不能为空")
    return keyword, count


SEARCH_FILTERS = {
    "sort_by": {
        "label": "排序",
        "aliases": ("排序", "sort_by", "sort"),
        "values": ("综合", "最新", "最多点赞", "最多评论", "最多收藏"),
    },
    "note_type": {
        "label": "类型",
        "aliases": ("类型", "note_type", "type"),
        "values": ("不限", "视频", "图文"),
    },
    "publish_time": {
        "label": "时间",
        "aliases": ("时间", "publish_time", "time"),
        "values": ("不限", "一天内", "一周内", "半年内"),
    },
    "search_scope": {
        "label": "范围",
        "aliases": ("范围", "search_scope", "scope"),
        "values": ("不限", "已看过", "未看过", "已关注"),
    },
    "location": {
        "label": "位置",
        "aliases": ("位置", "location"),
        "values": ("不限", "同城", "附近"),
    },
}


def _search_filter_key(raw: str) -> str:
    key = str(raw or "").strip().lower()
    for name, spec in SEARCH_FILTERS.items():
        if key in {alias.lower() for alias in spec["aliases"]}:
            return name
    return ""


def normalize_search_filters(values: dict[str, str] | None) -> dict[str, str]:
    """校验 AI 工具传来的筛选条件；空和“不限”都视为不筛选。"""

    if not isinstance(values, dict):
        return {}
    result: dict[str, str] = {}
    for key, spec in SEARCH_FILTERS.items():
        raw = str(values.get(key) or "").strip()
        if not raw or raw == "不限":
            continue
        if raw not in spec["values"]:
            raise ValueError(
                f"{spec['label']}只能是：" + "、".join(spec["values"]) + "。"
            )
        result[key] = raw
    return result


def parse_search_filter_args(
    raw: str,
    *,
    default: int = 8,
    maximum: int = 15,
) -> tuple[str, int, dict[str, str]]:
    """解析搜索关键词、数量和可选的 排序= / 类型= / 时间= / 范围= / 位置= 条件。"""

    text = str(raw or "").strip()
    if not text:
        raise ValueError(
            "用法：/小红书搜索 <关键词> [数量] [排序=最新] [类型=视频] [时间=一周内] [范围=未看过] [位置=同城]"
        )
    tokens = text.split()
    kept: list[str] = []
    filters: dict[str, str] = {}
    for token in tokens:
        normalized = token.replace("＝", "=")
        if "=" not in normalized:
            kept.append(token)
            continue
        raw_key, raw_value = normalized.split("=", 1)
        key = _search_filter_key(raw_key)
        if not key:
            kept.append(token)
            continue
        value = raw_value.strip()
        spec = SEARCH_FILTERS[key]
        if value not in spec["values"]:
            raise ValueError(
                f"{spec['label']}只能是：" + "、".join(spec["values"]) + "。"
            )
        filters[key] = value
    keyword, count = split_trailing_count(
        " ".join(kept).strip(), default=default, maximum=maximum
    )
    if not keyword:
        raise ValueError("关键词不能为空")
    return keyword, count, filters


def extract_link_and_tail(raw: str) -> tuple[str, str]:
    """取出链接，并返回链接后面的文字。

    分享文案里的链接不一定在最前面，所以取链接后面的内容，前面那截宣传语丢掉。
    """

    text = str(raw or "").strip()
    if not text:
        raise ValueError("请提供小红书链接")
    url = extract_url(text)
    index = text.find(url)
    tail = text[index + len(url) :] if index != -1 else ""
    return url, tail.lstrip(URL_TAIL_STRIP).strip()


def parse_comment_args(raw: str) -> tuple[str, str]:
    url, tail = extract_link_and_tail(raw)
    if not tail:
        raise ValueError("用法：/小红书评 <链接> <评论内容>")
    return url, tail


def parse_rounds(raw: str, *, default: int = 5, maximum: int = 15) -> int:
    text = str(raw or "").strip()
    if not text:
        return default
    try:
        rounds = int(text.split()[0])
    except (TypeError, ValueError):
        return default
    return max(1, min(rounds, maximum))


def parse_link_and_count(
    raw: str,
    *,
    default: int = 8,
    maximum: int = 15,
) -> tuple[str, int]:
    url, tail = extract_link_and_tail(raw)
    if tail:
        match = re.fullmatch(r"(\d{1,2})", tail)
        if match:
            count = int(match.group(1))
            if 1 <= count <= maximum:
                return url, count
    return url, default


NOTIFICATION_TAB_ALIASES = {
    "": "mentions",
    "mentions": "mentions",
    "mention": "mentions",
    "comment": "mentions",
    "comments": "mentions",
    "评论": "mentions",
    "评论和@": "mentions",
    "评论和艾特": "mentions",
    "@": "mentions",
    "@我": "mentions",
    "likes": "likes",
    "like": "likes",
    "赞": "likes",
    "赞藏": "likes",
    "赞和收藏": "likes",
    "赞与收藏": "likes",
    "收藏": "likes",
    "connections": "connections",
    "connection": "connections",
    "follow": "connections",
    "follows": "connections",
    "关注": "connections",
    "新增关注": "connections",
    "新关注": "connections",
    "新增粉丝": "connections",
}


def normalize_notification_tab(raw: str) -> str:
    """把通知分区写法归一成服务端的 mentions / likes / connections。"""

    value = str(raw or "").strip().lower()
    tab = NOTIFICATION_TAB_ALIASES.get(value)
    if tab:
        return tab
    raise ValueError("通知分区只能是：评论和@、赞和收藏、新增关注；只看未读数用 /小红书未读。")


def parse_notification_args(
    raw: str,
    *,
    default_limit: int = 10,
    maximum: int = 30,
) -> tuple[str, int]:
    """解析 /小红书通知 [分区] [数量]。默认看评论和@，默认 10 条。"""

    text = str(raw or "").strip()
    if not text:
        return "mentions", default_limit

    parts = text.split()
    tab = "mentions"
    if parts[0].isdigit():
        count = max(1, min(int(parts[0]), maximum))
        if len(parts) > 1:
            raise ValueError("用法：/小红书通知 [分区] [数量]")
        return tab, count

    tab = normalize_notification_tab(parts[0])
    if len(parts) == 1:
        return tab, default_limit
    if len(parts) > 2 or not parts[1].isdigit():
        raise ValueError("通知数量要写数字，1 到 30。")
    count = max(1, min(int(parts[1]), maximum))
    return tab, count


def parse_notification_reply_args(raw: str) -> tuple[str, str]:
    """解析 /小红书回复通知 <评论ID> <内容>。"""

    text = str(raw or "").strip()
    parts = text.split(None, 1)
    if len(parts) < 2:
        raise ValueError("用法：/小红书回复通知 <评论ID> <回复内容>")
    comment_id = parts[0].strip()
    content = parts[1].strip()
    if not comment_id or not content:
        raise ValueError("用法：/小红书回复通知 <评论ID> <回复内容>")
    return comment_id, content


def parse_comment_id(raw: str, usage: str = "") -> str:
    text = str(raw or "").strip()
    if not text:
        raise ValueError(usage or "需要评论 ID。")
    parts = text.split()
    if len(parts) != 1:
        raise ValueError(usage or "一次只处理一个评论 ID。")
    return parts[0]


def parse_profile_tab(raw: str) -> str:
    value = str(raw or "").strip().lower()
    if value in ("", "note", "notes", "笔记"):
        return "note"
    if value in ("fav", "favorites", "收藏"):
        return "fav"
    if value in ("liked", "likes", "点赞"):
        return "liked"
    raise ValueError("主页分区只能是：笔记、收藏、点赞。")


def parse_video_publish_args(
    raw: str,
    *,
    video_attached: bool = False,
) -> tuple[str, str, str]:
    """解析 /小红书视频。

    - 消息里已经带了视频：/小红书视频 标题 | 正文
    - 没有带视频：/小红书视频 <视频链接或主服务可读路径> 标题 | 正文
    标题和正文用 | 或 ｜ 隔开；没有 | 时允许用换行隔开第一行标题和后面的正文。
    """

    text = str(raw or "").strip()
    if video_attached:
        usage = "用法：/小红书视频 <标题> | <正文>（视频要和指令放在同一条消息里）"
    else:
        usage = (
            "用法：/小红书视频 <视频链接或主服务能读到的路径> <标题> | <正文>；"
            "消息里带视频时，直接用 /小红书视频 <标题> | <正文>"
        )
    if not text:
        raise ValueError(usage)

    source = ""
    rest = text
    if not video_attached:
        parts = text.split(None, 1)
        if len(parts) < 2:
            raise ValueError(usage)
        source, rest = parts[0].strip(), parts[1].strip()
        if not rest:
            raise ValueError(usage)

    normalized = rest.replace("｜", "|")
    if "|" in normalized:
        title, content = normalized.split("|", 1)
    elif "\n" in normalized:
        title, content = normalized.split("\n", 1)
    else:
        raise ValueError("标题和正文要用 | 隔开，例如：标题 | 正文")

    title = title.strip()
    content = content.strip()
    if not title or not content:
        raise ValueError("标题和正文都不能为空。")
    return source, title, content
