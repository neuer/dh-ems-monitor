from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from openpyxl import load_workbook

from app.worker.exports import (
    ExportProcessor,
    sanitize_excel_text,
)


NOW = datetime(2026, 7, 26, 8, 0, tzinfo=UTC)


@dataclass
class FakeExportRepository:
    jobs: list[dict[str, Any]]
    rows: list[dict[str, Any]]
    completed: list[dict[str, Any]] = field(default_factory=list)
    failed: list[tuple[int, str]] = field(default_factory=list)
    expired: list[dict[str, Any]] = field(default_factory=list)
    cleared: list[int] = field(default_factory=list)
    completion_error: BaseException | None = None
    completion_persisted: bool = False
    completion_checks: list[tuple[int, str, int]] = field(
        default_factory=list
    )
    referenced: frozenset[str] = frozenset()

    async def claim_next(self) -> dict[str, Any] | None:
        return self.jobs.pop(0) if self.jobs else None

    async def iter_rows(
        self,
        job: dict[str, Any],
    ) -> AsyncIterator[dict[str, Any]]:
        del job
        for row in self.rows:
            yield row

    async def complete(
        self,
        *,
        job_id: int,
        file_path: str,
        row_count: int,
        expires_at: datetime,
    ) -> None:
        self.completed.append(
            {
                "job_id": job_id,
                "file_path": file_path,
                "row_count": row_count,
                "expires_at": expires_at,
            }
        )
        if self.completion_error is not None:
            raise self.completion_error

    async def fail(self, job_id: int, error: str) -> None:
        self.failed.append((job_id, error))

    async def completion_matches(
        self,
        *,
        job_id: int,
        file_path: str,
        row_count: int,
    ) -> bool:
        self.completion_checks.append(
            (job_id, file_path, row_count)
        )
        return self.completion_persisted

    async def successful_files(self) -> frozenset[str]:
        return self.referenced

    async def expired_files(
        self,
        now: datetime,
    ) -> tuple[dict[str, Any], ...]:
        assert now == NOW
        return tuple(self.expired)

    async def clear_file(self, job_id: int) -> None:
        self.cleared.append(job_id)


def point_job() -> dict[str, Any]:
    return {
        "id": 7,
        "kind": "point_data",
        "params": {
            "point_ids": ["point-a"],
            "start": "2026-07-25T08:00:00Z",
            "end": "2026-07-26T08:00:00Z",
            "granularity": "raw",
        },
    }


@pytest.mark.asyncio
async def test_processor_streams_xlsx_atomically_and_neutralizes_formulas(
    tmp_path: Path,
) -> None:
    repository = FakeExportRepository(
        jobs=[point_job()],
        rows=[
            {
                "point_id": "point-a",
                "point_name": "=WEBSERVICE(\"https://bad\")",
                "unit": "V",
                "time": NOW,
                "value": 220.5,
                "min_v": None,
                "max_v": None,
                "last_v": None,
                "source": "realtime",
                "granularity": "raw",
            }
        ],
    )
    processor = ExportProcessor(
        repository=repository,
        export_dir=tmp_path,
        wall_clock=lambda: NOW,
    )

    assert await processor.process_next() is True

    completed = repository.completed[0]
    assert completed["row_count"] == 1
    assert completed["expires_at"] == NOW + timedelta(days=7)
    output = tmp_path / completed["file_path"]
    assert output.is_file()
    assert not list(tmp_path.glob("*.partial"))
    workbook = load_workbook(output, read_only=True, data_only=False)
    rows = list(workbook.active.iter_rows(values_only=True))
    workbook.close()
    assert rows[0][0:4] == (
        "测点 ID",
        "测点名称",
        "单位",
        "时间（Asia/Shanghai）",
    )
    assert rows[1][1].startswith("'=")
    assert rows[1][4] == 220.5


@pytest.mark.asyncio
async def test_processor_fails_closed_at_the_row_limit_and_removes_partial(
    tmp_path: Path,
) -> None:
    repository = FakeExportRepository(
        jobs=[point_job()],
        rows=[
            {
                "point_id": f"point-{index}",
                "point_name": "测点",
                "unit": None,
                "time": NOW,
                "value": float(index),
                "min_v": None,
                "max_v": None,
                "last_v": None,
                "source": "realtime",
                "granularity": "raw",
            }
            for index in range(3)
        ],
    )
    processor = ExportProcessor(
        repository=repository,
        export_dir=tmp_path,
        point_row_limit=2,
        wall_clock=lambda: NOW,
    )

    assert await processor.process_next() is True

    assert repository.completed == []
    assert repository.failed == [(7, "row_limit_exceeded")]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_completion_response_loss_keeps_committed_file(
    tmp_path: Path,
) -> None:
    repository = FakeExportRepository(
        jobs=[point_job()],
        rows=[],
        completion_error=RuntimeError("connection lost"),
        completion_persisted=True,
    )
    processor = ExportProcessor(
        repository=repository,
        export_dir=tmp_path,
        wall_clock=lambda: NOW,
    )

    assert await processor.process_next() is True

    completed = repository.completed[0]
    assert (tmp_path / completed["file_path"]).is_file()
    assert repository.completion_checks == [
        (7, completed["file_path"], 0)
    ]
    assert repository.failed == []


@pytest.mark.asyncio
async def test_rejected_completion_fails_job_and_removes_final_file(
    tmp_path: Path,
) -> None:
    repository = FakeExportRepository(
        jobs=[point_job()],
        rows=[],
        completion_error=RuntimeError("commit rejected"),
    )
    processor = ExportProcessor(
        repository=repository,
        export_dir=tmp_path,
        wall_clock=lambda: NOW,
    )

    assert await processor.process_next() is True

    assert repository.failed == [(7, "processing_failed")]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_startup_orphan_cleanup_keeps_only_referenced_exports(
    tmp_path: Path,
) -> None:
    referenced = (
        "export-1-0123456789abcdef0123456789abcdef.xlsx"
    )
    orphan = "export-2-0123456789abcdef0123456789abcdef.xlsx"
    partial = (
        ".export-3-0123456789abcdef0123456789abcdef.xlsx.partial"
    )
    unrelated = "operator-notes.txt"
    for name in (referenced, orphan, partial, unrelated):
        (tmp_path / name).write_bytes(b"content")
    repository = FakeExportRepository(
        jobs=[],
        rows=[],
        referenced=frozenset({referenced}),
    )
    processor = ExportProcessor(
        repository=repository,
        export_dir=tmp_path,
        wall_clock=lambda: NOW,
    )

    assert await processor.cleanup_orphans() == 2

    assert sorted(path.name for path in tmp_path.iterdir()) == [
        referenced,
        unrelated,
    ]


@pytest.mark.asyncio
async def test_expiry_cleanup_never_unlinks_outside_the_export_root(
    tmp_path: Path,
) -> None:
    safe = tmp_path / (
        "export-1-0123456789abcdef0123456789abcdef.xlsx"
    )
    safe.write_bytes(b"xlsx")
    outside = tmp_path.parent / "outside.xlsx"
    outside.write_bytes(b"keep")
    repository = FakeExportRepository(
        jobs=[],
        rows=[],
        expired=[
            {"id": 1, "file_path": safe.name},
            {"id": 2, "file_path": "../outside.xlsx"},
        ],
    )
    processor = ExportProcessor(
        repository=repository,
        export_dir=tmp_path,
        wall_clock=lambda: NOW,
    )

    assert await processor.cleanup_expired() == 2

    assert safe.exists() is False
    assert outside.read_bytes() == b"keep"
    assert repository.cleared == [1, 2]
    outside.unlink()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("=1+1", "'=1+1"),
        ("+cmd", "'+cmd"),
        ("-2+3", "'-2+3"),
        ("@SUM(A1)", "'@SUM(A1)"),
        ("normal", "normal"),
    ],
)
def test_excel_text_sanitizer_blocks_formula_injection(
    value: str,
    expected: str,
) -> None:
    assert sanitize_excel_text(value) == expected
