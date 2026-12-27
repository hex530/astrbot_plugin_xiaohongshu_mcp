"""今日活动和周报文本。"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from .store import JsonStore

ACTIVITY_LABELS = {
    "auto_reply": "自动回复评论",
    "notification_reply": "回复通知评论",
    "notification_like": "给通知评论点赞",
    "notification_unlike": "取消点赞通知评论",
    "notification_forward": "转告通知",
    "publish_note": "发布图文",
    "publish_video": "发布视频",
    "like": "点赞",
    "unlike": "取消点赞",
    "favorite": "收藏",
    "unfavorite": "取消收藏",
    "comment": "发表评论",
    "reply": "回复评论",
    "follow": "关注用户",
    "browse": "养号浏览",
    "weekly_report": "发送周报",
}


class ActivityLog:
    def __init__(self, store: JsonStore, filename: str = "activity.json") -> None:
        self.store = store
        self.filename = filename
        self._data = self._load()

    def _empty(self) -> dict[str, Any]:
        return {"events": []}

    def _load(self) -> dict[str, Any]:
        data = self.store.read(self.filename, self._empty())
        if not isinstance(data, dict) or not isinstance(data.get("events"), list):
            return self._empty()
        events = [
            dict(event)
            for event in data["events"]
            if isinstance(event, dict)
            and event.get("ts") is not None
            and str(event.get("kind") or "").strip()
        ]
        return {"events": events}

    def _reload(self) -> None:
        self._data = self._load()

    def record(
        self,
        kind: str,
        summary: str,
        *,
        detail: dict[str, Any] | None = None,
        retention_days: int = 30,
        timestamp: float | None = None,
    ) -> None:
        now = float(timestamp if timestamp is not None else time.time())
        event = {
            "ts": now,
            "kind": str(kind or "").strip(),
            "summary": str(summary or "").strip()[:600],
        }
        if isinstance(detail, dict) and detail:
            event["detail"] = {
                str(key): value
                for key, value in detail.items()
                if isinstance(value, (str, int, float, bool)) or value is None
            }
        cutoff = now - max(1, int(retention_days)) * 86_400
        with self.store._lock:
            self._reload()
            events = [
                item
                for item in self._data["events"]
                if float(item.get("ts") or 0) >= cutoff
            ]
            events.append(event)
            events.sort(key=lambda item: float(item.get("ts") or 0))
            self._data = {"events": events}
            self.store.write(self.filename, self._data)

    def events(self, *, since: float | None = None, until: float | None = None) -> list[dict[str, Any]]:
        self._reload()
        result = []
        for event in self._data.get("events", []):
            ts = float(event.get("ts") or 0)
            if since is not None and ts < since:
                continue
            if until is not None and ts > until:
                continue
            result.append(dict(event))
        return result

    def events_today(self, now: float | None = None) -> list[dict[str, Any]]:
        current = datetime.fromtimestamp(float(now if now is not None else time.time()))
        start = datetime(current.year, current.month, current.day).timestamp()
        return self.events(since=start, until=start + 86_400)

    def events_recent(self, days: int = 7, now: float | None = None) -> list[dict[str, Any]]:
        current = float(now if now is not None else time.time())
        return self.events(since=current - max(1, int(days)) * 86_400, until=current)

    def summary(self, events: list[dict[str, Any]]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for event in events:
            kind = str(event.get("kind") or "").strip()
            if not kind:
                continue
            counts[kind] = counts.get(kind, 0) + 1
        return counts

    def today_summary(self, now: float | None = None) -> dict[str, Any]:
        events = self.events_today(now)
        return {"events": events, "counts": self.summary(events)}

    def weekly_report(self, days: int = 7, now: float | None = None) -> str:
        events = self.events_recent(days, now)
        counts = self.summary(events)
        today = datetime.fromtimestamp(float(now if now is not None else time.time()))
        lines = [
            f"小红书最近 {max(1, int(days))} 天（到 {today:%Y-%m-%d %H:%M}）",
            f"共 {len(events)} 条活动。",
        ]
        if counts:
            lines.append("按类型：")
            for kind, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
                lines.append(f"- {ACTIVITY_LABELS.get(kind, kind)}：{count}")
        else:
            lines.append("这段时间还没有活动记录。")
        if events:
            lines.append("最近记录：")
            for event in events[-8:]:
                ts = datetime.fromtimestamp(float(event.get("ts") or 0))
                summary = str(event.get("summary") or "").strip()
                if summary:
                    lines.append(f"- {ts:%m-%d %H:%M} {summary}")
        return "\n".join(lines)
