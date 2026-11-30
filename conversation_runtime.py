"""Adapta mensagens LangChain ao armazenamento transacional de conversas."""
import json
from pathlib import Path
from uuid import uuid4

from langchain_core.messages import BaseMessage, messages_from_dict, messages_to_dict

from conversation_store import ConversationStore


def serialize_message(message: BaseMessage) -> dict:
    return messages_to_dict([message])[0]


def ensure_runtime_conversation(root: Path, model_id: str) -> ConversationStore:
    """Registra a conversa e importa o JSON legado, se ainda necessário."""
    store = ConversationStore(root.parent)
    store.ensure_conversation(root.name, model_id)
    history = root / 'conversation.json'
    if history.exists():
        serialized = json.loads(history.read_text(encoding='utf-8'))
        if not isinstance(serialized, list):
            raise ValueError('conversation.json legado inválido.')
        try:
            store.import_legacy_messages(root.name, serialized)
        except RuntimeError:
            # O corte já ocorreu e o arquivo é apenas um legado de leitura.
            pass
    return store


def load_messages(store: ConversationStore, session_id: str) -> list[BaseMessage]:
    serialized = []
    for row in store.messages(session_id):
        payload = row['payload']
        if isinstance(payload, dict) and payload.get('type') and 'data' in payload:
            serialized.append(payload)
    return messages_from_dict(serialized)


def load_turn_messages(store: ConversationStore, turn_id: str) -> list[BaseMessage]:
    serialized = []
    for row in store.execution_messages(turn_id):
        payload = row['payload']
        if isinstance(payload, dict) and payload.get('type') and 'data' in payload:
            serialized.append(payload)
    return messages_from_dict(serialized)


def submit_human_message(store: ConversationStore, session_id: str, message: BaseMessage,
                         *, config_snapshot: dict, client_message_id: str | None = None) -> dict:
    return store.submit_user_message(
        session_id, client_message_id or 'client_' + uuid4().hex,
        serialize_message(message), config_snapshot=config_snapshot)


def submit_job_result(store: ConversationStore, session_id: str, event_key: str,
                      message: BaseMessage, *, config_snapshot: dict) -> dict:
    return store.submit_structural_event(
        session_id, event_key, serialize_message(message), config_snapshot=config_snapshot)


def commit_messages(store: ConversationStore, turn_id: str, token: str,
                    messages: list[BaseMessage]) -> bool:
    return store.commit_turn(turn_id, token, [
        {'role': message.type, 'payload': serialize_message(message)} for message in messages
    ])
