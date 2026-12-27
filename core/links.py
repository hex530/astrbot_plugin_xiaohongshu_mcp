"""小红书分享链接解析。"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass

import aiohttp

URL_RE = re.compile(r"https?://[^\s<>\"'，。；、）】]+", re.IGNORECASE)
TRAILING = ".,;:!?)]}，。；：！？）】>\"'"

ALLOWED_HOST_SUFFIXES = (
    "xiaohongshu.com",
    "xhslink.com",
    "xhslink.cn",
)


@dataclass(frozen=True)
class NoteRef:
    feed_id: str
    xsec_token: str


@dataclass(frozen=True)
class UserRef:
    user_id: str
    xsec_token: str


def extract_url(text: str) -> str:
    """从分享文案里取第一个链接。"""

    match = URL_RE.search(text or "")
    if not match:
        raise ValueError("没找到小红书链接")
    url = match.group(0).rstrip(TRAILING)
    if not url:
        raise ValueError("没找到小红书链接")
    return url


def _host_of(url: str) -> str:
    return (urllib.parse.urlparse(url).hostname or "").lower()


def _is_allowed_host(host: str) -> bool:
    host = (host or "").lower().strip(".")
    return any(host == suffix or host.endswith("." + suffix) for suffix in ALLOWED_HOST_SUFFIXES)


def _is_short_host(host: str) -> bool:
    host = (host or "").lower().strip(".")
    return host == "xhslink.com" or host.endswith(".xhslink.com") or host == "xhslink.cn" or host.endswith(".xhslink.cn")


async def resolve_short_link(url: str, *, timeout: float = 15.0) -> str:
    """把 xhslink 短链接解析成最终链接。

    只跟随跳到小红书域名的跳转，不替任意链接发请求。
    """

    timeout_obj = aiohttp.ClientTimeout(total=max(3.0, float(timeout or 15.0)))
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )
    }
    current = url
    try:
        async with aiohttp.ClientSession(timeout=timeout_obj, headers=headers) as session:
            for _ in range(6):
                if not _is_short_host(_host_of(current)):
                    break
                async with session.get(current, allow_redirects=False) as response:
                    location = response.headers.get("Location")
                    if not location:
                        return current
                    next_url = urllib.parse.urljoin(current, location)
                    if not _is_allowed_host(_host_of(next_url)):
                        raise ValueError("短链接跳到了非小红书域名，已停止解析")
                    current = next_url
        return current
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"短链接解析失败：{exc}") from exc


def _extract_token(parsed: urllib.parse.ParseResult) -> str:
    query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    for key in ("xsec_token", "xsecToken", "xsec-token"):
        values = query.get(key)
        if values:
            token = values[0].strip()
            if token:
                return token
    if parsed.fragment:
        fragment_query = urllib.parse.urlparse(parsed.fragment).query
        fragment_values = urllib.parse.parse_qs(fragment_query, keep_blank_values=True)
        for key in ("xsec_token", "xsecToken", "xsec-token"):
            values = fragment_values.get(key)
            if values:
                token = values[0].strip()
                if token:
                    return token
    return ""


def _extract_id_and_token(url: str) -> NoteRef:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if not _is_allowed_host(host):
        raise ValueError("这不是小红书的链接")

    segments = [urllib.parse.unquote(part) for part in parsed.path.split("/") if part]
    feed_id = ""
    for marker in ("explore", "item", "search_result", "notes"):
        if marker in segments:
            index = segments.index(marker)
            if index + 1 < len(segments):
                feed_id = segments[index + 1]
                break
    if not feed_id:
        # 兜底：有些链接最后一段就是笔记 ID。
        candidate = segments[-1] if segments else ""
        if re.fullmatch(r"[0-9a-fA-F]{16,32}", candidate):
            feed_id = candidate
    if not feed_id:
        raise ValueError("链接里没找到笔记 ID")

    token = _extract_token(parsed)
    if not token:
        raise ValueError("链接里没有 xsec_token，请从小红书 App 重新复制完整分享链接")
    return NoteRef(feed_id=feed_id, xsec_token=token)


def _extract_user_id_and_token(url: str) -> UserRef:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if not _is_allowed_host(host):
        raise ValueError("这不是小红书的链接")
    segments = [
        urllib.parse.unquote(part)
        for part in parsed.path.split("/")
        if part
    ]
    user_id = ""
    for index, segment in enumerate(segments):
        if segment.lower() == "user" and index + 1 < len(segments):
            if segments[index + 1].lower() == "profile" and index + 2 < len(segments):
                user_id = segments[index + 2]
                break
            if index + 1 < len(segments):
                user_id = segments[index + 1]
                break
    if not user_id:
        # 有些分享链接把用户 ID 放在最后一段。
        candidate = segments[-1] if segments else ""
        if re.fullmatch(r"[0-9a-fA-F]{16,32}", candidate):
            user_id = candidate
    if not user_id:
        raise ValueError("链接里没找到用户 ID")
    token = _extract_token(parsed)
    if not token:
        raise ValueError("用户主页链接里没有 xsec_token，请重新复制完整链接")
    return UserRef(user_id=user_id, xsec_token=token)


async def resolve_user_ref(text: str, *, timeout: float = 15.0) -> UserRef:
    """从小红书用户主页链接解析 user_id 和 xsec_token。"""

    url = extract_url(text)
    if _is_short_host(_host_of(url)):
        url = await resolve_short_link(url, timeout=timeout)
    return _extract_user_id_and_token(url)


async def resolve_note_ref(text: str, *, timeout: float = 15.0) -> NoteRef:
    """从分享文案或链接里解析出 feed_id 和 xsec_token。"""

    url = extract_url(text)
    if _is_short_host(_host_of(url)):
        url = await resolve_short_link(url, timeout=timeout)
    return _extract_id_and_token(url)


def build_note_link(feed_id: str, xsec_token: str = "", *, xsec_source: str = "pc_share") -> str:
    """拼一个能打开笔记的链接；没有 token 时也保留笔记地址。"""

    feed_id = str(feed_id or "").strip()
    if not feed_id:
        return ""
    url = f"https://www.xiaohongshu.com/explore/{urllib.parse.quote(feed_id, safe='')}"
    query: dict[str, str] = {}
    if xsec_token:
        query["xsec_token"] = str(xsec_token)
    if xsec_source:
        query["xsec_source"] = str(xsec_source)
    if query:
        url += "?" + urllib.parse.urlencode(query)
    return url
