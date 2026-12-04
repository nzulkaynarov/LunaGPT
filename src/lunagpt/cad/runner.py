"""Luna's side of a run job: hand a model script to the CAD worker and wait for what it measured and drew."""

import asyncio
import time
from pathlib import Path

from lunagpt.cad import jobs
from lunagpt.cad.jobs import ProbeJob, ProbeResult, RunJob, RunResult

POLL_SECONDS = 0.3
LIMIT_SECONDS = 20 * 60  # with the queue: a run itself takes seconds


async def run_script(
    root: Path,
    script: str,
    poll: float = POLL_SECONDS,
    limit: float = LIMIT_SECONDS,
    title: str = "",
    author: str = "",
    code: str = "",
) -> tuple[RunResult, list[bytes]]:
    """The measurements and the pictures of one run. A worker that never answers gives a failed result
    with the reason, so whoever asked can say so instead of waiting forever."""
    job = RunJob(script=script, title=title, author=author, code=code, date=time.strftime("%d.%m.%y"))
    jobs.submit(root, job)
    started = time.monotonic()
    while True:
        result = jobs.take_run(root, job.id)
        if result is not None:
            break
        if time.monotonic() - started > limit:
            return RunResult(job=job.id, ok=False, error="the CAD worker did not answer"), []
        await asyncio.sleep(poll)
    looks = []
    for look in result.looks:
        try:
            looks.append((root / look).read_bytes())
        except OSError:
            continue
    return result, looks


def pages_of(root: Path, result: RunResult) -> list[bytes]:
    """The pages of a run's drawings as pictures, for whoever looks them over."""
    pages = []
    for page in result.paper.pages:
        try:
            pages.append((root / page).read_bytes())
        except OSError:
            continue
    return pages


async def probe_script(
    root: Path, folder: str, script: str, poll: float = POLL_SECONDS, limit: float = LIMIT_SECONDS
) -> ProbeResult:
    """What a measuring script printed about the model a run left in `folder`."""
    job = ProbeJob(folder=folder, script=script)
    jobs.submit(root, job)
    started = time.monotonic()
    while True:
        result = jobs.take_probe(root, job.id)
        if result is not None:
            return result
        if time.monotonic() - started > limit:
            return ProbeResult(job=job.id, ok=False, error="the CAD worker did not answer")
        await asyncio.sleep(poll)
