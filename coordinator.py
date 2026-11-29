"""Consome continuações de jobs fora do processo Streamlit."""
import argparse
import json
import os
from pathlib import Path
import time

from langchain_core.messages import SystemMessage, messages_from_dict

from agente import build_agent, complete_pending_calls
from jobs import JobStore
from storage import save_messages, session_settings


def load_messages(root: Path):
    """Carrega o histórico persistido de uma conversa."""
    path = root / 'conversation.json'
    if not path.exists():
        return []
    return messages_from_dict(json.loads(path.read_text(encoding='utf-8')))


def process_continuation(store: JobStore, request: dict, graph_factory=build_agent):
    """Retoma uma conversa a partir de um evento estrutural de resultado disponível."""
    root = store.base / request['session_id']
    job = store.get(root, request['job_id'])
    settings = session_settings(root, {
        'base_url': os.environ.get('LLAMA_BASE_URL', 'http://127.0.0.1:8080/v1'),
        'model': os.environ.get('LLAMA_MODEL', 'qwen'),
        'temperature': 0.2,
        'max_tokens': 4096,
    })
    messages = load_messages(root)
    messages.extend(complete_pending_calls(messages))
    messages.append(SystemMessage(content=(
        'JOB_RESULT_AVAILABLE (evento estrutural, não é mensagem do usuário): '
        f'job_id={job["job_id"]}; status={job["status"]}; '
        f'result_version_id={request["result_version_id"]}. '
        'Consulte get_job_status, analise logs, validação e artefatos, e informe o resultado. '
        'Não repita a execução nem crie outra tarefa sem necessidade explícita.')))
    save_messages(root, messages)
    graph = graph_factory(root, settings['base_url'], settings['model'],
                          float(settings['temperature']), int(settings['max_tokens']))
    for update in graph.stream({'messages': messages}, config={'recursion_limit': 24},
                               stream_mode='updates'):
        for delta in update.values():
            new_messages = delta.get('messages', [])
            if new_messages:
                messages.extend(new_messages)
                save_messages(root, messages)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    store = JobStore()
    print('Turn Coordinator ativo.', flush=True)
    while True:
        store.reconcile_continuations()
        request = store.claim_continuation()
        if request:
            print(f"Retomando {request['job_id']} em {request['session_id']}", flush=True)
            try:
                process_continuation(store, request)
            except Exception as exc:
                store.finish_continuation(request['id'], request['active_token'],
                                          error=str(exc)[:2000])
                print(f"Continuação {request['id']} falhou: {exc}", flush=True)
            else:
                store.finish_continuation(request['id'], request['active_token'])
        if args.once:
            return
        if not request:
            time.sleep(1)


if __name__ == '__main__':
    main()
