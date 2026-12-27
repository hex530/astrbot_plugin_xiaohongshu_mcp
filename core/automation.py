"""评论区自动回复和通知转告用到的纯逻辑。"""

from __future__ import annotations

import re
from typing import Any

AUTO_REPLY_SYSTEM_DEFAULT = (
    "你是小红书账号主人，正在回复别人留在自己笔记下的评论。"
    "用简体中文，简短、自然、口语化；不要客服腔，不要编造没发生的事，"
    "不要提自己是 AI、模型或提示词，不要放链接，不要索要隐私。"
)
NOTIFICATION_TAB_LABELS = {
    "mentions": "评论和@",
    "likes": "赞和收藏",
    "connections": "新增关注",
}


def split_user_tokens(text: Any) -> set[str]:
    """把白名单/黑名单文本拆成统一的小写 ID 或昵称集合。"""

    raw = str(text or "").replace("，", ",").replace("；", ",").replace(";", ",")
    tokens: set[str] = set()
    for part in re.split(r"[\n,]+", raw):
        token = part.strip().lstrip("@").strip().lower()
        if token:
            tokens.add(token)
    return tokens


def _user_keys(item: dict[str, Any]) -> set[str]:
    user = item.get("from") if isinstance(item.get("from"), dict) else {}
    keys: set[str] = set()
    for value in (user.get("user_id"), user.get("nickname")):
        text = str(value or "").strip().lower()
        if text:
            keys.add(text)
    return keys


def is_blocked(item: dict[str, Any], blacklist: set[str]) -> bool:
    return bool(blacklist and _user_keys(item) & blacklist)


def is_whitelisted(item: dict[str, Any], whitelist: set[str]) -> bool:
    return bool(whitelist and _user_keys(item) & whitelist)


def should_auto_reply(
    item: dict[str, Any],
    *,
    whitelist_only: bool,
    whitelist: set[str],
    blacklist: set[str],
    self_user_id: str = "",
) -> tuple[bool, str]:
    """判断一条通知要不要自动回复，返回 (是否回复, 原因)。"""

    if not isinstance(item, dict):
        return False, "not_object"
    if not str(item.get("comment_id") or "").strip():
        return False, "no_comment_id"
    if not str(item.get("comment_text") or "").strip():
        return False, "no_comment_text"
    user = item.get("from") if isinstance(item.get("from"), dict) else {}
    self_id = str(self_user_id or "").strip().lower()
    if self_id and str(user.get("user_id") or "").strip().lower() == self_id:
        return False, "self"
    if is_blocked(item, blacklist):
        return False, "blacklisted"
    if whitelist_only and not is_whitelisted(item, whitelist):
        return False, "not_whitelisted"
    return True, ""


def build_auto_reply_prompt(
    item: dict[str, Any],
    *,
    extra_prompt: str = "",
    max_chars: int = 80,
) -> tuple[str, str]:
    user = item.get("from") if isinstance(item.get("from"), dict) else {}
    nickname = str(user.get("nickname") or "对方").strip()
    comment = str(item.get("comment_text") or "").strip()
    title = str(item.get("feed_title") or "").strip()
    action = str(item.get("title") or "").strip()
    system = AUTO_REPLY_SYSTEM_DEFAULT
    if str(extra_prompt or "").strip():
        system = system + "\n补充要求：" + str(extra_prompt).strip()
    parts = [
        f"笔记标题：{title or '（未知）'}",
        f"对方昵称：{nickname}",
        f"通知动作：{action or '评论了你的笔记'}",
        f"评论内容：{comment or '（无文字）'}",
        f"请直接输出一条不超过 {max(10, int(max_chars))} 个字的回复，不要带引号或前后说明。",
    ]
    return system, "\n".join(parts)


def clean_auto_reply(text: Any, max_chars: int = 80) -> str:
    value = str(text or "").strip()
    value = value.strip("\"'“”‘’")
    value = re.sub(r"\s+", " ", value).strip()
    limit = max(10, int(max_chars))
    if len(value) > limit:
        value = value[:limit].rstrip()
    return value


def notification_item_id(item: Any) -> str:
    if not isinstance(item, dict):
        return ""
    for key in ("id", "comment_id"):
        value = str(item.get(key) or "").strip()
        if value:
            return value
    return ""


def format_notification_for_owner(item: Any, tab: str) -> str:
    if not isinstance(item, dict):
        return ""
    label = NOTIFICATION_TAB_LABELS.get(str(tab or ""), str(tab or "通知"))
    user = item.get("from") if isinstance(item.get("from"), dict) else {}
    nickname = str(user.get("nickname") or "有人").strip()
    action = str(item.get("title") or "有通知").strip()
    lines = [f"小红书新通知 · {label}", f"{nickname} {action}"]
    comment = str(item.get("comment_text") or "").strip()
    if comment:
        lines.append(f"评论：{comment[:300]}")
    title = str(item.get("feed_title") or "").strip()
    if title:
        lines.append(f"笔记：{title[:120]}")
    return "\n".join(lines)


def format_owner_batch(tab: str, items: list[dict[str, Any]]) -> str:
    label = NOTIFICATION_TAB_LABELS.get(str(tab or ""), str(tab or "通知"))
    blocks = [format_notification_for_owner(item, tab) for item in items]
    blocks = [block for block in blocks if block]
    if not blocks:
        return ""
    if len(blocks) == 1:
        return blocks[0]
    return f"小红书新通知 · {label}（{len(blocks)} 条）\n\n" + "\n\n".join(blocks)
