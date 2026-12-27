"""主插件和浏览器平台适配器之间的窄桥：只找已经加载的小红书平台实例。"""

from __future__ import annotations

from typing import Any

FOLLOW_PLATFORM_NAME = "xiaohongshu"


def find_follow_platform(context: Any) -> Any | None:
    """找到能执行浏览器关注的平台适配器；找不到返回 None。"""

    manager = getattr(context, "platform_manager", None)
    if manager is None:
        return None

    getter = getattr(manager, "get_insts", None)
    if callable(getter):
        try:
            instances = getter()
        except Exception:
            instances = []
    else:
        instances = getattr(manager, "platform_insts", []) or []

    for instance in instances or []:
        try:
            meta = instance.meta()
        except Exception:
            continue
        if str(getattr(meta, "name", "")).strip().lower() != FOLLOW_PLATFORM_NAME:
            continue
        if callable(getattr(instance, "follow_user", None)):
            return instance
    return None
