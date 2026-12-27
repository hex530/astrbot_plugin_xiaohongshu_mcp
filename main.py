"""小红书 Bot 主插件（xiaohongshu-mcp 的 AstrBot 薄适配层）。"""

from __future__ import annotations

import asyncio
import re
import time
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import Image, Plain, Video
from astrbot.api.star import Context, Star, StarTools, register
from astrbot.api.web import error_response, json_response, request

from .core.formatting import (
    format_action_result,
    format_comments,
    format_follow_result,
    format_note_detail,
    format_notification_unread,
    format_notifications,
    format_publish_result,
    format_search_results,
    format_user_profile,
    format_video_publish_result,
    notification_items_for_ui,
)
from .core.inputs import (
    normalize_notification_tab,
    normalize_search_filters,
    parse_comment_args,
    parse_comment_id,
    parse_link_and_count,
    parse_notification_args,
    parse_notification_reply_args,
    parse_profile_tab,
    parse_rounds,
    parse_search_args,
    parse_search_filter_args,
    parse_video_publish_args,
    strip_command,
)
from .core.activity import ACTIVITY_LABELS, ActivityLog
from .core.automation import (
    build_auto_reply_prompt,
    clean_auto_reply,
    format_owner_batch,
    notification_item_id,
    should_auto_reply,
    split_user_tokens,
)
from .core.links import resolve_note_ref, resolve_user_ref
from .core.nurture import run_browse
from .core.platform_bridge import find_follow_platform
from .core.service import XhsServiceClient, XhsServiceError
from .core.settings import (
    DEFAULT_AI_ACTIONS,
    DEFAULT_SERVICE_URL,
    DEFAULT_VIDEO_SERVICE_DATA_DIR,
    MIN_AUTO_NURTURE_INTERVAL,
    normalize_ai_actions,
    normalize_notification_tabs,
    parse_settings_update,
    persist_settings,
    read_settings,
)
from .core.store import JsonStore
from .core.video import map_video_path_for_service

PLUGIN_NAME = "astrbot_plugin_xiaohongshu"
VERSION = "0.7.0"

LOGIN_CACHE_SECONDS = 30.0


@register(
    PLUGIN_NAME,
    "黯渊",
    "小红书插件：搜索/笔记/评论/浏览/发布/养号，通知回复与转告、自动回复、活动周报；关注复用私信平台适配器",
    VERSION,
)
class XiaohongshuPlugin(Star):
    def __init__(self, context: Context, config=None):
        super().__init__(context)
        self._cfg = config or {}
        self._service_url = str(
            self._cfg_get("service_url", DEFAULT_SERVICE_URL) or DEFAULT_SERVICE_URL
        ).strip()
        self._service_token = str(self._cfg_get("service_token", "") or "").strip()
        self._client = XhsServiceClient(
            self._service_url,
            self._service_token,
            request_timeout=self._cfg_float("request_timeout", 90.0, minimum=5.0),
            publish_timeout=self._cfg_float("publish_timeout", 600.0, minimum=30.0),
        )
        self._op_lock = asyncio.Lock()

        self._login_state: dict[str, Any] | None = None
        self._login_checked_at = 0.0
        self._login_error = ""

        self._shutdown = False
        self._auto_task: asyncio.Task | None = None
        self._browse_task: asyncio.Task | None = None
        self._browse_active = False
        self._auto_next_at = 0.0
        self._browse_stats = {"views": 0, "likes": 0, "collects": 0}
        self._last_browse_at = 0.0
        self._last_browse_result = ""
        self._last_browse_error = ""

        self._automation_task: asyncio.Task | None = None
        self._last_automation_poll = 0.0
        try:
            self._data_dir = Path(StarTools.get_data_dir(PLUGIN_NAME))
        except Exception as exc:
            logger.warning("[xhs] 读取插件数据目录失败，临时改用 /tmp：%s", exc)
            self._data_dir = Path("/tmp") / PLUGIN_NAME
        self._store = JsonStore(self._data_dir)
        self._activity = ActivityLog(self._store)
        self._automation_state = self._load_automation_state()
        self._pending_writes: dict[str, dict[str, Any]] = {}

        self._register_web_apis(context)

    # ── 基础 ────────────────────────────────────────────────────────
    def _cfg_get(self, key: str, default: Any = None) -> Any:
        cfg = self._cfg
        if isinstance(cfg, dict):
            return cfg.get(key, default)
        try:
            return cfg.get(key, default)
        except Exception:
            return getattr(cfg, key, default)

    def _cfg_bool(self, key: str, default: bool) -> bool:
        value = self._cfg_get(key, default)
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "yes", "on", "是")

    def _cfg_int(
        self,
        key: str,
        default: int,
        *,
        minimum: int | None = None,
        maximum: int | None = None,
    ) -> int:
        try:
            value = int(self._cfg_get(key, default))
        except (TypeError, ValueError):
            value = default
        if minimum is not None:
            value = max(minimum, value)
        if maximum is not None:
            value = min(maximum, value)
        return value

    def _cfg_float(
        self,
        key: str,
        default: float,
        *,
        minimum: float | None = None,
        maximum: float | None = None,
    ) -> float:
        try:
            value = float(self._cfg_get(key, default))
        except (TypeError, ValueError):
            value = default
        if minimum is not None:
            value = max(minimum, value)
        if maximum is not None:
            value = min(maximum, value)
        return value

    def _raw_args(self, event: AstrMessageEvent, command_name: str) -> str:
        raw = getattr(event, "message_str", "") or ""
        if not raw:
            try:
                raw = event.get_message_str() or ""
            except Exception:
                raw = ""
        return strip_command(str(raw), command_name)

    @staticmethod
    def _shorten(text: Any, limit: int = 300) -> str:
        value = str(text or "").strip()
        if len(value) <= limit:
            return value
        return value[:limit].rstrip() + "..."

    # ── 服务调用 ────────────────────────────────────────────────────
    def _service_error_text(self, exc: XhsServiceError) -> str:
        if exc.status == 401:
            return "小红书服务鉴权失败：插件里的 service_token 和服务端的 AUTH_TOKEN 不一致。"
        text = str(exc).strip() or "小红书服务返回了未知错误"
        lower = text.lower()
        if any(
            marker in text or marker in lower
            for marker in ("未登录", "登录态已失效", "重新扫码", "not logged in", "login required")
        ):
            return f"{text}（先发 /小红书登录 扫码）"
        return text

    # ── 自动化状态和活动记录 ────────────────────────────────────────
    def _automation_default(self) -> dict[str, Any]:
        return {
            "seen": {},
            "initialized": {},
            "auto_reply_counts": {},
            "weekly_report_date": "",
        }

    def _load_automation_state(self) -> dict[str, Any]:
        data = self._store.read("automation.json", self._automation_default())
        if not isinstance(data, dict):
            data = self._automation_default()
        default = self._automation_default()
        for key, value in default.items():
            data.setdefault(key, value)
        if not isinstance(data.get("seen"), dict):
            data["seen"] = {}
        if not isinstance(data.get("initialized"), dict):
            data["initialized"] = {}
        if not isinstance(data.get("auto_reply_counts"), dict):
            data["auto_reply_counts"] = {}
        return data

    def _save_automation_state(self) -> None:
        try:
            self._store.write("automation.json", self._automation_state)
        except Exception as exc:
            logger.warning("[xhs] 保存自动化状态失败：%s", exc)

    def _log_activity(
        self,
        kind: str,
        summary: str,
        *,
        detail: dict[str, Any] | None = None,
    ) -> None:
        if not self._cfg_bool("activity_enabled", True):
            return
        try:
            self._activity.record(
                kind,
                summary,
                detail=detail,
                retention_days=self._cfg_int(
                    "activity_retention_days", 30, minimum=1, maximum=365
                ),
            )
        except Exception as exc:
            logger.warning("[xhs] 记录活动失败：%s", exc)

    def _new_notification_items(
        self,
        items: list[dict[str, Any]],
        *,
        feature: str,
        tab: str,
    ) -> list[dict[str, Any]]:
        key = f"{feature}:{tab}"
        seen = self._automation_state["seen"].get(key, [])
        seen_set = {str(value) for value in seen if value}
        initialized = bool(self._automation_state["initialized"].get(key))
        fresh: list[dict[str, Any]] = []
        for item in items:
            item_id = notification_item_id(item)
            if not item_id:
                continue
            if item_id in seen_set:
                continue
            if initialized or self._cfg_bool("automation_process_existing", False):
                fresh.append(item)
        if not initialized:
            self._automation_state["initialized"][key] = True
        self._automation_state["seen"][key] = list(seen)[-500:]
        return fresh

    def _remember_notification_ids(
        self,
        items: list[dict[str, Any]],
        *,
        feature: str,
        tab: str,
    ) -> None:
        key = f"{feature}:{tab}"
        seen = [
            str(value)
            for value in self._automation_state["seen"].get(key, [])
            if value
        ]
        seen_set = set(seen)
        for item in items:
            item_id = notification_item_id(item)
            if item_id and item_id not in seen_set:
                seen.append(item_id)
                seen_set.add(item_id)
        self._automation_state["seen"][key] = seen[-500:]

    @staticmethod
    def _local_date(timestamp: float | None = None) -> str:
        return datetime.fromtimestamp(
            float(timestamp if timestamp is not None else time.time())
        ).strftime("%Y-%m-%d")

    def _resolve_llm_provider_id(self) -> str:
        getter = getattr(self.context, "get_using_provider", None)
        if callable(getter):
            try:
                provider = getter()
                meta = provider.meta() if callable(getattr(provider, "meta", None)) else None
                provider_id = getattr(meta, "id", None) if meta is not None else None
                if provider_id:
                    return str(provider_id)
            except Exception as exc:
                logger.debug("[xhs] 读取默认聊天模型失败：%s", exc)
        providers_getter = getattr(self.context, "get_all_providers", None)
        if callable(providers_getter):
            try:
                providers = providers_getter() or []
                if providers:
                    meta = (
                        providers[0].meta()
                        if callable(getattr(providers[0], "meta", None))
                        else None
                    )
                    provider_id = getattr(meta, "id", None) if meta is not None else None
                    if provider_id:
                        return str(provider_id)
            except Exception as exc:
                logger.debug("[xhs] 读取可用聊天模型失败：%s", exc)
        return ""

    async def _generate_auto_reply(self, item: dict[str, Any]) -> str:
        provider_id = self._resolve_llm_provider_id()
        generator = getattr(self.context, "llm_generate", None)
        if not provider_id or not callable(generator):
            logger.warning("[xhs] 自动回复没有可用聊天模型，跳过这一条")
            return ""
        system, prompt = build_auto_reply_prompt(
            item,
            extra_prompt=str(self._cfg_get("auto_reply_prompt", "") or ""),
            max_chars=self._cfg_int("auto_reply_max_chars", 80, minimum=10, maximum=300),
        )
        try:
            response = await asyncio.wait_for(
                generator(
                    prompt=prompt,
                    system_prompt=system,
                    chat_provider_id=provider_id,
                    max_tokens=300,
                ),
                timeout=90,
            )
            text = getattr(response, "completion_text", "") or ""
            return clean_auto_reply(
                text,
                max_chars=self._cfg_int(
                    "auto_reply_max_chars", 80, minimum=10, maximum=300
                ),
            )
        except Exception as exc:
            logger.warning("[xhs] 自动回复生成失败：%s", exc)
            return ""

    async def _send_owner_notification(self, tab: str, items: list[dict[str, Any]]) -> bool:
        target = str(self._cfg_get("owner_notify_target", "") or "").strip()
        if not target:
            return False
        message = format_owner_batch(tab, items)
        if not message:
            return False
        try:
            await self.context.send_message(target, MessageChain().message(message))
            return True
        except Exception as exc:
            logger.warning("[xhs] 通知转告发送失败：%s", exc)
            return False

    async def _poll_automation_notifications(self) -> None:
        auto_enabled = self._cfg_bool("auto_reply_enabled", False)
        notify_enabled = self._cfg_bool("owner_notify_enabled", False)
        notify_target = str(self._cfg_get("owner_notify_target", "") or "").strip()
        notify_tabs = (
            normalize_notification_tabs(
                self._cfg_get("owner_notify_tabs", "mentions")
            )
            if notify_enabled and notify_target
            else []
        )
        tabs: list[str] = []
        if auto_enabled:
            tabs.append("mentions")
        for tab in notify_tabs:
            if tab not in tabs:
                tabs.append(tab)
        if not tabs:
            return
        self._last_automation_poll = time.time()
        for tab in tabs:
            ok, data, err = await self._call_service(
                self._client.list_notifications,
                tab,
                20,
            )
            if not ok:
                logger.warning("[xhs] 自动化读取通知失败（%s）：%s", tab, err)
                continue
            payload = data if isinstance(data, dict) else {}
            raw_items = payload.get("items") if isinstance(payload.get("items"), list) else []
            items = [item for item in raw_items if isinstance(item, dict)]
            if not items:
                continue

            if auto_enabled and tab == "mentions":
                fresh = self._new_notification_items(
                    items, feature="auto_reply", tab=tab
                )
                await self._auto_reply_items(tab, fresh)
                self._remember_notification_ids(
                    items, feature="auto_reply", tab=tab
                )

            if notify_enabled and notify_tabs and tab in notify_tabs:
                fresh = self._new_notification_items(
                    items, feature="notify", tab=tab
                )
                blacklist = split_user_tokens(
                    self._cfg_get("user_blacklist", "")
                )
                fresh = [
                    item
                    for item in fresh
                    if not blacklist
                    or not (split_user_tokens(
                        f"{((item.get('from') or {}).get('user_id') or '')},"
                        f"{((item.get('from') or {}).get('nickname') or '')}"
                    ) & blacklist)
                ]
                if fresh:
                    sent = await self._send_owner_notification(tab, fresh)
                    if sent:
                        labels = {
                            "mentions": "评论和@",
                            "likes": "赞和收藏",
                            "connections": "新增关注",
                        }
                        self._log_activity(
                            "notification_forward",
                            f"转告了 {len(fresh)} 条{labels.get(tab, tab)}通知",
                        )
                self._remember_notification_ids(
                    items, feature="notify", tab=tab
                )
            self._save_automation_state()

    async def _auto_reply_items(self, tab: str, items: list[dict[str, Any]]) -> None:
        if not items:
            return
        login = self._login_state or {}
        self_user_id = str(login.get("user_id") or "").strip()
        whitelist = split_user_tokens(self._cfg_get("user_whitelist", ""))
        blacklist = split_user_tokens(self._cfg_get("user_blacklist", ""))
        whitelist_only = self._cfg_bool("auto_reply_whitelist_only", True)
        limit = self._cfg_int("auto_reply_daily_limit", 20, minimum=1, maximum=200)
        today = self._local_date()
        counts = self._automation_state["auto_reply_counts"]
        today_count = int(counts.get(today) or 0)
        for item in items:
            if today_count >= limit:
                break
            allowed, reason = should_auto_reply(
                item,
                whitelist_only=whitelist_only,
                whitelist=whitelist,
                blacklist=blacklist,
                self_user_id=self_user_id,
            )
            if not allowed:
                if reason not in ("no_comment_id", "no_comment_text", "self"):
                    logger.info("[xhs] 跳过自动回复：%s", reason)
                continue
            reply = await self._generate_auto_reply(item)
            if not reply:
                continue
            ok, data, err = await self._call_service(
                self._client.reply_notification,
                str(item.get("comment_id") or ""),
                reply,
            )
            if not ok:
                logger.warning("[xhs] 自动回复发送失败：%s", err)
                continue
            today_count += 1
            counts[today] = today_count
            self._log_activity(
                "auto_reply",
                f"自动回复了 {((item.get('from') or {}).get('nickname') or '有人')} 的评论",
                detail={
                    "comment_id": str(item.get("comment_id") or ""),
                    "reply": reply,
                },
            )
            self._save_automation_state()

    async def _maybe_send_weekly_report(self) -> None:
        if not self._cfg_bool("weekly_report_enabled", False):
            return
        target = str(self._cfg_get("owner_notify_target", "") or "").strip()
        if not target:
            return
        now = datetime.now()
        if now.isoweekday() != self._cfg_int("weekly_report_weekday", 7, minimum=1, maximum=7):
            return
        if now.hour < self._cfg_int("weekly_report_hour", 20, minimum=0, maximum=23):
            return
        today = now.strftime("%Y-%m-%d")
        if str(self._automation_state.get("weekly_report_date") or "") == today:
            return
        report = self._activity.weekly_report(7)
        try:
            await self.context.send_message(
                target,
                MessageChain().message(report),
            )
            self._automation_state["weekly_report_date"] = today
            self._save_automation_state()
            self._log_activity("weekly_report", "发送了最近 7 天总结")
        except Exception as exc:
            logger.warning("[xhs] 周报发送失败：%s", exc)

    async def _automation_loop(self) -> None:
        while not self._shutdown:
            try:
                auto_enabled = self._cfg_bool("auto_reply_enabled", False)
                notify_enabled = self._cfg_bool("owner_notify_enabled", False)
                target = str(self._cfg_get("owner_notify_target", "") or "").strip()
                if auto_enabled or (notify_enabled and target):
                    interval = self._cfg_int(
                        "automation_poll_seconds", 300, minimum=60, maximum=3600
                    )
                    if time.time() - self._last_automation_poll >= interval:
                        await self._poll_automation_notifications()
                await self._maybe_send_weekly_report()
            except Exception as exc:
                logger.warning("[xhs] 自动化循环异常：%s", exc)
            try:
                await asyncio.sleep(20)
            except asyncio.CancelledError:
                break

    async def _call_service(self, func, *args, **kwargs) -> tuple[bool, Any, str]:
        try:
            async with self._op_lock:
                data = await func(*args, **kwargs)
            return True, data, ""
        except XhsServiceError as exc:
            return False, None, self._service_error_text(exc)

    async def _follow_target(self, raw_target: str) -> tuple[bool, dict[str, Any], str]:
        """通过小红书私信平台适配器关注用户。"""

        target = str(raw_target or "").strip()
        if not target:
            return False, {}, "关注需要用户主页链接或用户 ID。"
        platform = find_follow_platform(self.context)
        if platform is None:
            return (
                False,
                {},
                "关注要复用“小红书私信”平台适配器；先在 AstrBot 平台里启用它并完成登录。",
            )
        try:
            result = await platform.follow_user(target)
        except Exception as exc:
            logger.warning("[xhs] 关注失败：%s", exc)
            message = str(exc).strip() or "平台没有返回原因"
            if "不确定" in message or message.startswith("关注"):
                return False, {}, self._shorten(message, 400)
            return False, {}, "关注没成功：" + self._shorten(message, 380)
        if not isinstance(result, dict):
            return False, {}, "关注返回结构不对，没拿到结果。"
        return True, result, format_follow_result(result)

    async def _health_snapshot(self) -> dict[str, Any]:
        try:
            data = await self._client.health()
            return {
                "ok": True,
                "version": str(data.get("version") or ""),
                "service": str(data.get("service") or data.get("account") or ""),
                "error": "",
            }
        except XhsServiceError as exc:
            return {
                "ok": False,
                "version": "",
                "service": "",
                "error": self._service_error_text(exc),
            }

    async def _check_login(self, *, force: bool = False) -> dict[str, Any]:
        if (
            not force
            and self._login_state is not None
            and time.time() - self._login_checked_at < LOGIN_CACHE_SECONDS
        ):
            return self._login_state

        async with self._op_lock:
            if (
                not force
                and self._login_state is not None
                and time.time() - self._login_checked_at < LOGIN_CACHE_SECONDS
            ):
                return self._login_state
            try:
                data = await self._client.check_login()
            except XhsServiceError as exc:
                self._login_error = self._service_error_text(exc)
                raise
            checked_at = time.time()
            self._login_state = {
                "checked": True,
                "is_logged_in": bool(data.get("is_logged_in")),
                "username": str(data.get("username") or ""),
                "user_id": str(data.get("user_id") or ""),
                "checked_at": checked_at,
            }
            self._login_checked_at = checked_at
            self._login_error = ""
            return self._login_state

    async def _live_status(self, *, force_login: bool = False):
        health = await self._health_snapshot()
        login = self._login_state
        login_error = self._login_error
        if health.get("ok"):
            try:
                login = await self._check_login(force=force_login)
                login_error = ""
            except XhsServiceError as exc:
                login_error = self._service_error_text(exc)
        return health, login, login_error

    def _ai_actions(self) -> list[str]:
        return normalize_ai_actions(self._cfg_get("ai_actions", DEFAULT_AI_ACTIONS))

    def _ai_gate(self, action: str) -> str:
        if not self._cfg_bool("ai_enabled", True):
            return "AI 自动操作未开启（ai_enabled=false），先在插件设置里打开。"
        allowed = self._ai_actions()
        if action not in allowed:
            return f"动作 {action} 不在 AI 允许列表里（当前允许：{', '.join(allowed) or '无'}）。"
        return ""

    def _nurture_config(self) -> dict[str, Any]:
        return {
            "enabled": self._cfg_bool("nurture_enabled", True),
            "auto": self._cfg_bool("nurture_auto", False),
            "interval": max(
                MIN_AUTO_NURTURE_INTERVAL,
                self._cfg_int("nurture_interval", 3600, minimum=1),
            ),
            "rounds": self._cfg_int("nurture_rounds", 5, minimum=1, maximum=15),
            "wait": self._cfg_int("nurture_wait", 6, minimum=1, maximum=120),
            "like_prob": self._cfg_float(
                "nurture_like_prob", 0.2, minimum=0.0, maximum=1.0
            ),
            "collect_prob": self._cfg_float(
                "nurture_collect_prob", 0.15, minimum=0.0, maximum=1.0
            ),
        }

    async def _apply_settings_runtime(self, updates: dict[str, Any]) -> bool:
        """把刚保存的设置同步到当前运行的客户端。返回是否重建了服务连接。"""

        service_keys = {
            "service_url",
            "service_token",
            "request_timeout",
            "publish_timeout",
        }
        if any(key in updates for key in service_keys):
            old_client = self._client
            self._service_url = str(
                self._cfg_get("service_url", DEFAULT_SERVICE_URL)
                or DEFAULT_SERVICE_URL
            ).strip()
            self._service_token = str(
                self._cfg_get("service_token", "") or ""
            ).strip()
            self._client = XhsServiceClient(
                self._service_url,
                self._service_token,
                request_timeout=self._cfg_float(
                    "request_timeout", 90.0, minimum=5.0
                ),
                publish_timeout=self._cfg_float(
                    "publish_timeout", 600.0, minimum=30.0
                ),
            )
            self._login_state = None
            self._login_checked_at = 0.0
            self._login_error = ""
            try:
                await old_client.close()
            except Exception as exc:
                logger.warning("[xhs] 关闭旧服务连接失败：%s", exc)
            return True

        if any(key.startswith("nurture_") for key in updates):
            self._auto_next_at = 0.0
        return False

    # ── 生命周期和后台养号 ──────────────────────────────────────────
    async def initialize(self):
        self._shutdown = False
        if not self._service_token:
            logger.warning("[xhs] service_token 还没配置，服务端如果开了鉴权会返回 401")
        logger.info("[xhs] 小红书插件 v%s 已加载，服务地址 %s", VERSION, self._service_url)
        if self._auto_task is None or self._auto_task.done():
            self._auto_task = asyncio.create_task(self._auto_loop())
        if self._automation_task is None or self._automation_task.done():
            self._automation_task = asyncio.create_task(self._automation_loop())

    async def terminate(self):
        self._shutdown = True
        tasks = [
            task
            for task in (
                self._auto_task,
                self._automation_task,
                self._browse_task,
            )
            if task is not None
        ]
        for task in tasks:
            if not task.done():
                task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError, Exception):
                await task
        self._auto_task = None
        self._automation_task = None
        self._browse_task = None
        with suppress(Exception):
            await self._client.close()

    def _begin_browse(self) -> bool:
        if self._browse_active:
            return False
        self._browse_active = True
        return True

    def _auto_tick(self) -> None:
        cfg = self._nurture_config()
        if not cfg["enabled"] or not cfg["auto"]:
            self._auto_next_at = 0.0
            return

        now = time.time()
        if self._auto_next_at <= 0:
            self._auto_next_at = now + cfg["interval"]
            return
        if now < self._auto_next_at:
            return
        if self._browse_active or self._op_lock.locked():
            return
        if not self._begin_browse():
            return

        self._auto_next_at = now + cfg["interval"]
        try:
            self._browse_task = asyncio.create_task(self._perform_browse("auto"))
        except Exception:
            self._browse_active = False
            raise

    async def _auto_loop(self) -> None:
        while not self._shutdown:
            try:
                self._auto_tick()
            except Exception as exc:
                logger.warning("[xhs] 自动养号调度异常：%s", exc)
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                break

    async def _perform_browse(
        self,
        source: str,
        rounds: int | None = None,
    ) -> str:
        cfg = self._nurture_config()
        use_rounds = cfg["rounds"] if rounds is None else max(1, min(int(rounds), 15))
        try:
            result = await run_browse(
                self._client,
                self._op_lock,
                rounds=use_rounds,
                wait_seconds=cfg["wait"],
                like_prob=cfg["like_prob"],
                collect_prob=cfg["collect_prob"],
            )
            self._last_browse_at = time.time()
            self._browse_stats["views"] += int(result.get("views") or 0)
            self._browse_stats["likes"] += int(result.get("likes") or 0)
            self._browse_stats["collects"] += int(result.get("collects") or 0)
            self._last_browse_error = str(result.get("last_error") or "")
            summary = (
                f"浏览完成：看 {result.get('views', 0)} 条，"
                f"赞 {result.get('likes', 0)}，藏 {result.get('collects', 0)}"
            )
            if result.get("skipped"):
                summary += f"，跳过 {result.get('skipped')} 条"
            if result.get("failed"):
                summary += f"，失败 {result.get('failed')} 条"
            if result.get("last_error"):
                summary += f"。最近错误：{self._shorten(result.get('last_error'), 180)}"
            self._last_browse_result = summary
            logger.info("[xhs] 养号(%s)：%s", source, summary)
            self._log_activity("browse", summary)
            return summary
        except Exception as exc:
            self._last_browse_at = time.time()
            self._last_browse_error = str(exc)
            text = f"养号没跑成：{self._shorten(exc, 300)}"
            self._last_browse_result = text
            logger.warning("[xhs] 养号(%s)失败：%s", source, exc)
            return text
        finally:
            self._browse_active = False

    def _status_payload(self, health: dict[str, Any] | None = None) -> dict[str, Any]:
        health = health or {"ok": False, "version": "", "service": "", "error": ""}
        cfg = self._nurture_config()
        login = dict(
            self._login_state
            or {
                "checked": False,
                "is_logged_in": False,
                "username": "",
                "user_id": "",
                "checked_at": 0.0,
            }
        )
        login["error"] = self._login_error
        return {
            "version": VERSION,
            "service": {
                "ok": bool(health.get("ok")),
                "version": str(health.get("version") or ""),
                "service": str(health.get("service") or ""),
                "url": self._service_url,
                "token_configured": bool(self._service_token),
                "error": str(health.get("error") or ""),
            },
            "login": login,
            "nurture": {
                "enabled": cfg["enabled"],
                "auto": cfg["auto"],
                "interval": cfg["interval"],
                "rounds": cfg["rounds"],
                "wait": cfg["wait"],
                "like_prob": cfg["like_prob"],
                "collect_prob": cfg["collect_prob"],
                "running": bool(self._browse_active),
                "last_at": self._last_browse_at,
                "last_result": self._last_browse_result,
                "last_error": self._last_browse_error,
                "next_at": self._auto_next_at if cfg["enabled"] and cfg["auto"] else 0.0,
                "stats": dict(self._browse_stats),
            },
            "ai": {
                "enabled": self._cfg_bool("ai_enabled", True),
                "actions": self._ai_actions(),
            },
            "follow": {
                "available": bool(find_follow_platform(self.context)),
            },
        }

    async def _status_payload_live(self) -> dict[str, Any]:
        health = await self._health_snapshot()
        return self._status_payload(health)

    def _render_status_text(
        self,
        health: dict[str, Any],
        login: dict[str, Any] | None,
        login_error: str,
    ) -> str:
        lines: list[str] = []
        if health.get("ok"):
            version = health.get("version") or "未知"
            lines.append(f"小红书服务：正常（{version}）")
        else:
            lines.append(f"小红书服务：异常（{self._shorten(health.get('error'), 200)}）")

        if login_error:
            lines.append(f"登录：检查失败（{self._shorten(login_error, 200)}）")
        elif login and login.get("checked"):
            if login.get("is_logged_in"):
                username = login.get("username") or "未知名"
                lines.append(f"登录：已登录（{username}）")
            else:
                lines.append("登录：未登录")
        else:
            lines.append("登录：还没检查")

        if not (login and login.get("is_logged_in")):
            lines.append("登录方法：发 /小红书登录 扫码")

        if find_follow_platform(self.context) is None:
            lines.append("关注：需要先启用“小红书私信”平台适配器")
        else:
            lines.append("关注：由“小红书私信”平台适配器执行")

        ai_enabled = self._cfg_bool("ai_enabled", True)
        actions = ", ".join(self._ai_actions()) or "无"
        lines.append(f"AI 操作：{'开' if ai_enabled else '关'}（允许动作：{actions}）")

        cfg = self._nurture_config()
        if cfg["enabled"]:
            auto = "开" if cfg["auto"] else "关"
            lines.append(
                f"养号：开；自动：{auto}；每次 {cfg['rounds']} 条；间隔 {cfg['interval']} 秒"
            )
        else:
            lines.append("养号：关")

        if self._browse_active:
            lines.append("当前正在浏览养号。")
        if self._last_browse_result:
            lines.append(f"最近养号：{self._shorten(self._last_browse_result, 220)}")
        stats = self._browse_stats
        lines.append(
            f"累计：浏览 {stats['views']}，赞 {stats['likes']}，藏 {stats['collects']}"
        )
        return "\n".join(lines)

    # ── 登录二维码 ──────────────────────────────────────────────────
    @staticmethod
    def _split_qr_image(image: str) -> tuple[str, str]:
        raw = str(image or "").strip()
        if not raw:
            return "", ""
        if raw.startswith("data:"):
            header, separator, payload = raw.partition(",")
            if not separator or "base64" not in header.lower():
                raise ValueError("二维码格式不支持")
            return raw, payload.strip()
        return "data:image/png;base64," + raw, raw

    def _bool_option(self, value: Any, label: str, default: bool) -> bool:
        text = str(value or "").strip().lower()
        if not text:
            return default
        if text in ("是", "开", "true", "1", "yes", "on", "原创"):
            return True
        if text in ("否", "关", "false", "0", "no", "off", "不原创"):
            return False
        raise ValueError(f"{label}只能填 是 或 否。")

    def _publish_defaults(self) -> dict[str, Any]:
        visibility = str(
            self._cfg_get("publish_default_visibility", "公开可见")
            or "公开可见"
        ).strip()
        if visibility not in ("公开可见", "仅自己可见", "仅互关好友可见"):
            visibility = "公开可见"
        products = [
            item.strip()
            for item in self._split_multi(self._cfg_get("publish_default_products", ""))
            if item.strip()
        ]
        return {
            "visibility": visibility,
            "is_original": self._cfg_bool("publish_default_is_original", False),
            "is_ai_generated": self._cfg_bool(
                "publish_default_is_ai_generated", False
            ),
            "products": products,
        }

    def _publish_tool_options(
        self,
        *,
        visibility: str = "",
        is_original: str = "",
        is_ai_generated: str = "",
        products: str = "",
        at_users: str = "",
    ) -> dict[str, Any]:
        defaults = self._publish_defaults()
        resolved_visibility = str(visibility or "").strip() or defaults["visibility"]
        if resolved_visibility not in ("公开可见", "仅自己可见", "仅互关好友可见"):
            raise ValueError("可见范围只能是：公开可见、仅自己可见、仅互关好友可见。")
        resolved_original = self._bool_option(
            is_original, "原创声明", defaults["is_original"]
        )
        resolved_ai = self._bool_option(
            is_ai_generated, "AI 生成声明", defaults["is_ai_generated"]
        )
        product_text = str(products or "").strip()
        if not product_text:
            resolved_products = defaults["products"]
        elif product_text.lower() in ("无", "none", "不绑定", "-"):
            resolved_products = []
        else:
            resolved_products = [
                item.strip() for item in self._split_multi(product_text) if item.strip()
            ]
        resolved_at_users = [
            item.strip()
            for item in self._split_multi(at_users)
            if item.strip()
        ]
        return {
            "visibility": resolved_visibility,
            "is_original": resolved_original,
            "is_ai_generated": resolved_ai,
            "products": resolved_products or None,
            "at_users": resolved_at_users or None,
        }

    def _write_session_key(self, event: AstrMessageEvent) -> str:
        return str(
            getattr(event, "unified_msg_origin", "")
            or getattr(event, "session_id", "")
            or ""
        ).strip()

    @staticmethod
    def _event_sender_key(event: AstrMessageEvent) -> str:
        getter = getattr(event, "get_sender_id", None)
        if callable(getter):
            try:
                return str(getter() or "").strip()
            except Exception:
                pass
        return str(getattr(event, "sender_id", "") or "").strip()

    async def _run_or_confirm_write(
        self,
        event: AstrMessageEvent,
        action: str,
        summary: str,
        runner: Any,
    ) -> str:
        """AI 写操作的统一入口：关闭写确认就直接跑，开启就先挂待确认单。"""

        if not self._cfg_bool("write_confirm_enabled", False):
            return await runner()
        key = self._write_session_key(event)
        if not key:
            return "没有拿到当前会话，不能生成待确认写操作；先在插件设置里关闭写确认再试。"
        self._pending_writes[key] = {
            "action": str(action or "写操作"),
            "summary": str(summary or ""),
            "runner": runner,
            "actor": self._event_sender_key(event),
            "created": time.time(),
        }
        return (
            f"需要确认：{summary}\n"
            "在同一个聊天里发 /小红书确认 才会真正执行；发 /小红书放弃 可以取消。"
        )

    def _format_today_activity(self) -> str:
        summary = self._activity.today_summary()
        events = summary["events"]
        counts = summary["counts"]
        lines = [f"今天的小红书活动（{len(events)} 条）"]
        if not events:
            lines.append("今天还没有活动记录。")
            return "\n".join(lines)
        for kind, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
            lines.append(f"- {ACTIVITY_LABELS.get(kind, kind)}：{count}")
        lines.append("最近：")
        for event in events[-10:]:
            ts = datetime.fromtimestamp(float(event.get("ts") or 0))
            lines.append(f"- {ts:%H:%M} {event.get('summary', '')}")
        return "\n".join(lines)

    # ── 指令 ────────────────────────────────────────────────────────
    @filter.command("小红书登录")
    async def cmd_login(self, event: AstrMessageEvent):
        """生成小红书登录二维码。"""
        ok, data, err = await self._call_service(self._client.get_login_qrcode)
        if not ok:
            yield event.plain_result(err)
            return

        if data.get("is_logged_in"):
            previous = self._login_state or {}
            checked_at = time.time()
            self._login_state = {
                "checked": True,
                "is_logged_in": True,
                "username": str(previous.get("username") or ""),
                "user_id": str(previous.get("user_id") or ""),
                "checked_at": checked_at,
            }
            self._login_checked_at = checked_at
            self._login_error = ""
            yield event.plain_result("小红书已经登录了，不用再扫码。")
            return

        try:
            _data_url, payload = self._split_qr_image(str(data.get("img") or ""))
        except ValueError as exc:
            yield event.plain_result(f"二维码数据有问题：{exc}")
            return
        if not payload:
            yield event.plain_result("服务没返回二维码，请稍后再试。")
            return

        self._login_state = None
        self._login_checked_at = 0.0
        self._login_error = ""

        timeout = str(data.get("timeout") or "").strip()
        caption = "请用小红书 App 扫码登录。"
        if timeout:
            caption += f" 二维码有效期约：{timeout}。"
        caption += " 扫完后发 /小红书状态 确认。"
        yield event.chain_result(
            [Image.fromBase64(payload), Plain(caption)]
        )

    @filter.command("小红书状态")
    async def cmd_status(self, event: AstrMessageEvent):
        """查看小红书登录、服务和养号状态。"""
        health, login, login_error = await self._live_status(force_login=True)
        yield event.plain_result(self._render_status_text(health, login, login_error))

    @filter.command("小红书退出")
    async def cmd_logout(self, event: AstrMessageEvent):
        """退出小红书登录，清除服务里的 cookies。"""
        ok, data, err = await self._call_service(self._client.delete_cookies)
        if not ok:
            yield event.plain_result(err)
            return
        checked_at = time.time()
        self._login_state = {
            "checked": True,
            "is_logged_in": False,
            "username": "",
            "user_id": "",
            "checked_at": checked_at,
        }
        self._login_checked_at = checked_at
        self._login_error = ""
        message = str(data.get("message") or "小红书已退出登录。")
        yield event.plain_result(message)

    @filter.command("小红书搜索")
    async def cmd_search(self, event: AstrMessageEvent):
        """搜索小红书笔记。用法：/小红书搜索 <关键词> [数量]"""
        raw = self._raw_args(event, "小红书搜索")
        try:
            keyword, count, filters = parse_search_filter_args(raw)
        except ValueError as exc:
            yield event.plain_result(str(exc))
            return
        filters = {
            key: value
            for key, value in filters.items()
            if value and value != "不限"
        }

        yield event.plain_result(f"正在搜索「{keyword}」...")
        ok, data, err = await self._call_service(
            self._client.search_feeds,
            keyword,
            filters=filters or None,
        )
        if not ok:
            yield event.plain_result(err)
            return
        yield event.plain_result(format_search_results(data, keyword, limit=count))

    @filter.command("小红书笔记")
    async def cmd_note(self, event: AstrMessageEvent):
        """查看小红书笔记详情。用法：/小红书笔记 <链接>"""
        raw = self._raw_args(event, "小红书笔记")
        if not raw:
            yield event.plain_result("用法：/小红书笔记 <链接>")
            return
        try:
            ref = await resolve_note_ref(raw)
        except ValueError as exc:
            yield event.plain_result(f"链接解析失败：{exc}")
            return

        ok, data, err = await self._call_service(
            self._client.get_feed_detail,
            ref.feed_id,
            ref.xsec_token,
        )
        if not ok:
            yield event.plain_result(err)
            return
        yield event.plain_result(format_note_detail(data))

    @filter.command("小红书评论")
    async def cmd_comments(self, event: AstrMessageEvent):
        """读取小红书笔记评论。用法：/小红书评论 <链接> [数量]"""
        raw = self._raw_args(event, "小红书评论")
        try:
            url, count = parse_link_and_count(raw)
        except ValueError as exc:
            yield event.plain_result(str(exc))
            return
        try:
            ref = await resolve_note_ref(url)
        except ValueError as exc:
            yield event.plain_result(f"链接解析失败：{exc}")
            return

        load_all = count > 10
        comment_config = {"max_comment_items": count} if load_all else None
        ok, data, err = await self._call_service(
            self._client.get_feed_detail,
            ref.feed_id,
            ref.xsec_token,
            load_all_comments=load_all,
            comment_config=comment_config,
        )
        if not ok:
            yield event.plain_result(err)
            return
        yield event.plain_result(format_comments(data, limit=count))

    @filter.command("小红书点赞")
    async def cmd_like(self, event: AstrMessageEvent):
        """给小红书笔记点赞。用法：/小红书点赞 <链接>"""
        raw = self._raw_args(event, "小红书点赞")
        if not raw:
            yield event.plain_result("用法：/小红书点赞 <链接>")
            return
        try:
            ref = await resolve_note_ref(raw)
        except ValueError as exc:
            yield event.plain_result(f"链接解析失败：{exc}")
            return

        ok, data, err = await self._call_service(
            self._client.like_feed,
            ref.feed_id,
            ref.xsec_token,
        )
        if not ok:
            yield event.plain_result(err)
            return
        self._log_activity(
            "like", f"点赞了笔记 {ref.feed_id}", detail={"feed_id": ref.feed_id}
        )
        yield event.plain_result(format_action_result(data, default="点赞成功"))

    @filter.command("小红书收藏")
    async def cmd_favorite(self, event: AstrMessageEvent):
        """收藏小红书笔记。用法：/小红书收藏 <链接>"""
        raw = self._raw_args(event, "小红书收藏")
        if not raw:
            yield event.plain_result("用法：/小红书收藏 <链接>")
            return
        try:
            ref = await resolve_note_ref(raw)
        except ValueError as exc:
            yield event.plain_result(f"链接解析失败：{exc}")
            return

        ok, data, err = await self._call_service(
            self._client.favorite_feed,
            ref.feed_id,
            ref.xsec_token,
        )
        if not ok:
            yield event.plain_result(err)
            return
        self._log_activity(
            "favorite",
            f"收藏了笔记 {ref.feed_id}",
            detail={"feed_id": ref.feed_id},
        )
        yield event.plain_result(format_action_result(data, default="收藏成功"))

    @filter.command("小红书关注")
    async def cmd_follow(self, event: AstrMessageEvent):
        """关注小红书用户。用法：/小红书关注 <用户主页链接或用户 ID>"""
        raw = self._raw_args(event, "小红书关注")
        if not raw:
            yield event.plain_result("用法：/小红书关注 <用户主页链接或用户 ID>")
            return
        ok, _result, text = await self._follow_target(raw)
        if ok:
            self._log_activity("follow", text)
        yield event.plain_result(text)

    @filter.command("小红书通知")
    async def cmd_notifications(self, event: AstrMessageEvent):
        """查看小红书通知列表。用法：/小红书通知 [分区] [数量]"""
        raw = self._raw_args(event, "小红书通知")
        try:
            tab, limit = parse_notification_args(raw)
        except ValueError as exc:
            yield event.plain_result(str(exc))
            return

        yield event.plain_result("正在读取小红书通知，可能需要一点时间...")
        ok, data, err = await self._call_service(
            self._client.list_notifications,
            tab,
            limit,
        )
        if not ok:
            yield event.plain_result(err)
            return
        yield event.plain_result(format_notifications(data, tab=tab, limit=limit))

    @filter.command("小红书未读")
    async def cmd_notification_unread(self, event: AstrMessageEvent):
        """查看小红书通知未读数，只看未读，不会清标记。"""
        yield event.plain_result("正在读取小红书通知未读数...")
        ok, data, err = await self._call_service(self._client.get_notification_unread)
        if not ok:
            yield event.plain_result(err)
            return
        yield event.plain_result(format_notification_unread(data))

    @filter.command("小红书视频")
    async def cmd_publish_video(self, event: AstrMessageEvent):
        """发布视频笔记。用法：/小红书视频 <视频链接或主服务能读到的路径> <标题> | <正文>"""
        raw = self._raw_args(event, "小红书视频")
        component = self._find_message_video(event)
        try:
            source, title, content = parse_video_publish_args(
                raw,
                video_attached=component is not None,
            )
        except ValueError as exc:
            yield event.plain_result(str(exc))
            return

        yield event.plain_result("正在准备并发布视频，上传可能需要几分钟，请稍等...")
        try:
            video_path = await self._resolve_video_source(source, component=component)
        except ValueError as exc:
            yield event.plain_result(str(exc))
            return

        defaults = self._publish_defaults()
        ok, data, err = await self._call_service(
            self._client.publish_video,
            title=title,
            content=content,
            video=video_path,
            visibility=defaults["visibility"],
            is_original=defaults["is_original"],
            is_ai_generated=defaults["is_ai_generated"],
            products=defaults["products"] or None,
        )
        if not ok:
            yield event.plain_result(err)
            return
        self._log_activity(
            "publish_video", f"发布了视频《{title}》", detail={"title": title}
        )
        yield event.plain_result(format_video_publish_result(data, title=title))

    @filter.command("小红书评")
    async def cmd_comment(self, event: AstrMessageEvent):
        """给小红书笔记发评论。用法：/小红书评 <链接> <评论内容>"""
        raw = self._raw_args(event, "小红书评")
        try:
            url, content = parse_comment_args(raw)
        except ValueError as exc:
            yield event.plain_result(str(exc))
            return
        try:
            ref = await resolve_note_ref(url)
        except ValueError as exc:
            yield event.plain_result(f"链接解析失败：{exc}")
            return

        ok, data, err = await self._call_service(
            self._client.post_comment,
            ref.feed_id,
            ref.xsec_token,
            content,
        )
        if not ok:
            yield event.plain_result(err)
            return
        self._log_activity(
            "comment",
            f"给笔记 {ref.feed_id} 发了评论",
            detail={"feed_id": ref.feed_id},
        )
        yield event.plain_result(format_action_result(data, default="评论已发表"))

    @filter.command("小红书浏览")
    async def cmd_browse(self, event: AstrMessageEvent):
        """浏览推荐流养号。用法：/小红书浏览 [轮数]"""
        cfg = self._nurture_config()
        if not cfg["enabled"]:
            yield event.plain_result("养号总开关是关的（nurture_enabled=false）。")
            return
        raw = self._raw_args(event, "小红书浏览")
        rounds = parse_rounds(raw, default=cfg["rounds"], maximum=15)
        if not self._begin_browse():
            yield event.plain_result("已经在浏览推荐流了，等这一轮结束。")
            return

        yield event.plain_result(
            f"开始浏览推荐流（{rounds} 条），每条之间会停 {cfg['wait']} 秒，请稍等。"
        )
        summary = await self._perform_browse("command", rounds=rounds)
        yield event.plain_result(summary)

    @filter.command("小红书主页")
    async def cmd_user_profile(self, event: AstrMessageEvent):
        """查看小红书用户主页。用法：/小红书主页 <用户主页链接>"""
        raw = self._raw_args(event, "小红书主页")
        if not raw:
            yield event.plain_result("用法：/小红书主页 <用户主页链接>")
            return
        try:
            ref = await resolve_user_ref(raw)
        except ValueError as exc:
            yield event.plain_result(f"链接解析失败：{exc}")
            return
        yield event.plain_result("正在读取用户主页，可能需要一点时间...")
        ok, data, err = await self._call_service(
            self._client.get_user_profile,
            ref.user_id,
            ref.xsec_token,
        )
        if not ok:
            yield event.plain_result(err)
            return
        yield event.plain_result(format_user_profile(data))

    @filter.command("小红书我的主页")
    async def cmd_my_profile(self, event: AstrMessageEvent):
        """查看当前登录账号的主页和最近笔记。"""
        yield event.plain_result("正在读取我的主页，可能需要一点时间...")
        ok, data, err = await self._call_service(self._client.get_my_profile)
        if not ok:
            yield event.plain_result(err)
            return
        yield event.plain_result(format_user_profile(data, is_me=True))

    @filter.command("小红书回复通知")
    async def cmd_reply_notification(self, event: AstrMessageEvent):
        """回复一条评论通知。用法：/小红书回复通知 <评论ID> <回复内容>"""
        raw = self._raw_args(event, "小红书回复通知")
        try:
            comment_id, content = parse_notification_reply_args(raw)
        except ValueError as exc:
            yield event.plain_result(str(exc))
            return
        yield event.plain_result("正在发送回复...")
        ok, data, err = await self._call_service(
            self._client.reply_notification,
            comment_id,
            content,
        )
        if not ok:
            yield event.plain_result(err)
            return
        message = format_action_result(data, default="回复成功")
        self._log_activity(
            "notification_reply",
            "回复了通知里的评论",
            detail={"comment_id": comment_id},
        )
        yield event.plain_result(message)

    @filter.command("小红书赞通知")
    async def cmd_like_notification(self, event: AstrMessageEvent):
        """给通知里的评论点赞。用法：/小红书赞通知 <评论ID>"""
        raw = self._raw_args(event, "小红书赞通知")
        try:
            comment_id = parse_comment_id(raw, "用法：/小红书赞通知 <评论ID>")
        except ValueError as exc:
            yield event.plain_result(str(exc))
            return
        yield event.plain_result("正在给评论点赞...")
        ok, data, err = await self._call_service(
            self._client.like_notification,
            comment_id,
        )
        if not ok:
            yield event.plain_result(err)
            return
        self._log_activity(
            "notification_like",
            "给通知里的评论点赞",
            detail={"comment_id": comment_id},
        )
        yield event.plain_result(format_action_result(data, default="点赞成功"))

    @filter.command("小红书取消赞通知")
    async def cmd_unlike_notification(self, event: AstrMessageEvent):
        """取消通知里评论的点赞。用法：/小红书取消赞通知 <评论ID>"""
        raw = self._raw_args(event, "小红书取消赞通知")
        try:
            comment_id = parse_comment_id(raw, "用法：/小红书取消赞通知 <评论ID>")
        except ValueError as exc:
            yield event.plain_result(str(exc))
            return
        yield event.plain_result("正在取消点赞...")
        ok, data, err = await self._call_service(
            self._client.like_notification,
            comment_id,
            unlike=True,
        )
        if not ok:
            yield event.plain_result(err)
            return
        self._log_activity(
            "notification_unlike",
            "取消点赞通知里的评论",
            detail={"comment_id": comment_id},
        )
        yield event.plain_result(format_action_result(data, default="已取消点赞"))

    @filter.command("小红书今天")
    async def cmd_today(self, event: AstrMessageEvent):
        """看今天的小红书活动记录。"""
        yield event.plain_result(self._format_today_activity())

    @filter.command("小红书周报")
    async def cmd_weekly_report(self, event: AstrMessageEvent):
        """查看最近 7 天活动；发 /小红书周报 发 可发到转告目标。"""
        raw = self._raw_args(event, "小红书周报").strip()
        report = self._activity.weekly_report(7)
        if raw not in ("发", "发送", "发一下"):
            yield event.plain_result(report)
            return
        target = str(self._cfg_get("owner_notify_target", "") or "").strip()
        if not target:
            yield event.plain_result(
                "还没有设置转告目标。先在目标 QQ 会话里发 /小红书转告这里。"
            )
            return
        try:
            await self.context.send_message(target, MessageChain().message(report))
        except Exception as exc:
            yield event.plain_result(f"周报发送失败：{self._shorten(exc, 300)}")
            return
        self._log_activity("weekly_report", "手动发送了最近 7 天总结")
        yield event.plain_result("周报已发到转告目标。")

    @filter.command("小红书转告这里")
    async def cmd_set_owner_target(self, event: AstrMessageEvent):
        """把当前 QQ 会话设为通知转告/周报目标（仅管理员）。"""
        is_admin = getattr(event, "is_admin", None)
        if not callable(is_admin) or not is_admin():
            yield event.plain_result("只有 AstrBot 管理员能设置转告目标。")
            return
        umo = str(getattr(event, "unified_msg_origin", "") or "").strip()
        if not umo:
            yield event.plain_result("没拿到当前会话 ID，设置失败。")
            return
        try:
            await persist_settings(
                self._cfg,
                {"owner_notify_target": umo, "owner_notify_enabled": True},
            )
        except Exception as exc:
            yield event.plain_result(f"保存转告目标失败：{self._shorten(exc, 300)}")
            return
        yield event.plain_result(
            "已把当前会话设为转告目标，并打开通知转告。周报也会发到这里。"
        )

    @filter.command("小红书确认")
    async def cmd_confirm_write(self, event: AstrMessageEvent):
        """执行刚挂起的 AI 写操作。"""
        key = self._write_session_key(event)
        pending = self._pending_writes.get(key)
        if not pending:
            yield event.plain_result("没有待确认的写操作。")
            return
        if time.time() - float(pending.get("created") or 0) > 600:
            self._pending_writes.pop(key, None)
            yield event.plain_result("这个待确认写操作已经过期，重新发起一次。")
            return
        expected_actor = str(pending.get("actor") or "")
        actual_actor = self._event_sender_key(event)
        if expected_actor and actual_actor and expected_actor != actual_actor:
            yield event.plain_result("这个待确认写操作是另一个人发起的，换发起人自己确认。")
            return
        self._pending_writes.pop(key, None)
        runner = pending.get("runner")
        if not callable(runner):
            yield event.plain_result("待确认内容丢了，重新发起一次。")
            return
        try:
            result = await runner()
        except Exception as exc:
            yield event.plain_result(f"写操作执行失败：{self._shorten(exc, 300)}")
            return
        yield event.plain_result(str(result or "操作完成。"))

    @filter.command("小红书放弃")
    async def cmd_cancel_write(self, event: AstrMessageEvent):
        """放弃待确认的 AI 写操作。"""
        key = self._write_session_key(event)
        pending = self._pending_writes.pop(key, None)
        if not pending:
            yield event.plain_result("没有待确认的写操作。")
            return
        yield event.plain_result("已放弃这次待确认写操作。")

    # ── AI 工具 ────────────────────────────────────────────────────
    @filter.llm_tool(name="xhs_publish_note")
    async def xhs_publish_note(
        self,
        event: AstrMessageEvent,
        images: str = "",
        title: str = "",
        content: str = "",
        topics: str = "",
        visibility: str = "",
        schedule_at: str = "",
        is_original: str = "",
        is_ai_generated: str = "",
        products: str = "",
        at_users: str = "",
    ) -> str:
        """在小红书发布一篇图文笔记。

        当用户明确要求在小红书发笔记、发图文、更新小红书时调用。发布前要确认内容已得到用户同意。如果当前消息里带了图片，images 可以留空。

        Args:
            images(string): 图片列表，支持 http(s) 图片链接或服务能读到的本地路径，多张用逗号或换行分隔；留空时使用当前消息里的图片
            title(string): 笔记标题（20 字以内）
            content(string): 笔记正文
            topics(string): 话题词，不带 # 号，多个用逗号或换行分隔
            visibility(string): 可见范围：公开可见、仅自己可见、仅互关好友可见；不填用设置里的默认
            schedule_at(string): 定时发布时间，ISO8601，例如 2026-12-28T20:00:00+08:00；不填立即发布
            is_original(string): 是否原创，填 是/否；不填用设置里的默认
            is_ai_generated(string): 是否 AI 生成，填 是/否；不填用设置里的默认
            products(string): 带货商品关键词，多个用逗号或换行分隔；不填用设置里的默认，填“无”可以不绑定
            at_users(string): 要 @ 的用户，多个用逗号或换行分隔
        """
        gate = self._ai_gate("publish")
        if gate:
            return gate

        image_sources = self._split_multi(images)
        if not image_sources:
            image_sources = self._extract_message_images(event)
        if not image_sources:
            return "缺少图片：请提供图片链接，或者把图片和发布指令放在同一条消息里。"

        title = str(title or "").strip()
        content = str(content or "").strip()
        if not title:
            return "缺少标题，请补充标题后再发布。"
        if not content:
            return "缺少正文，请补充正文后再发布。"

        try:
            publish_options = self._publish_tool_options(
                visibility=visibility,
                is_original=is_original,
                is_ai_generated=is_ai_generated,
                products=products,
                at_users=at_users,
            )
        except ValueError as exc:
            return str(exc)

        tags = [item.lstrip("#").strip() for item in self._split_multi(topics)]
        tags = [item for item in tags if item]

        schedule_value = str(schedule_at or "").strip() or None

        async def perform():
            ok, data, err = await self._call_service(
                self._client.publish_note,
                title=title,
                content=content,
                images=image_sources,
                tags=tags or None,
                visibility=publish_options["visibility"],
                schedule_at=schedule_value,
                is_original=publish_options["is_original"],
                is_ai_generated=publish_options["is_ai_generated"],
                products=publish_options["products"],
                at_users=publish_options["at_users"],
            )
            if not ok:
                return err
            self._log_activity(
                "publish_note",
                f"发布了图文《{title}》（{len(image_sources)} 张图）",
                detail={"title": title, "scheduled": bool(schedule_value)},
            )
            return format_publish_result(
                data, title=title, image_count=len(image_sources)
            )

        return await self._run_or_confirm_write(
            event,
            "发布图文笔记",
            f"发布图文《{title}》（{len(image_sources)} 张图）",
            perform,
        )

    @filter.llm_tool(name="xhs_publish_video")
    async def xhs_publish_video(
        self,
        event: AstrMessageEvent,
        video: str = "",
        title: str = "",
        content: str = "",
        topics: str = "",
        visibility: str = "",
        schedule_at: str = "",
        is_original: str = "",
        is_ai_generated: str = "",
        products: str = "",
    ) -> str:
        """在小红书发布一条视频笔记。

        当用户明确要求把视频发到小红书时调用。发布前要确认内容已得到用户同意。video 可以填视频直链、主服务能读到的本地路径；如果当前消息里带了视频，video 可以留空。表单不支持单独选封面。

        Args:
            video(string): 视频直链或主服务能读到的本地路径；留空时从当前消息（含引用消息）里取视频
            title(string): 笔记标题（20 字以内）
            content(string): 笔记正文
            topics(string): 话题词，不带 # 号，多个用逗号或换行分隔
            visibility(string): 可见范围：公开可见、仅自己可见、仅互关好友可见；不填用设置里的默认
            schedule_at(string): 定时发布时间，ISO8601，例如 2026-12-28T20:00:00+08:00；不填立即发布
            is_original(string): 是否原创，填 是/否；不填用设置里的默认
            is_ai_generated(string): 是否 AI 生成，填 是/否；不填用设置里的默认
            products(string): 带货商品关键词，多个用逗号或换行分隔；不填用设置里的默认，填“无”可以不绑定
        """
        gate = self._ai_gate("publish")
        if gate:
            return gate

        title = str(title or "").strip()
        content = str(content or "").strip()
        if not title:
            return "缺少标题，请补充标题后再发布。"
        if not content:
            return "缺少正文，请补充正文后再发布。"

        try:
            publish_options = self._publish_tool_options(
                visibility=visibility,
                is_original=is_original,
                is_ai_generated=is_ai_generated,
                products=products,
            )
        except ValueError as exc:
            return str(exc)

        video_value = str(video or "").strip()
        component = None
        if not video_value:
            component = self._find_message_video(event)
            if component is None:
                return (
                    "缺少视频：请给视频直链、主服务能读到的本地路径，"
                    "或者把视频和发布指令放在同一条消息里。"
                )
        try:
            video_path = await self._resolve_video_source(video_value, component=component)
        except ValueError as exc:
            return str(exc)

        tags = [item.lstrip("#").strip() for item in self._split_multi(topics)]
        tags = [item for item in tags if item]

        schedule_value = str(schedule_at or "").strip() or None

        async def perform():
            ok, data, err = await self._call_service(
                self._client.publish_video,
                title=title,
                content=content,
                video=video_path,
                tags=tags or None,
                visibility=publish_options["visibility"],
                schedule_at=schedule_value,
                is_original=publish_options["is_original"],
                is_ai_generated=publish_options["is_ai_generated"],
                products=publish_options["products"],
            )
            if not ok:
                return err
            self._log_activity(
                "publish_video",
                f"发布了视频《{title}》",
                detail={"title": title, "scheduled": bool(schedule_value)},
            )
            return format_video_publish_result(data, title=title)

        return await self._run_or_confirm_write(
            event,
            "发布视频笔记",
            f"发布视频《{title}》",
            perform,
        )

    @filter.llm_tool(name="xhs_search_notes")
    async def xhs_search_notes(
        self,
        event: AstrMessageEvent,
        keyword: str = "",
        num: str = "6",
        sort_by: str = "",
        note_type: str = "",
        publish_time: str = "",
        search_scope: str = "",
        location: str = "",
    ) -> str:
        """搜索小红书笔记。

        当用户想找小红书上的内容、查攻略、找参考时调用。

        Args:
            keyword(string): 搜索关键词
            num(string): 返回数量，1-15，默认 6
            sort_by(string): 排序：综合、最新、最多点赞、最多评论、最多收藏；不填用综合
            note_type(string): 笔记类型：视频、图文；不填为不限
            publish_time(string): 发布时间：一天内、一周内、半年内；不填为不限
            search_scope(string): 搜索范围：已看过、未看过、已关注；不填为不限
            location(string): 位置距离：同城、附近；不填为不限
        """
        gate = self._ai_gate("search")
        if gate:
            return gate
        keyword = str(keyword or "").strip()
        if not keyword:
            return "缺少搜索关键词。"
        count = self._as_int(num, 6, 1, 15)
        try:
            filters = normalize_search_filters(
                {
                    "sort_by": sort_by,
                    "note_type": note_type,
                    "publish_time": publish_time,
                    "search_scope": search_scope,
                    "location": location,
                }
            )
        except ValueError as exc:
            return str(exc)

        ok, data, err = await self._call_service(
            self._client.search_feeds,
            keyword,
            filters=filters or None,
        )
        if not ok:
            return err
        return format_search_results(data, keyword, limit=count)

    @filter.llm_tool(name="xhs_note_detail")
    async def xhs_note_detail(
        self,
        event: AstrMessageEvent,
        url: str = "",
    ) -> str:
        """看一篇小红书笔记的详情。

        当用户发来小红书链接或想问某篇笔记写了什么、作者是谁、数据怎么样时调用。

        Args:
            url(string): 小红书笔记链接或分享文案
        """
        gate = self._ai_gate("search")
        if gate:
            return gate
        if not str(url or "").strip():
            return "缺少小红书笔记链接。"
        try:
            ref = await resolve_note_ref(str(url))
        except ValueError as exc:
            return f"链接解析失败：{exc}"

        ok, data, err = await self._call_service(
            self._client.get_feed_detail,
            ref.feed_id,
            ref.xsec_token,
        )
        if not ok:
            return err
        return format_note_detail(data)

    @filter.llm_tool(name="xhs_note_comments")
    async def xhs_note_comments(
        self,
        event: AstrMessageEvent,
        url: str = "",
        num: str = "8",
    ) -> str:
        """读取一篇小红书笔记的评论。

        当用户想看看评论区怎么说，或者准备回复某条评论时调用。返回结果会带评论 ID，便于后续回复。

        Args:
            url(string): 小红书笔记链接或分享文案
            num(string): 读取评论数量，1-15，默认 8
        """
        gate = self._ai_gate("search")
        if gate:
            return gate
        if not str(url or "").strip():
            return "缺少小红书笔记链接。"
        count = self._as_int(num, 8, 1, 15)
        try:
            ref = await resolve_note_ref(str(url))
        except ValueError as exc:
            return f"链接解析失败：{exc}"

        load_all = count > 10
        comment_config = {"max_comment_items": count} if load_all else None
        ok, data, err = await self._call_service(
            self._client.get_feed_detail,
            ref.feed_id,
            ref.xsec_token,
            load_all_comments=load_all,
            comment_config=comment_config,
        )
        if not ok:
            return err
        return format_comments(data, limit=count, include_ids=True)

    @filter.llm_tool(name="xhs_notifications")
    async def xhs_notifications(
        self,
        event: AstrMessageEvent,
        tab: str = "",
        num: str = "10",
    ) -> str:
        """查看小红书通知列表。

        当用户想看谁评论了、谁点赞或收藏了、谁关注了小红书时调用。支持三个分区：评论和@（默认）、赞和收藏、新增关注。查看列表会清除所选分区的未读标记；只需要未读数时请改用 xhs_notification_unread。不要在结果不明时重复调用。

        Args:
            tab(string): 分区：mentions=评论和@（默认），likes=赞和收藏，connections=新增关注，也接受中文分区名
            num(string): 返回条数，1-30，默认 10
        """
        gate = self._ai_gate("search")
        if gate:
            return gate
        try:
            tab_value = normalize_notification_tab(tab)
        except ValueError as exc:
            return str(exc)
        limit = self._as_int(num, 10, 1, 30)
        ok, data, err = await self._call_service(
            self._client.list_notifications,
            tab_value,
            limit,
        )
        if not ok:
            return err
        return format_notifications(data, tab=tab_value, limit=limit)

    @filter.llm_tool(name="xhs_notification_unread")
    async def xhs_notification_unread(self, event: AstrMessageEvent) -> str:
        """查看小红书通知未读数。

        当用户只问有没有新通知、各个分区有几条未读时调用。只读，不会清除未读标记。
        """
        gate = self._ai_gate("search")
        if gate:
            return gate
        ok, data, err = await self._call_service(self._client.get_notification_unread)
        if not ok:
            return err
        return format_notification_unread(data)

    @filter.llm_tool(name="xhs_user_profile")
    async def xhs_user_profile(
        self,
        event: AstrMessageEvent,
        url: str = "",
        tab: str = "",
    ) -> str:
        """看一个用户的小红书主页和笔记列表。

        Args:
            url(string): 小红书用户主页链接，需带完整的 xsec_token
            tab(string): 分区：笔记、收藏、点赞；不填看笔记
        """
        gate = self._ai_gate("search")
        if gate:
            return gate
        if not str(url or "").strip():
            return "缺少小红书用户主页链接。"
        try:
            profile_tab = parse_profile_tab(tab)
            ref = await resolve_user_ref(str(url))
        except ValueError as exc:
            return f"链接解析失败：{exc}"
        ok, data, err = await self._call_service(
            self._client.get_user_profile,
            ref.user_id,
            ref.xsec_token,
            profile_tab,
        )
        if not ok:
            return err
        return format_user_profile(data)

    @filter.llm_tool(name="xhs_my_profile")
    async def xhs_my_profile(
        self,
        event: AstrMessageEvent,
        tab: str = "",
    ) -> str:
        """查看当前登录账号的主页和笔记列表。

        Args:
            tab(string): 分区：笔记、收藏、点赞；不填看笔记
        """
        gate = self._ai_gate("search")
        if gate:
            return gate
        try:
            profile_tab = parse_profile_tab(tab)
        except ValueError as exc:
            return str(exc)
        ok, data, err = await self._call_service(
            self._client.get_my_profile,
            profile_tab,
        )
        if not ok:
            return err
        return format_user_profile(data, is_me=True)

    @filter.llm_tool(name="xhs_reply_notification")
    async def xhs_reply_notification(
        self,
        event: AstrMessageEvent,
        comment_id: str = "",
        content: str = "",
    ) -> str:
        """在通知里原地回复一条评论。

        comment_id 从 xhs_notifications 或 /小红书通知 的结果里取，通常形如“评论ID：...”。

        Args:
            comment_id(string): 通知里的评论 ID
            content(string): 回复内容
        """
        gate = self._ai_gate("interact")
        if gate:
            return gate
        comment_id = str(comment_id or "").strip()
        content = str(content or "").strip()
        if not comment_id:
            return "缺少评论 ID。"
        if not content:
            return "回复内容不能为空。"
        async def perform():
            ok, data, err = await self._call_service(
                self._client.reply_notification,
                comment_id,
                content,
            )
            if not ok:
                return err
            self._log_activity(
                "notification_reply",
                "AI 回复了通知里的评论",
                detail={"comment_id": comment_id},
            )
            return format_action_result(data, default="回复成功")

        return await self._run_or_confirm_write(
            event,
            "回复通知评论",
            f"在通知里回复评论 {comment_id}",
            perform,
        )

    @filter.llm_tool(name="xhs_like_notification")
    async def xhs_like_notification(
        self,
        event: AstrMessageEvent,
        comment_id: str = "",
        unlike: str = "",
    ) -> str:
        """给通知里的评论点赞或取消点赞。

        Args:
            comment_id(string): 通知里的评论 ID
            unlike(string): 填“是”取消点赞；不填或“否”是点赞
        """
        gate = self._ai_gate("interact")
        if gate:
            return gate
        comment_id = str(comment_id or "").strip()
        if not comment_id:
            return "缺少评论 ID。"
        try:
            should_unlike = self._bool_option(unlike, "取消点赞", False)
        except ValueError as exc:
            return str(exc)
        async def perform():
            ok, data, err = await self._call_service(
                self._client.like_notification,
                comment_id,
                unlike=should_unlike,
            )
            if not ok:
                return err
            self._log_activity(
                "notification_unlike" if should_unlike else "notification_like",
                "AI 取消点赞通知评论" if should_unlike else "AI 给通知评论点赞",
                detail={"comment_id": comment_id},
            )
            return format_action_result(
                data, default="已取消点赞" if should_unlike else "点赞成功"
            )

        return await self._run_or_confirm_write(
            event,
            "取消点赞通知评论" if should_unlike else "点赞通知评论",
            f"{'取消点赞' if should_unlike else '点赞'}评论通知 {comment_id}",
            perform,
        )

    @filter.llm_tool(name="xhs_like_note")
    async def xhs_like_note(
        self,
        event: AstrMessageEvent,
        url: str = "",
        unlike: bool = False,
    ) -> str:
        """给小红书笔记点赞或取消点赞。

        当用户明确要求点赞、取消点赞某篇小红书笔记时调用。

        Args:
            url(string): 小红书笔记链接或分享文案
            unlike(boolean): 传 true 表示取消点赞，默认 false
        """
        gate = self._ai_gate("interact")
        if gate:
            return gate
        if not str(url or "").strip():
            return "缺少小红书笔记链接。"
        try:
            ref = await resolve_note_ref(str(url))
        except ValueError as exc:
            return f"链接解析失败：{exc}"

        unlike_value = self._as_bool(unlike)

        async def perform():
            ok, data, err = await self._call_service(
                self._client.like_feed,
                ref.feed_id,
                ref.xsec_token,
                unlike=unlike_value,
            )
            if not ok:
                return err
            self._log_activity(
                "unlike" if unlike_value else "like",
                f"{'取消点赞' if unlike_value else '点赞'}了笔记 {ref.feed_id}",
                detail={"feed_id": ref.feed_id},
            )
            return format_action_result(
                data, default="已取消点赞" if unlike_value else "点赞成功"
            )

        return await self._run_or_confirm_write(
            event,
            "取消点赞笔记" if unlike_value else "点赞笔记",
            f"{'取消点赞' if unlike_value else '点赞'}笔记 {ref.feed_id}",
            perform,
        )

    @filter.llm_tool(name="xhs_collect_note")
    async def xhs_collect_note(
        self,
        event: AstrMessageEvent,
        url: str = "",
        unfavorite: bool = False,
    ) -> str:
        """收藏或取消收藏一篇小红书笔记。

        当用户明确要求收藏、取消收藏某篇小红书笔记时调用。

        Args:
            url(string): 小红书笔记链接或分享文案
            unfavorite(boolean): 传 true 表示取消收藏，默认 false
        """
        gate = self._ai_gate("interact")
        if gate:
            return gate
        if not str(url or "").strip():
            return "缺少小红书笔记链接。"
        try:
            ref = await resolve_note_ref(str(url))
        except ValueError as exc:
            return f"链接解析失败：{exc}"

        unfavorite_value = self._as_bool(unfavorite)

        async def perform():
            ok, data, err = await self._call_service(
                self._client.favorite_feed,
                ref.feed_id,
                ref.xsec_token,
                unfavorite=unfavorite_value,
            )
            if not ok:
                return err
            self._log_activity(
                "unfavorite" if unfavorite_value else "favorite",
                f"{'取消收藏' if unfavorite_value else '收藏'}了笔记 {ref.feed_id}",
                detail={"feed_id": ref.feed_id},
            )
            return format_action_result(
                data, default="已取消收藏" if unfavorite_value else "收藏成功"
            )

        return await self._run_or_confirm_write(
            event,
            "取消收藏笔记" if unfavorite_value else "收藏笔记",
            f"{'取消收藏' if unfavorite_value else '收藏'}笔记 {ref.feed_id}",
            perform,
        )

    @filter.llm_tool(name="xhs_follow_user")
    async def xhs_follow_user(self, event: AstrMessageEvent, url: str = "") -> str:
        """关注一个小红书用户。

        当用户明确要求关注某个小红书博主或用户时调用。需要该用户的个人主页链接或用户 ID，笔记链接不行。关注是写操作；如果结果不明，不要自动重复调用。

        Args:
            url(string): 小红书用户主页链接或用户 ID
        """
        gate = self._ai_gate("interact")
        if gate:
            return gate
        link = str(url or "").strip()
        if not link:
            return "缺少用户主页链接或用户 ID。"
        async def perform():
            ok, _result, text = await self._follow_target(link)
            if ok:
                self._log_activity("follow", text)
            return text

        return await self._run_or_confirm_write(
            event,
            "关注用户",
            f"关注小红书用户：{link}",
            perform,
        )

    @filter.llm_tool(name="xhs_comment_note")
    async def xhs_comment_note(
        self,
        event: AstrMessageEvent,
        url: str = "",
        content: str = "",
    ) -> str:
        """给一篇小红书笔记发表评论。

        当用户明确要求在某篇笔记下评论时调用。评论内容要用用户表达的意思，不要自行编造。

        Args:
            url(string): 小红书笔记链接或分享文案
            content(string): 评论内容
        """
        gate = self._ai_gate("interact")
        if gate:
            return gate
        content = str(content or "").strip()
        if not str(url or "").strip():
            return "缺少小红书笔记链接。"
        if not content:
            return "缺少评论内容。"
        try:
            ref = await resolve_note_ref(str(url))
        except ValueError as exc:
            return f"链接解析失败：{exc}"

        async def perform():
            ok, data, err = await self._call_service(
                self._client.post_comment,
                ref.feed_id,
                ref.xsec_token,
                content,
            )
            if not ok:
                return err
            self._log_activity(
                "comment",
                f"给笔记 {ref.feed_id} 发了评论",
                detail={"feed_id": ref.feed_id},
            )
            return format_action_result(data, default="评论已发表")

        return await self._run_or_confirm_write(
            event,
            "发表评论",
            f"给笔记 {ref.feed_id} 发表评论",
            perform,
        )

    @filter.llm_tool(name="xhs_reply_comment")
    async def xhs_reply_comment(
        self,
        event: AstrMessageEvent,
        url: str = "",
        content: str = "",
        comment_id: str = "",
        user_id: str = "",
    ) -> str:
        """回复小红书笔记下的某条评论。

        当用户要回复评论区里的某个人或某条评论时调用。comment_id 和 user_id 至少提供一个。

        Args:
            url(string): 小红书笔记链接或分享文案
            content(string): 回复内容
            comment_id(string): 被回复的评论 ID，可从 xhs_note_comments 的结果里拿
            user_id(string): 被回复用户的 ID，和 comment_id 至少提供一个
        """
        gate = self._ai_gate("interact")
        if gate:
            return gate
        content = str(content or "").strip()
        comment_id = str(comment_id or "").strip()
        user_id = str(user_id or "").strip()
        if not str(url or "").strip():
            return "缺少小红书笔记链接。"
        if not content:
            return "缺少回复内容。"
        if not comment_id and not user_id:
            return "回复评论需要 comment_id 或 user_id 其中一个。"
        try:
            ref = await resolve_note_ref(str(url))
        except ValueError as exc:
            return f"链接解析失败：{exc}"

        async def perform():
            ok, data, err = await self._call_service(
                self._client.reply_comment,
                ref.feed_id,
                ref.xsec_token,
                content,
                comment_id=comment_id or None,
                user_id=user_id or None,
            )
            if not ok:
                return err
            self._log_activity(
                "reply",
                f"回复了笔记 {ref.feed_id} 下的评论",
                detail={"feed_id": ref.feed_id, "comment_id": comment_id},
            )
            return format_action_result(data, default="回复已发表")

        return await self._run_or_confirm_write(
            event,
            "回复评论",
            f"回复笔记 {ref.feed_id} 下的评论",
            perform,
        )

    @filter.llm_tool(name="xhs_account_status")
    async def xhs_account_status(self, event: AstrMessageEvent) -> str:
        """查询小红书账号当前状态。

        当用户问小红书机器人还能不能用、登录状态怎么样、最近养号情况时调用。只读，不产生操作。
        """
        health, login, login_error = await self._live_status(force_login=False)
        return self._render_status_text(health, login, login_error)

    # ── 小工具 ──────────────────────────────────────────────────────
    @staticmethod
    def _as_int(value: Any, default: int, minimum: int, maximum: int) -> int:
        try:
            result = int(str(value).strip())
        except (TypeError, ValueError):
            result = default
        return max(minimum, min(maximum, result))

    @staticmethod
    def _as_bool(value: Any) -> bool:
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "yes", "on", "是")

    @staticmethod
    def _split_multi(raw: Any) -> list[str]:
        return [item.strip() for item in re.split(r"[\n,，]+", str(raw or "")) if item.strip()]

    def _extract_message_images(self, event: AstrMessageEvent) -> list[str]:
        """从当前消息（包括引用的消息）里取图片链接或本地路径。"""

        found: list[str] = []
        seen: set[str] = set()

        def add(source: Any) -> None:
            value = str(source or "").strip()
            if not value or value.startswith("base64://"):
                return
            if value not in seen:
                seen.add(value)
                found.append(value)

        def visit(components: Any, depth: int = 0) -> None:
            if depth > 2 or not components:
                return
            for component in components:
                if isinstance(component, Image):
                    url = str(getattr(component, "url", "") or "").strip()
                    file = str(getattr(component, "file", "") or "").strip()
                    path = str(getattr(component, "path", "") or "").strip()
                    if url.startswith(("http://", "https://")):
                        add(url)
                    elif file.startswith(("http://", "https://")):
                        add(file)
                    elif path:
                        add(path)
                    elif file:
                        add(file)
                nested = getattr(component, "chain", None)
                if nested:
                    try:
                        visit(nested, depth + 1)
                    except Exception:
                        pass

        message_obj = getattr(event, "message_obj", None)
        if message_obj is not None:
            visit(getattr(message_obj, "message", []) or [])
        return found

    def _find_message_video(self, event: AstrMessageEvent) -> Any | None:
        """从当前消息或引用消息里找第一个视频组件。"""

        def visit(components: Any, depth: int = 0) -> Any | None:
            if depth > 2 or not components:
                return None
            for component in components:
                if isinstance(component, Video):
                    return component
                nested = getattr(component, "chain", None)
                if nested:
                    try:
                        found = visit(nested, depth + 1)
                    except Exception:
                        found = None
                    if found is not None:
                        return found
            return None

        message_obj = getattr(event, "message_obj", None)
        if message_obj is None:
            return None
        return visit(getattr(message_obj, "message", []) or [])

    def _video_service_data_dir(self) -> str:
        value = self._cfg_get(
            "video_service_data_dir",
            DEFAULT_VIDEO_SERVICE_DATA_DIR,
        )
        return str(value or "").strip()

    def _service_video_path(self, local_path: str) -> str:
        local_root = ""
        try:
            from astrbot.core.utils.astrbot_path import get_astrbot_data_path

            local_root = get_astrbot_data_path()
        except Exception:
            local_root = ""
        return map_video_path_for_service(
            local_path,
            local_data_root=local_root,
            service_data_dir=self._video_service_data_dir(),
        )

    async def _resolve_video_source(
        self,
        source: str,
        *,
        component: Any | None = None,
    ) -> str:
        """把消息视频、视频直链或本地路径换成主服务能读到的本地路径。"""

        value = str(source or "").strip()
        if component is not None:
            try:
                local_path = await component.convert_to_file_path()
            except Exception as exc:
                raise ValueError(f"读取消息里的视频失败：{self._shorten(exc, 200)}") from exc
            if not str(local_path or "").strip():
                raise ValueError("消息里的视频没有拿到本地文件。")
            return self._service_video_path(str(local_path or ""))
        if not value:
            raise ValueError("缺少视频")

        if value.startswith(("http://", "https://", "file://", "base64://", "data:")):
            try:
                local_path = await Video(file=value).convert_to_file_path()
            except Exception as exc:
                raise ValueError(f"下载视频失败：{self._shorten(exc, 200)}") from exc
            if not str(local_path or "").strip():
                raise ValueError("视频链接没有下载到本地文件。")
            return self._service_video_path(str(local_path or ""))

        path = Path(value).expanduser()
        try:
            exists = path.exists()
        except OSError:
            exists = False
        if exists:
            return self._service_video_path(str(path))
        if path.is_absolute():
            # 可能是主服务那边才有的本机路径，交给服务检查。
            return value
        raise ValueError(
            "找不到视频文件；请给视频直链、主服务能读到的绝对路径，"
            "或者把视频和指令放在同一条消息里。"
        )

    # ── 面板接口 ────────────────────────────────────────────────────
    def _register_web_apis(self, context: Context) -> None:
        routes = [
            (f"/{PLUGIN_NAME}/status", self.web_status, ["GET"], "小红书状态"),
            (f"/{PLUGIN_NAME}/login/check", self.web_login_check, ["POST"], "检查登录"),
            (f"/{PLUGIN_NAME}/login/qr", self.web_login_qr, ["POST"], "获取登录二维码"),
            (f"/{PLUGIN_NAME}/logout", self.web_logout, ["POST"], "退出登录"),
            (f"/{PLUGIN_NAME}/follow", self.web_follow, ["POST"], "关注用户"),
            (f"/{PLUGIN_NAME}/notifications/unread", self.web_notifications_unread, ["POST"], "读取通知未读"),
            (f"/{PLUGIN_NAME}/notifications/list", self.web_notifications_list, ["POST"], "读取通知列表"),
            (f"/{PLUGIN_NAME}/nurture/run", self.web_nurture_run, ["POST"], "立即浏览养号"),
            (f"/{PLUGIN_NAME}/settings", self.web_settings, ["GET"], "读取面板设置"),
            (f"/{PLUGIN_NAME}/settings", self.web_settings_save, ["POST"], "保存面板设置"),
            (f"/{PLUGIN_NAME}/notifications/reply", self.web_notifications_reply, ["POST"], "回复通知评论"),
            (f"/{PLUGIN_NAME}/notifications/like", self.web_notifications_like, ["POST"], "给通知评论点赞"),
            (f"/{PLUGIN_NAME}/activity", self.web_activity, ["GET"], "读取今日活动和周报"),
        ]
        for path, handler, methods, desc in routes:
            try:
                context.register_web_api(path, handler, methods=methods, desc=desc)
            except Exception as exc:
                logger.warning("[xhs] 注册面板接口 %s 失败：%s", path, exc)

    async def web_status(self):
        return json_response(await self._status_payload_live())

    async def web_login_check(self):
        try:
            login = await self._check_login(force=True)
        except XhsServiceError as exc:
            return error_response(self._service_error_text(exc), status_code=502)
        return json_response(dict(login, error=""))

    async def web_login_qr(self):
        ok, data, err = await self._call_service(self._client.get_login_qrcode)
        if not ok:
            return error_response(err, status_code=502)

        if data.get("is_logged_in"):
            previous = self._login_state or {}
            checked_at = time.time()
            self._login_state = {
                "checked": True,
                "is_logged_in": True,
                "username": str(previous.get("username") or ""),
                "user_id": str(previous.get("user_id") or ""),
                "checked_at": checked_at,
            }
            self._login_checked_at = checked_at
            self._login_error = ""
            return json_response(
                {
                    "already": True,
                    "is_logged_in": True,
                    "image": "",
                    "timeout": str(data.get("timeout") or ""),
                }
            )

        try:
            data_url, payload = self._split_qr_image(str(data.get("img") or ""))
        except ValueError as exc:
            return error_response(f"二维码数据有问题：{exc}", status_code=502)
        if not payload:
            return error_response("服务没有返回二维码", status_code=502)

        self._login_state = None
        self._login_checked_at = 0.0
        self._login_error = ""
        return json_response(
            {
                "already": False,
                "is_logged_in": False,
                "image": data_url,
                "timeout": str(data.get("timeout") or ""),
            }
        )

    async def web_logout(self):
        ok, data, err = await self._call_service(self._client.delete_cookies)
        if not ok:
            return error_response(err, status_code=502)
        checked_at = time.time()
        self._login_state = {
            "checked": True,
            "is_logged_in": False,
            "username": "",
            "user_id": "",
            "checked_at": checked_at,
        }
        self._login_checked_at = checked_at
        self._login_error = ""
        return json_response(
            {"message": str(data.get("message") or "小红书已退出登录。")}
        )

    async def web_follow(self):
        try:
            body = await request.json(default={})
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        target = str(body.get("url") or "").strip()
        if not target:
            return error_response("关注需要用户主页链接或用户 ID。", status_code=400)
        ok, result, message = await self._follow_target(target)
        if not ok:
            return error_response(message, status_code=400)
        self._log_activity("follow", message)
        payload = {"ok": True, "message": message}
        payload.update(result)
        return json_response(payload)

    async def web_notifications_unread(self):
        ok, data, err = await self._call_service(self._client.get_notification_unread)
        if not ok:
            return error_response(err, status_code=502)
        unread = data if isinstance(data, dict) else {}
        return json_response(
            {
                "ok": True,
                "message": format_notification_unread(unread),
                "unread": unread,
            }
        )

    async def web_notifications_list(self):
        try:
            body = await request.json(default={})
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        try:
            tab = normalize_notification_tab(str(body.get("tab") or "mentions"))
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        limit = self._as_int(body.get("limit") or body.get("num") or 10, 10, 1, 30)
        ok, data, err = await self._call_service(
            self._client.list_notifications,
            tab,
            limit,
        )
        if not ok:
            return error_response(err, status_code=502)
        ui_data = notification_items_for_ui(data, tab=tab, limit=limit)
        return json_response(
            {
                "ok": True,
                "message": format_notifications(data, tab=tab, limit=limit),
                "tab": tab,
                "limit": limit,
                "filtered": ui_data["filtered"],
                "items": ui_data["items"],
            }
        )

    def _activity_payload(self) -> dict[str, Any]:
        today_events = self._activity.events_today()
        week_events = self._activity.events_recent(7)
        return {
            "date": self._local_date(),
            "labels": ACTIVITY_LABELS,
            "today": {
                "events": [
                    {
                        **event,
                        "label": ACTIVITY_LABELS.get(
                            str(event.get("kind") or ""),
                            str(event.get("kind") or ""),
                        ),
                    }
                    for event in today_events
                ],
                "counts": self._activity.summary(today_events),
            },
            "week": {
                "events_count": len(week_events),
                "counts": self._activity.summary(week_events),
                "report": self._activity.weekly_report(7),
            },
        }

    async def web_activity(self):
        return json_response({"ok": True, **self._activity_payload()})

    async def web_notifications_reply(self):
        try:
            body = await request.json(default={})
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        comment_id = str(body.get("comment_id") or "").strip()
        content = str(body.get("content") or "").strip()
        if not comment_id:
            return error_response("缺少评论 ID。", status_code=400)
        if not content:
            return error_response("回复内容不能为空。", status_code=400)
        ok, data, err = await self._call_service(
            self._client.reply_notification,
            comment_id,
            content,
        )
        if not ok:
            return error_response(err, status_code=502)
        self._log_activity(
            "notification_reply",
            "在面板里回复了通知评论",
            detail={"comment_id": comment_id},
        )
        return json_response(
            {
                "ok": True,
                "message": format_action_result(data, default="回复成功"),
            }
        )

    async def web_notifications_like(self):
        try:
            body = await request.json(default={})
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        comment_id = str(body.get("comment_id") or "").strip()
        if not comment_id:
            return error_response("缺少评论 ID。", status_code=400)
        unlike = bool(body.get("unlike"))
        ok, data, err = await self._call_service(
            self._client.like_notification,
            comment_id,
            unlike=unlike,
        )
        if not ok:
            return error_response(err, status_code=502)
        self._log_activity(
            "notification_unlike" if unlike else "notification_like",
            "在面板里取消点赞了通知评论" if unlike else "在面板里给通知评论点了赞",
            detail={"comment_id": comment_id},
        )
        return json_response(
            {
                "ok": True,
                "message": format_action_result(
                    data, default="已取消点赞" if unlike else "点赞成功"
                ),
            }
        )

    async def web_settings(self):
        return json_response({"ok": True, "settings": read_settings(self._cfg)})

    async def web_settings_save(self):
        try:
            body = await request.json(default={})
        except Exception:
            body = {}
        try:
            updates = parse_settings_update(body)
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        if not updates:
            return json_response(
                {
                    "ok": True,
                    "message": "没有需要保存的设置。",
                    "settings": read_settings(self._cfg),
                    "service_reconnected": False,
                }
            )
        try:
            await persist_settings(self._cfg, updates)
        except Exception as exc:
            logger.warning("[xhs] 保存插件设置失败：%s", exc)
            return error_response(f"设置保存失败：{exc}", status_code=500)
        reconnected = await self._apply_settings_runtime(updates)
        message = (
            "设置已保存，服务连接已更新。" if reconnected else "设置已保存。"
        )
        return json_response(
            {
                "ok": True,
                "message": message,
                "settings": read_settings(self._cfg),
                "service_reconnected": reconnected,
            }
        )

    async def web_nurture_run(self):
        cfg = self._nurture_config()
        if not cfg["enabled"]:
            return error_response("养号总开关是关的（nurture_enabled=false）。", status_code=400)

        health = await self._health_snapshot()
        if not health.get("ok"):
            return error_response(
                str(health.get("error") or "小红书服务不可用"), status_code=502
            )
        if not self._begin_browse():
            return error_response("已经在浏览推荐流了，等这一轮结束。", status_code=409)
        try:
            self._browse_task = asyncio.create_task(self._perform_browse("web"))
        except Exception as exc:
            self._browse_active = False
            return error_response(f"启动养号失败：{exc}", status_code=500)
        return json_response({"started": True, "rounds": cfg["rounds"]})
