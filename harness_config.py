"""Configuração central e não persistida de acesso ao provider."""
import os


def cockpit_enabled() -> bool:
    return os.environ.get('HARNESS_INFERENCE_MODE', 'cockpit').casefold() == 'cockpit'


def cockpit_base_url() -> str:
    return os.environ.get('COCKPIT_BASE_URL', 'http://127.0.0.1:8765').rstrip('/') + '/v1'


def inference_base_url(legacy: str | None = None) -> str:
    """Retorna a URL efetiva; legacy só é aceito no modo explicitamente local."""
    if cockpit_enabled():
        return cockpit_base_url()
    return (legacy or os.environ.get('LLAMA_BASE_URL', 'http://127.0.0.1:8080/v1')).rstrip('/')


def migrate_legacy_settings(settings: dict, *, default_model: str) -> dict:
    """Converte apenas configuração antiga; não altera mensagens nem histórico."""
    if not cockpit_enabled():
        return settings
    migrated = dict(settings)
    old_url = str(migrated.get('base_url', '')).rstrip('/')
    if old_url.endswith(':8080/v1') or old_url.endswith('/v1') and ':8765' not in old_url:
        migrated['base_url'] = cockpit_base_url()
    if migrated.get('model') in (None, '', 'qwen'):
        migrated['model'] = default_model
    return migrated
