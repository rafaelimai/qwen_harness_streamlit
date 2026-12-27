import json

import pytest
from langchain_core.messages import HumanMessage

from conversation_runtime import ensure_runtime_conversation, submit_human_message
from model_profiles import ModelProfileRegistry
from storage import create_session


def _catalog(path, profiles, default='alpha'):
    path.write_text(json.dumps({
        'schema_version': 1,
        'default_profile_id': default,
        'profiles': profiles,
    }), encoding='utf-8')
    return path


def _profile(identifier, revision=1, model='qwen', temperature=0.2):
    return {
        'id': identifier,
        'revision': revision,
        'label': identifier.title(),
        'provider': 'llama_cpp',
        'model_id': model,
        'base_url': 'http://127.0.0.1:8080/v1',
        'artifact': {'name': model, 'sha256': None},
        'runtime': {'context_size': 32768, 'threads': 8, 'gpu_layers': 0},
        'capabilities': {'tools': True, 'vision': False, 'reasoning': False},
        'generation': {'temperature': temperature, 'max_tokens': 1024},
    }


def test_registry_freezes_distinct_versioned_snapshots(tmp_path):
    path = _catalog(tmp_path / 'profiles.yaml', [
        _profile('alpha', model='qwen-a'),
        _profile('beta', revision=3, model='qwen-b', temperature=0.4),
    ])
    registry = ModelProfileRegistry(path)
    alpha = registry.snapshot('alpha')
    beta = registry.snapshot('beta')
    assert alpha['profile_id'] == 'alpha'
    assert beta['profile_revision'] == 3
    assert alpha['model_id'] == 'qwen-a'
    assert beta['model_id'] == 'qwen-b'
    assert alpha['snapshot_digest'] != beta['snapshot_digest']
    assert alpha['profile_digest'] != beta['profile_digest']
    assert alpha['context_window'] == 32768
    assert alpha['capabilities']['tools'] is True


def test_registry_migrates_legacy_context_size_and_defaults_capabilities(tmp_path):
    profile = _profile('alpha')
    profile.pop('capabilities')
    registry = ModelProfileRegistry(_catalog(tmp_path / 'profiles.yaml', [profile]))
    snapshot = registry.snapshot('alpha')
    assert snapshot['context_window'] == 32768
    assert snapshot['capabilities'] == {'tools': False, 'vision': False, 'reasoning': False}


def test_profile_edit_does_not_change_frozen_turn(tmp_path):
    catalog = tmp_path / 'profiles.yaml'
    _catalog(catalog, [_profile('alpha', model='qwen-v1')])
    snapshot = ModelProfileRegistry(catalog).snapshot('alpha')
    root = create_session(tmp_path / 'data')
    conversations = ensure_runtime_conversation(root, snapshot['model_id'])
    submitted = submit_human_message(
        conversations, root.name, HumanMessage(content='Olá'),
        config_snapshot=snapshot, client_message_id='stable-message')

    _catalog(catalog, [_profile('alpha', revision=2, model='qwen-v2')])
    changed = ModelProfileRegistry(catalog).snapshot('alpha')
    turn = conversations.claim_turn(turn_id=submitted['turn_id'])
    assert turn['config_snapshot']['model_id'] == 'qwen-v1'
    assert turn['config_snapshot']['profile_revision'] == 1
    assert turn['config_snapshot']['snapshot_digest'] == snapshot['snapshot_digest']
    assert changed['snapshot_digest'] != snapshot['snapshot_digest']


def test_registry_rejects_credentials_and_unknown_profile(tmp_path):
    unsafe = _profile('alpha')
    unsafe['api_key'] = 'não pode persistir'
    with pytest.raises(ValueError, match='sensível'):
        ModelProfileRegistry(_catalog(tmp_path / 'unsafe.yaml', [unsafe]))

    registry = ModelProfileRegistry(
        _catalog(tmp_path / 'safe.yaml', [_profile('alpha')]))
    with pytest.raises(KeyError, match='desconhecido'):
        registry.snapshot('missing')


def test_effective_generation_changes_snapshot_not_profile_digest(tmp_path):
    registry = ModelProfileRegistry(
        _catalog(tmp_path / 'profiles.yaml', [_profile('alpha')]))
    original = registry.snapshot('alpha')
    overridden = registry.snapshot_for_settings({
        'profile_id': 'alpha', 'temperature': 0.7, 'max_tokens': 2048,
    })
    assert overridden['profile_digest'] == original['profile_digest']
    assert overridden['snapshot_digest'] != original['snapshot_digest']
    assert overridden['generation'] == {'temperature': 0.7, 'max_tokens': 2048}


def test_two_conversations_freeze_different_profiles(tmp_path):
    registry = ModelProfileRegistry(_catalog(tmp_path / 'profiles.yaml', [
        _profile('alpha', model='qwen-a'),
        _profile('beta', model='qwen-b'),
    ]))
    data = tmp_path / 'data'
    first, second = create_session(data), create_session(data)
    snapshots = [registry.snapshot('alpha'), registry.snapshot('beta')]
    turns = []
    for index, (root, snapshot) in enumerate(zip((first, second), snapshots)):
        conversations = ensure_runtime_conversation(root, snapshot['model_id'])
        submitted = submit_human_message(
            conversations, root.name, HumanMessage(content=f'Mensagem {index}'),
            config_snapshot=snapshot, client_message_id=f'message-{index}')
        turns.append(conversations.claim_turn(turn_id=submitted['turn_id']))
    assert [turn['model_id'] for turn in turns] == ['qwen-a', 'qwen-b']
    assert [turn['config_snapshot']['profile_id'] for turn in turns] == ['alpha', 'beta']
