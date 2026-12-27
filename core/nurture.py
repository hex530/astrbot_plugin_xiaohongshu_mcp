"""单账号低频浏览养号。所有操作都走 xiaohongshu-mcp。"""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Any

from .formatting import extract_feed_identity, extract_feeds
from .service import XhsServiceClient

logger = logging.getLogger("astrbot_plugin_xiaohongshu.nurture")


def _feed_flags(feed: Any) -> tuple[bool, bool]:
    if not isinstance(feed, dict):
        return False, False
    card = feed.get("noteCard") or feed.get("note_card") or {}
    info = card.get("interactInfo") or card.get("interact_info") or {}
    if not isinstance(info, dict):
        return False, False
    return bool(info.get("liked")), bool(info.get("collected"))


def _action_succeeded(data: Any) -> bool:
    return not (isinstance(data, dict) and data.get("success") is False)


async def run_browse(
    client: XhsServiceClient,
    lock: asyncio.Lock,
    *,
    rounds: int = 5,
    wait_seconds: float = 6.0,
    like_prob: float = 0.2,
    collect_prob: float = 0.15,
    rng: random.Random | None = None,
) -> dict[str, Any]:
    """取一次推荐流，逐条打开详情，按概率点赞/收藏。"""

    rng = rng or random.Random()
    limit = max(1, min(int(rounds or 5), 30))
    wait_seconds = max(0.0, min(float(wait_seconds or 0), 120.0))
    like_prob = max(0.0, min(float(like_prob or 0), 1.0))
    collect_prob = max(0.0, min(float(collect_prob or 0), 1.0))

    async with lock:
        data = await client.list_feeds()

    feeds = extract_feeds(data)
    if not feeds:
        return {
            "views": 0,
            "likes": 0,
            "collects": 0,
            "skipped": 0,
            "failed": 0,
            "last_error": "推荐流暂时为空，没有可浏览的内容",
        }

    rng.shuffle(feeds)
    selected = feeds[:limit]
    result = {
        "views": 0,
        "likes": 0,
        "collects": 0,
        "skipped": 0,
        "failed": 0,
        "last_error": "",
    }

    for index, feed in enumerate(selected):
        identity = extract_feed_identity(feed)
        if not identity or not identity[1]:
            result["skipped"] += 1
            continue
        feed_id, xsec_token = identity
        liked, collected = _feed_flags(feed)

        try:
            async with lock:
                await client.get_feed_detail(feed_id, xsec_token)
                result["views"] += 1

                if not liked and rng.random() < like_prob:
                    liked_data = await client.like_feed(feed_id, xsec_token)
                    if _action_succeeded(liked_data):
                        result["likes"] += 1

                if not collected and rng.random() < collect_prob:
                    collected_data = await client.favorite_feed(feed_id, xsec_token)
                    if _action_succeeded(collected_data):
                        result["collects"] += 1
        except Exception as exc:
            result["failed"] += 1
            result["last_error"] = str(exc)
            logger.warning("浏览笔记 %s 失败：%s", feed_id, exc)

        if index < len(selected) - 1 and wait_seconds:
            await asyncio.sleep(wait_seconds)

    return result
