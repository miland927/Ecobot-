from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path
from typing import Any

from ..asr import ASRService, build_default_asr_service
from ..channels import ChannelManager, ChannelsConfig, MessageBus, load_channels_config
from ..gateway import (
    DeliveryStore,
    GatewayRuntime,
    GatewaySessionService,
    RouteSessionStore,
)
from ..models import LLMMessage, LLMResponse, LLMTool
from ..providers.base import LLMProvider
from ..runtime.bootstrap import RuntimeContext, RuntimeOptions, build_runtime_context
from ..runtime.session_service import SessionLifecycleService
from ..tts import TTSService, build_default_tts_service
from .services.chat import ChatService
from .services.channels import ChannelService
from .services.roles import RoleService
from .services.web_console import WebConsoleService
from ..providers.openai_compatible import OpenAICompatibleProvider, OpenAICompatibleSettings


RuntimeContextBuilder = Callable[[RuntimeOptions], RuntimeContext]
TTSServiceBuilder = Callable[[Path], TTSService]
ASRServiceBuilder = Callable[[Path], ASRService]


class UnconfiguredLLMProvider(LLMProvider):
    def __init__(self, settings: OpenAICompatibleSettings) -> None:
        self.settings = settings

    async def generate(
        self,
        messages: Sequence[LLMMessage],
        *,
        tools: Sequence[LLMTool] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        del messages, tools, tool_choice, temperature, max_tokens
        raise RuntimeError("LLM API key is not configured")

    async def stream_generate(
        self,
        messages: Sequence[LLMMessage],
        *,
        tools: Sequence[LLMTool] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        await self.generate(
            messages,
            tools=tools,
            tool_choice=tool_choice,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        if False:
            yield ""


class AppRuntime:
    def __init__(
        self,
        *,
        runtime_options: RuntimeOptions,
        channel_config_path: str | Path,
        context_builder: RuntimeContextBuilder | None = None,
        tts_service_builder: TTSServiceBuilder | None = None,
        asr_service_builder: ASRServiceBuilder | None = None,
    ) -> None:
        self.runtime_options = runtime_options
        self.channel_config_path = _resolve_runtime_path(
            runtime_options.workspace,
            channel_config_path,
        )
        self._context_builder = context_builder or _default_context_builder
        self._tts_service_builder = tts_service_builder or _default_tts_service_builder
        self._asr_service_builder = asr_service_builder or _default_asr_service_builder

        self.context: RuntimeContext | None = None
        self.bus: MessageBus | None = None
        self.channels_config: ChannelsConfig | None = None
        self.channel_manager: ChannelManager | None = None
        self.delivery_store: DeliveryStore | None = None
        self.route_session_store: RouteSessionStore | None = None
        self.gateway: GatewayRuntime | None = None
        self.gateway_task: asyncio.Task[None] | None = None
        self.session_service: GatewaySessionService | None = None
        self.chat_service: ChatService | None = None
        self.role_service: RoleService | None = None
        self.channel_service: ChannelService | None = None
        self.web_console_service: WebConsoleService | None = None
        self.tts_service: TTSService | None = None
        self.asr_service: ASRService | None = None
        self._llm_settings_lock = asyncio.Lock()
        self._started = False

    @property
    def workspace(self) -> Path:
        if self.context is None:
            raise RuntimeError("App runtime has not been started")
        return self.context.workspace

    async def start(self) -> None:
        if self._started:
            return

        self.context = self._context_builder(self.runtime_options)
        initial_settings = self.llm_settings()
        if (
            isinstance(self.context.agent.provider, OpenAICompatibleProvider)
            and not _has_usable_api_key(initial_settings.api_key)
        ):
            self.apply_llm_settings(initial_settings)
        self.bus = MessageBus()
        self.channels_config = load_channels_config(self.channel_config_path)
        self.channel_manager = ChannelManager(
            self.channels_config,
            self.bus,
            attachment_store=self.context.attachment_store,
        )
        self.delivery_store = DeliveryStore(
            self.context.workspace / ".echobot" / "delivery.json",
        )
        self.route_session_store = RouteSessionStore(
            self.context.workspace / ".echobot" / "route_sessions.json",
        )
        core_session_service = SessionLifecycleService(
            self.context.session_store,
            self.context.agent_session_store,
            coordinator=self.context.coordinator,
        )
        self.session_service = GatewaySessionService(
            core_session_service,
            route_session_store=self.route_session_store,
            delivery_store=self.delivery_store,
        )
        self.gateway = GatewayRuntime(
            self.context,
            self.bus,
            session_service=self.session_service,
        )
        self.chat_service = ChatService(
            self.context.coordinator,
            self.session_service,
        )
        self.role_service = RoleService(
            self.context.role_registry,
            self.context.session_store,
        )
        self.channel_service = ChannelService(
            config_path=self.channel_config_path,
            get_status=self.channel_status,
            reload_channels=self.reload_channels,
        )
        self.asr_service = self._asr_service_builder(self.context.workspace)
        self.tts_service = self._tts_service_builder(self.context.workspace)
        self.web_console_service = WebConsoleService(
            self.context.workspace,
            self.tts_service,
            self.asr_service,
        )
        asr_initialized = await self.web_console_service.initialize_runtime_settings()
        if not asr_initialized:
            await self.asr_service.on_startup()

        await self.channel_manager.start_all()
        self.gateway_task = asyncio.create_task(
            self.gateway.run(),
            name="echobot_gateway_runtime",
        )
        self._started = True

    def llm_settings(self) -> OpenAICompatibleSettings:
        if self.context is None:
            raise RuntimeError("EchoBot runtime is not ready")
        settings = getattr(self.context.agent.provider, "settings", None)
        if isinstance(settings, OpenAICompatibleSettings):
            return settings
        return OpenAICompatibleSettings(
            api_key="",
            model="",
        )

    def apply_llm_settings(self, settings: OpenAICompatibleSettings) -> None:
        if self.context is None:
            raise RuntimeError("EchoBot runtime is not ready")

        attachment_store = self.context.attachment_store

        def provider() -> LLMProvider:
            if not _has_usable_api_key(settings.api_key):
                return UnconfiguredLLMProvider(settings)
            return OpenAICompatibleProvider(settings, attachment_store=attachment_store)

        self.context.agent.provider = provider()
        self.context.session_runner._agent.provider = provider()
        decider_agent = self.context.coordinator._decision_engine._decider_agent
        if decider_agent is not None:
            decider_agent.provider = provider()
        self.context.coordinator._roleplay_engine._role_agent.provider = provider()
        if self.context.heartbeat_service is not None:
            self.context.heartbeat_service.provider = provider()

    async def update_llm_settings(
        self,
        *,
        base_url: str,
        model: str,
        api_key_action: str,
        api_key: str | None,
    ) -> OpenAICompatibleSettings:
        if self.web_console_service is None:
            raise RuntimeError("EchoBot runtime is not ready")
        async with self._llm_settings_lock:
            current_settings = self.llm_settings()
            normalized_key = api_key.strip() if api_key is not None else None
            if api_key_action == "preserve":
                effective_api_key = current_settings.api_key
            elif api_key_action == "replace":
                if not normalized_key:
                    raise ValueError("API key is required when replacing the stored key")
                effective_api_key = normalized_key
            else:
                effective_api_key = "your-api-key"
            normalized_url, normalized_model = self.web_console_service.validate_llm_settings(
                base_url=base_url,
                model=model,
            )
            settings = OpenAICompatibleSettings(
                api_key=effective_api_key,
                model=normalized_model,
                base_url=normalized_url,
                timeout=current_settings.timeout,
                extra_headers=dict(current_settings.extra_headers),
                extra_body=dict(current_settings.extra_body),
            )
            await self.web_console_service.save_llm_settings(
                base_url=normalized_url,
                model=normalized_model,
                api_key_action=api_key_action,
                api_key=normalized_key,
            )
            self.apply_llm_settings(settings)
            return settings

    async def test_llm_connection(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str,
    ) -> None:
        if self.context is None:
            raise RuntimeError("EchoBot runtime is not ready")
        current_settings = self.llm_settings()
        provider = OpenAICompatibleProvider(
            OpenAICompatibleSettings(
                api_key=api_key,
                model=model,
                base_url=base_url,
                timeout=min(current_settings.timeout, 30),
                extra_headers=dict(current_settings.extra_headers),
                extra_body=dict(current_settings.extra_body),
            ),
            attachment_store=self.context.attachment_store,
        )
        try:
            await provider.generate(
                [LLMMessage(role="user", content="Reply with OK only.")],
                temperature=0,
                max_tokens=8,
            )
        finally:
            close = getattr(provider, "close", None)
            if close is not None:
                await close()

    async def stop(self) -> None:
        if not self._started:
            return

        if self.gateway_task is not None:
            self.gateway_task.cancel()
            await asyncio.gather(self.gateway_task, return_exceptions=True)
            self.gateway_task = None

        if self.channel_manager is not None:
            await self.channel_manager.stop_all()

        if self.context is not None:
            await self.context.coordinator.close()
        if self.tts_service is not None:
            await self.tts_service.close()
        if self.asr_service is not None:
            await self.asr_service.close()

        self._started = False

    async def reload_channels(
        self,
        config: ChannelsConfig | None = None,
    ) -> None:
        if self.bus is None:
            raise RuntimeError("App runtime has not been started")

        next_config = config or load_channels_config(self.channel_config_path)
        next_manager = ChannelManager(
            next_config,
            self.bus,
            attachment_store=self.context.attachment_store,
        )
        await next_manager.start_all()

        previous_manager = self.channel_manager
        self.channel_manager = next_manager
        self.channels_config = next_config

        if previous_manager is not None:
            await previous_manager.stop_all()

    def channel_status(self) -> dict[str, dict[str, bool]]:
        if self.channel_manager is None:
            return {}
        return self.channel_manager.get_status()

    async def health_snapshot(self) -> dict[str, object]:
        if self.context is None or self.bus is None or self.session_service is None:
            raise RuntimeError("App runtime has not been started")

        current_session = await self.session_service.load_current_session()
        current_role = await self.context.coordinator.current_role_name(
            current_session.name,
        )
        job_counts = await self.context.coordinator.job_counts()
        return {
            "status": "ok",
            "workspace": str(self.context.workspace),
            "current_session": current_session.name,
            "current_role": current_role,
            "channels": self.channel_status(),
            "bus": {
                "inbound_size": self.bus.inbound_size,
                "outbound_size": self.bus.outbound_size,
            },
            "jobs": job_counts,
        }


def _has_usable_api_key(api_key: str) -> bool:
    normalized = api_key.strip()
    return bool(normalized and normalized != "your-api-key")


def _default_context_builder(options: RuntimeOptions) -> RuntimeContext:
    return build_runtime_context(options, load_session_state=False)


def _default_tts_service_builder(workspace: Path) -> TTSService:
    return build_default_tts_service(workspace)


def _default_asr_service_builder(workspace: Path) -> ASRService:
    return build_default_asr_service(workspace)


def _resolve_runtime_path(
    workspace: Path | None,
    path: str | Path,
) -> Path:
    resolved_path = Path(path).expanduser()
    if resolved_path.is_absolute() or workspace is None:
        return resolved_path
    return workspace / resolved_path
