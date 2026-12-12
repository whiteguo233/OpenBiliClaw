"""Targeted chat reads through the existing browser-extension search queues."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from openbiliclaw.discovery.inspiration import ExaPreviewItem
from openbiliclaw.sources.dy_tasks import DyTaskQueue
from openbiliclaw.sources.instagram import instagram_item_to_content
from openbiliclaw.sources.instagram_tasks import InstagramTaskQueue
from openbiliclaw.sources.linuxdo_tasks import LinuxdoTaskQueue, linuxdo_discovery_items_to_contents
from openbiliclaw.sources.reddit_tasks import RedditTaskQueue, reddit_items_to_contents
from openbiliclaw.sources.research_documents import remember_post
from openbiliclaw.sources.task_result_protocol import parse_task_result
from openbiliclaw.sources.xhs_tasks import XhsTaskQueue
from openbiliclaw.sources.zhihu_tasks import ZhihuTaskQueue, zhihu_discovery_items_to_contents

from .research_tools import ResearchSourceError

if TYPE_CHECKING:
    from openbiliclaw.discovery.inspiration_provider import PlatformSearchBackend

_QUEUES: dict[
    str,
    tuple[
        type[XhsTaskQueue]
        | type[ZhihuTaskQueue]
        | type[DyTaskQueue]
        | type[RedditTaskQueue]
        | type[LinuxdoTaskQueue]
        | type[InstagramTaskQueue],
        str,
        str,
    ],
] = {
    "instagram": (InstagramTaskQueue, "items", "instagram_task_available"),
    "douyin": (DyTaskQueue, "videos", "dy_task_available"),
    "xiaohongshu": (XhsTaskQueue, "notes", "xhs_task_available"),
    "zhihu": (ZhihuTaskQueue, "items", "zhihu_task_available"),
    "reddit": (RedditTaskQueue, "items", "reddit_task_available"),
    "linuxdo": (LinuxdoTaskQueue, "items", "linuxdo_task_available"),
}


class ExtensionResearchSearch:
    """Request one search, correlate its reply and release unfinished work on cancel."""

    risk_controlled = True
    uses_extension = True

    def __init__(self, platform: str, database: Any, config: Any, presence: Any, hub: Any):
        self.platform = platform
        self.search_surface = "topic" if platform == "instagram" else "keyword"
        self.database = database
        self.config = config
        self.presence = presence
        self.hub = hub

    async def search(self, query: str, *, limit: int) -> list[ExaPreviewItem]:
        grace = self.config.scheduler.extension_disconnect_grace_seconds
        if not self.presence or not self.presence.is_present(grace):
            raise ResearchSourceError(f"{self.platform} 浏览器扩展未连接", "disconnected")
        queue_cls, field, event = _QUEUES[self.platform]
        queue = queue_cls(self.database)
        if isinstance(queue, XhsTaskQueue):
            if queue.cooldown_remaining_seconds():
                raise ResearchSourceError("小红书正在冷却", "cooldown")
            delay = int(queue.runtime_state().get("next_claim_delay_seconds", 0) or 0)
            if delay:
                raise ResearchSourceError(f"小红书检索间隔尚余 {delay} 秒，请稍后重试", "cooldown")
        if isinstance(queue, DyTaskQueue) and queue.discovery_retry_at():
            raise ResearchSourceError("抖音正在冷却", "cooldown")
        payload: dict[str, Any] = {
            "keywords": [query],
            "max_items_per_keyword": limit,
            "max_items": limit,
        }
        if self.platform == "xiaohongshu":
            payload = {"keyword": query, "max_items": limit, "purpose": "chat_research"}
        cfg = getattr(self.config.sources, self.platform)
        if isinstance(queue, InstagramTaskQueue):
            if len(query) > 120:
                raise ResearchSourceError("Instagram 话题最多 120 个字符")
            task_id = queue.enqueue_with_id(
                "discover",
                {
                    "mode": "topic",
                    "topic": query,
                    "query": query,
                    "max_items": limit,
                    "max_pages": 1,
                },
                daily_budget=cfg.daily_topic_budget,
            )
        else:
            if self.platform == "linuxdo":
                payload["hydrate_topic_details"] = True
            task_id = queue.enqueue_with_id("search", payload, daily_budget=cfg.daily_search_budget)
        if not task_id:
            raise ResearchSourceError(f"{self.platform} 搜索未获队列额度", "rate_limited")
        try:
            if self.hub:
                await self.hub.publish({"type": event, "source": "chat_research"})
            while True:
                task = queue.get(task_id)
                if not task:
                    raise ResearchSourceError(f"{self.platform} 扩展任务不存在")
                if task["status"] == "failed":
                    reason = str(parse_task_result(task["result_json"]).get("error", ""))
                    code = "unavailable"
                    if reason.endswith("login_required") or reason in {"http_401", "http_403"}:
                        code = "login_required"
                        detail = "平台要求登录"
                    elif reason.endswith("access_blocked"):
                        code = "access_blocked"
                        detail = "站点拦截了当前访问"
                    elif reason in {"http_429", "rate_limited"}:
                        code = "rate_limited"
                        detail = "平台限制请求频率"
                    elif reason in {
                        "captcha_required",
                        "verification_required",
                        "challenge",
                        "challenge_required",
                    }:
                        code = "verification_required"
                        detail = "平台要求人工验证"
                    elif reason == "public_page_unavailable":
                        code = "public_page_unavailable"
                        detail = "公开话题页暂不可用，无法确认是否有匹配"
                    elif reason == "xhs_empty_result":
                        code = "unconfirmed"
                        detail = "搜索页未返回可核验的笔记"
                    elif reason == "sendMessage_failed":
                        code = "disconnected"
                        detail = "扩展未能连接到平台页面"
                    else:
                        detail = "扩展搜索失败"
                    raise ResearchSourceError(f"{self.platform} {detail}", code)
                if task["status"] == "completed":
                    result = parse_task_result(task["result_json"])
                    break
                await asyncio.sleep(0.5)
        finally:
            # Uses the queue's terminal compare-and-set; a completed callback wins.
            if (task := queue.get(task_id)) and task["status"] not in {"completed", "failed"}:
                if isinstance(queue, InstagramTaskQueue):
                    queue.cancel_task(task_id, claim_token=task.get("claim_token", ""))
                else:
                    queue.fail(task_id, error="chat_search_interrupted")
        return self._previews([r for r in result.get(field, []) if isinstance(r, dict)])[:limit]

    def _previews(self, rows: list[dict[str, Any]]) -> list[ExaPreviewItem]:
        if self.platform == "zhihu":
            contents = zhihu_discovery_items_to_contents(rows)
        elif self.platform == "linuxdo":
            contents = linuxdo_discovery_items_to_contents(rows)
        elif self.platform == "instagram":
            contents = [
                content
                for row in rows
                if (content := instagram_item_to_content(row, strategy="instagram-topic"))
                and content.content_type != "user"
            ]
        elif self.platform == "reddit":
            contents = reddit_items_to_contents(rows, strategy="reddit-search")
        else:
            previews = []
            for row in rows:
                url = row.get("url") or row.get("note_url") or row.get("content_url")
                if not url and self.platform == "douyin" and row.get("aweme_id"):
                    url = "https://www.douyin.com/video/" + str(row["aweme_id"])
                if not url and self.platform == "xiaohongshu" and row.get("note_id"):
                    url = "https://www.xiaohongshu.com/explore/" + str(row["note_id"])
                if url and row.get("title"):
                    remember_post(
                        self.platform,
                        url,
                        row["title"],
                        str(row.get("body_text") or row.get("desc") or ""),
                        complete=False,
                    )
                    previews.append(
                        ExaPreviewItem(
                            title=row["title"],
                            url=url,
                            highlights=(str(row.get("body_text") or row.get("desc") or ""),),
                        )
                    )
            return previews
        full_posts = {
            (str(item.get("url")), str(item.get("selftext") or item.get("body") or "").strip())
            for item in rows
            if self.platform == "reddit" and not item.get("truncated")
        }
        for row in contents:
            if (
                row.content_url
                and row.body_text
                and row.body_text not in {"[removed]", "[deleted]"}
            ):
                remember_post(
                    self.platform,
                    row.content_url,
                    row.title,
                    row.body_text,
                    complete=(row.content_url, row.body_text) in full_posts,
                )
        return [
            ExaPreviewItem(
                title=row.title, url=row.content_url, highlights=(row.body_text or row.description,)
            )
            for row in contents
            if row.content_url
        ]


def chat_platform_backends(
    native: list[PlatformSearchBackend],
    config: Any,
    database: Any,
    presence: Any,
    hub: Any,
) -> tuple[PlatformSearchBackend, ...]:
    """Expose only configured platform connections that support keyword or topic search."""
    backends = [
        b
        for b in native
        if "search"
        in getattr(getattr(config.sources, b.platform, None), "source_modes", ("search",))
    ]
    connected = {b.platform for b in backends}
    for platform in _QUEUES:
        source = getattr(config.sources, platform, None)
        if (
            platform not in connected
            and getattr(source, "enabled", False)
            and ("topic" if platform == "instagram" else "search")
            in getattr(source, "source_modes", ("search",))
        ):
            backends.append(ExtensionResearchSearch(platform, database, config, presence, hub))
    return tuple(backends)
