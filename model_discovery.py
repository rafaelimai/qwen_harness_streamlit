"""Descoberta somente-leitura de modelos expostos por APIs OpenAI-compatible."""
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

import requests
import os


@dataclass(frozen=True)
class ModelDiscovery:
    """Resultado normalizado de uma consulta ao endpoint ``/models``."""

    base_url: str
    status: str
    model_ids: tuple[str, ...] = ()
    error: str | None = None
    http_status: int | None = None

    def contains(self, model_id: str) -> bool:
        return model_id in self.model_ids


def discover_models(base_url: str, *, timeout_seconds: float = 3.0,
                    session: Any = requests, headers: dict[str, str] | None = None) -> ModelDiscovery:
    """Consulta ``GET {base_url}/models`` sem iniciar ou alterar o provider.

    ``status`` pode ser ``available`` (resposta válida), ``unavailable``
    (falha de rede/HTTP) ou ``invalid`` (resposta incompatível).
    """
    if not isinstance(base_url, str) or not base_url.strip():
        raise ValueError('base_url não pode ser vazio.')
    if timeout_seconds <= 0:
        raise ValueError('timeout_seconds deve ser positivo.')
    endpoint = urljoin(base_url.rstrip('/') + '/', 'models')
    try:
        request_headers = dict(headers or {})
        token = os.environ.get('COCKPIT_API_TOKEN')
        if token and base_url.rstrip('/').endswith(':8765/v1'):
            request_headers.setdefault('Authorization', f'Bearer {token}')
        response = session.get(endpoint, timeout=timeout_seconds,
                               **({'headers': request_headers} if request_headers else {}))
        http_status = getattr(response, 'status_code', None)
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError, TypeError, AttributeError) as exc:
        return ModelDiscovery(base_url, 'unavailable', error=str(exc),
                              http_status=locals().get('http_status'))

    entries = payload.get('data') if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return ModelDiscovery(base_url, 'invalid', error='Resposta sem campo data[].',
                              http_status=http_status)
    model_ids = []
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get('id'), str) and entry['id'].strip():
            model_ids.append(entry['id'])
    if len(model_ids) != len(entries):
        return ModelDiscovery(base_url, 'invalid', error='Resposta contém modelo sem id.',
                              http_status=http_status)
    return ModelDiscovery(base_url, 'available', tuple(dict.fromkeys(model_ids)),
                          http_status=http_status)
