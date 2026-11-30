"""Medição passiva e persistente do uso físico de inferências LLM."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from threading import Lock
from time import monotonic
from uuid import uuid4

from langchain_core.callbacks import BaseCallbackHandler


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _integer(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class TokenMeter:
    """Fonte SQLite append-only para eventos de uso e suas projeções."""

    def __init__(self, base: Path):
        self.path = Path(base).resolve() / 'token_meter.sqlite3'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS inference_requests (
                  llm_call_id TEXT PRIMARY KEY,
                  attempt_id TEXT NOT NULL UNIQUE,
                  session_id TEXT NOT NULL,
                  turn_id TEXT,
                  task_id TEXT,
                  cycle_id TEXT,
                  agent_id TEXT NOT NULL,
                  model_id TEXT NOT NULL,
                  purpose TEXT NOT NULL,
                  status TEXT NOT NULL,
                  started_at TEXT NOT NULL,
                  finished_at TEXT,
                  error TEXT
                );
                CREATE TABLE IF NOT EXISTS llm_usage_events (
                  event_id TEXT PRIMARY KEY,
                  llm_call_id TEXT NOT NULL,
                  attempt_id TEXT NOT NULL UNIQUE,
                  session_id TEXT NOT NULL,
                  turn_id TEXT,
                  task_id TEXT,
                  cycle_id TEXT,
                  agent_id TEXT NOT NULL,
                  model_id TEXT NOT NULL,
                  model_revision TEXT,
                  purpose TEXT NOT NULL,
                  status TEXT NOT NULL,
                  input_tokens INTEGER,
                  output_tokens INTEGER,
                  cached_input_tokens INTEGER,
                  total_tokens INTEGER,
                  queue_ms REAL,
                  model_load_ms REAL,
                  prompt_eval_ms REAL,
                  generation_ms REAL,
                  elapsed_ms REAL,
                  context_tokens_observed INTEGER,
                  usage_source TEXT NOT NULL,
                  raw_usage TEXT,
                  recorded_at TEXT NOT NULL,
                  FOREIGN KEY(llm_call_id) REFERENCES inference_requests(llm_call_id)
                );
                CREATE INDEX IF NOT EXISTS ix_usage_session
                  ON llm_usage_events(session_id, recorded_at);
                CREATE INDEX IF NOT EXISTS ix_usage_model
                  ON llm_usage_events(model_id, recorded_at);
                CREATE INDEX IF NOT EXISTS ix_usage_turn
                  ON llm_usage_events(turn_id, recorded_at);
            ''')

    def _db(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        return db

    def start(self, *, llm_call_id: str, attempt_id: str, session_id: str,
              model_id: str, purpose: str, agent_id: str = 'main_agent',
              turn_id: str | None = None, task_id: str | None = None,
              cycle_id: str | None = None, started_at: str | None = None):
        with self._db() as db:
            db.execute('''INSERT OR IGNORE INTO inference_requests
                (llm_call_id,attempt_id,session_id,turn_id,task_id,cycle_id,agent_id,
                 model_id,purpose,status,started_at)
                VALUES (?,?,?,?,?,?,?,?,?,'STARTED',?)''',
                (llm_call_id, attempt_id, session_id, turn_id, task_id, cycle_id,
                 agent_id, model_id, purpose, started_at or _now()))

    def finish(self, *, llm_call_id: str, attempt_id: str, session_id: str,
               model_id: str, purpose: str, status: str, usage: dict | None,
               usage_source: str, elapsed_ms: float | None = None,
               error: str | None = None, agent_id: str = 'main_agent',
               turn_id: str | None = None, task_id: str | None = None,
               cycle_id: str | None = None):
        usage = dict(usage or {})
        input_tokens = _integer(usage.get('input_tokens', usage.get('prompt_tokens')))
        output_tokens = _integer(usage.get('output_tokens', usage.get('completion_tokens')))
        total_tokens = _integer(usage.get('total_tokens'))
        details = usage.get('input_token_details') or usage.get('prompt_tokens_details') or {}
        cached = _integer(details.get('cache_read', details.get('cached_tokens')))
        timestamp = _now()
        event_id = 'usage_evt_' + attempt_id
        with self._db() as db:
            db.execute('''UPDATE inference_requests SET status=?,finished_at=?,error=?
                          WHERE llm_call_id=? AND attempt_id=?''',
                       (status, timestamp, error, llm_call_id, attempt_id))
            db.execute('''INSERT OR IGNORE INTO llm_usage_events
                (event_id,llm_call_id,attempt_id,session_id,turn_id,task_id,cycle_id,
                 agent_id,model_id,purpose,status,input_tokens,output_tokens,
                 cached_input_tokens,total_tokens,elapsed_ms,context_tokens_observed,
                 usage_source,raw_usage,recorded_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (event_id, llm_call_id, attempt_id, session_id, turn_id, task_id,
                 cycle_id, agent_id, model_id, purpose, status, input_tokens,
                 output_tokens, cached, total_tokens, elapsed_ms, input_tokens,
                 usage_source, json.dumps(usage, ensure_ascii=False, sort_keys=True), timestamp))

    def summary(self, *, session_id: str | None = None,
                model_id: str | None = None) -> dict:
        filters, values = [], []
        if session_id is not None:
            filters.append('session_id=?')
            values.append(session_id)
        if model_id is not None:
            filters.append('model_id=?')
            values.append(model_id)
        where = (' WHERE ' + ' AND '.join(filters)) if filters else ''
        with self._db() as db:
            row = db.execute(f'''SELECT COUNT(*) calls,
                SUM(CASE WHEN input_tokens IS NOT NULL OR output_tokens IS NOT NULL THEN 1 ELSE 0 END) measured_calls,
                SUM(input_tokens) input_tokens, SUM(output_tokens) output_tokens,
                SUM(cached_input_tokens) cached_input_tokens, SUM(total_tokens) provider_total_tokens,
                SUM(elapsed_ms) elapsed_ms
                FROM llm_usage_events{where}''', values).fetchone()
        result = dict(row)
        result['known_total_tokens'] = (
            result['input_tokens'] + result['output_tokens']
            if result['input_tokens'] is not None and result['output_tokens'] is not None else None)
        result['measured_calls'] = result['measured_calls'] or 0
        result['unknown_calls'] = result['calls'] - result['measured_calls']
        return result

    def by_model(self, *, session_id: str | None = None) -> list[dict]:
        where, values = (' WHERE session_id=?', [session_id]) if session_id else ('', [])
        with self._db() as db:
            rows = db.execute(f'''SELECT model_id,COUNT(*) calls,
                SUM(input_tokens) input_tokens,SUM(output_tokens) output_tokens,
                SUM(cached_input_tokens) cached_input_tokens,SUM(total_tokens) total_tokens
                FROM llm_usage_events{where} GROUP BY model_id ORDER BY model_id''', values).fetchall()
        return [dict(row) for row in rows]


class TokenMeterCallback(BaseCallbackHandler):
    """Converte o lifecycle do LangChain em uma medição por chamada física."""

    def __init__(self, meter: TokenMeter, *, session_id: str, model_id: str,
                 purpose: str = 'agent_runtime', agent_id: str = 'main_agent',
                 turn_id: str | None = None, task_id: str | None = None,
                 cycle_id: str | None = None):
        self.meter = meter
        self.session_id = session_id
        self.model_id = model_id
        self.purpose = purpose
        self.agent_id = agent_id
        self.turn_id = turn_id
        self.task_id = task_id
        self.cycle_id = cycle_id
        self._runs = {}
        self._lock = Lock()

    def on_llm_start(self, serialized, prompts, *, run_id, **kwargs):
        attempt_id = 'llm_attempt_' + uuid4().hex
        call_id = 'llm_call_' + uuid4().hex
        started_at = _now()
        with self._lock:
            self._runs[str(run_id)] = (call_id, attempt_id, monotonic())
        self.meter.start(llm_call_id=call_id, attempt_id=attempt_id,
                         session_id=self.session_id, model_id=self.model_id,
                         purpose=self.purpose, agent_id=self.agent_id,
                         turn_id=self.turn_id, task_id=self.task_id,
                         cycle_id=self.cycle_id,
                         started_at=started_at)

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        # ChatModel possui um callback dedicado; ambos representam a mesma chamada física.
        self.on_llm_start(serialized, messages, run_id=run_id, **kwargs)

    def _pop(self, run_id):
        with self._lock:
            return self._runs.pop(str(run_id), None)

    @staticmethod
    def _usage(response) -> tuple[dict, str]:
        output = getattr(response, 'llm_output', None) or {}
        usage = output.get('token_usage') or output.get('usage')
        if usage:
            return dict(usage), 'provider'
        for group in getattr(response, 'generations', []) or []:
            for generation in group:
                message = getattr(generation, 'message', None)
                metadata = getattr(message, 'usage_metadata', None)
                if metadata:
                    return dict(metadata), 'provider'
        return {}, 'unknown'

    def on_llm_end(self, response, *, run_id, **kwargs):
        run = self._pop(run_id)
        if run is None:
            return
        call_id, attempt_id, started = run
        usage, source = self._usage(response)
        self.meter.finish(llm_call_id=call_id, attempt_id=attempt_id,
                          session_id=self.session_id, model_id=self.model_id,
                          purpose=self.purpose, agent_id=self.agent_id,
                          turn_id=self.turn_id, task_id=self.task_id,
                          cycle_id=self.cycle_id,
                          status='COMPLETED', usage=usage, usage_source=source,
                          elapsed_ms=(monotonic() - started) * 1000)

    def on_llm_error(self, error, *, run_id, **kwargs):
        run = self._pop(run_id)
        if run is None:
            return
        call_id, attempt_id, started = run
        self.meter.finish(llm_call_id=call_id, attempt_id=attempt_id,
                          session_id=self.session_id, model_id=self.model_id,
                          purpose=self.purpose, agent_id=self.agent_id,
                          turn_id=self.turn_id, task_id=self.task_id,
                          cycle_id=self.cycle_id,
                          status='INCOMPLETE', usage=None, usage_source='unknown',
                          elapsed_ms=(monotonic() - started) * 1000,
                          error=str(error)[:2000])
