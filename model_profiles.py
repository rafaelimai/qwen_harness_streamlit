"""Catálogo versionado e snapshots imutáveis de configuração de inferência."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from typing import Any


SENSITIVE_KEYS = {'api_key', 'authorization', 'credential', 'credentials', 'password',
                  'secret', 'token'}


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _digest(value: Any) -> str:
    return 'sha256:' + sha256(_canonical(value).encode('utf-8')).hexdigest()


def _reject_sensitive(value: Any, path: str = 'profile') -> None:
    if isinstance(value, dict):
        for key, nested in value.items():
            if str(key).casefold() in SENSITIVE_KEYS:
                raise ValueError(f'Campo sensível não permitido em {path}: {key}.')
            _reject_sensitive(nested, f'{path}.{key}')
    elif isinstance(value, list):
        for index, nested in enumerate(value):
            _reject_sensitive(nested, f'{path}[{index}]')


class ModelProfileRegistry:
    """Lê perfis declarativos; JSON é usado como subconjunto válido de YAML."""

    def __init__(self, path: Path):
        self.path = Path(path).resolve()
        try:
            document = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise ValueError(f'Catálogo de modelos inválido: {self.path}.') from exc
        if document.get('schema_version') != 1:
            raise ValueError('schema_version do catálogo deve ser 1.')
        profiles = document.get('profiles')
        if not isinstance(profiles, list) or not profiles:
            raise ValueError('O catálogo precisa conter ao menos um perfil.')
        self._profiles = {}
        for raw in profiles:
            profile = self._validate_profile(raw)
            if profile['id'] in self._profiles:
                raise ValueError(f'Perfil duplicado: {profile["id"]}.')
            self._profiles[profile['id']] = profile
        self.default_profile_id = document.get('default_profile_id')
        if self.default_profile_id not in self._profiles:
            raise ValueError('default_profile_id não existe no catálogo.')

    @staticmethod
    def _validate_profile(raw: dict) -> dict:
        if not isinstance(raw, dict):
            raise ValueError('Cada perfil deve ser um objeto.')
        _reject_sensitive(raw)
        required = ('id', 'revision', 'provider', 'model_id', 'base_url',
                    'runtime', 'generation')
        missing = [key for key in required if key not in raw]
        if missing:
            raise ValueError('Perfil sem campos obrigatórios: ' + ', '.join(missing))
        profile = deepcopy(raw)
        if not isinstance(profile['id'], str) or not profile['id'].strip():
            raise ValueError('ID de perfil inválido.')
        if not isinstance(profile['revision'], int) or profile['revision'] < 1:
            raise ValueError('A revisão do perfil deve ser um inteiro positivo.')
        if not all(isinstance(profile[key], str) and profile[key].strip()
                   for key in ('provider', 'model_id', 'base_url')):
            raise ValueError('provider, model_id e base_url são obrigatórios.')
        if not isinstance(profile['runtime'], dict) or not isinstance(profile['generation'], dict):
            raise ValueError('runtime e generation devem ser objetos.')
        runtime_context = profile['runtime'].get('context_window',
                                                 profile['runtime'].get('context_size'))
        if not isinstance(runtime_context, int) or isinstance(runtime_context, bool) or runtime_context <= 0:
            raise ValueError('runtime.context_window deve ser um inteiro positivo.')
        profile['runtime']['context_window'] = runtime_context
        profile['runtime'].setdefault('context_size', runtime_context)
        alias = profile.get('alias', profile['model_id'])
        if not isinstance(alias, str) or not alias.strip():
            raise ValueError('alias deve ser uma string não vazia.')
        profile['alias'] = alias
        capabilities = profile.get('capabilities', {})
        if not isinstance(capabilities, dict):
            raise ValueError('capabilities deve ser um objeto.')
        for key in ('tools', 'vision', 'reasoning'):
            if key in capabilities and not isinstance(capabilities[key], bool):
                raise ValueError(f'capabilities.{key} deve ser booleano.')
        profile['capabilities'] = {
            key: bool(capabilities.get(key, False))
            for key in ('tools', 'vision', 'reasoning')
        }
        temperature = profile['generation'].get('temperature')
        max_tokens = profile['generation'].get('max_tokens')
        if not isinstance(temperature, (int, float)) or isinstance(temperature, bool):
            raise ValueError('generation.temperature deve ser numérico.')
        if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or max_tokens <= 0:
            raise ValueError('generation.max_tokens deve ser um inteiro positivo.')
        return profile

    def ids(self) -> list[str]:
        return list(self._profiles)

    def get(self, profile_id: str) -> dict:
        try:
            return deepcopy(self._profiles[profile_id])
        except KeyError as exc:
            raise KeyError(f'Perfil de modelo desconhecido: {profile_id}.') from exc

    def label(self, profile_id: str) -> str:
        profile = self.get(profile_id)
        return profile.get('label') or profile['id']

    def snapshot(self, profile_id: str, *, effective: dict | None = None) -> dict:
        """Congela perfil e overrides efetivos sem alterar o catálogo em memória."""
        profile = self.get(profile_id)
        overrides = deepcopy(effective or {})
        _reject_sensitive(overrides, 'effective')
        generation = {**profile['generation'], **overrides.pop('generation', {})}
        runtime = {**profile['runtime'], **overrides.pop('runtime', {})}
        allowed = {'base_url', 'model_id'}
        unknown = sorted(set(overrides) - allowed)
        if unknown:
            raise ValueError('Overrides efetivos desconhecidos: ' + ', '.join(unknown))
        snapshot = {
            'schema_version': 1,
            'profile_id': profile['id'],
            'profile_revision': profile['revision'],
            'provider': profile['provider'],
            'alias': profile['alias'],
            'capabilities': deepcopy(profile['capabilities']),
            'profile_digest': _digest(profile),
            'artifact': deepcopy(profile.get('artifact', {})),
            'runtime': runtime,
            'generation': generation,
            'base_url': overrides.get('base_url', profile['base_url']),
            'model_id': overrides.get('model_id', profile['model_id']),
            # Campos planos mantêm leitores legados funcionando durante a migração.
            'temperature': generation['temperature'],
            'max_tokens': generation['max_tokens'],
        }
        snapshot['context_window'] = runtime.get('context_window', runtime.get('context_size'))
        snapshot['snapshot_digest'] = _digest(snapshot)
        return snapshot

    def snapshot_for_settings(self, settings: dict, *, runtime: dict | None = None) -> dict:
        """Converte configurações persistidas atuais em snapshot versionado."""
        profile_id = settings.get('profile_id') or self.default_profile_id
        profile = self.get(profile_id)
        return self.snapshot(profile_id, effective={
            'base_url': settings.get('base_url', profile['base_url']),
            'model_id': settings.get('model', settings.get('model_id', profile['model_id'])),
            'generation': {
                'temperature': float(settings.get(
                    'temperature', profile['generation']['temperature'])),
                'max_tokens': int(settings.get(
                    'max_tokens', profile['generation']['max_tokens'])),
            },
            'runtime': dict(runtime or {}),
        })
