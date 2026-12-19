"""HTTP routes exposing ULTRON's self-heal (auto problem-solving) engine."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Query

from ultron.selfheal import SelfHealEngine, default_report, get_default_engine

router = APIRouter(prefix="/v1/ultron/selfheal", tags=["selfheal"])


@router.get("")
async def selfheal_status(live: bool = Query(False, description="Probe live")):
    """Return the last self-heal report; ``?live=true`` probes without fixing."""
    if live:
        report = await asyncio.to_thread(get_default_engine().run_once, fix=False)
        return report
    return default_report()


@router.post("/run")
async def selfheal_run(fix: bool = Query(True, description="Apply repairs")):
    """Run all healers; repairs are applied unless ``fix=false``."""
    engine = get_default_engine()
    return await asyncio.to_thread(engine.run_once, fix=fix)


@router.get("/journal")
async def selfheal_journal(limit: int = Query(20, ge=1, le=200)):
    """Return recent self-heal incidents from the local journal."""
    return SelfHealEngine().journal(limit=limit)
