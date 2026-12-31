"""Cliente HTTP restrito para o Master Cockpit.

Este módulo conhece somente a API do Cockpit; não expõe processos, portas de
providers ou caminhos de modelos para a aplicação.
"""
from dataclasses import dataclass
import os
from typing import Any
from urllib.parse import urljoin

import requests


class CockpitError(RuntimeError):
    """Erro estruturado ao comunicar com o Cockpit."""


@dataclass(frozen=True)
class CockpitHealth:
    status: str
    payload: dict[str, Any]


class CockpitClient:
    def __init__(self, base_url: str | None = None, *, token: str | None = None,
                 timeout_seconds: float = 3.0, session: Any = requests):
        self.base_url = (base_url or os.environ.get('COCKPIT_BASE_URL',
                                                     'http://127.0.0.1:8765')).rstrip('/')
        self.token = token if token is not None else os.environ.get('COCKPIT_API_TOKEN', '')
        self.timeout_seconds = timeout_seconds
        self.session = session
        if not self.base_url.startswith(('http://', 'https://')):
            raise ValueError('COCKPIT_BASE_URL deve usar http ou https.')
        if timeout_seconds <= 0:
            raise ValueError('timeout_seconds deve ser positivo.')

    def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        headers = dict(kwargs.pop('headers', {}))
        if self.token:
            headers['Authorization'] = f'Bearer {self.token}'
        headers.setdefault('Accept', 'application/json')
        try:
            response = self.session.request(method, urljoin(self.base_url + '/', path.lstrip('/')),
                                            headers=headers, timeout=self.timeout_seconds, **kwargs)
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError, TypeError, AttributeError) as exc:
            raise CockpitError(f'Cockpit indisponível ou resposta inválida: {exc}') from exc
        if not isinstance(payload, dict):
            raise CockpitError('Cockpit retornou JSON que não é um objeto.')
        return payload

    def health(self) -> CockpitHealth:
        payload = self._request('GET', '/health')
        return CockpitHealth(str(payload.get('status', 'unknown')), payload)

    def list_models(self) -> tuple[str, ...]:
        payload = self._request('GET', '/v1/models')
        entries = payload.get('data')
        if not isinstance(entries, list):
            raise CockpitError('Resposta de /v1/models sem data[].')
        ids = []
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get('id'), str) or not entry['id'].strip():
                raise CockpitError('Resposta de /v1/models contém item sem id.')
            ids.append(entry['id'])
        return tuple(dict.fromkeys(ids))
