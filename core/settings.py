"""插件配置读取、校验和保存。"""

from __future__ import annotations

import math
from typing import Any
from urllib.parse import urlparse

DEFAULT_SERVICE_URL = "http://172.18.0.1:18060"
DEFAULT_VIDEO_SERVICE_DATA_DIR = "/opt/astrbot/data"
DEFAULT_AI_ACTIONS = "search,publish,interact,browse"
AI_ACTION_NAMES = ("search", "publish", "interact", "browse")
AI_ACTION_LABELS = {
    "search": "搜索",
    "publish": "发布",
    "interact": "互动",
    "browse": "养号",
}
MIN_AUTO_NURTURE_INTERVAL = 600
DEFAULT_REQUEST_TIMEOUT = 90.0
DEFAULT_PUBLISH_TIMEOUT = 600.0
DEFAULT_AUTOMATION_POLL_SECONDS = 300
DEFAULT_AUTO_REPLY_DAILY_LIMIT = 20
DEFAULT_AUTO_REPLY_MAX_CHARS = 80
NOTIFICATION_TAB_NAMES = ("mentions", "likes", "connections")
DEFAULT_OWNER_NOTIFY_TABS = "mentions"
ALLOWED_PUBLISH_VISIBILITY = ("公开可见", "仅自己可见", "仅互关好友可见")
DEFAULT_ACTIVITY_RETENTION_DAYS = 30

_MISSING = object()


def _cfg_value(cfg: Any, key: str, default: Any = None) -> Any:
    if isinstance(cfg, dict):
        return cfg.get(key, default)
    try:
        return cfg.get(key, default)
    except Exception:
        return getattr(cfg, key, default)


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value != 0
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on", "是", "开"):
        return True
    if text in ("0", "false", "no", "off", "否", "关", ""):
        return False
    return default


def _as_int(
    value: Any,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    if minimum is not None:
        number = max(minimum, number)
    if maximum is not None:
        number = min(maximum, number)
    return number


def _as_float(
    value: Any,
    default: float,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    if not math.isfinite(number):
        number = default
    if minimum is not None:
        number = max(minimum, number)
    if maximum is not None:
        number = min(maximum, number)
    return number


def normalize_ai_actions(value: Any, *, strict: bool = False) -> list[str]:
    """把逗号字符串或列表整理成动作名列表。

    strict=True 时遇到不认识的动作会抛出 ValueError；读配置时则忽略不认识的值。
    """

    if isinstance(value, (list, tuple, set)):
        raw_items = [str(item) for item in value]
    else:
        raw_items = str(value or "").replace("，", ",").split(",")

    actions: list[str] = []
    for raw in raw_items:
        action = str(raw).strip().lower()
        if not action:
            continue
        if action not in AI_ACTION_NAMES:
            if strict:
                names = "、".join(AI_ACTION_NAMES)
                raise ValueError(f"不认识的 AI 动作「{action}」，可用：{names}。")
            continue
        if action not in actions:
            actions.append(action)
    return actions


def normalize_notification_tabs(value: Any, *, strict: bool = False) -> list[str]:
    """把逗号字符串或列表整理成通知分区列表，统一成固定顺序。"""

    if isinstance(value, (list, tuple, set)):
        raw_items = [str(item) for item in value]
    else:
        raw_items = str(value or "").replace("，", ",").split(",")

    seen: set[str] = set()
    for raw in raw_items:
        tab = str(raw).strip().lower()
        if not tab:
            continue
        if tab not in NOTIFICATION_TAB_NAMES:
            if strict:
                names = "、".join(NOTIFICATION_TAB_NAMES)
                raise ValueError(f"不认识的通知分区「{tab}」，可用：{names}。")
            continue
        seen.add(tab)
    return [tab for tab in NOTIFICATION_TAB_NAMES if tab in seen]


def read_settings(cfg: Any) -> dict[str, Any]:
    """返回面板需要的当前配置，不返回服务令牌原文。"""

    ai_actions = normalize_ai_actions(
        _cfg_value(cfg, "ai_actions", DEFAULT_AI_ACTIONS)
    )
    service_url = str(
        _cfg_value(cfg, "service_url", DEFAULT_SERVICE_URL) or DEFAULT_SERVICE_URL
    ).strip()
    token = str(_cfg_value(cfg, "service_token", "") or "").strip()
    notify_tabs = normalize_notification_tabs(
        _cfg_value(cfg, "owner_notify_tabs", DEFAULT_OWNER_NOTIFY_TABS)
    )
    publish_visibility = str(
        _cfg_value(cfg, "publish_default_visibility", "公开可见") or "公开可见"
    ).strip()
    if publish_visibility not in ALLOWED_PUBLISH_VISIBILITY:
        publish_visibility = "公开可见"
    return {
        "ai_enabled": _as_bool(_cfg_value(cfg, "ai_enabled", True), True),
        "ai_actions": ai_actions,
        "nurture_enabled": _as_bool(
            _cfg_value(cfg, "nurture_enabled", True), True
        ),
        "nurture_auto": _as_bool(_cfg_value(cfg, "nurture_auto", False), False),
        "nurture_interval": _as_int(
            _cfg_value(cfg, "nurture_interval", 3600),
            3600,
            minimum=MIN_AUTO_NURTURE_INTERVAL,
        ),
        "nurture_rounds": _as_int(
            _cfg_value(cfg, "nurture_rounds", 5), 5, minimum=1, maximum=15
        ),
        "nurture_wait": _as_int(
            _cfg_value(cfg, "nurture_wait", 6), 6, minimum=1, maximum=120
        ),
        "nurture_like_prob": _as_float(
            _cfg_value(cfg, "nurture_like_prob", 0.2),
            0.2,
            minimum=0.0,
            maximum=1.0,
        ),
        "nurture_collect_prob": _as_float(
            _cfg_value(cfg, "nurture_collect_prob", 0.15),
            0.15,
            minimum=0.0,
            maximum=1.0,
        ),
        "service_url": service_url,
        "service_token_configured": bool(token),
        "request_timeout": _as_float(
            _cfg_value(cfg, "request_timeout", DEFAULT_REQUEST_TIMEOUT),
            DEFAULT_REQUEST_TIMEOUT,
            minimum=5.0,
        ),
        "publish_timeout": _as_float(
            _cfg_value(cfg, "publish_timeout", DEFAULT_PUBLISH_TIMEOUT),
            DEFAULT_PUBLISH_TIMEOUT,
            minimum=30.0,
        ),
        "video_service_data_dir": str(
            _cfg_value(
                cfg,
                "video_service_data_dir",
                DEFAULT_VIDEO_SERVICE_DATA_DIR,
            )
            or ""
        ).strip(),
        "automation_poll_seconds": _as_int(
            _cfg_value(cfg, "automation_poll_seconds", DEFAULT_AUTOMATION_POLL_SECONDS),
            DEFAULT_AUTOMATION_POLL_SECONDS,
            minimum=60,
            maximum=3600,
        ),
        "automation_process_existing": _as_bool(
            _cfg_value(cfg, "automation_process_existing", False), False
        ),
        "auto_reply_enabled": _as_bool(
            _cfg_value(cfg, "auto_reply_enabled", False), False
        ),
        "auto_reply_whitelist_only": _as_bool(
            _cfg_value(cfg, "auto_reply_whitelist_only", True), True
        ),
        "auto_reply_daily_limit": _as_int(
            _cfg_value(cfg, "auto_reply_daily_limit", DEFAULT_AUTO_REPLY_DAILY_LIMIT),
            DEFAULT_AUTO_REPLY_DAILY_LIMIT,
            minimum=1,
            maximum=200,
        ),
        "auto_reply_max_chars": _as_int(
            _cfg_value(cfg, "auto_reply_max_chars", DEFAULT_AUTO_REPLY_MAX_CHARS),
            DEFAULT_AUTO_REPLY_MAX_CHARS,
            minimum=10,
            maximum=300,
        ),
        "auto_reply_prompt": str(
            _cfg_value(cfg, "auto_reply_prompt", "") or ""
        ).strip(),
        "owner_notify_enabled": _as_bool(
            _cfg_value(cfg, "owner_notify_enabled", False), False
        ),
        "owner_notify_target": str(
            _cfg_value(cfg, "owner_notify_target", "") or ""
        ).strip(),
        "owner_notify_tabs": notify_tabs,
        "write_confirm_enabled": _as_bool(
            _cfg_value(cfg, "write_confirm_enabled", False), False
        ),
        "user_whitelist": str(_cfg_value(cfg, "user_whitelist", "") or "").strip(),
        "user_blacklist": str(_cfg_value(cfg, "user_blacklist", "") or "").strip(),
        "publish_default_visibility": publish_visibility,
        "publish_default_is_original": _as_bool(
            _cfg_value(cfg, "publish_default_is_original", False), False
        ),
        "publish_default_is_ai_generated": _as_bool(
            _cfg_value(cfg, "publish_default_is_ai_generated", False), False
        ),
        "publish_default_products": str(
            _cfg_value(cfg, "publish_default_products", "") or ""
        ).strip(),
        "activity_enabled": _as_bool(
            _cfg_value(cfg, "activity_enabled", True), True
        ),
        "activity_retention_days": _as_int(
            _cfg_value(cfg, "activity_retention_days", DEFAULT_ACTIVITY_RETENTION_DAYS),
            DEFAULT_ACTIVITY_RETENTION_DAYS,
            minimum=1,
            maximum=365,
        ),
        "weekly_report_enabled": _as_bool(
            _cfg_value(cfg, "weekly_report_enabled", False), False
        ),
        "weekly_report_weekday": _as_int(
            _cfg_value(cfg, "weekly_report_weekday", 7),
            7,
            minimum=1,
            maximum=7,
        ),
        "weekly_report_hour": _as_int(
            _cfg_value(cfg, "weekly_report_hour", 20),
            20,
            minimum=0,
            maximum=23,
        ),
    }


def _require_bool(value: Any, label: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1", "yes", "on", "是", "开"):
            return True
        if text in ("false", "0", "no", "off", "否", "关"):
            return False
    raise ValueError(f"{label}必须是开或关。")


def _require_number(
    value: Any,
    label: str,
    *,
    minimum: float,
    maximum: float | None = None,
    integer: bool = False,
) -> int | float:
    if isinstance(value, bool):
        raise ValueError(f"{label}必须是数字。")
    try:
        number = int(value) if integer else float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label}必须是数字。") from None
    if isinstance(number, float) and not math.isfinite(number):
        raise ValueError(f"{label}必须是有限数字。")
    if number < minimum:
        raise ValueError(f"{label}不能小于 {minimum}。")
    if maximum is not None and number > maximum:
        raise ValueError(f"{label}不能大于 {maximum}。")
    return number


def _require_text(value: Any, label: str, *, limit: int = 4000) -> str:
    text = str(value if value is not None else "")
    if len(text) > limit:
        raise ValueError(f"{label}不能超过 {limit} 个字符。")
    return text.strip()


def parse_settings_update(body: Any) -> dict[str, Any]:
    """校验面板提交的配置；只返回本次要保存的字段。"""

    if not isinstance(body, dict):
        raise ValueError("设置数据格式不对。")

    updates: dict[str, Any] = {}

    if "ai_enabled" in body:
        updates["ai_enabled"] = _require_bool(body["ai_enabled"], "AI 自动操作")
    if "ai_actions" in body:
        updates["ai_actions"] = ",".join(
            normalize_ai_actions(body["ai_actions"], strict=True)
        )
    if "nurture_enabled" in body:
        updates["nurture_enabled"] = _require_bool(
            body["nurture_enabled"], "养号总开关"
        )
    if "nurture_auto" in body:
        updates["nurture_auto"] = _require_bool(body["nurture_auto"], "自动养号")
    if "nurture_interval" in body:
        updates["nurture_interval"] = int(
            _require_number(
                body["nurture_interval"],
                "养号间隔",
                minimum=MIN_AUTO_NURTURE_INTERVAL,
                integer=True,
            )
        )
    if "nurture_rounds" in body:
        updates["nurture_rounds"] = int(
            _require_number(
                body["nurture_rounds"],
                "每轮浏览条数",
                minimum=1,
                maximum=15,
                integer=True,
            )
        )
    if "nurture_wait" in body:
        updates["nurture_wait"] = int(
            _require_number(
                body["nurture_wait"],
                "每条等待",
                minimum=1,
                maximum=120,
                integer=True,
            )
        )
    if "nurture_like_prob" in body:
        updates["nurture_like_prob"] = float(
            _require_number(
                body["nurture_like_prob"],
                "点赞概率",
                minimum=0.0,
                maximum=1.0,
            )
        )
    if "nurture_collect_prob" in body:
        updates["nurture_collect_prob"] = float(
            _require_number(
                body["nurture_collect_prob"],
                "收藏概率",
                minimum=0.0,
                maximum=1.0,
            )
        )

    if "automation_poll_seconds" in body:
        updates["automation_poll_seconds"] = int(
            _require_number(
                body["automation_poll_seconds"],
                "自动检查间隔",
                minimum=60,
                maximum=3600,
                integer=True,
            )
        )
    if "automation_process_existing" in body:
        updates["automation_process_existing"] = _require_bool(
            body["automation_process_existing"], "处理旧通知"
        )
    if "auto_reply_enabled" in body:
        updates["auto_reply_enabled"] = _require_bool(
            body["auto_reply_enabled"], "评论区自动回复"
        )
    if "auto_reply_whitelist_only" in body:
        updates["auto_reply_whitelist_only"] = _require_bool(
            body["auto_reply_whitelist_only"], "只回名单内"
        )
    if "auto_reply_daily_limit" in body:
        updates["auto_reply_daily_limit"] = int(
            _require_number(
                body["auto_reply_daily_limit"],
                "每天自动回复上限",
                minimum=1,
                maximum=200,
                integer=True,
            )
        )
    if "auto_reply_max_chars" in body:
        updates["auto_reply_max_chars"] = int(
            _require_number(
                body["auto_reply_max_chars"],
                "自动回复字数上限",
                minimum=10,
                maximum=300,
                integer=True,
            )
        )
    if "auto_reply_prompt" in body:
        updates["auto_reply_prompt"] = _require_text(
            body["auto_reply_prompt"], "自动回复提示词"
        )
    if "owner_notify_enabled" in body:
        updates["owner_notify_enabled"] = _require_bool(
            body["owner_notify_enabled"], "通知转告"
        )
    if "owner_notify_target" in body:
        updates["owner_notify_target"] = _require_text(
            body["owner_notify_target"], "转告目标会话", limit=500
        )
    if "owner_notify_tabs" in body:
        updates["owner_notify_tabs"] = ",".join(
            normalize_notification_tabs(body["owner_notify_tabs"], strict=True)
        )
    if "write_confirm_enabled" in body:
        updates["write_confirm_enabled"] = _require_bool(
            body["write_confirm_enabled"], "AI 写操作确认"
        )
    if "user_whitelist" in body:
        updates["user_whitelist"] = _require_text(
            body["user_whitelist"], "白名单"
        )
    if "user_blacklist" in body:
        updates["user_blacklist"] = _require_text(
            body["user_blacklist"], "黑名单"
        )
    if "publish_default_visibility" in body:
        visibility = _require_text(
            body["publish_default_visibility"], "默认可视范围", limit=50
        )
        if visibility not in ALLOWED_PUBLISH_VISIBILITY:
            raise ValueError(
                "默认可视范围只能是：" + "、".join(ALLOWED_PUBLISH_VISIBILITY) + "。"
            )
        updates["publish_default_visibility"] = visibility
    if "publish_default_is_original" in body:
        updates["publish_default_is_original"] = _require_bool(
            body["publish_default_is_original"], "默认原创声明"
        )
    if "publish_default_is_ai_generated" in body:
        updates["publish_default_is_ai_generated"] = _require_bool(
            body["publish_default_is_ai_generated"], "默认 AI 生成声明"
        )
    if "publish_default_products" in body:
        updates["publish_default_products"] = _require_text(
            body["publish_default_products"], "默认商品词"
        )
    if "activity_enabled" in body:
        updates["activity_enabled"] = _require_bool(
            body["activity_enabled"], "记录今日活动"
        )
    if "activity_retention_days" in body:
        updates["activity_retention_days"] = int(
            _require_number(
                body["activity_retention_days"],
                "活动记录保留天数",
                minimum=1,
                maximum=365,
                integer=True,
            )
        )
    if "weekly_report_enabled" in body:
        updates["weekly_report_enabled"] = _require_bool(
            body["weekly_report_enabled"], "每周总结"
        )
    if "weekly_report_weekday" in body:
        updates["weekly_report_weekday"] = int(
            _require_number(
                body["weekly_report_weekday"],
                "周报星期",
                minimum=1,
                maximum=7,
                integer=True,
            )
        )
    if "weekly_report_hour" in body:
        updates["weekly_report_hour"] = int(
            _require_number(
                body["weekly_report_hour"],
                "周报小时",
                minimum=0,
                maximum=23,
                integer=True,
            )
        )

    if "service_url" in body:
        url = str(body["service_url"] or "").strip()
        if not url:
            raise ValueError("服务地址不能为空。")
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("服务地址要以 http:// 或 https:// 开头，并包含主机名。")
        updates["service_url"] = url
    if "service_token" in body:
        token = str(body["service_token"] or "").strip()
        if token:
            updates["service_token"] = token
    if "request_timeout" in body:
        updates["request_timeout"] = float(
            _require_number(
                body["request_timeout"],
                "请求超时",
                minimum=5.0,
            )
        )
    if "publish_timeout" in body:
        updates["publish_timeout"] = float(
            _require_number(
                body["publish_timeout"],
                "发布超时",
                minimum=30.0,
            )
        )
    if "video_service_data_dir" in body:
        updates["video_service_data_dir"] = str(
            body["video_service_data_dir"] or ""
        ).strip()

    return updates


async def persist_settings(cfg: Any, updates: dict[str, Any]) -> None:
    """把配置写进 AstrBot 配置对象并落盘；保存失败时回滚内存里的改动。"""

    if not updates:
        return

    old_values = {key: _cfg_value(cfg, key, _MISSING) for key in updates}
    try:
        for key, value in updates.items():
            cfg[key] = value
    except Exception:
        for key, old in old_values.items():
            if old is _MISSING:
                try:
                    cfg.pop(key, None)
                except Exception:
                    pass
            else:
                cfg[key] = old
        raise

    try:
        save_async = getattr(cfg, "save_config_async", None)
        if callable(save_async):
            await save_async()
        else:
            save = getattr(cfg, "save_config", None)
            if not callable(save):
                raise RuntimeError("当前插件配置对象不支持保存。")
            save()
    except Exception:
        for key, old in old_values.items():
            if old is _MISSING:
                try:
                    cfg.pop(key, None)
                except Exception:
                    pass
            else:
                cfg[key] = old
        raise
