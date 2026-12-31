"""Executa turnos persistidos e continuações fora do processo Streamlit."""
import argparse
import os
from pathlib import Path
import threading
import time

from langchain_core.messages import SystemMessage

from agente import build_agent
from conversation_runtime import (commit_messages, ensure_runtime_conversation,
                                  load_turn_messages, submit_job_result)
from conversation_store import ConversationStore
from jobs import JobStore
from model_profiles import ModelProfileRegistry
from model_discovery import discover_models
from storage import session_settings
from harness_config import inference_base_url, migrate_legacy_settings


DEFAULTS = {
    'base_url': inference_base_url(),
    'model': os.environ.get('LLAMA_MODEL', 'qwen'),
    'temperature': 0.2,
    'max_tokens': 4096,
}
PROFILE_CATALOG = Path(os.environ.get(
    'HARNESS_MODEL_PROFILES', Path(__file__).parent / 'model_profiles.yaml'))
MODEL_PROFILES = ModelProfileRegistry(PROFILE_CATALOG)
DEFAULTS['profile_id'] = MODEL_PROFILES.default_profile_id
RETRY_SAFE_TOOLS = {'list_files', 'read_file', 'search_files', 'get_job_status'}


class NonRetryableTurnError(RuntimeError):
    """A tentativa observou efeito de ferramenta que não pode ser repetido."""


class ModelUnavailableError(RuntimeError):
    """O endpoint não está servindo o modelo solicitado pelo turno."""


def _settings(root: Path, snapshot: dict | None = None) -> dict:
    """O snapshot do turno prevalece sobre mudanças posteriores da sessão."""
    saved = session_settings(root, DEFAULTS)
    saved = migrate_legacy_settings(saved, default_model=MODEL_PROFILES.get(
        MODEL_PROFILES.default_profile_id)['model_id'])
    snapshot = snapshot or {}
    generation = snapshot.get('generation') or {}
    settings = {
        'base_url': inference_base_url(snapshot.get('base_url', saved['base_url'])),
        'model': snapshot.get('model_id', snapshot.get('model', saved['model'])),
        'temperature': float(generation.get(
            'temperature', snapshot.get('temperature', saved['temperature']))),
        'max_tokens': int(generation.get(
            'max_tokens', snapshot.get('max_tokens', saved['max_tokens']))),
    }
    if settings['model'] == 'qwen':
        settings['model'] = MODEL_PROFILES.get(MODEL_PROFILES.default_profile_id)['model_id']
    return settings


def _model_snapshot(settings: dict) -> dict:
    profile = MODEL_PROFILES.get(
        settings.get('profile_id') or MODEL_PROFILES.default_profile_id)
    runtime = {
        'context_size': int(os.environ.get(
            'CONTEXT', profile['runtime'].get('context_size', 0))),
        'threads': int(os.environ.get(
            'THREADS', profile['runtime'].get('threads', 0))),
        'gpu_layers': os.environ.get(
            'GPU_LAYERS', profile['runtime'].get('gpu_layers')),
    }
    return MODEL_PROFILES.snapshot_for_settings(settings, runtime=runtime)


def process_turn(conversations, root: Path, turn: dict, graph_factory=build_agent,
                 *, renew_interval: float = 30, model_probe=None):
    """Gera mensagens candidatas e as publica em um único commit cercado."""
    settings = _settings(root, turn.get('config_snapshot'))
    if model_probe is not None:
        discovery = model_probe(settings['base_url'], timeout_seconds=3)
        if discovery.status != 'available':
            raise ModelUnavailableError(
                f'Endpoint de inferência indisponível ou inválido: {discovery.error or discovery.status}.')
        if not discovery.contains(settings['model']):
            raise ModelUnavailableError(
                f'Modelo solicitado não está servido: {settings["model"]}. '
                f'Disponíveis: {", ".join(discovery.model_ids) or "nenhum"}.')
    messages = load_turn_messages(conversations, turn['turn_id'])
    graph = graph_factory(root, settings['base_url'], settings['model'],
                          settings['temperature'], settings['max_tokens'],
                          turn_id=turn['turn_id'],
                          task_id=turn['config_snapshot'].get('job_id'),
                          purpose=('job_result_analysis'
                                   if turn.get('turn_kind') == 'job_result'
                                   else 'agent_response'))
    candidates = []
    stopped = threading.Event()
    authority_lost = threading.Event()

    def renew():
        while not stopped.wait(renew_interval):
            if not conversations.renew_turn(turn['turn_id'], turn['fencing_token']):
                authority_lost.set()
                return

    heartbeat = threading.Thread(target=renew, daemon=True)
    heartbeat.start()
    try:
        for update in graph.stream({'messages': messages}, config={'recursion_limit': 24},
                                   stream_mode='updates'):
            if authority_lost.is_set():
                raise RuntimeError('Autoridade do turno perdida durante a execução.')
            for delta in update.values():
                candidates.extend(delta.get('messages', []))
    except Exception as exc:
        unsafe = sorted({message.name for message in candidates
                         if getattr(message, 'type', None) == 'tool'
                         and getattr(message, 'name', None) not in RETRY_SAFE_TOOLS})
        if unsafe:
            raise NonRetryableTurnError(
                'Falha após ferramenta sem retry automático: ' + ', '.join(unsafe)) from exc
        raise
    finally:
        stopped.set()
        heartbeat.join(timeout=1)
    if authority_lost.is_set():
        raise RuntimeError('Autoridade do turno perdida antes do commit.')
    if not commit_messages(conversations, turn['turn_id'], turn['fencing_token'], candidates):
        raise RuntimeError('Commit rejeitado: tentativa obsoleta.')
    return candidates


def process_continuation(store: JobStore, request: dict, graph_factory=build_agent,
                         *, model_probe=None):
    """Converte resultado de job em turno estrutural prioritário e cercado."""
    root = store.base / request['session_id']
    job = store.get(root, request['job_id'])
    settings = session_settings(root, DEFAULTS)
    conversations = ensure_runtime_conversation(root, settings['model'])
    attempt_number = int(request.get('attempt_number', 1))
    # Um novo fencing token da outbox torna tentativas estruturais anteriores
    # deste job obsoletas antes que a nova seja criada.
    conversations.supersede_job_result_attempts(
        root.name, job['job_id'], attempt_number)
    message = SystemMessage(content=(
        'JOB_RESULT_AVAILABLE (evento estrutural, não é mensagem do usuário): '
        f'job_id={job["job_id"]}; status={job["status"]}; '
        f'result_version_id={request["result_version_id"]}. '
        'Consulte get_job_status, analise logs, validação e artefatos, e informe o resultado. '
        'Não repita a execução nem crie outra tarefa sem necessidade explícita.'))
    snapshot = _model_snapshot(settings)
    snapshot.update({
        'job_id': job['job_id'], 'continuation_attempt': attempt_number,
    })
    submitted = submit_job_result(
        conversations, root.name,
        f"{request['id']}:attempt:{attempt_number}", message,
        config_snapshot=snapshot)
    turn = conversations.claim_turn(turn_id=submitted['turn_id'])
    if turn is None:
        return False
    try:
        process_turn(conversations, root, turn, graph_factory, model_probe=model_probe)
    except Exception as exc:
        conversations.fail_turn(
            turn['turn_id'], turn['fencing_token'], str(exc),
            retryable=False)  # a outbox da continuação controla suas tentativas
        raise
    return True


def process_next_user_turn(store: JobStore, graph_factory=build_agent, *, model_probe=None):
    """Processa mensagem comum somente quando não há resultado prioritário."""
    conversations = ConversationStore(store.base)
    turn = conversations.claim_turn(turn_kind='human')
    if turn is None:
        return False
    root = store.base / turn['session_id']
    try:
        process_turn(conversations, root, turn, graph_factory, model_probe=model_probe)
    except Exception as exc:
        conversations.fail_turn(
            turn['turn_id'], turn['fencing_token'], str(exc),
            retryable=not isinstance(exc, NonRetryableTurnError))
        raise
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    store = JobStore()
    print('Turn Coordinator ativo.', flush=True)
    while True:
        store.reconcile_continuations()
        request = store.claim_continuation()
        worked = False
        if request:
            print(f"Retomando {request['job_id']} em {request['session_id']}", flush=True)
            try:
                worked = process_continuation(store, request, model_probe=discover_models)
            except Exception as exc:
                store.finish_continuation(
                    request['id'], request['active_token'], error=str(exc)[:2000],
                    retryable=not isinstance(exc, NonRetryableTurnError))
                print(f"Continuação {request['id']} falhou: {exc}", flush=True)
            else:
                if worked:
                    store.finish_continuation(request['id'], request['active_token'])
                else:
                    store.release_continuation(request['id'], request['active_token'])
        else:
            try:
                worked = process_next_user_turn(store, model_probe=discover_models)
            except Exception as exc:
                print(f'Turno de conversa falhou: {exc}', flush=True)
        if args.once:
            return
        if not worked:
            time.sleep(1)


if __name__ == '__main__':
    main()
