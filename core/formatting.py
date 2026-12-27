"""把 xiaohongshu-mcp 的响应整理成适合聊天和供 AI 读取的文字。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .links import build_note_link

CN_TZ = timezone(timedelta(hours=8))

NOTIFICATION_TAB_LABELS = {
    "mentions": "评论和@",
    "likes": "赞和收藏",
    "connections": "新增关注",
}


def _get(data: Any, *keys: str, default: Any = "") -> Any:
    if not isinstance(data, dict):
        return default
    for key in keys:
        value = data.get(key)
        if value not in (None, ""):
            return value
    return default


def _clip(text: Any, limit: int = 800) -> str:
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    return value[:limit].rstrip() + "..."


def _user_name(user: Any) -> str:
    if not isinstance(user, dict):
        return ""
    return str(_get(user, "nickname", "nickName", "name", default="")).strip()


def _one_line(text: Any, limit: int = 200) -> str:
    return _clip(" ".join(str(text or "").split()), limit)


def _to_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _unwrap_data(data: Any) -> dict[str, Any]:
    if isinstance(data, dict):
        nested = data.get("data")
        if isinstance(nested, dict):
            return nested
        return data
    return {}


def _fmt_time(value: Any) -> str:
    try:
        timestamp = float(value)
    except (TypeError, ValueError):
        return ""
    if timestamp <= 0:
        return ""
    if timestamp > 100_000_000_000:
        timestamp = timestamp / 1000.0
    try:
        return datetime.fromtimestamp(timestamp, tz=CN_TZ).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return ""


def _counts_line(info: Any) -> str:
    if not isinstance(info, dict):
        return ""
    parts: list[str] = []
    likes = _get(info, "likedCount", "liked_count")
    collects = _get(info, "collectedCount", "collected_count")
    comments = _get(info, "commentCount", "comment_count")
    shares = _get(info, "sharedCount", "shared_count")
    if likes:
        parts.append(f"赞 {likes}")
    if collects:
        parts.append(f"藏 {collects}")
    if comments:
        parts.append(f"评 {comments}")
    if shares:
        parts.append(f"转 {shares}")
    return " | ".join(parts)


def extract_feeds(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if not isinstance(data, dict):
        return []
    feeds = data.get("feeds")
    if feeds is None and isinstance(data.get("items"), list):
        feeds = data.get("items")
    if feeds is None and isinstance(data.get("data"), dict):
        nested = data["data"]
        feeds = nested.get("feeds") if isinstance(nested, dict) else None
    if isinstance(feeds, list):
        return [item for item in feeds if isinstance(item, dict)]
    return []


def extract_feed_identity(feed: Any) -> tuple[str, str] | None:
    if not isinstance(feed, dict):
        return None
    card = feed.get("noteCard") or feed.get("note_card") or {}
    feed_id = str(
        _get(feed, "id", "feed_id", "noteId", "note_id", default="")
        or _get(card, "noteId", "note_id", default="")
    ).strip()
    token = str(
        _get(feed, "xsecToken", "xsec_token", "token", default="")
        or _get(card, "xsecToken", "xsec_token", default="")
    ).strip()
    if not feed_id:
        return None
    return feed_id, token


def extract_feed_detail(data: Any) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """统一不同层级的详情响应，返回 feed_id、note、comments。"""

    if not isinstance(data, dict):
        return "", {}, {}
    feed_id = str(_get(data, "feed_id", "feedId", default="")).strip()
    inner = data
    nested = data.get("data")
    if isinstance(nested, dict) and ("note" in nested or "comments" in nested):
        inner = nested
    note = inner.get("note") if isinstance(inner.get("note"), dict) else {}
    comments = inner.get("comments") if isinstance(inner.get("comments"), dict) else {}
    if not feed_id:
        feed_id = str(_get(note, "noteId", "note_id", "id", default="")).strip()
    return feed_id, note, comments


def _feed_card(feed: dict[str, Any]) -> dict[str, Any]:
    card = feed.get("noteCard") or feed.get("note_card")
    return card if isinstance(card, dict) else {}


def _feed_title(feed: dict[str, Any]) -> str:
    card = _feed_card(feed)
    return str(
        _get(card, "displayTitle", "display_title", "title", default="")
        or _get(feed, "title", default="")
    ).strip()


def _feed_author(feed: dict[str, Any]) -> str:
    card = _feed_card(feed)
    return _user_name(card.get("user") or feed.get("user") or {})


def format_search_results(data: Any, keyword: str, *, limit: int = 8) -> str:
    feeds = extract_feeds(data)
    if not feeds:
        return f"没搜到「{keyword}」相关的结果。"

    total = _get(data, "count", default="") if isinstance(data, dict) else ""
    shown = feeds[: max(1, min(int(limit or 8), 20))]
    total_text = f"共 {total} 条，" if total not in ("", None) else ""
    lines = [f"「{keyword}」搜索结果（{total_text}显示 {len(shown)} 条）"]
    for index, feed in enumerate(shown, 1):
        card = _feed_card(feed)
        title = _clip(_feed_title(feed) or "（无标题）", 80)
        author = _feed_author(feed)
        info = card.get("interactInfo") or card.get("interact_info") or {}
        counts = _counts_line(info)
        identity = extract_feed_identity(feed)
        link = build_note_link(*identity, xsec_source="pc_search") if identity else ""
        lines.append(f"{index}. {title}")
        detail_parts = []
        if author:
            detail_parts.append(f"作者：{author}")
        if counts:
            detail_parts.append(counts)
        if detail_parts:
            lines.append("   " + " | ".join(detail_parts))
        if link:
            lines.append(f"   {link}")
    if len(feeds) > len(shown):
        lines.append(f"还有 {len(feeds) - len(shown)} 条未显示。")
    return "\n".join(lines)


def format_note_detail(data: Any) -> str:
    feed_id, note, _ = extract_feed_detail(data)
    if not note:
        return "没读到笔记详情，可能链接失效或笔记不可见。"

    title = _clip(_get(note, "title", default="") or "（无标题）", 120)
    author = _user_name(note.get("user"))
    info = note.get("interactInfo") or note.get("interact_info") or {}
    counts = _counts_line(info)
    note_type = "视频" if note.get("video") else "图文"
    images = note.get("imageList") or note.get("image_list") or []
    image_count = len(images) if isinstance(images, list) else 0
    time_text = _fmt_time(_get(note, "time", default=""))
    ip_location = _get(note, "ipLocation", "ip_location", default="")

    lines = [f"标题：{title}"]
    meta: list[str] = []
    if author:
        meta.append(f"作者：{author}")
    meta.append(f"类型：{note_type}")
    if counts:
        meta.append(counts)
    if meta:
        lines.append(" | ".join(meta))
    extra: list[str] = []
    if image_count:
        extra.append(f"图片 {image_count} 张")
    if time_text:
        extra.append(f"时间 {time_text}")
    if ip_location:
        extra.append(f"IP {ip_location}")
    if extra:
        lines.append(" | ".join(extra))

    desc = _clip(_get(note, "desc", "description", default=""), 1200)
    lines.append("正文：")
    lines.append(desc if desc else "（没有正文）")

    token = str(_get(note, "xsecToken", "xsec_token", default="")).strip()
    note_id = feed_id or str(_get(note, "noteId", "note_id", default="")).strip()
    if note_id:
        link = build_note_link(note_id, token, xsec_source="pc_share")
        if link:
            lines.append(f"链接：{link}")
    if isinstance(info, dict) and note_type == "视频":
        video = note.get("video")
        if isinstance(video, dict):
            duration = _get(video.get("capa") or {}, "duration", default="")
            if duration not in ("", None):
                lines.append(f"视频时长：{duration} 秒")
    return "\n".join(lines)


def format_comments(data: Any, *, limit: int = 8, include_ids: bool = False) -> str:
    _, note, comments = extract_feed_detail(data)
    items = comments.get("list") if isinstance(comments, dict) else None
    if not isinstance(items, list) or not items:
        return "这篇笔记暂时没有可读取的评论。"

    title = _get(note, "title", default="")
    shown = items[: max(1, min(int(limit or 8), 30))]
    header = f"《{title}》评论（显示 {len(shown)} 条）" if title else f"评论（显示 {len(shown)} 条）"
    lines = [header]
    for index, comment in enumerate(shown, 1):
        if not isinstance(comment, dict):
            continue
        author = _user_name(comment.get("userInfo") or comment.get("user_info") or comment.get("user") or {})
        content = _clip(comment.get("content", ""), 300)
        like_count = _get(comment, "likeCount", "like_count", default="")
        suffix = f"（赞 {like_count}）" if like_count else ""
        id_text = f" [ID:{comment.get('id')}]" if include_ids and comment.get("id") else ""
        lines.append(f"{index}. {author or '匿名'}：{content}{suffix}{id_text}")
        sub_comments = comment.get("subComments") or comment.get("sub_comments") or []
        if isinstance(sub_comments, list):
            for sub in sub_comments[:2]:
                if isinstance(sub, dict):
                    sub_author = _user_name(sub.get("userInfo") or sub.get("user_info") or {})
                    sub_content = _clip(sub.get("content", ""), 160)
                    lines.append(f"   回复 {sub_author or '匿名'}：{sub_content}")
    if isinstance(comments, dict) and comments.get("hasMore"):
        lines.append("还有更多评论未加载。")
    return "\n".join(lines)


def format_notification_unread(data: Any) -> str:
    payload = _unwrap_data(data)
    if not any(key in payload for key in ("mentions", "likes", "connections", "unread")):
        return "通知未读数没读出来，服务返回的格式不对。"
    mentions = _to_int(payload.get("mentions"))
    likes = _to_int(payload.get("likes"))
    connections = _to_int(payload.get("connections"))
    if "unread" in payload and payload.get("unread") not in (None, ""):
        total = _to_int(payload.get("unread"))
    else:
        total = mentions + likes + connections
    line = (
        f"通知未读：评论和@ {mentions}，赞和收藏 {likes}，"
        f"新增关注 {connections}（总计 {total}）。"
    )
    if mentions + likes + connections == 0:
        return line + "\n三个分区都没有未读通知。"
    return line + "\n看具体内容用 /小红书通知 <分区> <数量>；查看列表会把那个分区标成已读。"


def format_notifications(data: Any, *, tab: str = "", limit: int = 10) -> str:
    payload = _unwrap_data(data)
    raw_tab = str(tab or payload.get("tab") or "mentions").strip().lower()
    label = NOTIFICATION_TAB_LABELS.get(raw_tab, raw_tab or "通知")
    items = payload.get("items")
    if not isinstance(items, list):
        items = []
    try:
        shown_limit = max(1, min(int(limit), 30))
    except (TypeError, ValueError):
        shown_limit = 10
    shown = [item for item in items if isinstance(item, dict)][:shown_limit]
    filtered = _to_int(payload.get("filtered"))

    header = f"小红书通知 · {label}（显示 {len(shown)} 条）"
    if filtered:
        header += f"，过滤 {filtered} 条不可见"
    lines = [header]
    if not shown:
        lines.append("这个分区暂时没有可见通知。")
    for index, item in enumerate(shown, 1):
        nickname = _user_name(item.get("from") or {}) or "有人"
        action = _one_line(item.get("title"), 60) or "有通知"
        comment = _one_line(item.get("comment_text"), 160)
        feed_title = _one_line(item.get("feed_title"), 80)
        headline = f"{index}. {nickname} {action}"
        if comment:
            headline += f"：{comment}"
        lines.append(headline)

        meta: list[str] = []
        if feed_title:
            meta.append(f"内容：{feed_title}")
        comment_id = str(_get(item, "comment_id", default="")).strip()
        if comment_id:
            meta.append(f"评论ID：{comment_id}")
            meta.append("已赞" if bool(item.get("liked")) else "未赞")
        time_text = _fmt_time(item.get("time"))
        if time_text:
            meta.append(time_text)
        if meta:
            lines.append("   " + " · ".join(meta))

        feed_id = str(_get(item, "feed_id", default="")).strip()
        feed_token = str(_get(item, "feed_xsec_token", default="")).strip()
        if feed_id and feed_token:
            link = build_note_link(feed_id, feed_token)
            if link:
                lines.append(f"   链接：{link}")

    lines.append(f"查看列表会把「{label}」分区标成已读；只想看未读用 /小红书未读。")
    return "\n".join(lines)


def format_user_profile(
    data: Any, *, is_me: bool = False, limit: int = 5
) -> str:
    """把用户主页/我的主页整理成聊天文本。"""

    payload = _unwrap_data(data)
    info = payload.get("userBasicInfo") or payload.get("basicInfo") or {}
    if not isinstance(info, dict):
        info = {}
    nickname = _one_line(info.get("nickname") or info.get("nickName") or "", 80)
    red_id = _one_line(info.get("redId") or info.get("red_id") or "", 80)
    desc = _clip(" ".join(str(info.get("desc") or "").split()), 500)
    ip_location = _one_line(info.get("ipLocation") or info.get("ip_location") or "", 80)
    if not nickname and not red_id and not payload.get("interactions") and not payload.get("feeds"):
        return "没读到主页信息，可能链接失效或主页不可见。"

    title = "我的小红书主页" if is_me else "小红书用户主页"
    lines = [title]
    if nickname:
        suffix = f"（小红书号：{red_id}）" if red_id else ""
        lines.append(f"{nickname}{suffix}")
    elif red_id:
        lines.append(f"小红书号：{red_id}")
    if desc:
        lines.append(f"简介：{desc}")
    if ip_location:
        lines.append(f"地区：{ip_location}")

    interactions = payload.get("interactions")
    if isinstance(interactions, list):
        stats: list[str] = []
        for item in interactions:
            if not isinstance(item, dict):
                continue
            name = _one_line(item.get("name") or item.get("type") or "", 40)
            count = _one_line(item.get("count") or "", 40)
            if name and count:
                stats.append(f"{name} {count}")
        if stats:
            lines.append(" | ".join(stats))

    feeds = extract_feeds(payload)
    try:
        shown_limit = max(1, min(int(limit), 20))
    except (TypeError, ValueError):
        shown_limit = 5
    shown = feeds[:shown_limit]
    if shown:
        lines.append(f"笔记（显示 {len(shown)} 条）：")
        for index, feed in enumerate(shown, 1):
            title_text = _clip(_feed_title(feed) or "（无标题）", 100)
            lines.append(f"{index}. {title_text}")
            card = _feed_card(feed)
            info_card = card.get("interactInfo") or card.get("interact_info") or {}
            counts = _counts_line(info_card)
            if counts:
                lines.append(f"   {counts}")
            identity = extract_feed_identity(feed)
            if identity:
                link = build_note_link(*identity)
                if link:
                    lines.append(f"   {link}")
    else:
        lines.append("主页暂时没有可见笔记。")
    return "\n".join(lines)


def notification_items_for_ui(
    data: Any, *, tab: str = "", limit: int = 10
) -> dict[str, Any]:
    """给新版面板的通知列表返回结构化的条目，不暴露分享令牌。"""

    payload = _unwrap_data(data)
    raw_tab = str(tab or payload.get("tab") or "mentions").strip().lower()
    try:
        shown_limit = max(1, min(int(limit), 30))
    except (TypeError, ValueError):
        shown_limit = 10
    items = payload.get("items") if isinstance(payload.get("items"), list) else []
    normalized: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if len(normalized) >= shown_limit:
            break
        user = item.get("from") if isinstance(item.get("from"), dict) else {}
        normalized.append(
            {
                "id": str(item.get("id") or "").strip(),
                "type": str(item.get("type") or "").strip(),
                "title": _one_line(item.get("title"), 80),
                "time": _to_int(item.get("time")),
                "from": {
                    "user_id": str(user.get("user_id") or "").strip(),
                    "nickname": _user_name(user),
                },
                "comment_id": str(item.get("comment_id") or "").strip(),
                "comment_text": _clip(item.get("comment_text") or "", 500),
                "liked": bool(item.get("liked")),
                "feed_id": str(item.get("feed_id") or "").strip(),
                "feed_title": _one_line(item.get("feed_title"), 120),
            }
        )
    return {
        "tab": raw_tab,
        "filtered": _to_int(payload.get("filtered")),
        "items": normalized,
    }


def format_action_result(data: Any, *, default: str = "操作完成") -> str:
    if isinstance(data, dict):
        if data.get("success") is False:
            message = _get(data, "message", "error", "detail", default="操作失败")
            return f"操作失败：{_clip(message, 400)}"
        message = _get(data, "message", "msg", default="")
        if message:
            return str(message)
    return default


def format_follow_result(result: Any) -> str:
    if not isinstance(result, dict):
        return "关注请求已提交，但结果没确认。"
    status = str(result.get("status") or "").strip()
    user_id = str(result.get("user_id") or "").strip()
    nickname = str(result.get("nickname") or "").strip()
    if nickname and user_id and nickname != user_id:
        label = f"{nickname}（{user_id}）"
    else:
        label = nickname or user_id or "该用户"

    if status == "followed":
        return f"已关注 {label}。"
    if status == "already_following":
        return f"已经关注过 {label}。"
    if status == "followed_unverified":
        return (
            f"关注请求已经提交给 {label}，但页面暂时没确认。"
            "先别重复点，去小红书主页看看。"
        )
    return "关注请求已提交，但结果没确认。"


def format_publish_result(data: Any, *, title: str, image_count: int) -> str:
    if isinstance(data, dict) and data.get("success") is False:
        return format_action_result(data, default="发布失败")
    message = format_action_result(data, default="")
    if message and message != "操作完成":
        if message.startswith("发布") or "成功" in message:
            return message
        return f"发布成功：{message}"
    if title:
        return f"发布成功：{title}（图片 {image_count} 张）"
    return "发布成功"


def format_video_publish_result(data: Any, *, title: str) -> str:
    if isinstance(data, dict) and data.get("success") is False:
        return format_action_result(data, default="视频发布失败")
    message = format_action_result(data, default="")
    if message and message != "操作完成":
        if message.startswith("视频") or "成功" in message:
            return message
        return f"视频发布成功：{message}"
    clean_title = str(title or "").strip()
    if clean_title:
        return f"视频发布成功：{clean_title}"
    return "视频发布成功"
