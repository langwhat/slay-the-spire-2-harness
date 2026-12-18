"""Content-addressed recording blocks and lossless packaging of sealed SQLite files."""

import hashlib
import os
import sqlite3
import tempfile
import zlib
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import zstandard as zstd

from sts2_harness.journal_models import BlobKind


class ArchiveError(Exception):
    """An invalid configuration, unsupported archive, or corrupt recorded evidence."""


# A zlib stream cannot start with Z. The next 32 bytes identify one standalone block.
SHARED_BLOCK_PREFIX = b"Z"
_MIN_BYTES = 1500
_GROUP_SIZE = 16


@dataclass
class _Base:
    digest: str
    dictionary: zstd.ZstdCompressionDict
    remaining: int = _GROUP_SIZE - 1


def _dictionary(content: bytes) -> zstd.ZstdCompressionDict:
    return zstd.ZstdCompressionDict(content, dict_type=zstd.DICT_TYPE_RAWCONTENT)


class BlobWriter:
    """Reuse a recent similar JSON block without creating chains or external files."""

    def __init__(self) -> None:
        self._bases: dict[bytes, _Base] = {}

    def write(
        self, connection: sqlite3.Connection, content: bytes, kind: BlobKind = BlobKind.VALUE
    ) -> str:
        digest = hashlib.sha256(content).hexdigest()
        if connection.execute("SELECT 1 FROM blobs WHERE digest=?", (digest,)).fetchone():
            return digest
        encoded = zlib.compress(content)
        if len(content) >= _MIN_BYTES and content.startswith(b'{"'):
            # Stable first field groups serialized models without parsing their bodies.
            key = content[:32].partition(b":")[0]
            base = self._bases.get(key)
            if base is None or not base.remaining:
                if len(self._bases) >= 32 and key not in self._bases:
                    del self._bases[next(iter(self._bases))]
                self._bases[key] = _Base(digest, _dictionary(content))
            else:
                base.remaining -= 1
                compressor = zstd.ZstdCompressor(level=3, dict_data=base.dictionary)
                candidate = (
                    SHARED_BLOCK_PREFIX + bytes.fromhex(base.digest) + compressor.compress(content)
                )
                if len(candidate) < len(encoded):
                    encoded = candidate
        connection.execute("INSERT INTO blobs VALUES (?,?,?)", (digest, encoded, kind.value))
        return digest


def _stored(connection: sqlite3.Connection, digest: str) -> bytes:
    row = connection.execute("SELECT content FROM blobs WHERE digest=?", (digest,)).fetchone()
    if row is None or not isinstance(row[0], bytes):
        raise ArchiveError("A recording content block is missing.")
    return row[0]


def _verified(content: bytes, digest: str) -> bytes:
    if hashlib.sha256(content).hexdigest() != digest:
        raise ArchiveError("A recording content block failed its integrity check.")
    return content


def read_blob(connection: sqlite3.Connection, digest: str) -> bytes:
    encoded = _stored(connection, digest)
    try:
        if encoded.startswith(SHARED_BLOCK_PREFIX):
            reference = encoded[1:33].hex()
            base = _verified(zlib.decompress(_stored(connection, reference)), reference)
            decoder = zstd.ZstdDecompressor(dict_data=_dictionary(base))
            content = decoder.decompress(encoded[33:], allow_extra_data=False)
        else:
            content = zlib.decompress(encoded)
    except (zlib.error, zstd.ZstdError):
        raise ArchiveError("A recording content block is corrupt.") from None
    return _verified(content, digest)


def archive_path(path: Path) -> Path:
    if path.suffix != ".zst" and not path.exists():
        packed = Path(f"{path}.zst")
        if packed.is_file():
            return packed
    return path


def _unpack(path: Path) -> Iterator[bytes]:
    decoder = zstd.ZstdDecompressor().decompressobj()
    try:
        with path.open("rb") as source:
            while chunk := source.read(65536):
                if decoder.eof:
                    raise ArchiveError("Unexpected data after the packed recording.")
                yield decoder.decompress(chunk)
            if not decoder.eof or decoder.unused_data:
                raise ArchiveError("Incomplete or invalid packed recording.")
    except zstd.ZstdError:
        raise ArchiveError("The packed recording is corrupt.") from None


@contextmanager
def readable_archive(path: Path) -> Generator[Path]:
    """Keep one private SQLite image for the lifetime of a packed archive reader."""
    path = archive_path(path)
    if path.suffix != ".zst":
        yield path
        return
    with tempfile.TemporaryDirectory(prefix="sts2-journal-") as directory:
        database = Path(directory) / "archive.sqlite"
        with database.open("xb") as output:
            output.writelines(_unpack(path))
        yield database


def archive_sha256(path: Path) -> str:
    """Hash the sealed SQLite image, independent of the outer compression."""
    path = archive_path(path)
    try:
        if path.suffix == ".zst":
            digest = hashlib.sha256()
            header = b""
            for chunk in _unpack(path):
                header += chunk[: 20 - len(header)]
                digest.update(chunk)
        else:
            with path.open("rb") as source:
                header = source.read(20)
                source.seek(0)
                digest = hashlib.file_digest(source, "sha256")
        if header[18:20] != b"\x01\x01":
            raise ArchiveError("A sealed standalone recording archive is required.")
        return digest.hexdigest()
    except OSError:
        raise ArchiveError("Cannot read the sealed recording archive.") from None


def pack_archive(path: Path) -> Path:
    """Publish a verified smaller file without replacing another recording."""
    target = Path(f"{path}.zst")
    try:
        original = path.stat()
        expected = archive_sha256(path)
        with tempfile.TemporaryDirectory(dir=path.parent) as directory:
            candidate = Path(directory) / target.name
            compressor = zstd.ZstdCompressor(level=6, write_checksum=True)
            with path.open("rb") as source, candidate.open("xb") as output:
                compressor.copy_stream(source, output, size=original.st_size)
                output.flush()
                os.fsync(output.fileno())
            if candidate.stat().st_size >= original.st_size:
                return path
            if archive_sha256(candidate) != expected:
                raise ArchiveError("The packed recording does not match the sealed archive.")
            current = path.stat()
            if (
                not os.path.samestat(original, current)
                or original.st_mtime_ns != current.st_mtime_ns
                or original.st_size != current.st_size
                or Path(f"{path}-wal").exists()
            ):
                raise ArchiveError("The sealed recording changed during compression.")
            os.link(candidate, target)
            path.unlink()
        return target
    except (OSError, zstd.ZstdError) as error:
        raise ArchiveError("Cannot compress the sealed recording.") from error
