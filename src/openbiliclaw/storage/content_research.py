"""Read-only joins over collected content and normalized saved memberships."""

from __future__ import annotations

import json
from contextlib import closing
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .database import Database


def find_content(
    db: Database,
    *,
    scope: str = "collected",
    query: str = "",
    platform: str = "",
    after: str = "",
    item_key: str = "",
    source_url: str = "",
    limit: int = 1,
    offset: int = 0,
    chars: int = 0,
) -> list[dict[str, Any]]:
    """Page stable content identities or read a slice of one exact item.

    Collection membership selects identities first. A matching candidate/cache
    can enrich the same item, including saved-only snapshots from older installs.
    """
    if scope not in {"collected", "favorite", "watch_later"}:
        raise ValueError("未知的资料范围")
    key_filter = " = :key" if item_key else " > :after"
    if scope == "collected":
        keys = f"""
            SELECT item_key FROM content_cache WHERE item_key {key_filter}
            UNION SELECT candidate_key FROM discovery_candidates WHERE candidate_key {key_filter}
            UNION SELECT item_key FROM saved_memberships WHERE item_key {key_filter}
        """
    else:
        keys = f"""SELECT item_key FROM saved_memberships
                   WHERE list_kind = :scope AND item_key {key_filter}"""
    sql = f"""
        WITH keys(item_key) AS ({keys}), stored AS (
            SELECT k.item_key, substr(k.item_key, 1, instr(k.item_key, ':')-1) AS platform,
                coalesce(nullif(c.title,''), nullif(d.title,''), s.title,'') AS title,
                coalesce(nullif(c.author_name,''), nullif(c.up_name,''),
                         nullif(d.author_name,''), nullif(d.up_name,''),
                         s.author_name,'') AS author,
                coalesce(nullif(s.content_url,''), nullif(c.content_url,''),
                         d.content_url,'') AS url,
                coalesce(nullif(c.body_text,''), d.body_text,'') AS raw_body,
                coalesce(nullif(c.description,''), d.description,'') AS raw_description,
                coalesce(nullif(c.tags,'[]'), d.tags,'') AS tags
            FROM keys k
            LEFT JOIN content_cache c ON c.item_key=k.item_key
            LEFT JOIN discovery_candidates d ON d.candidate_key=k.item_key
            LEFT JOIN saved_items s ON s.item_key=k.item_key
        ), materials AS (
            SELECT *,
                CASE WHEN trim(raw_body,:spaces) COLLATE NOCASE IN ('','[removed]','[deleted]')
                     THEN '' ELSE raw_body END AS body,
                CASE WHEN trim(raw_description,:spaces) COLLATE NOCASE
                          IN ('','[removed]','[deleted]')
                          OR trim(raw_description,:spaces) = trim(title,:spaces)
                     THEN '' ELSE raw_description END AS description
            FROM stored
        ), matched AS (
            SELECT *, CASE WHEN body != '' THEN 'body' WHEN description != '' THEN 'description'
                           WHEN title != '' THEN 'title' ELSE 'metadata' END AS material,
                coalesce(nullif(body,''),nullif(description,''),title) AS text
            FROM materials
            WHERE (:platform='' OR platform=:platform)
              AND (:url='' OR url=:url OR (url='' AND platform='bilibili'
                       AND :url='https://www.bilibili.com/video/' || substr(item_key,10)))
              AND (:query='' OR NOT EXISTS (
                  SELECT 1 FROM json_each(:terms) term
                  WHERE instr(lower(title || char(10) || author || char(10) ||
                              description || char(10) || body || char(10) || tags),
                              lower(term.value)) = 0
              ))
        )
        SELECT item_key, platform, title, author, url, material,
               substr(text, :offset+1, :chars) AS content, length(text) AS length
        FROM matched ORDER BY item_key LIMIT :limit
    """
    with closing(db.open_connection()) as conn:
        rows = conn.execute(
            sql,
            {
                "spaces": " \t\n\r\v\f\u00a0\u3000",
                "scope": scope,
                "query": query,
                "terms": json.dumps(query.split(), ensure_ascii=False),
                "platform": platform,
                "after": after,
                "key": item_key,
                "url": source_url,
                "limit": limit,
                "offset": offset,
                "chars": chars,
            },
        ).fetchall()
    return [dict(row) for row in rows]
