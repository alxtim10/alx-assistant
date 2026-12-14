"""Scheduler async (loop 30 detik, FOR UPDATE SKIP LOCKED, croniter Asia/Jakarta) + watchdog."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from croniter import croniter
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.contracts import JobContext, JobSpec, Module
from app.core.scheduler.models import ScheduledJob
from app.modules.finance.models import InstallmentSchedule, Transaction

log = logging.getLogger(__name__)
TZ = ZoneInfo("Asia/Jakarta")


def next_cron_time(cron_expr: str, after: datetime) -> datetime:
    base = after.astimezone(TZ)
    nxt = croniter(cron_expr, base).get_next(datetime)
    if nxt.tzinfo is None:
        return nxt.replace(tzinfo=TZ)
    return nxt.astimezone(TZ)


async def purge_trash_job(ctx: JobContext) -> None:
    """Hapus permanen data di Trash yang sudah di-soft-delete > 30 hari."""
    cutoff = ctx.now - timedelta(days=30)
    stale_ids = select(Transaction.id).where(
        Transaction.deleted_at.is_not(None),
        Transaction.deleted_at < cutoff,
    )
    await ctx.session.execute(
        update(InstallmentSchedule)
        .where(InstallmentSchedule.paid_txn_id.in_(stale_ids))
        .values(paid_txn_id=None)
    )
    res = await ctx.session.execute(
        delete(Transaction).where(
            Transaction.deleted_at.is_not(None),
            Transaction.deleted_at < cutoff,
        )
    )
    if res.rowcount:
        log.info("purge_trash: %d transaksi dihapus permanen", res.rowcount)


TickHook = Callable[[JobContext], Awaitable[None]]


class Scheduler:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        bot,
        settings,
        modules: list[Module],
        *,
        clock: Callable[[], datetime] | None = None,
        tick_interval: float = 30.0,
        watchdog_interval: float = 60.0,
        stale_after_seconds: float = 300.0,
        extra_jobs: list[tuple[str, JobSpec]] | None = None,
        llm: Any = None,
        advisor_llm: Any = None,
    ) -> None:
        self.session_factory = session_factory
        self.bot = bot
        self.settings = settings
        self.llm = llm
        self.advisor_llm = advisor_llm
        self.clock = clock or (lambda: datetime.now(TZ))
        self.tick_interval = tick_interval
        self.watchdog_interval = watchdog_interval
        self.stale_after_seconds = stale_after_seconds

        self._specs: dict[str, tuple[str, JobSpec]] = {
            "core.purge_trash": ("core", JobSpec("core.purge_trash", "0 4 * * *", purge_trash_job))
        }
        for m in modules:
            for spec in m.jobs:
                self._specs[spec.name] = (m.name, spec)
        for mod_name, spec in extra_jobs or []:
            self._specs[spec.name] = (mod_name, spec)

        self._tick_hooks: list[TickHook] = []
        for m in modules:
            self._tick_hooks.extend(m.tick_hooks)
        self.last_tick_at: datetime | None = None
        self._alerted_stale = False
        self._tasks: list[asyncio.Task] = []

    def add_tick_hook(self, hook: TickHook) -> None:
        self._tick_hooks.append(hook)

    async def sync_jobs(self, now: datetime | None = None) -> None:
        now = (now or self.clock()).astimezone(TZ)
        async with self.session_factory() as session:
            for name, (mod_name, spec) in self._specs.items():
                row = await session.get(ScheduledJob, name)
                if row is None:
                    session.add(
                        ScheduledJob(
                            name=name,
                            module=mod_name,
                            cron_expr=spec.cron,
                            timezone="Asia/Jakarta",
                            next_run_at=next_cron_time(spec.cron, now),
                            enabled=True,
                        )
                    )
                elif row.cron_expr != spec.cron:
                    row.cron_expr = spec.cron
                    row.next_run_at = next_cron_time(spec.cron, now)
            await session.commit()

    async def tick(self, now: datetime | None = None) -> int:
        now = (now or self.clock()).astimezone(TZ)
        self.last_tick_at = now
        self._alerted_stale = False
        ran = 0

        async with self.session_factory() as session:
            due = (
                await session.scalars(
                    select(ScheduledJob)
                    .where(ScheduledJob.enabled.is_(True), ScheduledJob.next_run_at <= now)
                    .order_by(ScheduledJob.next_run_at)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            for job in due:
                entry = self._specs.get(job.name)
                if entry is None:
                    continue
                _, spec = entry
                ctx = JobContext(
                    session=session,
                    bot=self.bot,
                    chat_id=self.settings.allowed_telegram_id,
                    now=now,
                    settings=self.settings,
                    llm=self.llm,
                    advisor_llm=self.advisor_llm,
                )
                try:
                    async with session.begin_nested():
                        await spec.handler(ctx)
                    job.last_status = "ok"
                    job.last_error = None
                except Exception as exc:  # noqa: BLE001
                    log.exception("job %s gagal", job.name)
                    job.last_status = "failed"
                    job.last_error = str(exc)[:500]
                job.last_run_at = now
                job.next_run_at = next_cron_time(job.cron_expr, now)
                ran += 1
            await session.commit()

        for hook in self._tick_hooks:
            async with self.session_factory() as session:
                ctx = JobContext(
                    session=session,
                    bot=self.bot,
                    chat_id=self.settings.allowed_telegram_id,
                    now=now,
                    settings=self.settings,
                    llm=self.llm,
                    advisor_llm=self.advisor_llm,
                )
                try:
                    await hook(ctx)
                except Exception:  # noqa: BLE001
                    log.exception("tick hook gagal")
                    await session.rollback()
        return ran

    def is_stale(self, now: datetime | None = None) -> bool:
        if self.last_tick_at is None:
            return True
        now = (now or self.clock()).astimezone(TZ)
        return (now - self.last_tick_at).total_seconds() > self.stale_after_seconds

    async def check_watchdog(self, now: datetime | None = None) -> bool:
        now = (now or self.clock()).astimezone(TZ)
        if self.last_tick_at is None:
            return False
        elapsed = (now - self.last_tick_at).total_seconds()
        if elapsed > self.stale_after_seconds and not self._alerted_stale:
            self._alerted_stale = True
            mins = int(elapsed // 60)
            try:
                await self.bot.send_message(
                    chat_id=self.settings.allowed_telegram_id,
                    text=f"⚠️ Scheduler tidak berjalan selama {mins} menit (>5 menit).",
                )
            except Exception:  # noqa: BLE001
                log.exception("gagal mengirim alert watchdog")
            return True
        return False

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # noqa: BLE001
                log.exception("scheduler tick gagal")
            await asyncio.sleep(self.tick_interval)

    async def _watchdog_loop(self) -> None:
        while True:
            await asyncio.sleep(self.watchdog_interval)
            try:
                await self.check_watchdog()
            except Exception:  # noqa: BLE001
                log.exception("watchdog gagal")

    async def start(self) -> None:
        await self.sync_jobs()
        self.last_tick_at = self.clock().astimezone(TZ)
        self._tasks = [
            asyncio.create_task(self._loop()),
            asyncio.create_task(self._watchdog_loop()),
        ]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await t
        self._tasks.clear()
