"""Testes do contrato transacional de conversas e turnos."""
import threading

import pytest

from conversation_store import ConversationStore


def make_store(tmp_path):
    store = ConversationStore(tmp_path)
    store.ensure_conversation('conversation-a', 'qwen-a')
    return store


def test_submission_is_atomic_idempotent_and_freezes_model(tmp_path):
    store = make_store(tmp_path)
    first = store.submit_user_message('conversation-a', 'client-1', {'text': 'Olá'},
                                      config_snapshot={'temperature': 0.2})
    repeated = store.submit_user_message('conversation-a', 'client-1', {'text': 'Olá'},
                                         config_snapshot={'temperature': 0.9})
    assert repeated['turn_id'] == first['turn_id']
    assert first['model_id'] == 'qwen-a'
    assert first['config_snapshot'] == {'model_id': 'qwen-a', 'temperature': 0.2}
    with pytest.raises(ValueError, match='payload diferente'):
        store.submit_user_message('conversation-a', 'client-1', {'text': 'Outro'})


def test_messages_before_claim_are_grouped_into_one_pending_turn(tmp_path):
    store = make_store(tmp_path)
    first = store.submit_user_message('conversation-a', 'client-1', {'text': 'Primeira'})
    second = store.submit_user_message('conversation-a', 'client-2', {'text': 'Complemento'})
    assert second['turn_id'] == first['turn_id']
    assert [message['payload']['text'] for message in store.turn_messages(first['turn_id'])] == [
        'Primeira', 'Complemento'
    ]
    claimed = store.claim_turn()
    assert claimed['turn_id'] == first['turn_id']
    assert store.claim_turn() is None


def test_messages_during_running_turn_form_one_following_turn(tmp_path):
    store = make_store(tmp_path)
    current = store.submit_user_message('conversation-a', 'client-1', {'text': 'Atual'})
    claimed = store.claim_turn()
    next_first = store.submit_user_message('conversation-a', 'client-2', {'text': 'Depois 1'})
    next_second = store.submit_user_message('conversation-a', 'client-3', {'text': 'Depois 2'})
    assert next_first['turn_id'] == next_second['turn_id']
    assert next_first['turn_id'] != current['turn_id']
    assert store.commit_turn(claimed['turn_id'], claimed['fencing_token'], [
        {'role': 'assistant', 'payload': {'text': 'Concluído'}},
    ])
    following = store.claim_turn()
    assert following['turn_id'] == next_first['turn_id']


def test_model_selection_uses_cas_and_only_changes_future_turns(tmp_path):
    store = make_store(tmp_path)
    old = store.submit_user_message('conversation-a', 'client-1', {'text': 'Primeiro'})
    selected = store.select_model('conversation-a', 'qwen-b', expected_revision=1)
    assert selected['revision'] == 2
    with pytest.raises(RuntimeError, match='desatualizada'):
        store.select_model('conversation-a', 'qwen-c', expected_revision=1)
    claimed = store.claim_turn()
    assert claimed['turn_id'] == old['turn_id']
    new = store.submit_user_message('conversation-a', 'client-2', {'text': 'Segundo'})
    assert old['model_id'] == 'qwen-a'
    assert new['model_id'] == 'qwen-b'


def test_concurrent_submissions_receive_a_unique_durable_order(tmp_path):
    make_store(tmp_path)
    barrier = threading.Barrier(6)
    errors = []

    def submit(index):
        try:
            local = ConversationStore(tmp_path)
            barrier.wait()
            local.submit_user_message('conversation-a', f'client-{index}', {'index': index})
        except Exception as exc:  # pragma: no cover - diagnóstico em caso de corrida
            errors.append(exc)

    threads = [threading.Thread(target=submit, args=(index,)) for index in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    messages = ConversationStore(tmp_path).messages('conversation-a')
    assert [message['sequence'] for message in messages] == list(range(1, 7))
    assert {message['payload']['index'] for message in messages} == set(range(6))
    assert len({message['turn_id'] for message in messages}) == 1


def test_only_one_turn_per_conversation_runs_at_once(tmp_path):
    store = make_store(tmp_path)
    first = store.submit_user_message('conversation-a', 'client-1', {'text': 'A'})
    claimed = store.claim_turn(at='2026-11-28T10:00:00+00:00', lease_seconds=60)
    assert claimed['turn_id'] == first['turn_id']
    second = store.submit_user_message('conversation-a', 'client-2', {'text': 'B'})
    assert store.claim_turn(at='2026-11-28T10:00:30+00:00') is None
    assert store.commit_turn(claimed['turn_id'], claimed['fencing_token'], [
        {'role': 'assistant', 'payload': {'text': 'Resposta A'}},
    ])
    assert store.claim_turn(at='2026-11-28T10:00:31+00:00')['turn_id'] == second['turn_id']


def test_expired_turn_is_reclaimed_and_old_token_cannot_commit(tmp_path):
    store = make_store(tmp_path)
    submitted = store.submit_user_message('conversation-a', 'client-1', {'text': 'A'})
    first = store.claim_turn(at='2026-11-28T10:00:00+00:00', lease_seconds=10)
    second = store.claim_turn(at='2026-11-28T10:00:11+00:00', lease_seconds=10)
    assert second['turn_id'] == submitted['turn_id']
    assert second['attempt_number'] == 2
    assert second['fencing_token'] != first['fencing_token']
    assert not store.commit_turn(first['turn_id'], first['fencing_token'], [
        {'role': 'assistant', 'payload': {'text': 'Obsoleta'}},
    ])
    assert store.commit_turn(second['turn_id'], second['fencing_token'], [
        {'role': 'assistant', 'payload': {'text': 'Definitiva'}},
    ])
    assert [message['payload']['text'] for message in store.messages('conversation-a')] == [
        'A', 'Definitiva'
    ]


def test_audit_events_are_append_only_ordered_and_idempotent(tmp_path):
    store = make_store(tmp_path)
    submitted = store.submit_user_message('conversation-a', 'client-1', {'text': 'A'})
    store.submit_user_message('conversation-a', 'client-1', {'text': 'A'})
    claimed = store.claim_turn(at='2026-11-28T10:00:00+00:00', lease_seconds=10)
    reclaimed = store.claim_turn(at='2026-11-28T10:00:11+00:00', lease_seconds=10)
    assert store.commit_turn(reclaimed['turn_id'], reclaimed['fencing_token'], [
        {'role': 'assistant', 'payload': {'text': 'Resposta'}},
    ])
    events = store.events('conversation-a')
    assert [event['stream_revision'] for event in events] == list(range(1, len(events) + 1))
    assert [event['event_type'] for event in events] == [
        'CONVERSATION_CREATED', 'TURN_QUEUED', 'USER_MESSAGE_ACCEPTED',
        'TURN_CLAIMED', 'TURN_RECLAIMED', 'TURN_COMMITTED',
    ]
    accepted = [event for event in events if event['event_type'] == 'USER_MESSAGE_ACCEPTED']
    assert len(accepted) == 1
    assert accepted[0]['payload']['turn_id'] == submitted['turn_id']
    assert claimed['fencing_token']
    assert 'fencing_token' not in events[3]['payload']


def test_model_selection_and_cancellation_are_audited(tmp_path):
    store = make_store(tmp_path)
    store.select_model('conversation-a', 'qwen-b', expected_revision=0)
    pending = store.submit_user_message('conversation-a', 'client-1', {'text': 'A'})
    assert store.cancel_turn(pending['turn_id'])
    assert not store.cancel_turn(pending['turn_id'])
    assert [event['event_type'] for event in store.events('conversation-a')] == [
        'CONVERSATION_CREATED', 'MODEL_SELECTED', 'TURN_QUEUED',
        'USER_MESSAGE_ACCEPTED', 'TURN_CANCELLED',
    ]


def test_running_cancellation_requires_current_fencing_token(tmp_path):
    store = make_store(tmp_path)
    store.submit_user_message('conversation-a', 'client-1', {'text': 'A'})
    claimed = store.claim_turn()
    assert not store.cancel_turn(claimed['turn_id'], token='obsoleto')
    assert store.cancel_turn(claimed['turn_id'], token=claimed['fencing_token'])
    assert not store.commit_turn(claimed['turn_id'], claimed['fencing_token'], [
        {'role': 'assistant', 'payload': {'text': 'Tardia'}},
    ])


def test_client_message_key_is_scoped_to_conversation(tmp_path):
    store = make_store(tmp_path)
    store.ensure_conversation('conversation-b', 'qwen-a')
    first = store.submit_user_message('conversation-a', 'client-1', {'text': 'A'})
    second = store.submit_user_message('conversation-b', 'client-1', {'text': 'B'})
    assert first['turn_id'] != second['turn_id']
    assert store.events('conversation-a')[-1]['event_type'] == 'USER_MESSAGE_ACCEPTED'
    assert store.events('conversation-b')[-1]['event_type'] == 'USER_MESSAGE_ACCEPTED'


def test_legacy_import_is_idempotent_and_json_is_not_authoritative(tmp_path):
    store = make_store(tmp_path)
    legacy = [{'type': 'human', 'data': {'content': 'Legado'}}]
    first = store.import_legacy_messages('conversation-a', legacy)
    repeated = store.import_legacy_messages('conversation-a', legacy)
    assert repeated['source_sha256'] == first['source_sha256']
    assert store.messages('conversation-a')[0]['payload'] == legacy[0]
    with pytest.raises(ValueError, match='mudou'):
        store.import_legacy_messages(
            'conversation-a', [{'type': 'human', 'data': {'content': 'Alterado'}}])


def test_job_result_has_priority_over_pending_human_turn(tmp_path):
    store = make_store(tmp_path)
    human = store.submit_user_message('conversation-a', 'client-1', {'text': 'Depois'})
    structural = store.submit_structural_event(
        'conversation-a', 'job-result-1', {'type': 'system', 'data': {'content': 'Resultado'}},
        config_snapshot={'job_id': 'job-1'})
    claimed = store.claim_turn()
    assert claimed['turn_id'] == structural['turn_id']
    assert claimed['turn_kind'] == 'job_result'
    assert claimed['turn_id'] != human['turn_id']
    execution = store.execution_messages(claimed['turn_id'])
    assert [message['message_id'] for message in execution] == [structural['message_id']]


def test_structured_control_preempts_job_result_but_not_human_turn(tmp_path):
    store = make_store(tmp_path)
    human = store.submit_user_message('conversation-a', 'client-1', {'text': 'Humana'})
    structural = store.submit_structural_event(
        'conversation-a', 'job-result-1', {'type': 'system', 'data': {'content': 'Resultado'}},
        config_snapshot={'job_id': 'job-1'})
    assert store.control_job_result('conversation-a', 'job-1', 'pause') == 1
    claimed = store.claim_turn()
    assert claimed['turn_id'] == human['turn_id']
    events = store.events('conversation-a')
    assert events[-2]['event_type'] == 'TURN_CONTROLLED'
    assert structural['turn_id'] == events[-2]['payload']['turn_id']


def test_transient_turn_failure_retries_with_backoff_but_unsafe_failure_does_not(tmp_path):
    store = make_store(tmp_path)
    submitted = store.submit_user_message('conversation-a', 'client-1', {'text': 'A'})
    first = store.claim_turn(at='2026-11-28T10:00:00+00:00')
    assert store.fail_turn(first['turn_id'], first['fencing_token'], 'temporário',
                           at='2026-11-28T10:00:01+00:00')
    assert store.claim_turn(at='2026-11-28T10:00:05+00:00') is None
    second = store.claim_turn(at='2026-11-28T10:00:06+00:00')
    assert second['turn_id'] == submitted['turn_id']
    assert second['attempt_number'] == 2
    assert store.fail_turn(second['turn_id'], second['fencing_token'], 'efeito incerto',
                           retryable=False, at='2026-11-28T10:00:07+00:00')
    assert store.claim_turn(at='2026-11-28T11:00:00+00:00') is None
    assert store.events('conversation-a')[-1]['event_type'] == 'TURN_FAILED'


def test_active_turn_projection_orders_running_before_pending(tmp_path):
    store = make_store(tmp_path)
    first = store.submit_user_message('conversation-a', 'client-1', {'text': 'A'})
    claimed = store.claim_turn()
    second = store.submit_user_message('conversation-a', 'client-2', {'text': 'B'})
    projected = store.active_turns('conversation-a')
    assert [(turn['turn_id'], turn['status']) for turn in projected] == [
        (claimed['turn_id'], 'running'), (second['turn_id'], 'pending')
    ]
    assert first['turn_id'] == claimed['turn_id']
    assert [turn['turn_id'] for turn in store.running_turns()] == [claimed['turn_id']]
    assert store.running_turns(at='2999-01-01T00:00:00+00:00') == []
