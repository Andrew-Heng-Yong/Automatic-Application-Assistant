"""Compare queue data-loading paths using a temporary, synthetic database only.

Run from the project root: python -m scripts.benchmark_queue --jobs 100
This measures local database work, not browser or model latency.
"""

from __future__ import annotations

import argparse
import json
import statistics
import tempfile
import time
from pathlib import Path

from backend.domain import (
    ApplicationDecision,
    ApprovalPolicy,
    DocumentSelection,
    JobAnalysis,
    JobCreate,
)
from backend.repository import ApplicationRepository


def benchmark(jobs: int, iterations: int, saved_state_bytes: int) -> dict:
    with tempfile.TemporaryDirectory(prefix="application-queue-benchmark-") as directory:
        repository = ApplicationRepository(Path(directory) / "synthetic.db")
        for index in range(jobs):
            job, _ = repository.add_job(
                JobCreate(
                    waterlooworks_id=str(index),
                    employer="Synthetic Company",
                    title=f"Developer {index}",
                    posting_text="Synthetic posting for benchmark. " * 100,
                )
            )
            repository.save_analysis(job.id, JobAnalysis(overall_match=80, recommendation="REVIEW"))
            repository.decide(job.id, ApplicationDecision.APPLY, ApprovalPolicy.PREPARE_ONLY)
            repository.save_document_selection(
                job.id, DocumentSelection(resume_id="synthetic-resume")
            )
        if saved_state_bytes:
            with repository.connect() as db:
                db.execute("UPDATE applications SET agent_state = ?", ("x" * saved_state_bytes,))

        def previous_queue_load():
            rows = []
            for job in repository.list_jobs():
                application = repository.application(job.id)
                rows.append((job, application.get("selected_documents") or {}))
            return rows

        if previous_queue_load() != repository.list_queue_jobs():
            raise RuntimeError("Queue data differed between the previous and optimized loaders")
        before, after = [], []
        for _ in range(iterations):
            started = time.perf_counter()
            previous_queue_load()
            before.append((time.perf_counter() - started) * 1000)
            started = time.perf_counter()
            repository.list_queue_jobs()
            after.append((time.perf_counter() - started) * 1000)
        old_ms, new_ms = statistics.median(before), statistics.median(after)
        return {
            "jobs": jobs,
            "iterations": iterations,
            "saved_state_bytes_per_job": saved_state_bytes,
            "previous_median_ms": round(old_ms, 2),
            "optimized_median_ms": round(new_ms, 2),
            "data_load_speedup": round(old_ms / new_ms, 1),
            "previous_selects": jobs + 1,
            "optimized_selects": 1,
            "scope": "Synthetic local queue data loading; excludes UI, browser and API latency",
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=100)
    parser.add_argument("--iterations", type=int, default=7)
    parser.add_argument("--saved-state-bytes", type=int, default=0)
    args = parser.parse_args()
    if args.jobs < 1 or args.iterations < 1 or args.saved_state_bytes < 0:
        parser.error("Jobs and iterations must be positive; saved state size must be nonnegative")
    print(json.dumps(benchmark(args.jobs, args.iterations, args.saved_state_bytes), indent=2))
