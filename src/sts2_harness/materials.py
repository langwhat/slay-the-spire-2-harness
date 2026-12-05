"""Read skill and supplementary documents from explicit file mappings."""

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from pydantic import MISSING

from sts2_harness.client.models import DecisionOwner
from sts2_harness.knowledge import (
    Document,
    DocumentView,
    MaterialRole,
    Resource,
    SkillRead,
    SkillSummary,
    SubjectId,
    UnknownDocument,
)
from sts2_harness.material_text import MaterialText, MaterialUnavailable


@dataclass(frozen=True, slots=True)
class ResourceSource:
    key: str
    description: str
    path: Path


@dataclass(frozen=True, slots=True)
class DocumentSource:
    id: str
    name: str
    description: str
    path: Path
    resources: tuple[ResourceSource, ...] = ()
    subjects: tuple[SubjectId, ...] = ()
    auto_roles: tuple[MaterialRole, ...] = (
        MaterialRole.RUN,
        MaterialRole.COMBAT,
        MaterialRole.DECK,
    )


class FileDocuments:
    def __init__(self, sources: tuple[DocumentSource, ...] = ()) -> None:
        self._sources = {source.id: source for source in sources}
        if len(self._sources) != len(sources):
            raise ValueError("Document identities must be unique.")
        for source in sources:
            if len({resource.key for resource in source.resources}) != len(source.resources):
                raise ValueError("Resource keys must be unique within a document.")
        self._source_order: dict[str, int] = {
            source.id: index for index, source in enumerate(sources)
        }
        by_subject: dict[SubjectId, list[DocumentSource]] = {}
        names: dict[str, MaterialText] = {}
        resources: dict[str, tuple[Resource, ...]] = {}
        summaries: list[SkillSummary] = []
        for source in sources:
            encoded_id = quote(source.id, safe="")
            name_text = MaterialText.create(f"document:{encoded_id}:name", source.name)
            description_text = MaterialText.create(
                f"document:{encoded_id}:description", source.description
            )
            names[source.id] = name_text
            resources[source.id] = tuple(
                Resource(
                    key=item.key,
                    description=MaterialText.create(
                        f"document:{encoded_id}:resource:{quote(item.key, safe='')}:description",
                        item.description,
                    ),
                )
                for item in source.resources
            )
            summaries.append(
                SkillSummary(id=source.id, name=name_text, description=description_text)
            )
            for subject in dict.fromkeys(source.subjects):
                by_subject.setdefault(subject, []).append(source)
        self._by_subject: dict[SubjectId, tuple[DocumentSource, ...]] = {
            subject: tuple(items) for subject, items in by_subject.items()
        }
        self._names = names
        self._resources = resources
        self._summaries = tuple(summaries)
        self._text_cache: dict[tuple[str, Path], tuple[int, int, int, MaterialText]] = {}

    def _read_text(self, identity: str, path: Path) -> MaterialText:
        key = (identity, path)
        try:
            stat = path.stat()
        except OSError:
            self._text_cache.pop(key, None)
            raise MaterialUnavailable("The configured material could not be read.") from None
        cached = self._text_cache.get(key)
        if (
            cached is not None
            and cached[0] == stat.st_mtime_ns
            and cached[1] == stat.st_size
            and cached[2] == stat.st_ino
        ):
            return cached[3]
        try:
            text = MaterialText.read(identity, path)
        except MaterialUnavailable:
            self._text_cache.pop(key, None)
            raise
        self._text_cache[key] = (stat.st_mtime_ns, stat.st_size, stat.st_ino, text)
        return text

    async def list(self, role: DecisionOwner) -> tuple[SkillSummary, ...]:
        return self._summaries

    async def read(self, request: SkillRead) -> DocumentView:
        source = self._sources.get(request.id)
        if source is None:
            raise UnknownDocument(f"Document {request.id!r} is not configured.")
        path = source.path
        identity = f"document:{quote(source.id, safe='')}:text"
        if request.resource is not None:
            resource = next(
                (item for item in source.resources if item.key == request.resource), None
            )
            if resource is None:
                raise UnknownDocument(
                    f"Resource {request.resource!r} is not advertised by document {source.id!r}."
                )
            path = resource.path
            identity = (
                f"document:{quote(source.id, safe='')}:resource:{quote(resource.key, safe='')}:text"
            )
        label = f"Document {source.id!r}"
        if request.resource is not None:
            label += f" resource {request.resource!r}"
        try:
            text = self._read_text(identity, path)
        except MaterialUnavailable as error:
            raise MaterialUnavailable(f"{label} could not be read.") from error
        return DocumentView(
            id=source.id,
            name=self._names[source.id],
            text=text,
            resources=self._resources[source.id],
            resource=request.resource if request.resource is not None else MISSING,
        )

    async def _lookup(
        self, subjects: tuple[SubjectId, ...], *, role: MaterialRole | None
    ) -> tuple[Document, ...]:
        matched_ids: set[str] = set()
        for subject in subjects:
            for source in self._by_subject.get(subject, ()):
                if role is not None and role not in source.auto_roles:
                    continue
                matched_ids.add(source.id)
        if not matched_ids:
            return ()
        documents: list[Document] = []
        for source_id in sorted(matched_ids, key=self._source_order.__getitem__):
            source = self._sources[source_id]
            view = await self.read(SkillRead(id=source.id))
            documents.append(
                Document(
                    id=view.id,
                    name=view.name,
                    text=view.text,
                    resources=view.resources,
                    subjects=source.subjects,
                    auto_roles=source.auto_roles,
                )
            )
        return tuple(documents)

    async def lookup(self, subjects: tuple[SubjectId, ...]) -> tuple[Document, ...]:
        return await self._lookup(subjects, role=None)

    async def lookup_for_role(
        self, subjects: tuple[SubjectId, ...], role: MaterialRole
    ) -> tuple[Document, ...]:
        return await self._lookup(subjects, role=role)
