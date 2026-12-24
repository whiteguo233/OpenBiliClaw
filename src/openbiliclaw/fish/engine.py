"""Blue Fish Lab engine — one fish, one comment-section turn at a time.

The engine is an **action layer**, not a second pipeline. It inherits every
decision the main flow already made:

* which videos are worth visiting comes from the ranked recommendation pool
  (``Database.get_recommendations(exclude_processed=True)``), not from a
  re-scoring pass of its own;
* what happened is recorded in the fish's own append-only ledger — and
  *nowhere else*. The fish's engagement is not the owner's engagement: it does
  not write recommendation feedback, does not touch the recommendation rows,
  and must never move the owner's soul profile.

What is genuinely new is the *external* act: pick one comment, write one
reply, post it with an ``@`` mention.

The engine is deliberately dependency-injected (LLM, candidate provider,
Bilibili client, clock) so the whole loop is unit-testable without a
network, a real account, or a real model.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Any, Protocol

from openbiliclaw.bilibili.api import BilibiliAPIError
from openbiliclaw.llm.concurrency import InventoryPriorityState
from openbiliclaw.llm.prompts import (
    build_blue_fish_notice_prompt,
    build_blue_fish_reply_prompt,
)
from openbiliclaw.memory.json_state import exclusive_file_lock

from .account import FishAccountStatus
from .comments import usable_comments
from .config import FishConfig, load_fish_config
from .guard import (
    GateResult,
    check_identity,
    check_reply_text,
    check_time_and_quota,
    mention_prefix,
    sanitize_reply,
)

if TYPE_CHECKING:
    from openbiliclaw.bilibili.api import CommentInfo

    from .account import FishAccount
    from .plan import FishPlan, FishPlanStore
    from .store import FishLedgerView, FishStore

logger = logging.getLogger(__name__)

_LOOP_INTERVAL_SECONDS = 300
_CYCLE_TIMEOUT_SECONDS = 180
_DISCOVERY_TIMEOUT_SECONDS = 45
_MODEL_TIMEOUT_SECONDS = 90
_UNCERTAIN = "没有拿到明确回执，已保留名额，不自动重发。请在 B 站核对。"


class _LedgerError(RuntimeError):
    """The caller cannot rely on a durable attempt record."""


class _ModelError(RuntimeError):
    """No valid structured response; never turn this into a model skip."""


_CheckSnapshot = Callable[[], Awaitable[bool]]
_DiscoveryTick = Callable[[], Awaitable[Any]]


class _SupportsStructuredTask(Protocol):
    async def complete_structured_task(self, **kwargs: Any) -> Any: ...


class _SupportsComments(Protocol):
    async def get_video_comments(self, bvid: str, limit: int = 20) -> list[CommentInfo]: ...

    async def post_comment(
        self,
        bvid: str,
        *,
        message: str,
        root: int | None = None,
        parent: int | None = None,
    ) -> dict[str, Any]: ...

    async def send_private_message(self, uid: int, text: str) -> dict[str, Any]: ...

    async def close(self) -> None: ...


ClientFactory = Callable[[str], _SupportsComments]
CandidateProvider = Callable[[int], Awaitable[list["FishCandidate"]]]


@dataclass(frozen=True)
class FishCandidate:
    """A video the fish may visit, taken from the existing ranked pool.

    ``recommendation_id`` is a trace id for the ledger: it says which row the
    main pipeline scored and explained. It is never written back.
    """

    bvid: str
    title: str
    up_name: str = ""
    score: float = 0.0
    description: str = ""
    recommendation_id: int = 0
    topic: str = ""
    # Copied from the pool row so the optional quality gates can judge it
    # without another API call. 0 / "" means the pool could not tell.
    view_count: int = 0
    published_at: str = ""
    # How this video reached the engine: ``pool`` (the historical ranked-pool
    # pick) or ``plan`` (the comment-thread discovery route handed it over).
    # Recorded in the ledger so "did discovery actually drive this?" is
    # answerable from the file alone.
    origin: str = "pool"


@dataclass
class FishRunResult:
    """Outcome of one engine pass."""

    ok: bool
    status: str
    message: str
    bvid: str = ""
    target_rpid: int = 0
    reply: str = ""
    reply_rpid: int = 0
    record: dict[str, Any] = field(default_factory=dict)


class BlueFishEngine:
    """Runs one fish turn: gate → ranked candidates → LLM → guard → post."""

    def __init__(
        self,
        *,
        data_dir: Any,
        account: FishAccount,
        store: FishStore,
        llm: _SupportsStructuredTask | None,
        candidate_provider: CandidateProvider,
        client_factory: ClientFactory,
        clock: Callable[[], datetime] | None = None,
        main_account_provider: Callable[[], Awaitable[tuple[int, str, str]]] | None = None,
        plan_store: FishPlanStore | None = None,
        local_tz: tzinfo | None = None,
        runtime_current: Callable[[], bool] | None = None,
        skip_backoff_seconds: float | None = None,
    ) -> None:
        self._data_dir = data_dir
        self._account = account
        self._store = store
        self._llm = llm
        self._candidate_provider = candidate_provider
        self._client_factory = client_factory
        self._clock = clock or (lambda: datetime.now(UTC))
        self._main_account_provider = main_account_provider
        self._runtime_current = runtime_current
        self._skip_backoff_seconds = skip_backoff_seconds
        # Plans are produced by the comment-thread discovery route. The engine
        # consumes them newest-first; ``None`` keeps the historical behaviour
        # (pick straight from the ranked pool), which is what tests and any
        # composition without the route get.
        self._plan_store = plan_store
        # Hour windows are wall-clock, so they need a local timezone even
        # though every stored timestamp stays UTC.
        self._local_tz = local_tz  # None asks the OS on every tick, including after DST.

    # ── read-only surface ────────────────────────────────────────────────

    @property
    def llm_available(self) -> bool:
        """Whether an LLM is wired.

        The discovery tick reads B站 comment pages; without a model the action
        pass can only answer ``llm_unavailable``, so spending those requests
        would be pure waste.
        """

        return self._llm is not None

    @property
    def waiting_for_inventory(self) -> bool:
        """Maintenance has no admission while canonical inventory is empty.

        Do not spend an entire five-minute grace period waiting with the run
        lock held. A fresh tick can retry with the new inventory and engine.
        """
        gate = getattr(self._llm, "concurrency_gate", None)
        return getattr(gate, "inventory_priority_state", None) == InventoryPriorityState.EMPTY

    @property
    def has_pending_plan(self) -> bool:
        """Whether a fresh discovery plan is already waiting to be acted on.

        The loop uses this to avoid scanning comment sections every tick
        while it is not allowed to speak (interval / quota): one plan in hand
        is enough, and ``take_fresh`` expires the ones that go stale.
        """

        if self._plan_store is None:
            return False
        return bool(self._plan_store.pending(now=self._clock()))

    async def status(self) -> dict[str, Any]:
        """Return everything the settings panel needs in one call."""
        config = load_fish_config(self._data_dir)
        today = self._today()
        view = self._store.view(today)
        stats = view.stats
        if config.enabled:
            account, _owner_name, _owner_mid = await self._account_status()
        else:
            account = FishAccountStatus(
                has_cookie=self._account.cookie_path.is_file(),
                authenticated=False,
                message="实验室未开启，暂不验证登录。",
            )
        return {
            "ok": True,
            "config": config.to_public_dict(),
            "account": {
                "has_cookie": account.has_cookie,
                "authenticated": account.authenticated,
                "mid": account.mid,
                "uname": account.uname,
                "message": account.message,
                "isolated": account.isolated,
            },
            "state": {
                "xp": stats.xp,
                "level": stats.level,
                "published_total": stats.published_total,
                "today_published": stats.today_published,
                "today_notified": stats.today_notified,
                "last_run_at": stats.last_run_at,
                "ledger_healthy": view.healthy,
                "waiting_for_inventory": self.waiting_for_inventory,
                "failure_streak": stats.failure_streak,
                "uncertain_total": stats.uncertain_total,
                "today_reserved": stats.today_reserved,
                "today_notice_reserved": stats.today_notice_reserved,
            },
            "recent": list(view.recent),
            # Human-readable view of the same acts; the ledger stays the
            # authoritative record.
            "today_report": self._store.read_report(today),
        }

    # ── run ─────────────────────────────────────────────────────────────

    async def run_once(
        self,
        *,
        trigger: str = "manual",
        dry_run: bool | None = None,
        manual: bool | None = None,
        discovery_tick: _DiscoveryTick | None = None,
    ) -> FishRunResult:
        """Run at most one turn per data directory; never queue stale clicks."""
        config = load_fish_config(self._data_dir)
        if not config.enabled:
            return FishRunResult(False, "disabled", "「养蓝色大肥鱼」还没开启。")
        preview = config.dry_run or (dry_run is not None and dry_run is not False)
        is_manual = trigger == "manual" if manual is None else manual
        if not is_manual and preview:
            return FishRunResult(False, "preview_only", "预览模式不执行定时任务。")
        try:
            with exclusive_file_lock(self._store.run_lock, blocking=False) as acquired:
                if not acquired:
                    return FishRunResult(False, "busy", "大肥鱼正在运行，本次没有排队。")
                async with asyncio.timeout(_CYCLE_TIMEOUT_SECONDS):
                    return await self._run_locked(
                        config=config,
                        dry_run=preview,
                        manual=is_manual,
                        discovery_tick=discovery_tick,
                    )
        except TimeoutError:
            return FishRunResult(False, "cycle_timeout", "本轮超时；未确认的发送不会自动重试。")
        except (_LedgerError, OSError):
            return _ledger_error()
        except Exception as exc:  # noqa: BLE001 - never expose provider payloads
            logger.warning("Blue Fish turn failed (%s)", type(exc).__name__)
            return FishRunResult(False, "run_failed", "本轮运行异常，请检查账号和运行状态。")

    async def _run_locked(
        self,
        *,
        config: FishConfig,
        dry_run: bool,
        manual: bool,
        discovery_tick: _DiscoveryTick | None,
    ) -> FishRunResult:
        now = self._clock()
        today = self._today(now)
        view = self._store.view(today)
        if not view.healthy:
            return _ledger_error()

        notice_due = _owner_notice_due(config, view=view)

        def quota_gate(at: datetime, *, check_daily_limit: bool = True) -> GateResult:
            return check_time_and_quota(
                config,
                today_published=view.stats.today_published + view.stats.today_reserved,
                last_published_at=view.stats.last_published_at,
                now=at,
                dry_run=dry_run,
                manual=manual,
                failure_streak=view.stats.failure_streak,
                last_failure_at=view.stats.last_failure_at,
                local_now=at.astimezone(self._local_tz),
                check_daily_limit=check_daily_limit,
            )

        # Do not even probe Bilibili while cooldown, window or quota blocks us.
        # Owner notice has its own daily quota, so normal comment daily_limit
        # must not block a due owner notice.
        gate = quota_gate(now, check_daily_limit=not notice_due)
        if not gate.ok:
            return FishRunResult(False, gate.code, gate.message)

        cookie = self._account.load_cookie()
        if not cookie:
            return FishRunResult(False, "not_logged_in", "大肥鱼还没登录。")
        if not dry_run and self.waiting_for_inventory:
            return FishRunResult(
                False, "inventory_wait", "后台正在补充推荐池，本轮推迟，可先手动预览。"
            )
        account, owner_name, owner_mid = await self._account_status()
        identity = check_identity(
            authenticated=account.authenticated,
            isolated=account.isolated and account.mid != owner_mid,
        )
        if not identity.ok:
            return FishRunResult(False, identity.code, identity.message)
        if account.mid <= 0 or (not dry_run and owner_mid <= 0):
            return FishRunResult(
                False, "identity_unknown", "无法核实两个账号的身份，请登录主号或填写主人 mid。"
            )
        if self._llm is None:
            return FishRunResult(False, "llm_unavailable", "当前没有可用的模型，先配置 LLM。")

        async def unchanged() -> bool:
            # Never dispatch with a stale snapshot after discovery or model I/O.
            if self._runtime_current is not None and not self._runtime_current():
                return False
            if not dry_run and self.waiting_for_inventory:
                return False
            if not dry_run and self._main_account_provider is not None:
                try:
                    current_mid, main_cookie, current_name = await self._main_account_provider()
                except Exception:  # noqa: BLE001
                    return False
                if current_mid != owner_mid or current_name != owner_name or main_cookie == cookie:
                    return False
            current = self._clock()
            return bool(
                config == load_fish_config(self._data_dir)
                and cookie == self._account.load_cookie()
                and self._today(current) == today
                and quota_gate(current, check_daily_limit=not notice_due).ok
            )

        if not await unchanged():
            return _snapshot_changed()
        if not manual and discovery_tick is not None and not self.has_pending_plan:
            try:
                async with asyncio.timeout(_DISCOVERY_TIMEOUT_SECONDS):
                    await discovery_tick()
            except Exception as exc:  # noqa: BLE001 - still allow ranked pool
                logger.warning("Blue Fish discovery failed (%s)", type(exc).__name__)
            if not await unchanged():
                return _snapshot_changed()

        try:
            pool = (await self._candidate_provider(config.max_candidates))[: config.max_candidates]
        except Exception as exc:  # noqa: BLE001
            logger.warning("Blue Fish candidate lookup failed (%s)", type(exc).__name__)
            return FishRunResult(False, "pool_failed", "未能读取推荐池。")
        if not pool:
            return FishRunResult(False, "no_candidates", "推荐池里还没有可用的视频。")
        candidates = [c for c in pool if _candidate_passes_quality(c, config=config, now=now)]
        if not candidates:
            return FishRunResult(False, "quality_gate", "候选都被播放量或发布时间门槛挡住了。")
        client = self._client_factory(cookie)
        try:
            if notice_due:
                notice_target: FishCandidate | None = None
                for candidate in candidates:
                    if not dry_run and (
                        candidate.bvid in view.uncertain_videos
                        or (
                            config.notify_channel != "dm"
                            and view.per_video_total.get(candidate.bvid, 0)
                            >= config.per_video_limit
                        )
                    ):
                        continue
                    notice_target = candidate
                    break
                if notice_target is None:
                    return FishRunResult(
                        False, "notice_blocked", "候选视频均已有未确认发送或达到单视频上限。"
                    )
                return await self._notify_owner(
                    client,
                    notice_target,
                    config=config,
                    dry_run=dry_run,
                    owner_name=owner_name,
                    owner_mid=owner_mid,
                    unchanged=unchanged,
                )

            # Plans cache comment data, not permission. Only a current,
            # quality-checked pool row can still authorize the video. Peek first
            # so dry_run and non-matching / aborted runs never destroy a plan.
            plan = (
                self._plan_store.peek_fresh(now=self._clock())
                if self._plan_store is not None
                else None
            )
            if plan:
                candidates.sort(key=lambda c: c.bvid != plan.bvid)
            visited: set[str] = set()
            live_fetches = 0
            for candidate in candidates:
                if candidate.bvid in visited or (
                    not dry_run and candidate.bvid in view.uncertain_videos
                ):
                    continue
                visited.add(candidate.bvid)
                comments = None
                matched_plan = False
                if (
                    plan
                    and candidate.bvid == plan.bvid
                    and candidate.recommendation_id == plan.recommendation_id
                ):
                    candidate = replace(candidate, origin="plan")
                    comments = _comments_from_plan(plan)[: config.comments_per_video]
                    matched_plan = True
                if not await unchanged():
                    return _snapshot_changed()
                if comments is None and live_fetches > 0:
                    delay = (
                        self._skip_backoff_seconds
                        if self._skip_backoff_seconds is not None
                        else (0.0 if dry_run else min(3.0, 0.5 * (2 ** min(live_fetches - 1, 3))))
                    )
                    if delay > 0:
                        await asyncio.sleep(delay)
                if comments is None:
                    live_fetches += 1
                result = await self._visit(
                    client,
                    candidate,
                    config=config,
                    view=view,
                    dry_run=dry_run,
                    fish_mid=account.mid,
                    comments=comments,
                    unchanged=unchanged,
                )
                if (
                    matched_plan
                    and plan is not None
                    and not dry_run
                    and self._plan_store is not None
                ):
                    self._plan_store.consume(
                        plan.bvid,
                        recommendation_id=plan.recommendation_id,
                        now=self._clock(),
                    )
                if result is not None:
                    return result
        finally:
            try:
                await client.close()
            except Exception:  # noqa: BLE001 - cleanup must not hide the outcome
                logger.warning("Blue Fish client cleanup failed")
        return FishRunResult(False, "nothing_to_say", "这批评论里没有能自然接上的，这次不说话。")

    async def _visit(
        self,
        client: _SupportsComments,
        candidate: FishCandidate,
        *,
        config: FishConfig,
        view: FishLedgerView,
        dry_run: bool,
        fish_mid: int,
        unchanged: _CheckSnapshot,
        comments: list[CommentInfo] | None = None,
    ) -> FishRunResult | None:
        """Try one video. Returns a result only when the run should stop.

        ``comments`` carries a discovery-produced snapshot: the route already
        paid for that fetch, so the engine reviews it instead of asking B站
        again. ``None`` keeps the historical fetch-per-visit behaviour.
        """
        # ``per_video_total`` is all-time, not today-only: once the fish has
        # spoken under a video it does not walk back in. The recommendation row
        # stays untouched, so this ledger check is the only thing stopping it
        # from repeating itself there.
        if not dry_run and view.per_video_total.get(candidate.bvid, 0) >= config.per_video_limit:
            return None

        if comments is None:
            try:
                comments = await client.get_video_comments(
                    candidate.bvid, limit=config.comments_per_video
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("Blue Fish comment fetch failed (%s)", type(exc).__name__)
                # Recorded, not just returned: the failure-streak breaker reads
                # these lines, and "nothing happened" must stay inspectable.
                self._record(
                    candidate,
                    status="failed",
                    dry_run=dry_run,
                    target_rpid=0,
                    target_uname="",
                    target_text="",
                    reply="",
                    reason="",
                    error=f"拉不到评论：{type(exc).__name__}",
                )
                return FishRunResult(
                    False,
                    "comment_fetch_failed",
                    f"拉不到 {candidate.bvid} 的评论。",
                    bvid=candidate.bvid,
                )

        usable = usable_comments(
            comments,
            config=config,
            answered=view.answered,
            bvid=candidate.bvid,
            fish_mid=fish_mid,
        )
        if not usable:
            return None

        payload = [
            {
                "rpid": int(item.rpid),
                "uname": item.uname,
                "like_count": int(item.like_count),
                "message": item.message,
            }
            for item in usable
        ]
        messages = build_blue_fish_reply_prompt(
            persona_name=config.persona_name,
            persona_prompt=config.persona_prompt,
            reply_rules=config.reply_rules,
            audience=config.audience_prompt,
            trigger=config.trigger_prompt,
            video={
                "bvid": candidate.bvid,
                "title": candidate.title,
                "up_name": candidate.up_name,
                "description": candidate.description[:500],
                # Carried over from the ranked pool row: reuse the main
                # pipeline's topic label instead of guessing one again.
                "topic": candidate.topic,
            },
            comments=payload,
            max_chars=config.max_chars,
            allow_top_level=config.allow_top_level,
        )
        try:
            decision = await self._ask_model(messages, config=config, preview=dry_run)
        except _ModelError:
            return self._model_failure(candidate, dry_run=dry_run, invalid=False)
        if decision is None:
            return self._model_failure(candidate, dry_run=dry_run, invalid=True)

        action, target_rpid, reply, reason = decision
        if action == "skip":
            self._record(
                candidate,
                status="skipped",
                dry_run=dry_run,
                target_rpid=0,
                target_uname="",
                target_text="",
                reply="",
                reason=reason,
                error="",
            )
            return None

        if action == "top_level":
            # Code-level gate, not a prompt promise: the model may ignore the
            # constraint, and a top-level comment is a different, noisier act
            # than answering inside a thread.
            if not config.allow_top_level:
                self._record(
                    candidate,
                    status="skipped",
                    dry_run=dry_run,
                    target_rpid=0,
                    target_uname="",
                    target_text="",
                    reply=reply,
                    reason=reason,
                    error="模型想发顶层评论，但配置不允许（allow_top_level=false）",
                )
                return None
            target = None
        else:
            target = next((item for item in usable if int(item.rpid) == target_rpid), None)
            if target is None:
                self._record(
                    candidate,
                    status="skipped",
                    dry_run=dry_run,
                    target_rpid=target_rpid,
                    target_uname="",
                    target_text="",
                    reply=reply,
                    reason=reason,
                    error="模型挑了一个不在候选里的 rpid",
                )
                return None

        body = sanitize_reply(reply)
        text_gate = check_reply_text(config, body)
        if not text_gate.ok or (target is not None and not _safe_name(target.uname)):
            self._record(
                candidate,
                status="skipped",
                dry_run=dry_run,
                target_rpid=int(target.rpid) if target is not None else 0,
                target_uname=target.uname if target is not None else "",
                target_text=target.message if target is not None else "",
                reply=body,
                reason=reason,
                error=text_gate.message or "昵称含有非法提及或控制符。",
            )
            return None

        if target is None:
            message = body
            root: int | None = None
            parent: int | None = None
            mode = "top_level"
        else:
            message = f"{mention_prefix(target.uname)}{body}"
            root = int(target.root) if int(target.root) > 0 else int(target.rpid)
            parent = int(target.rpid)
            mode = "reply"
        record_target_rpid = int(target.rpid) if target is not None else 0
        record_target_uname = target.uname if target is not None else ""
        record_target_text = target.message if target is not None else ""

        if dry_run:
            record = self._record(
                candidate,
                status="preview",
                dry_run=True,
                target_rpid=record_target_rpid,
                target_uname=record_target_uname,
                target_text=record_target_text,
                reply=message,
                reason=reason,
                error="",
                mode=mode,
            )
            return FishRunResult(
                True,
                "preview",
                "预览完成（没有发出去）。",
                bvid=candidate.bvid,
                target_rpid=record_target_rpid,
                reply=message,
                record=record,
            )

        return await self._deliver(
            client,
            candidate,
            unchanged=unchanged,
            mode=mode,
            public_text=message,
            root=root,
            parent=parent,
            target_uname=record_target_uname,
            target_text=record_target_text,
            reason=reason,
        )

    # ── helpers ─────────────────────────────────────────────────────────

    async def _account_status(self) -> tuple[FishAccountStatus, str, int]:
        if not self._account.load_cookie():
            return FishAccountStatus(False, False, message="大肥鱼还没登录。"), "", 0
        main_mid = 0
        main_cookie = ""
        owner_name = ""
        if self._main_account_provider is not None:
            try:
                main_mid, main_cookie, owner_name = await self._main_account_provider()
            except Exception:  # noqa: BLE001 - isolation degrades to "unknown"
                main_mid, main_cookie, owner_name = 0, "", ""
        status = await self._account.status(main_mid=main_mid, main_cookie=main_cookie)
        return status, owner_name, main_mid

    async def _notify_owner(
        self,
        client: _SupportsComments,
        candidate: FishCandidate,
        *,
        config: FishConfig,
        dry_run: bool,
        owner_name: str,
        owner_mid: int,
        unchanged: _CheckSnapshot,
    ) -> FishRunResult:
        """A private notice can never fall through to a public reply."""
        name = str(config.owner_name or owner_name or "").strip()
        want_comment = config.notify_channel in {"comment", "both"}
        want_dm = config.notify_channel in {"dm", "both"}
        if not _safe_name(name) or (want_dm and owner_mid <= 0):
            return FishRunResult(False, "notice_blocked", "主人信息不完整，本轮没有发送。")
        try:
            notice_line = await self._notice_line(
                candidate, config=config, owner_name=name, preview=dry_run
            )
        except _ModelError:
            return self._model_failure(candidate, dry_run=dry_run, invalid=False, mode="notify")
        if not notice_line:
            return self._model_failure(candidate, dry_run=dry_run, invalid=True, mode="notify")
        gate = check_reply_text(config, notice_line)
        if not gate.ok or len(notice_line) > 40:
            message = gate.message or "通知正文超过 40 字。"
            record = self._record(
                candidate,
                status="skipped",
                dry_run=dry_run,
                target_rpid=0,
                target_uname=name,
                target_text="",
                reply="",
                reason="",
                error=message,
                mode="notify",
            )
            return FishRunResult(False, "notice_blocked", message, record=record)
        public_text = f"@{name} {notice_line}"
        dm_text = _owner_dm_text(candidate, line=notice_line)
        shown_text = public_text if want_comment else dm_text

        if dry_run:
            record = self._record(
                candidate,
                status="preview",
                dry_run=True,
                target_rpid=0,
                target_uname=name,
                target_text="",
                reply=shown_text,
                reason="",
                error="",
                mode="notify",
                delivery=_delivery_label(comment=want_comment, dm=want_dm),
            )
            return FishRunResult(
                True,
                "preview",
                "预览完成（通知没有发出去）。",
                bvid=candidate.bvid,
                reply=shown_text,
                record=record,
            )

        return await self._deliver(
            client,
            candidate,
            unchanged=unchanged,
            mode="notify",
            public_text=public_text if want_comment else "",
            dm_text=dm_text if want_dm else "",
            owner_mid=owner_mid,
            target_uname=name,
        )

    async def _deliver(
        self,
        client: _SupportsComments,
        candidate: FishCandidate,
        *,
        unchanged: _CheckSnapshot,
        mode: str,
        target_uname: str,
        public_text: str,
        root: int | None = None,
        parent: int | None = None,
        target_text: str = "",
        reason: str = "",
        owner_mid: int = 0,
        dm_text: str = "",
    ) -> FishRunResult:
        """One fenced dispatch for replies, mentions and private notices.

        No retry on ambiguous transport errors, invalid acknowledgements or
        cancellation. A signed-off comment followed by a DM failure is still
        one notification; it never becomes a fresh comment on the next tick.
        """
        if not await unchanged():
            return _snapshot_changed()
        notice = mode == "notify"
        shown_text = public_text or dm_text
        planned = _delivery_label(comment=bool(public_text), dm=bool(dm_text))
        intent = self._record(
            candidate,
            status="sending",
            dry_run=False,
            target_rpid=parent or 0,
            target_uname=target_uname,
            target_text=target_text,
            reply=shown_text,
            reason=reason,
            error="",
            mode=mode,
            delivery=planned if notice else "",
            attempt_id=uuid.uuid4().hex,
        )
        reply_rpid = 0
        confirmed: list[str] = []
        uncertain = ""
        problem = ""
        channel = "comment" if public_text else "dm"
        try:
            if public_text:
                posted = await client.post_comment(
                    candidate.bvid, message=public_text, root=root, parent=parent
                )
                reply_rpid = _posted_rpid(posted)
                if not reply_rpid:
                    raise ValueError("missing comment receipt")
                confirmed.append("comment")
            if dm_text:
                channel = "dm"
                if confirmed and not await unchanged():
                    problem = "设置或账号已变更，未继续发私信。"
                else:
                    sent = await client.send_private_message(owner_mid, dm_text)
                    if not isinstance(sent, dict) or not _positive_id(sent.get("msg_key")):
                        raise ValueError("missing DM receipt")
                    confirmed.append("dm")
        except Exception as exc:  # noqa: BLE001 - never copy upstream text into logs
            # A Bilibili application-level rejection is definitive. Network
            # errors, malformed successes and unknown exceptions are not.
            if isinstance(exc, BilibiliAPIError) and exc.code:
                action = "私信" if channel == "dm" else "评论"
                problem = f"{action}没发出去：B 站拒绝请求（{exc.code}）。"
            else:
                uncertain = channel
                problem = ("私信" if channel == "dm" else "评论") + _UNCERTAIN
        if confirmed:
            outcome = "notified" if notice else "published"
        else:
            outcome = "uncertain" if uncertain else "failed"

        now = self._clock()
        record = {
            **intent,
            "status": outcome,
            "reply_rpid": reply_rpid,
            "error": problem,
            "ts": now.isoformat(),
            "day": self._today(now).isoformat(),
        }
        if notice and confirmed:
            record["delivery"] = "+".join(confirmed)
        if uncertain:
            record["uncertain_delivery"] = uncertain
        if not self._store.append(record):
            # The durable intent remains a reservation even across restarts.
            return FishRunResult(
                False,
                "delivery_uncertain",
                "未能写入最终账本。" + _UNCERTAIN,
                bvid=candidate.bvid,
                reply_rpid=reply_rpid,
            )
        self._store.append_report(record, when=now)
        status = outcome
        message = problem
        if confirmed:
            message = ("已经通知你了。" if notice else f"发出去了：{shown_text}") + problem
        elif uncertain:
            status = "delivery_uncertain"
        else:
            status = "notify_failed" if notice else "publish_failed"
        return FishRunResult(
            bool(confirmed),
            status,
            message,
            bvid=candidate.bvid,
            target_rpid=parent or 0,
            reply=shown_text,
            reply_rpid=reply_rpid,
            record=record,
        )

    def _model_failure(
        self, candidate: FishCandidate, *, dry_run: bool, invalid: bool, mode: str = "reply"
    ) -> FishRunResult:
        message = (
            "模型没有返回有效的结构化决定，本轮已停止。"
            if invalid
            else "本轮模型调用失败，未继续请求其他候选。"
        )
        record = self._record(
            candidate,
            status="failed",
            dry_run=dry_run,
            target_rpid=0,
            target_uname="",
            target_text="",
            reply="",
            reason="",
            error=message,
            mode=mode,
        )
        return FishRunResult(
            False,
            "invalid_decision" if invalid else "model_failed",
            message,
            bvid=candidate.bvid,
            record=record,
        )

    async def _notice_line(
        self,
        candidate: FishCandidate,
        *,
        config: FishConfig,
        owner_name: str,
        preview: bool,
    ) -> str:
        """Do not convert an unavailable model into an automatic public template."""
        messages = build_blue_fish_notice_prompt(
            persona_name=config.persona_name,
            persona_prompt=config.persona_prompt,
            reply_rules=config.reply_rules,
            owner_name=owner_name,
            video={
                "title": candidate.title,
                "up_name": candidate.up_name,
                "description": candidate.description[:300],
                "topic": candidate.topic,
            },
        )
        payload = await self._model_object(messages, notice=True, preview=preview)
        text = payload.get("notice") if payload else None
        return sanitize_reply(text) if isinstance(text, str) else ""

    async def _ask_model(
        self, messages: list[dict[str, str]], *, config: FishConfig, preview: bool
    ) -> tuple[str, int, str, str] | None:
        payload = await self._model_object(messages, notice=False, preview=preview)
        return _parse_decision(payload, max_chars=config.max_chars) if payload else None

    async def _model_object(
        self,
        messages: list[dict[str, str]],
        *,
        notice: bool,
        preview: bool,
    ) -> dict[str, Any] | None:
        assert self._llm is not None
        caller = "fish.owner_notice" if notice else "fish.comment_reply"
        if preview:
            caller = "fish.preview_notice" if notice else "fish.preview_reply"
        try:
            async with asyncio.timeout(_MODEL_TIMEOUT_SECONDS):
                response = await self._llm.complete_structured_task(
                    system_instruction=messages[0]["content"],
                    user_input=messages[1]["content"],
                    max_tokens=256 if notice else 1024,
                    temperature=0.9 if notice else 0.8,
                    caller=caller,
                    reasoning_effort=None,
                    inject_core_memory=False,
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Blue Fish model call failed (%s)", type(exc).__name__)
            raise _ModelError from None
        raw = str(getattr(response, "content", "") or "").strip()
        # Tolerant extraction from arbitrary prose is not safe for side effects:
        # e.g. two conflicting decisions or a quoted example plus a rejection.
        if len(raw) > 16_384 or getattr(response, "finish_reason", None) in (
            "length",
            "content_filter",
        ):
            return None
        try:
            payload = json.loads(raw, object_pairs_hook=_unique_keys)
        except (ValueError, RecursionError):
            return None
        return payload if isinstance(payload, dict) else None

    def _record(
        self,
        candidate: FishCandidate,
        *,
        status: str,
        dry_run: bool,
        target_rpid: int,
        target_uname: str,
        target_text: str,
        reply: str,
        reason: str,
        error: str,
        mode: str = "reply",
        reply_rpid: int = 0,
        delivery: str = "",
        attempt_id: str = "",
    ) -> dict[str, Any]:
        now = self._clock()
        record: dict[str, Any] = {
            "ts": now.isoformat(),
            "day": self._today(now).isoformat(),
            "recommendation_id": int(candidate.recommendation_id),
            "bvid": candidate.bvid,
            "video_title": candidate.title,
            "via": str(getattr(candidate, "origin", "pool") or "pool"),
            "mode": mode,
            "target_rpid": int(target_rpid),
            "target_uname": target_uname,
            "target_text": target_text[:300],
            "reply": reply,
            "reply_rpid": int(reply_rpid),
            "reason": reason,
            "status": status,
            "dry_run": bool(dry_run),
            "error": error,
        }
        if delivery:
            record["delivery"] = delivery
        if attempt_id:
            record["attempt_id"] = attempt_id
        if not self._store.append(record):
            raise _LedgerError
        if status != "sending":
            self._store.append_report(record, when=now)
        return record

    def _today(self, now: datetime | None = None) -> date:
        return (now or self._clock()).date()


def _snapshot_changed() -> FishRunResult:
    return FishRunResult(False, "config_changed", "账号、配置或时段已变，本轮已停止。")


def _ledger_error() -> FishRunResult:
    return FishRunResult(
        False, "ledger_unavailable", "无法可靠读写账本，已暂停运行，请检查文件和磁盘。"
    )


def _safe_name(name: str) -> bool:
    return bool(name.strip()) and not re.search(
        r"[@＠\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", name
    )


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    payload = dict(pairs)
    if len(payload) != len(pairs):
        raise ValueError("duplicate key")
    return payload


def _positive_id(value: object) -> int:
    """Never silently round floats, booleans or very long numeric strings."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return 0
    text = str(value).strip()
    return int(text) if re.fullmatch(r"[1-9][0-9]{0,19}", text) else 0


def _posted_rpid(payload: Any) -> int:
    if not isinstance(payload, dict):
        return 0
    return _positive_id(payload.get("rpid")) or _positive_id(payload.get("rpid_str"))


def _parse_decision(payload: dict[str, Any], *, max_chars: int) -> tuple[str, int, str, str] | None:
    """Unknown or missing actions can never become a reply."""
    action = payload.get("action")
    if not isinstance(action, str) or action not in {"reply", "top_level", "skip"}:
        return None
    target_rpid = _positive_id(payload.get("target_rpid"))
    if action == "reply" and not target_rpid:
        return None
    reply = payload.get("reply", "")
    if not isinstance(reply, str) or len(reply) > max_chars * 4:
        return None
    reason = payload.get("reason", "")
    return action, target_rpid, reply, reason.strip()[:200] if isinstance(reason, str) else ""


def _candidate_passes_quality(
    candidate: FishCandidate, *, config: FishConfig, now: datetime
) -> bool:
    """Apply the optional supply-quality gates (0 = gate off).

    An enabled gate fails when the pool cannot prove the value (0 views or an
    unparseable date) — the same fail-closed rule the rest of the pipeline
    uses for unparseable publication times.
    """

    if config.min_view_count > 0 and int(candidate.view_count) < config.min_view_count:
        return False
    if config.min_publish_age_days > 0:
        published = _parse_published(candidate.published_at)
        if published is None:
            return False
        if now - published < timedelta(days=config.min_publish_age_days):
            return False
    return True


def _parse_published(value: str) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _delivery_label(*, comment: bool, dm: bool) -> str:
    """Stable label for the ledger: ``comment`` / ``dm`` / ``comment+dm``."""

    return "+".join(name for name, wanted in (("comment", comment), ("dm", dm)) if wanted)


def _owner_dm_text(candidate: FishCandidate, *, line: str) -> str:
    return f"{line}\nhttps://www.bilibili.com/video/{candidate.bvid}"


def _owner_notice_due(config: FishConfig, *, view: FishLedgerView) -> bool:
    """Whether this pass should spend its one public act on the owner notice."""

    if not config.notify_owner:
        return False
    limit = int(config.notify_daily_limit)
    if limit <= 0:
        return False
    return view.stats.today_notified + view.stats.today_notice_reserved < limit


def _comments_from_plan(plan: FishPlan) -> list[CommentInfo]:
    """Rebuild the comment snapshot the discovery route fetched."""

    from openbiliclaw.bilibili.api import CommentInfo

    return [
        CommentInfo(
            mid=comment.mid,
            uname=comment.uname,
            message=comment.message,
            like_count=comment.like_count,
            ctime=comment.ctime,
            rpid=comment.rpid,
            root=comment.root,
            parent=comment.parent,
        )
        for comment in plan.comments
    ]


async def run_fish_loop(
    engine: BlueFishEngine | Callable[[Any], BlueFishEngine],
    *,
    data_dir: Any,
    interval_seconds: int = _LOOP_INTERVAL_SECONDS,
    discovery_tick: Callable[[], Awaitable[Any]] | None = None,
) -> None:
    """Background loop: discover, let the engine decide, sleep again.

    ``discovery_tick`` runs the comment-thread route through the owning
    discovery engine before the action pass. It is optional so compositions
    without a discovery engine keep the historical behaviour; the tick itself
    is inert unless the lab is enabled and has its own cookie.
    """
    while True:
        try:
            current_dir = data_dir() if callable(data_dir) else data_dir
            config = load_fish_config(current_dir)
            if config.enabled and not config.dry_run:
                # Resolve after hot-reload; the old service may have been closed.
                current = engine(current_dir) if callable(engine) else engine
                result = await current.run_once(
                    trigger="schedule",
                    manual=False,
                    dry_run=False,
                    discovery_tick=discovery_tick,
                )
                if not result.ok:
                    logger.debug("Blue Fish scheduled pass: %s", result.status)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a lab loop must never kill the host
            logger.warning("Blue Fish loop tick failed", exc_info=True)
        await asyncio.sleep(max(30, int(interval_seconds)))
