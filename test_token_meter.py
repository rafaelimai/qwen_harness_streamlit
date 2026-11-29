from types import SimpleNamespace
from uuid import uuid4

from token_meter import TokenMeter, TokenMeterCallback


def test_usage_is_persisted_deduplicated_and_aggregated(tmp_path):
    meter = TokenMeter(tmp_path)
    meter.start(llm_call_id='call-1', attempt_id='attempt-1', session_id='session-a',
                model_id='qwen-a', purpose='agent_response')
    args = dict(llm_call_id='call-1', attempt_id='attempt-1', session_id='session-a',
                model_id='qwen-a', purpose='agent_response', status='COMPLETED',
                usage={'prompt_tokens': 10, 'completion_tokens': 4, 'total_tokens': 14,
                       'prompt_tokens_details': {'cached_tokens': 3}},
                usage_source='provider', elapsed_ms=20)
    meter.finish(**args)
    meter.finish(**args)
    summary = meter.summary(session_id='session-a')
    assert summary == {'calls': 1, 'measured_calls': 1, 'input_tokens': 10,
                       'output_tokens': 4, 'cached_input_tokens': 3,
                       'provider_total_tokens': 14, 'elapsed_ms': 20.0,
                       'known_total_tokens': 14, 'unknown_calls': 0}


def test_unknown_usage_remains_unknown_and_failures_are_visible(tmp_path):
    meter = TokenMeter(tmp_path)
    callback = TokenMeterCallback(meter, session_id='session-a', model_id='qwen-a')
    run_id = uuid4()
    callback.on_llm_start({}, ['prompt'], run_id=run_id)
    callback.on_llm_error(RuntimeError('offline'), run_id=run_id)
    summary = meter.summary(session_id='session-a')
    assert summary['calls'] == 1
    assert summary['unknown_calls'] == 1
    assert summary['input_tokens'] is None
    assert summary['known_total_tokens'] is None


def test_callback_reads_langchain_usage_metadata(tmp_path):
    meter = TokenMeter(tmp_path)
    callback = TokenMeterCallback(meter, session_id='session-a', model_id='qwen-a')
    run_id = uuid4()
    callback.on_llm_start({}, ['prompt'], run_id=run_id)
    message = SimpleNamespace(usage_metadata={
        'input_tokens': 8, 'output_tokens': 2, 'total_tokens': 10,
        'input_token_details': {'cache_read': 5},
    })
    response = SimpleNamespace(llm_output={}, generations=[[SimpleNamespace(message=message)]])
    callback.on_llm_end(response, run_id=run_id)
    summary = meter.summary(session_id='session-a')
    assert summary['known_total_tokens'] == 10
    assert summary['cached_input_tokens'] == 5
