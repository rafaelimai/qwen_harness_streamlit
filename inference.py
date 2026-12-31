"""Contrato estreito entre o runtime do agente e backends de inferência."""
from dataclasses import dataclass
from typing import Any, Callable, Protocol, Sequence

from langchain_openai import ChatOpenAI
from cockpit_client import CockpitClient


@dataclass(frozen=True)
class InferenceRequest:
    """Configuração efetiva necessária para construir um cliente de chat."""

    base_url: str
    model_id: str
    temperature: float
    max_tokens: int
    timeout_seconds: float = 1800
    max_retries: int = 0

    def __post_init__(self):
        if not self.base_url.strip():
            raise ValueError('base_url de inferência não pode ser vazia.')
        if not self.model_id.strip():
            raise ValueError('model_id de inferência não pode ser vazio.')
        if self.max_tokens <= 0:
            raise ValueError('max_tokens deve ser positivo.')
        if self.timeout_seconds <= 0:
            raise ValueError('timeout_seconds deve ser positivo.')
        if self.max_retries < 0:
            raise ValueError('max_retries não pode ser negativo.')


class InferenceConfigurationError(RuntimeError):
    """O cliente não pôde ser construído com a configuração solicitada."""


class InferenceGatewayProtocol(Protocol):
    """Porta usada pelo agente; implementações futuras podem gerenciar runtimes."""

    def create_chat_model(self, request: InferenceRequest, *,
                          callbacks: Sequence[Any] = ()) -> Any:
        """Cria um cliente fixado à configuração efetiva da requisição."""


class OpenAICompatibleInferenceGateway:
    """Adapter do endpoint OpenAI compatível já usado pela harness."""

    def __init__(self, model_factory: Callable[..., Any] = ChatOpenAI):
        self.model_factory = model_factory

    def create_chat_model(self, request: InferenceRequest, *,
                          callbacks: Sequence[Any] = ()) -> Any:
        try:
            return self.model_factory(
                base_url=request.base_url,
                api_key='local',
                model=request.model_id,
                temperature=request.temperature,
                max_tokens=request.max_tokens,
                timeout=request.timeout_seconds,
                max_retries=request.max_retries,
                callbacks=list(callbacks),
                stream_usage=True,
            )
        except Exception as exc:
            raise InferenceConfigurationError(
                f'Falha ao configurar backend de inferência para {request.model_id}.') from exc


class CockpitInferenceGateway(OpenAICompatibleInferenceGateway):
    """Gateway que fixa toda inferência no endpoint OpenAI-compatible do Cockpit."""

    def __init__(self, client: CockpitClient | None = None,
                 model_factory: Callable[..., Any] = ChatOpenAI):
        super().__init__(model_factory=model_factory)
        self.client = client or CockpitClient()

    def create_chat_model(self, request: InferenceRequest, *,
                          callbacks: Sequence[Any] = ()) -> Any:
        cockpit_base = self.client.base_url.rstrip('/') + '/v1'
        if request.base_url.rstrip('/') != cockpit_base:
            raise InferenceConfigurationError(
                'Inferência deve usar exclusivamente a URL /v1 do Master Cockpit.')
        try:
            return self.model_factory(
                base_url=cockpit_base,
                api_key=self.client.token or 'cockpit',
                model=request.model_id,
                temperature=request.temperature,
                max_tokens=request.max_tokens,
                timeout=request.timeout_seconds,
                max_retries=request.max_retries,
                callbacks=list(callbacks),
                stream_usage=True,
            )
        except Exception as exc:
            raise InferenceConfigurationError(
                f'Falha ao configurar Cockpit para {request.model_id}.') from exc
