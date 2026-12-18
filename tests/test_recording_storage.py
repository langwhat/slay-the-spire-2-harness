import asyncio
import json
import sqlite3
import zlib
from contextlib import closing
from pathlib import Path

import httpx2 as httpx
import pytest
from test_interactive import ready_run
from test_lifecycle import terminal
from test_responses import configuration

from sts2_harness import recording_storage
from sts2_harness.client import ModClient
from sts2_harness.game import RunEnded, RunEndReason
from sts2_harness.journal import ArchiveError, Journal, Manifest, SessionMaterials
from sts2_harness.journal_models import MaterialFailed, MaterialFailure, PromptRead
from sts2_harness.live_session import live_session
from sts2_harness.llm.client import Llm
from sts2_harness.recording_storage import BlobWriter, pack_archive, read_blob, readable_archive


def _manifest() -> Manifest:
    return Manifest(
        materials=SessionMaterials(
            entry_documents_enabled=False, act_guidance={}, battle_guidance=()
        ),
        recording_id="session",
        core_version="test",
        game_instance_id="game",
        run_id="run",
        initial_notes="",
    )


def _request(index: int) -> PromptRead:
    return PromptRead(name=json.dumps(list(range(1000))) + str(index))


def test_dictionary_rotation_deduplication_and_corrupt_base() -> None:
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE blobs (digest TEXT PRIMARY KEY, content BLOB, kind TEXT)")
        writer = BlobWriter()
        bodies = [_request(i).model_dump_json().encode() for i in range(33)]
        ids = [writer.write(db, body) for body in bodies]
        assert writer.write(db, bodies[1]) == ids[1]
        assert [read_blob(db, key) for key in ids] == bodies
        size = db.execute("SELECT sum(length(content)) FROM blobs").fetchone()[0]
        assert size < sum(len(zlib.compress(body)) for body in bodies) // 2
        db.execute("UPDATE blobs SET content=? WHERE digest=?", (zlib.compress(b"bad"), ids[0]))
        with pytest.raises(ArchiveError, match="integrity"):
            read_blob(db, ids[1])
        db.execute("DELETE FROM blobs WHERE digest=?", (ids[0],))
        with pytest.raises(ArchiveError, match="missing"):
            read_blob(db, ids[1])
        assert read_blob(db, ids[-1]) == bodies[-1]


def test_failed_write_cannot_become_a_dictionary(tmp_path: Path) -> None:
    path = tmp_path / "archive.sqlite"
    with closing(Journal.create(path, _manifest())) as journal:
        with closing(sqlite3.connect(path)) as db:
            db.execute(
                "CREATE TRIGGER reject BEFORE INSERT ON materials "
                "BEGIN SELECT RAISE(ABORT, 'reject'); END"
            )
            with pytest.raises(sqlite3.IntegrityError):
                journal.begin_material(_request(0))
            journal.end()
            db.execute("DROP TRIGGER reject")
        for index in (1, 2):
            sequence = journal.begin_material(_request(index))
            journal.finish_material(
                sequence, MaterialFailed(failure=MaterialFailure.UNKNOWN, message="unavailable")
            )
    original = path.read_bytes()
    digest = Journal.archive_sha256(path)
    with closing(Journal.open(path)) as inspector:
        before = inspector.materials()
        packed = pack_archive(path)
        assert inspector.materials() == before
    assert not path.exists() and packed.stat().st_size < len(original)
    assert Journal.archive_sha256(packed) == Journal.archive_sha256(path) == digest
    assert Journal.read_manifest(packed) == _manifest()
    with readable_archive(packed) as restored:
        assert restored.read_bytes() == original
    assert not restored.exists()
    with closing(Journal.open(path)) as reader:
        assert reader.path == packed
        assert [record.request for record in reader.materials()] == [_request(1), _request(2)]
    with pytest.raises(ArchiveError, match="already exists"):
        Journal.create(path, _manifest())
    content = packed.read_bytes()
    for corrupt in (content[:-1], content + b"more", content[:-1] + bytes([content[-1] ^ 1])):
        packed.write_bytes(corrupt)
        with pytest.raises(ArchiveError):
            Journal.open(packed)
        with pytest.raises(ArchiveError):
            Journal.archive_sha256(packed)


def test_failed_round_trip_keeps_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "run.db"
    Journal.create(path, _manifest()).close()
    original = path.read_bytes()

    def mismatched_digest(candidate: Path) -> str:
        if candidate == path:
            return Journal.archive_sha256(path)
        return "0" * 64

    with monkeypatch.context() as patch:
        patch.setattr(recording_storage, "archive_sha256", mismatched_digest)
        with pytest.raises(ArchiveError, match="does not match"):
            pack_archive(path)
    assert path.read_bytes() == original
    assert not (tmp_path / "run.db.zst").exists()
    pack_archive(path)
    assert Journal.read_manifest(path) == _manifest()


def test_pack_preserves_unsealed_occupied_and_unprofitable_files(tmp_path: Path) -> None:
    path = tmp_path / "archive.sqlite"
    packed = path.with_suffix(".sqlite.zst")
    with closing(Journal.create(path, _manifest())):
        with pytest.raises(ArchiveError, match="sealed"):
            pack_archive(path)
    original = path.read_bytes()
    packed.write_bytes(b"other recording")
    with pytest.raises(ArchiveError):
        pack_archive(path)
    assert packed.read_bytes() == b"other recording" and path.read_bytes() == original
    packed.unlink()
    path.write_bytes(original[:20])
    assert pack_archive(path) == path
    assert path.read_bytes() == original[:20] and not packed.exists()


@pytest.mark.parametrize(
    ("result", "should_pack"),
    [
        ("defeat", True),
        ("unknown", False),
        ("escaped", False),
        ("other_run", False),
        ("unavailable", False),
        ("interrupted", False),
    ],
)
def test_terminal_receipt_requires_confirmed_result(
    tmp_path: Path, result: str, should_pack: bool
) -> None:
    path = tmp_path / "archive.sqlite"
    reads: list[str] = []

    def mod(request: httpx.Request) -> httpx.Response:
        reads.append(request.url.path)
        if result == "unavailable":
            raise httpx.ConnectError("closed")
        observation = json.loads(terminal(ready_run()).to_json())
        if result == "other_run":
            observation["location"]["run_id"] = "different"
        else:
            observation["state"]["result"] = result
        return httpx.Response(200, json={"status": "completed", "observation": observation})

    class Flow:
        async def run(self) -> RunEnded:
            return RunEnded(RunEndReason.TERMINAL, None)

    async def run() -> None:
        async with live_session(
            ModClient("http://mod", transport=httpx.MockTransport(mod)),
            _manifest(),
            path,
            model=Llm(configuration(tmp_path)),
            flow_factory=lambda _execution, _budget, _notes, _run, _combat: Flow(),
        ) as session:
            if result != "interrupted":
                await session.run()

    asyncio.run(run())
    assert reads == ([] if result == "interrupted" else ["/state"])
    assert path.exists() != should_pack
    assert path.with_suffix(".sqlite.zst").exists() == should_pack
    assert Journal.read_manifest(path).recording_id == "session"
