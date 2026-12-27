"""xiaohongshu-mcp HTTP 接口的薄客户端。"""

from __future__ import annotations

import json
import logging
from typing import Any

import aiohttp

logger = logging.getLogger("astrbot_plugin_xiaohongshu.service")


class XhsServiceError(RuntimeError):
    """服务返回错误、网络不通或超时。"""

    def __init__(self, message: str, *, code: str = "", status: int = 0):
        super().__init__(message)
        self.code = code
        self.status = status


class XhsServiceClient:
    """只通过 HTTP 调用 xiaohongshu-mcp，不操作浏览器。"""

    def __init__(
        self,
        base_url: str,
        token: str = "",
        *,
        request_timeout: float = 90.0,
        publish_timeout: float = 600.0,
    ) -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        self.token = (token or "").strip()
        self.request_timeout = max(5.0, float(request_timeout or 90.0))
        self.publish_timeout = max(30.0, float(publish_timeout or 600.0))
        self._session: aiohttp.ClientSession | None = None

    async def _session_or_create(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def _request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        if not self.base_url:
            raise XhsServiceError("xiaohongshu-mcp 服务地址是空的，请先在插件设置里填写")

        session = await self._session_or_create()
        headers: dict[str, str] = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        url = f"{self.base_url}{path}"
        request_timeout = aiohttp.ClientTimeout(total=float(timeout or self.request_timeout))

        try:
            async with session.request(
                method,
                url,
                json=payload,
                params=params,
                headers=headers,
                timeout=request_timeout,
            ) as response:
                raw = await response.text()
                try:
                    body: Any = json.loads(raw) if raw else {}
                except json.JSONDecodeError:
                    body = {"message": raw[:500]}

                failed = response.status >= 400
                if isinstance(body, dict) and body.get("success") is False:
                    failed = True
                if failed:
                    code = ""
                    if isinstance(body, dict):
                        code = str(body.get("code") or body.get("error") or "")
                    raise XhsServiceError(
                        _error_message(body, raw, response.status),
                        code=code,
                        status=response.status,
                    )

                if isinstance(body, dict):
                    if "data" in body:
                        return body["data"]
                    return body
                return body
        except XhsServiceError:
            raise
        except aiohttp.ClientError as exc:
            logger.warning("请求 xiaohongshu-mcp 失败：%s %s (%s)", method, path, exc)
            raise XhsServiceError("连不上小红书服务，请确认服务是否启动") from exc
        except TimeoutError as exc:
            logger.warning("请求 xiaohongshu-mcp 超时：%s %s", method, path)
            raise XhsServiceError("小红书服务响应超时，请稍后再试") from exc

    async def health(self) -> dict[str, Any]:
        data = await self._request("GET", "/health", timeout=15)
        return data if isinstance(data, dict) else {}

    async def check_login(self) -> dict[str, Any]:
        data = await self._request("GET", "/api/v1/login/status", timeout=120)
        return data if isinstance(data, dict) else {}

    async def get_login_qrcode(self) -> dict[str, Any]:
        data = await self._request("GET", "/api/v1/login/qrcode", timeout=120)
        return data if isinstance(data, dict) else {}

    async def delete_cookies(self) -> dict[str, Any]:
        data = await self._request("DELETE", "/api/v1/login/cookies", timeout=30)
        return data if isinstance(data, dict) else {}

    async def list_feeds(self) -> dict[str, Any]:
        data = await self._request("GET", "/api/v1/feeds/list", timeout=120)
        return data if isinstance(data, dict) else {"feeds": data}

    async def search_feeds(
        self,
        keyword: str,
        *,
        filters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"keyword": keyword}
        if filters:
            payload["filters"] = filters
        data = await self._request("POST", "/api/v1/feeds/search", payload=payload, timeout=120)
        return data if isinstance(data, dict) else {"feeds": data}

    async def get_feed_detail(
        self,
        feed_id: str,
        xsec_token: str,
        *,
        load_all_comments: bool = False,
        comment_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "feed_id": feed_id,
            "xsec_token": xsec_token,
            "load_all_comments": bool(load_all_comments),
        }
        if comment_config:
            payload["comment_config"] = comment_config
        data = await self._request("POST", "/api/v1/feeds/detail", payload=payload, timeout=150)
        return data if isinstance(data, dict) else {}

    async def publish_note(
        self,
        *,
        title: str,
        content: str,
        images: list[str],
        tags: list[str] | None = None,
        visibility: str | None = None,
        at_users: list[str] | None = None,
        schedule_at: str | None = None,
        is_original: bool | None = None,
        is_ai_generated: bool | None = None,
        products: list[str] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "title": title,
            "content": content,
            "images": images,
        }
        if tags:
            payload["tags"] = tags
        if visibility:
            payload["visibility"] = visibility
        if at_users:
            payload["at_users"] = at_users
        if schedule_at:
            payload["schedule_at"] = schedule_at
        if is_original is not None:
            payload["is_original"] = bool(is_original)
        if is_ai_generated is not None:
            payload["is_ai_generated"] = bool(is_ai_generated)
        if products:
            payload["products"] = products
        data = await self._request(
            "POST",
            "/api/v1/publish",
            payload=payload,
            timeout=self.publish_timeout,
        )
        return data if isinstance(data, dict) else {}

    async def publish_video(
        self,
        *,
        title: str,
        content: str,
        video: str,
        tags: list[str] | None = None,
        visibility: str | None = None,
        schedule_at: str | None = None,
        is_original: bool | None = None,
        is_ai_generated: bool | None = None,
        products: list[str] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "title": title,
            "content": content,
            "video": video,
        }
        if tags:
            payload["tags"] = tags
        if visibility:
            payload["visibility"] = visibility
        if schedule_at:
            payload["schedule_at"] = schedule_at
        if is_original is not None:
            payload["is_original"] = bool(is_original)
        if is_ai_generated is not None:
            payload["is_ai_generated"] = bool(is_ai_generated)
        if products:
            payload["products"] = products
        data = await self._request(
            "POST",
            "/api/v1/publish_video",
            payload=payload,
            timeout=self.publish_timeout,
        )
        return data if isinstance(data, dict) else {}

    async def post_comment(self, feed_id: str, xsec_token: str, content: str) -> dict[str, Any]:
        payload = {"feed_id": feed_id, "xsec_token": xsec_token, "content": content}
        data = await self._request("POST", "/api/v1/feeds/comment", payload=payload, timeout=150)
        return data if isinstance(data, dict) else {}

    async def reply_comment(
        self,
        feed_id: str,
        xsec_token: str,
        content: str,
        *,
        comment_id: str | None = None,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "feed_id": feed_id,
            "xsec_token": xsec_token,
            "content": content,
        }
        if comment_id:
            payload["comment_id"] = comment_id
        if user_id:
            payload["user_id"] = user_id
        data = await self._request(
            "POST",
            "/api/v1/feeds/comment/reply",
            payload=payload,
            timeout=150,
        )
        return data if isinstance(data, dict) else {}

    async def like_feed(
        self,
        feed_id: str,
        xsec_token: str,
        *,
        unlike: bool = False,
    ) -> dict[str, Any]:
        payload = {"feed_id": feed_id, "xsec_token": xsec_token, "unlike": bool(unlike)}
        data = await self._request("POST", "/api/v1/feeds/like", payload=payload, timeout=150)
        return data if isinstance(data, dict) else {}

    async def favorite_feed(
        self,
        feed_id: str,
        xsec_token: str,
        *,
        unfavorite: bool = False,
    ) -> dict[str, Any]:
        payload = {
            "feed_id": feed_id,
            "xsec_token": xsec_token,
            "unfavorite": bool(unfavorite),
        }
        data = await self._request("POST", "/api/v1/feeds/favorite", payload=payload, timeout=150)
        return data if isinstance(data, dict) else {}

    async def reply_notification(self, comment_id: str, content: str) -> dict[str, Any]:
        payload = {
            "comment_id": str(comment_id or "").strip(),
            "content": str(content or "").strip(),
        }
        data = await self._request(
            "POST",
            "/api/v1/notifications/reply",
            payload=payload,
            timeout=150,
        )
        return data if isinstance(data, dict) else {}

    async def like_notification(
        self,
        comment_id: str,
        *,
        unlike: bool = False,
    ) -> dict[str, Any]:
        payload = {
            "comment_id": str(comment_id or "").strip(),
            "unlike": bool(unlike),
        }
        data = await self._request(
            "POST",
            "/api/v1/notifications/like",
            payload=payload,
            timeout=150,
        )
        return data if isinstance(data, dict) else {}

    async def get_my_profile(self, tab: str = "") -> dict[str, Any]:
        params = {"tab": str(tab).strip()} if str(tab or "").strip() else None
        data = await self._request(
            "GET",
            "/api/v1/user/me",
            params=params,
            timeout=180,
        )
        return _unwrap_nested_data(data)

    async def get_user_profile(
        self,
        user_id: str,
        xsec_token: str,
        tab: str = "",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "user_id": str(user_id or "").strip(),
            "xsec_token": str(xsec_token or "").strip(),
        }
        if str(tab or "").strip():
            payload["tab"] = str(tab).strip()
        data = await self._request(
            "POST",
            "/api/v1/user/profile",
            payload=payload,
            timeout=180,
        )
        return _unwrap_nested_data(data)

    async def get_notification_unread(self) -> dict[str, Any]:
        data = await self._request(
            "GET",
            "/api/v1/notifications/unread",
            timeout=180,
        )
        return _unwrap_nested_data(data)

    async def list_notifications(
        self,
        tab: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        try:
            count = max(1, min(int(limit), 30))
        except (TypeError, ValueError):
            count = 20
        payload: dict[str, Any] = {"limit": count}
        tab_value = str(tab or "").strip()
        if tab_value:
            payload["tab"] = tab_value
        data = await self._request(
            "POST",
            "/api/v1/notifications/list",
            payload=payload,
            timeout=300,
        )
        return _unwrap_nested_data(data)


def _unwrap_nested_data(data: Any) -> dict[str, Any]:
    if isinstance(data, dict):
        nested = data.get("data")
        if isinstance(nested, dict):
            return nested
        return data
    return {}


def _error_message(body: Any, raw: str, status: int) -> str:
    """从服务的错误响应里取一段给人看的话，避免把整段原始响应贴回来。"""

    if isinstance(body, dict):
        base = body.get("error") or body.get("message") or body.get("detail")
        details = body.get("details")
        if base and details:
            text = f"{base}：{details}"
        elif base:
            text = str(base)
        elif details:
            text = str(details)
        else:
            text = ""
        if text:
            return text[:800]
    text = (raw or "").strip()
    if text:
        try:
            # 让错误提示里不出现一整页 HTML。
            if text.startswith("<"):
                return f"小红书服务返回 HTTP {status}"
        except Exception:
            pass
        return text[:800]
    return f"小红书服务返回 HTTP {status}"
