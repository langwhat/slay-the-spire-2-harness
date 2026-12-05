"""The local HTTP boundary for the fixed external gameplay tools."""

import asyncio
import socket
from collections.abc import Callable, Generator
from contextlib import contextmanager
from importlib.resources import files

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route
from starlette.types import Message, Receive, Scope, Send

from sts2_harness.client import ModClient
from sts2_harness.client import models as native
from sts2_harness.config import Configuration, ConfigurationError, validate_mod_url
from sts2_harness.diagnostics import Diagnostics, Lifecycle
from sts2_harness.entry_materials import EntryMaterials
from sts2_harness.external import ExternalBackend, ExternalReply, GuidanceMode, reject
from sts2_harness.game import RunEnded, RunEndReason
from sts2_harness.interactive import InteractiveOptions
from sts2_harness.results import ReasonCode, SemanticValue
from sts2_harness.tools import ToolName
from sts2_harness.tools.inputs import DEFINITIONS, Definition


class RoleDefinitions(SemanticValue):
    run: tuple[Definition, ...]
    combat: tuple[Definition, ...]


class Discovery(SemanticValue):
    roles: RoleDefinitions


class _ReplyResponse(Response):
    def __init__(
        self,
        backend: ExternalBackend,
        reply: ExternalReply,
        disconnected: asyncio.Future[Message],
        active_task: asyncio.Task[ExternalReply] | None = None,
    ) -> None:
        super().__init__(reply.result.to_json(), media_type="application/json")
        self._backend = backend
        self._reply = reply
        self._disconnected = disconnected
        self._active_task = active_task

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            # Let a pending pre-send disconnect settle before ASGI send (which may no-op).
            await asyncio.sleep(0)
            await super().__call__(scope, receive, send)
            # ASGI send establishes exposure, not proof that the caller received it.
            if not self._disconnected.done():
                self._backend.exposed(self._reply)
        finally:
            self._disconnected.cancel()
            await asyncio.gather(self._disconnected, return_exceptions=True)
            if self._active_task is not None:
                self._backend.finish_response(self._active_task, self._reply)


def _parse_guidance_mode(raw: str | None) -> GuidanceMode | None:
    if raw is None:
        return GuidanceMode.ALL
    normalized = raw.lower()
    if normalized in ("1", "true", "yes", "on", "all"):
        return GuidanceMode.ALL
    if normalized == "same_role":
        return GuidanceMode.SAME_ROLE
    if normalized in ("0", "false", "no", "off", "none"):
        return GuidanceMode.NONE
    return None


def _without_show_pile(definition: Definition) -> Definition:
    properties = definition.input_schema.get("properties")
    if not isinstance(properties, dict) or "show_pile" not in properties:
        return definition
    return definition.model_copy(
        update={
            "input_schema": definition.input_schema
            | {
                "properties": {
                    key: value for key, value in properties.items() if key != "show_pile"
                }
            }
        }
    )


def create_app(backend: ExternalBackend) -> Starlette:
    external_run_act = Definition.model_validate_json(
        files("sts2_harness.tools").joinpath("external-run-act.json").read_text(encoding="utf-8"),
        strict=True,
    )
    model_only_tools = frozenset({ToolName.RUN_PLAN, ToolName.RUN_NEXT, ToolName.RUN_DECK_CHOICE})
    include_show_pile = backend.pile_showcase_enabled

    def expose(definition: Definition) -> Definition:
        if include_show_pile or definition.name not in (ToolName.RUN_ACT, ToolName.COMBAT_ACT):
            return definition
        return _without_show_pile(definition)

    discovery = Discovery(
        roles=RoleDefinitions(
            run=tuple(
                expose(external_run_act if item.name == ToolName.RUN_ACT else item)
                for item in DEFINITIONS
                if item.name.startswith("run_") and item.name not in model_only_tools
            ),
            combat=tuple(expose(item) for item in DEFINITIONS if item.name.startswith("combat_")),
        )
    ).to_json()

    async def tools(request: Request) -> Response:
        return Response(discovery, media_type="application/json")

    async def call(request: Request) -> Response:
        try:
            name = ToolName(request.path_params["name"])
            if name in model_only_tools:
                raise ValueError("The tool is not exposed externally.")
        except ValueError:
            return Response(
                reject(ReasonCode.INVALID_ARGUMENTS, "Unknown tool name.").result.to_json(),
                status_code=404,
                media_type="application/json",
            )
        try:
            arguments = (await request.body()).decode("utf-8")
        except UnicodeDecodeError:
            return Response(
                reject(
                    ReasonCode.INVALID_ARGUMENTS, "Arguments must be UTF-8 JSON."
                ).result.to_json(),
                status_code=400,
                media_type="application/json",
            )
        guidance_mode = _parse_guidance_mode(request.query_params.get("guidance"))
        if guidance_mode is None:
            return Response(
                reject(
                    ReasonCode.INVALID_ARGUMENTS, "Invalid guidance query parameter."
                ).result.to_json(),
                status_code=400,
                media_type="application/json",
            )
        disconnected = asyncio.ensure_future(request.receive())
        accepted: asyncio.Task[ExternalReply] | ExternalReply | None = None
        try:
            accepted = backend.accept(
                name, arguments, guidance_mode=guidance_mode, hold_until_exposed=True
            )
            reply = (
                await asyncio.shield(accepted) if isinstance(accepted, asyncio.Task) else accepted
            )
            return _ReplyResponse(
                backend,
                reply,
                disconnected,
                active_task=accepted if isinstance(accepted, asyncio.Task) else None,
            )
        except BaseException:
            if isinstance(accepted, asyncio.Task):
                backend.detach_response(accepted)
            disconnected.cancel()
            await asyncio.gather(disconnected, return_exceptions=True)
            raise

    return Starlette(
        routes=[
            Route("/tools", tools, methods=["GET"]),
            Route("/tools/{name}", call, methods=["POST"]),
        ]
    )


_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS = 5


async def serve_external(
    client: ModClient,
    *,
    tool_port: int,
    diagnostics: Diagnostics,
    stop_requested: asyncio.Event,
    materials: EntryMaterials | None = None,
    auto_pause: bool = True,
    display_reasons: bool = True,
    pile_showcase: bool = False,
    default_ascension: int | None = None,
    on_listening: Callable[[int], None] | None = None,
    stop_on_terminal: bool = False,
    graceful_shutdown_timeout: int | None = _GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS,
) -> RunEnded | None:
    if not 0 <= tool_port <= 65535:
        raise ConfigurationError("The tool port must be between 0 and 65535.")
    try:
        listener = socket.create_server(("127.0.0.1", tool_port))
    except OSError:
        raise ConfigurationError("The tool port could not be opened.") from None
    with listener:
        bound_port = int(listener.getsockname()[1])
        shutdown = asyncio.Event()
        terminal_ended: RunEnded | None = None
        backend_box: list[ExternalBackend] = []

        def handle_terminal(observation: native.Observation | None) -> None:
            nonlocal terminal_ended
            if not stop_on_terminal:
                return
            if terminal_ended is None:
                terminal_ended = RunEnded(RunEndReason.TERMINAL, observation)
            if backend_box:
                backend_box[0].stop_accepting()
            shutdown.set()

        async with ExternalBackend(
            client,
            diagnostics=diagnostics,
            display_reasons=display_reasons,
            pile_showcase=pile_showcase,
            materials=materials,
            auto_pause=auto_pause,
            default_ascension=default_ascension,
            on_terminal=handle_terminal if stop_on_terminal else None,
        ) as backend:
            backend_box.append(backend)
            server = LocalServer(
                uvicorn.Config(
                    create_app(backend),
                    host="127.0.0.1",
                    port=bound_port,
                    workers=1,
                    proxy_headers=False,
                    access_log=False,
                    log_config=None,
                    timeout_graceful_shutdown=graceful_shutdown_timeout,
                    lifespan="off",
                )
            )
            monitor = asyncio.create_task(backend.maintain())

            async def forward_stop() -> None:
                await stop_requested.wait()
                shutdown.set()

            async def stop() -> None:
                await shutdown.wait()
                backend.stop_accepting()
                diagnostics.lifecycle(Lifecycle.STOPPING)
                server.should_exit = True

            forwarding = asyncio.create_task(forward_stop())
            stopping = asyncio.create_task(stop())
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                if on_listening is not None:
                    while (
                        not server.started
                        and not serving.done()
                        and not shutdown.is_set()
                        and not stop_requested.is_set()
                    ):
                        await asyncio.sleep(0.01)
                    if server.started and not shutdown.is_set() and not stop_requested.is_set():
                        on_listening(bound_port)
                done, _ = await asyncio.wait(
                    (serving, monitor, stopping), return_when=asyncio.FIRST_COMPLETED
                )
                if monitor in done:
                    await monitor
                if serving in done:
                    await serving
            finally:
                server.should_exit = True
                backend.stop_accepting()
                monitor.cancel()
                forwarding.cancel()
                stopping.cancel()
                await asyncio.gather(monitor, forwarding, stopping, return_exceptions=True)
                await serving
        return terminal_ended


async def run_external(
    options: InteractiveOptions,
    configuration: Configuration,
    *,
    tool_port: int,
    stop_requested: asyncio.Event,
    materials: EntryMaterials | None = None,
) -> None:
    if not 0 <= tool_port <= 65535:
        raise ConfigurationError("The tool port must be between 0 and 65535.")
    mod_port = validate_mod_url(options.mod_url)
    diagnostics = Diagnostics(
        None,
        directory=options.output_directory.resolve(),
        control_endpoint=options.mod_url.rstrip("/") + "/control",
    )
    diagnostics.configured(configuration, mod_port)
    try:
        await serve_external(
            ModClient(options.mod_url),
            tool_port=tool_port,
            diagnostics=diagnostics,
            stop_requested=stop_requested,
            materials=materials,
            auto_pause=True,
            display_reasons=True,
            pile_showcase=True,
        )
        diagnostics.lifecycle(Lifecycle.STOPPED)
    finally:
        diagnostics.close()


class LocalServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self) -> Generator[None]:
        # The CLI owns signals so every driver uses the same stop boundary.
        yield
