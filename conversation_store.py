"""Persistência transacional de conversas e turnos, independente da interface."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

MAX_TURN_ATTEMPTS = 3

def _now(value=None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


class ConversationStore:
    """Fonte de verdade SQLite para mensagens e autoridade de turnos.

    `conversation.json` não participa deste contrato. A integração e migração do
    formato legado serão feitas em uma etapa posterior.
    """

    def __init__(self, base: Path):
        self.base = Path(base).resolve()
        self.base.mkdir(parents=True, exist_ok=True)
        self.path = self.base / 'conversations.sqlite3'
        with self.db() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA foreign_keys=ON')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS conversations (
                  session_id TEXT PRIMARY KEY,
                  revision INTEGER NOT NULL DEFAULT 0,
                  selected_model_id TEXT NOT NULL,
                  created_at TEXT NOT NULL,
                  updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS conversation_messages (
                  message_id TEXT PRIMARY KEY,
                  session_id TEXT NOT NULL,
                  sequence INTEGER NOT NULL,
                  role TEXT NOT NULL,
                  payload TEXT NOT NULL,
                  turn_id TEXT,
                  client_message_id TEXT,
                  created_at TEXT NOT NULL,
                  FOREIGN KEY(session_id) REFERENCES conversations(session_id),
                  UNIQUE(session_id, sequence)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS uq_client_message
                  ON conversation_messages(session_id, client_message_id)
                  WHERE client_message_id IS NOT NULL;
                CREATE TABLE IF NOT EXISTS turns (
                  turn_id TEXT PRIMARY KEY,
                  session_id TEXT NOT NULL,
                  source_message_id TEXT NOT NULL,
                  status TEXT NOT NULL CHECK(status IN
                    ('pending','running','completed','failed','cancelled')),
                  model_id TEXT NOT NULL,
                  config_snapshot TEXT NOT NULL,
                  attempt_number INTEGER NOT NULL DEFAULT 0,
                  fencing_token TEXT,
                  lease_expires_at TEXT,
                  created_at TEXT NOT NULL,
                  claimed_at TEXT,
                  finished_at TEXT,
                  error TEXT,
                  turn_kind TEXT NOT NULL DEFAULT 'human',
                  priority INTEGER NOT NULL DEFAULT 10,
                  next_attempt_at TEXT,
                  retry_allowed INTEGER NOT NULL DEFAULT 1,
                  FOREIGN KEY(session_id) REFERENCES conversations(session_id),
                  FOREIGN KEY(source_message_id) REFERENCES conversation_messages(message_id)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS uq_running_turn_per_conversation
                  ON turns(session_id) WHERE status='running';
                CREATE INDEX IF NOT EXISTS ix_turn_claim
                  ON turns(status, priority, created_at, turn_id);
                CREATE TABLE IF NOT EXISTS conversation_events (
                  event_id TEXT PRIMARY KEY,
                  stream_id TEXT NOT NULL,
                  stream_revision INTEGER NOT NULL,
                  event_type TEXT NOT NULL,
                  producer TEXT NOT NULL,
                  idempotency_key TEXT NOT NULL,
                  payload TEXT NOT NULL,
                  recorded_at TEXT NOT NULL,
                  UNIQUE(stream_id, stream_revision),
                  UNIQUE(producer, idempotency_key)
                );
                CREATE INDEX IF NOT EXISTS ix_conversation_events_type
                  ON conversation_events(event_type, recorded_at);
                CREATE TABLE IF NOT EXISTS legacy_conversation_imports (
                  session_id TEXT PRIMARY KEY,
                  source_sha256 TEXT NOT NULL,
                  message_count INTEGER NOT NULL,
                  imported_at TEXT NOT NULL,
                  FOREIGN KEY(session_id) REFERENCES conversations(session_id)
                );
            ''')
            turn_columns = {row['name'] for row in db.execute('PRAGMA table_info(turns)')}
            if 'turn_kind' not in turn_columns:
                db.execute("ALTER TABLE turns ADD COLUMN turn_kind TEXT NOT NULL DEFAULT 'human'")
            if 'priority' not in turn_columns:
                db.execute('ALTER TABLE turns ADD COLUMN priority INTEGER NOT NULL DEFAULT 10')
            if 'next_attempt_at' not in turn_columns:
                db.execute('ALTER TABLE turns ADD COLUMN next_attempt_at TEXT')
            if 'retry_allowed' not in turn_columns:
                db.execute('ALTER TABLE turns ADD COLUMN retry_allowed INTEGER NOT NULL DEFAULT 1')

    @contextmanager
    def db(self):
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys=ON')
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _decode(row):
        if row is None:
            return None
        result = dict(row)
        for field in ('payload', 'config_snapshot'):
            if field in result:
                result[field] = json.loads(result[field])
        return result
    @staticmethod
    def _append_event(db, *, session_id: str, event_type: str, producer: str,
                      idempotency_key: str, payload: dict, recorded_at: str):
        """Anexa um evento na revisão seguinte do fluxo da conversa.

        Deve ser chamada dentro da mesma transação que altera o estado autoritativo.
        """
        stream_id = 'conversation:' + session_id
        existing = db.execute('''SELECT * FROM conversation_events
            WHERE producer=? AND idempotency_key=?''',
            (producer, idempotency_key)).fetchone()
        encoded = _json(payload)
        if existing:
            if (existing['event_type'] != event_type or existing['stream_id'] != stream_id
                    or existing['payload'] != encoded):
                raise ValueError('Chave idempotente de evento reutilizada com outro conteúdo.')
            return dict(existing)
        revision = db.execute('''SELECT COALESCE(MAX(stream_revision),0)+1
            FROM conversation_events WHERE stream_id=?''', (stream_id,)).fetchone()[0]
        event_id = 'event_' + uuid4().hex
        db.execute('''INSERT INTO conversation_events
            (event_id,stream_id,stream_revision,event_type,producer,
             idempotency_key,payload,recorded_at)
            VALUES (?,?,?,?,?,?,?,?)''',
            (event_id, stream_id, revision, event_type, producer,
             idempotency_key, encoded, recorded_at))
        return {
            'event_id': event_id,
            'stream_id': stream_id,
            'stream_revision': revision,
            'event_type': event_type,
            'producer': producer,
            'idempotency_key': idempotency_key,
            'payload': payload,
            'recorded_at': recorded_at,
        }

    def ensure_conversation(self, session_id: str, model_id: str) -> dict:
        """Registra uma conversa sem alterar uma seleção de modelo existente."""
        if not session_id or not model_id:
            raise ValueError('session_id e model_id são obrigatórios.')
        timestamp = _now().isoformat()
        with self.db() as db:
            created = db.execute('''INSERT OR IGNORE INTO conversations
                (session_id,selected_model_id,created_at,updated_at)
                VALUES (?,?,?,?)''', (session_id, model_id, timestamp, timestamp))
            if created.rowcount == 1:
                self._append_event(
                    db, session_id=session_id, event_type='CONVERSATION_CREATED',
                    producer='conversation_store', idempotency_key='conversation:' + session_id,
                    payload={'selected_model_id': model_id}, recorded_at=timestamp)
            row = db.execute('SELECT * FROM conversations WHERE session_id=?',
                             (session_id,)).fetchone()
        return dict(row)

    def import_legacy_messages(self, session_id: str, serialized_messages: list[dict]) -> dict:
        """Importa `conversation.json` uma única vez sem alterá-lo.

        A importação só é aceita antes de qualquer mensagem autoritativa. Repetir
        o mesmo conteúdo é idempotente; apresentar outro digest é conflito.
        """
        encoded = _json(serialized_messages)
        digest = sha256(encoded.encode('utf-8')).hexdigest()
        timestamp = _now().isoformat()
        roles = {'human': 'user', 'ai': 'assistant', 'system': 'system', 'tool': 'tool'}
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            conversation = db.execute(
                'SELECT * FROM conversations WHERE session_id=?', (session_id,)).fetchone()
            if conversation is None:
                raise ValueError('Conversa inexistente.')
            previous = db.execute('''SELECT * FROM legacy_conversation_imports
                WHERE session_id=?''', (session_id,)).fetchone()
            if previous:
                if previous['source_sha256'] != digest:
                    raise ValueError('O histórico legado mudou depois da importação.')
                return dict(previous)
            count = db.execute('''SELECT COUNT(*) FROM conversation_messages
                WHERE session_id=?''', (session_id,)).fetchone()[0]
            if count:
                raise RuntimeError('A conversa já possui mensagens autoritativas.')
            for sequence, item in enumerate(serialized_messages, 1):
                if not isinstance(item, dict) or item.get('type') not in roles:
                    raise ValueError('Mensagem legada inválida.')
                db.execute('''INSERT INTO conversation_messages
                    (message_id,session_id,sequence,role,payload,created_at)
                    VALUES (?,?,?,?,?,?)''',
                    ('legacy_' + digest[:16] + f'_{sequence}', session_id, sequence,
                     roles[item['type']], _json(item), timestamp))
            db.execute('''INSERT INTO legacy_conversation_imports
                (session_id,source_sha256,message_count,imported_at) VALUES (?,?,?,?)''',
                (session_id, digest, len(serialized_messages), timestamp))
            db.execute('''UPDATE conversations SET revision=revision+1,updated_at=?
                WHERE session_id=?''', (timestamp, session_id))
            self._append_event(
                db, session_id=session_id, event_type='LEGACY_HISTORY_IMPORTED',
                producer='conversation_migration', idempotency_key='legacy:' + digest,
                payload={'source_sha256': digest, 'message_count': len(serialized_messages)},
                recorded_at=timestamp)
            row = db.execute('SELECT * FROM legacy_conversation_imports WHERE session_id=?',
                             (session_id,)).fetchone()
        return dict(row)

    def select_model(self, session_id: str, model_id: str, expected_revision: int) -> dict:
        """Altera apenas turnos futuros usando compare-and-swap da conversa."""
        timestamp = _now().isoformat()
        with self.db() as db:
            changed = db.execute('''UPDATE conversations
                SET selected_model_id=?, revision=revision+1, updated_at=?
                WHERE session_id=? AND revision=?''',
                (model_id, timestamp, session_id, expected_revision))
            if changed.rowcount != 1:
                raise RuntimeError('Revisão da conversa está desatualizada.')
            self._append_event(
                db, session_id=session_id, event_type='MODEL_SELECTED',
                producer='conversation_store',
                idempotency_key=f'model:{session_id}:{expected_revision + 1}',
                payload={'model_id': model_id, 'previous_revision': expected_revision},
                recorded_at=timestamp)
            row = db.execute('SELECT * FROM conversations WHERE session_id=?',
                             (session_id,)).fetchone()
        return dict(row)

    def submit_user_message(self, session_id: str, client_message_id: str, payload,
                            *, config_snapshot: dict | None = None) -> dict:
        """Persiste mensagem e intenção de turno na mesma transação.

        Reentregar o mesmo `client_message_id` e payload devolve o mesmo turno.
        Reutilizar a chave com outro payload é conflito.
        """
        if not client_message_id:
            raise ValueError('client_message_id é obrigatório.')
        encoded = _json(payload)
        timestamp = _now().isoformat()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            conversation = db.execute(
                'SELECT * FROM conversations WHERE session_id=?', (session_id,)).fetchone()
            if conversation is None:
                raise ValueError('Conversa inexistente.')
            existing = db.execute('''SELECT m.*,t.status,t.model_id,t.config_snapshot
                FROM conversation_messages m JOIN turns t ON t.turn_id=m.turn_id
                WHERE m.session_id=? AND m.client_message_id=?''',
                (session_id, client_message_id)).fetchone()
            if existing:
                if existing['payload'] != encoded:
                    raise ValueError('client_message_id reutilizado com payload diferente.')
                return self._decode(existing)
            sequence = db.execute('''SELECT COALESCE(MAX(sequence),0)+1
                FROM conversation_messages WHERE session_id=?''', (session_id,)).fetchone()[0]
            message_id = 'message_' + uuid4().hex
            pending = db.execute('''SELECT * FROM turns
                WHERE session_id=? AND status='pending'
                ORDER BY created_at,turn_id LIMIT 1''', (session_id,)).fetchone()
            turn_id = pending['turn_id'] if pending else 'turn_' + uuid4().hex
            db.execute('''INSERT INTO conversation_messages
                (message_id,session_id,sequence,role,payload,turn_id,client_message_id,created_at)
                VALUES (?,?,?,'user',?,?,?,?)''',
                (message_id, session_id, sequence, encoded, turn_id,
                 client_message_id, timestamp))
            if pending is None:
                snapshot = dict(config_snapshot or {})
                snapshot['model_id'] = conversation['selected_model_id']
                db.execute('''INSERT INTO turns
                    (turn_id,session_id,source_message_id,status,model_id,config_snapshot,created_at)
                    VALUES (?,?,?,'pending',?,?,?)''',
                    (turn_id, session_id, message_id, conversation['selected_model_id'],
                     _json(snapshot), timestamp))
                self._append_event(
                    db, session_id=session_id, event_type='TURN_QUEUED',
                    producer='conversation_store', idempotency_key='turn:' + turn_id,
                    payload={'turn_id': turn_id, 'model_id': conversation['selected_model_id']},
                    recorded_at=timestamp)
            self._append_event(
                db, session_id=session_id, event_type='USER_MESSAGE_ACCEPTED',
                producer='conversation_store',
                idempotency_key=f'client:{session_id}:{client_message_id}',
                payload={'message_id': message_id, 'turn_id': turn_id, 'sequence': sequence},
                recorded_at=timestamp)
            db.execute('''UPDATE conversations SET revision=revision+1,updated_at=?
                WHERE session_id=?''', (timestamp, session_id))
            row = db.execute('''SELECT m.*,t.status,t.model_id,t.config_snapshot
                FROM conversation_messages m JOIN turns t ON t.turn_id=m.turn_id
                WHERE m.message_id=?''', (message_id,)).fetchone()
        return self._decode(row)

    def submit_structural_event(self, session_id: str, event_key: str, payload,
                                *, config_snapshot: dict | None = None) -> dict:
        """Cria turno prioritário para um resultado de job, sem agrupá-lo ao humano."""
        if not event_key:
            raise ValueError('event_key é obrigatório.')
        encoded = _json(payload)
        timestamp = _now().isoformat()
        client_key = 'structural:' + event_key
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            conversation = db.execute(
                'SELECT * FROM conversations WHERE session_id=?', (session_id,)).fetchone()
            if conversation is None:
                raise ValueError('Conversa inexistente.')
            existing = db.execute('''SELECT m.*,t.status,t.model_id,t.config_snapshot
                FROM conversation_messages m JOIN turns t ON t.turn_id=m.turn_id
                WHERE m.session_id=? AND m.client_message_id=?''',
                (session_id, client_key)).fetchone()
            if existing:
                if existing['payload'] != encoded:
                    raise ValueError('Evento estrutural reutilizado com payload diferente.')
                return self._decode(existing)
            sequence = db.execute('''SELECT COALESCE(MAX(sequence),0)+1
                FROM conversation_messages WHERE session_id=?''', (session_id,)).fetchone()[0]
            message_id = 'message_' + uuid4().hex
            turn_id = 'turn_' + uuid4().hex
            snapshot = dict(config_snapshot or {})
            snapshot['model_id'] = conversation['selected_model_id']
            db.execute('''INSERT INTO conversation_messages
                (message_id,session_id,sequence,role,payload,turn_id,client_message_id,created_at)
                VALUES (?,?,?,'system',?,?,?,?)''',
                (message_id, session_id, sequence, encoded, turn_id, client_key, timestamp))
            db.execute('''INSERT INTO turns
                (turn_id,session_id,source_message_id,status,model_id,config_snapshot,
                 created_at,turn_kind,priority)
                VALUES (?,?,?,'pending',?,?,?,'job_result',0)''',
                (turn_id, session_id, message_id, conversation['selected_model_id'],
                 _json(snapshot), timestamp))
            self._append_event(
                db, session_id=session_id, event_type='STRUCTURAL_TURN_QUEUED',
                producer='turn_coordinator', idempotency_key=client_key,
                payload={'message_id': message_id, 'turn_id': turn_id, 'event_key': event_key},
                recorded_at=timestamp)
            db.execute('''UPDATE conversations SET revision=revision+1,updated_at=?
                WHERE session_id=?''', (timestamp, session_id))
            row = db.execute('''SELECT m.*,t.status,t.model_id,t.config_snapshot
                FROM conversation_messages m JOIN turns t ON t.turn_id=m.turn_id
                WHERE m.message_id=?''', (message_id,)).fetchone()
        return self._decode(row)

    def turn_messages(self, turn_id: str) -> list[dict]:
        """Lista, em ordem, todas as entradas agrupadas no mesmo turno."""
        with self.db() as db:
            rows = db.execute('''SELECT * FROM conversation_messages
                WHERE turn_id=? ORDER BY sequence''', (turn_id,)).fetchall()
        return [self._decode(row) for row in rows]

    def execution_messages(self, turn_id: str) -> list[dict]:
        """Projeta somente histórico concluído e entradas do turno reivindicado."""
        with self.db() as db:
            turn = db.execute('SELECT session_id FROM turns WHERE turn_id=?',
                              (turn_id,)).fetchone()
            if turn is None:
                raise ValueError('Turno inexistente.')
            rows = db.execute('''SELECT m.* FROM conversation_messages m
                LEFT JOIN turns owner ON owner.turn_id=m.turn_id
                WHERE m.session_id=? AND (
                  m.turn_id IS NULL OR m.turn_id=? OR owner.status='completed')
                ORDER BY m.sequence''', (turn['session_id'], turn_id)).fetchall()
        return [self._decode(row) for row in rows]

    def claim_turn(self, *, at=None, lease_seconds: int = 1800,
                   turn_id: str | None = None, turn_kind: str | None = None) -> dict | None:
        """Reivindica um turno elegível sem permitir dois ativos na conversa."""
        current = _now(at)
        expires = current + timedelta(seconds=lease_seconds)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            target_clause = ' AND t.turn_id=?' if turn_id else ''
            parameters = [current.isoformat(), current.isoformat(), current.isoformat()]
            if turn_id:
                parameters.append(turn_id)
            if turn_kind:
                target_clause += ' AND t.turn_kind=?'
                parameters.append(turn_kind)
            row = db.execute(f'''SELECT t.* FROM turns t
                WHERE ((t.status='pending' AND
                         (t.next_attempt_at IS NULL OR t.next_attempt_at<=?)) OR
                       (t.status='running' AND t.lease_expires_at<=?))
                  AND NOT EXISTS (SELECT 1 FROM turns active
                    WHERE active.session_id=t.session_id AND active.status='running'
                      AND active.turn_id<>t.turn_id AND active.lease_expires_at>?)
                  {target_clause}
                ORDER BY t.priority,t.created_at,t.turn_id LIMIT 1''', parameters).fetchone()
            if row is None:
                return None
            token = uuid4().hex
            changed = db.execute('''UPDATE turns SET status='running',
                attempt_number=attempt_number+1,fencing_token=?,claimed_at=?,
                lease_expires_at=?,finished_at=NULL,error=NULL,next_attempt_at=NULL
                WHERE turn_id=? AND ((status='pending' AND
                  (next_attempt_at IS NULL OR next_attempt_at<=?)) OR
                  (status='running' AND lease_expires_at<=?))''',
                (token, current.isoformat(), expires.isoformat(), row['turn_id'],
                 current.isoformat(), current.isoformat()))
            if changed.rowcount != 1:
                return None
            claimed = db.execute('SELECT * FROM turns WHERE turn_id=?',
                                 (row['turn_id'],)).fetchone()
            event_type = 'TURN_RECLAIMED' if claimed['attempt_number'] > 1 else 'TURN_CLAIMED'
            self._append_event(
                db, session_id=claimed['session_id'], event_type=event_type,
                producer='turn_coordinator',
                idempotency_key=f"claim:{claimed['turn_id']}:{claimed['attempt_number']}",
                payload={
                    'turn_id': claimed['turn_id'],
                    'attempt_number': claimed['attempt_number'],
                    'lease_expires_at': claimed['lease_expires_at'],
                }, recorded_at=current.isoformat())
        return self._decode(claimed)

    def fail_turn(self, turn_id: str, token: str, error: str, *, at=None,
                  retryable: bool = True) -> bool:
        """Encerra somente a tentativa que ainda detém autoridade sobre o turno."""
        timestamp = _now(at).isoformat()
        with self.db() as db:
            current = db.execute('''SELECT * FROM turns WHERE turn_id=?
                AND status='running' AND fencing_token=?''', (turn_id, token)).fetchone()
            if current is None:
                return False
            should_retry = (retryable and current['retry_allowed']
                            and current['attempt_number'] < MAX_TURN_ATTEMPTS)
            status = 'pending' if should_retry else 'failed'
            next_attempt = ((_now(at) + timedelta(
                seconds=5 * (2 ** max(current['attempt_number'] - 1, 0)))).isoformat()
                if should_retry else None)
            changed = db.execute('''UPDATE turns SET status=?,finished_at=?,
                lease_expires_at=NULL,error=?,next_attempt_at=?,retry_allowed=?
                WHERE turn_id=? AND status='running' AND fencing_token=?''',
                (status, timestamp, error[:2000], next_attempt, int(retryable),
                 turn_id, token))
            if changed.rowcount:
                turn = db.execute('SELECT session_id,attempt_number FROM turns WHERE turn_id=?',
                                  (turn_id,)).fetchone()
                self._append_event(
                    db, session_id=turn['session_id'],
                    event_type=('TURN_RETRY_SCHEDULED' if should_retry else 'TURN_FAILED'),
                    producer='turn_coordinator',
                    idempotency_key=f"fail:{turn_id}:{turn['attempt_number']}",
                    payload={'turn_id': turn_id, 'attempt_number': turn['attempt_number'],
                             'error': error[:2000]}, recorded_at=timestamp)
        return changed.rowcount == 1

    def control_job_result(self, session_id: str, job_id: str, action: str,
                           *, at=None) -> int:
        """Preempta turnos estruturais por comando humano explícito e auditável."""
        if action not in ('cancel', 'pause', 'dismiss'):
            raise ValueError('Ação de controle inválida.')
        timestamp = _now(at).isoformat()
        affected = []
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            rows = db.execute('''SELECT * FROM turns WHERE session_id=?
                AND turn_kind='job_result' AND status IN ('pending','running')''',
                (session_id,)).fetchall()
            for row in rows:
                snapshot = json.loads(row['config_snapshot'])
                if snapshot.get('job_id') != job_id:
                    continue
                changed = db.execute('''UPDATE turns SET status='cancelled',finished_at=?,
                    lease_expires_at=NULL,error=? WHERE turn_id=?
                    AND status IN ('pending','running')''',
                    (timestamp, f'Controle humano: {action}', row['turn_id']))
                if changed.rowcount:
                    affected.append(row['turn_id'])
                    self._append_event(
                        db, session_id=session_id, event_type='TURN_CONTROLLED',
                        producer='human_control',
                        idempotency_key=f"control:{row['turn_id']}:{action}",
                        payload={'turn_id': row['turn_id'], 'job_id': job_id,
                                 'action': action}, recorded_at=timestamp)
        return len(affected)

    def supersede_job_result_attempts(self, session_id: str, job_id: str,
                                      current_attempt: int, *, at=None) -> int:
        """Invalida somente tentativas estruturais anteriores ao fencing atual."""
        timestamp = _now(at).isoformat()
        affected = 0
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            rows = db.execute('''SELECT * FROM turns WHERE session_id=?
                AND turn_kind='job_result' AND status IN ('pending','running')''',
                (session_id,)).fetchall()
            for row in rows:
                snapshot = json.loads(row['config_snapshot'])
                if (snapshot.get('job_id') != job_id
                        or int(snapshot.get('continuation_attempt', 0)) >= current_attempt):
                    continue
                changed = db.execute('''UPDATE turns SET status='cancelled',finished_at=?,
                    lease_expires_at=NULL,error='Tentativa estrutural substituída.'
                    WHERE turn_id=? AND status IN ('pending','running')''',
                    (timestamp, row['turn_id']))
                affected += changed.rowcount
                if changed.rowcount:
                    self._append_event(
                        db, session_id=session_id, event_type='TURN_SUPERSEDED',
                        producer='turn_coordinator',
                        idempotency_key=f"supersede:{row['turn_id']}:{current_attempt}",
                        payload={'turn_id': row['turn_id'], 'job_id': job_id,
                                 'new_attempt': current_attempt}, recorded_at=timestamp)
        return affected

    def renew_turn(self, turn_id: str, token: str, *, at=None,
                   lease_seconds: int = 1800) -> bool:
        current = _now(at)
        expires = current + timedelta(seconds=lease_seconds)
        with self.db() as db:
            changed = db.execute('''UPDATE turns SET lease_expires_at=?
                WHERE turn_id=? AND status='running' AND fencing_token=?''',
                (expires.isoformat(), turn_id, token))
        return changed.rowcount == 1

    def commit_turn(self, turn_id: str, token: str, messages: list[dict], *, at=None) -> bool:
        """Publica mensagens e conclusão somente para o titular vigente."""
        timestamp = _now(at).isoformat()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            turn = db.execute('''SELECT * FROM turns WHERE turn_id=? AND status='running'
                AND fencing_token=?''', (turn_id, token)).fetchone()
            if turn is None:
                return False
            sequence = db.execute('''SELECT COALESCE(MAX(sequence),0)
                FROM conversation_messages WHERE session_id=?''',
                (turn['session_id'],)).fetchone()[0]
            for item in messages:
                sequence += 1
                db.execute('''INSERT INTO conversation_messages
                    (message_id,session_id,sequence,role,payload,turn_id,created_at)
                    VALUES (?,?,?,?,?,?,?)''',
                    (item.get('message_id') or 'message_' + uuid4().hex,
                     turn['session_id'], sequence, item['role'], _json(item['payload']),
                     turn_id, timestamp))
            changed = db.execute('''UPDATE turns SET status='completed',finished_at=?,
                lease_expires_at=NULL WHERE turn_id=? AND status='running'
                AND fencing_token=?''', (timestamp, turn_id, token))
            if changed.rowcount != 1:
                raise RuntimeError('Autoridade do turno mudou durante o commit.')
            db.execute('''UPDATE conversations SET revision=revision+1,updated_at=?
                WHERE session_id=?''', (timestamp, turn['session_id']))
            self._append_event(
                db, session_id=turn['session_id'], event_type='TURN_COMMITTED',
                producer='turn_coordinator',
                idempotency_key=f"commit:{turn_id}:{turn['attempt_number']}",
                payload={'turn_id': turn_id, 'attempt_number': turn['attempt_number'],
                         'message_count': len(messages)}, recorded_at=timestamp)
        return True

    def cancel_turn(self, turn_id: str, *, token: str | None = None, at=None) -> bool:
        """Cancela um turno pendente ou a tentativa vigente de um turno em execução."""
        timestamp = _now(at).isoformat()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            turn = db.execute('SELECT * FROM turns WHERE turn_id=?', (turn_id,)).fetchone()
            if turn is None or turn['status'] not in ('pending', 'running'):
                return False
            if turn['status'] == 'running' and turn['fencing_token'] != token:
                return False
            changed = db.execute('''UPDATE turns SET status='cancelled',finished_at=?,
                lease_expires_at=NULL WHERE turn_id=? AND status=?''',
                (timestamp, turn_id, turn['status']))
            if changed.rowcount != 1:
                return False
            db.execute('''UPDATE conversations SET revision=revision+1,updated_at=?
                WHERE session_id=?''', (timestamp, turn['session_id']))
            self._append_event(
                db, session_id=turn['session_id'], event_type='TURN_CANCELLED',
                producer='turn_coordinator',
                idempotency_key=f"cancel:{turn_id}:{turn['attempt_number']}",
                payload={'turn_id': turn_id, 'attempt_number': turn['attempt_number'],
                         'previous_status': turn['status']}, recorded_at=timestamp)
        return True

    def messages(self, session_id: str) -> list[dict]:
        with self.db() as db:
            rows = db.execute('''SELECT * FROM conversation_messages
                WHERE session_id=? ORDER BY sequence''', (session_id,)).fetchall()
        return [self._decode(row) for row in rows]

    def active_turns(self, session_id: str) -> list[dict]:
        """Projeta a fila visível da conversa sem conceder autoridade à UI."""
        with self.db() as db:
            rows = db.execute('''SELECT * FROM turns WHERE session_id=?
                AND status IN ('pending','running')
                ORDER BY CASE status WHEN 'running' THEN 0 ELSE 1 END,
                         priority,created_at,turn_id''', (session_id,)).fetchall()
        return [self._decode(row) for row in rows]

    def running_turns(self, *, at=None) -> list[dict]:
        """Lista atividades globais cujo lease ainda indica execução saudável."""
        timestamp = _now(at).isoformat()
        with self.db() as db:
            rows = db.execute('''SELECT * FROM turns WHERE status='running'
                AND lease_expires_at IS NOT NULL AND lease_expires_at>?
                ORDER BY claimed_at,turn_id''', (timestamp,)).fetchall()
        return [self._decode(row) for row in rows]

    def events(self, session_id: str) -> list[dict]:
        """Retorna o log de auditoria na ordem autoritativa do fluxo."""
        with self.db() as db:
            rows = db.execute('''SELECT * FROM conversation_events
                WHERE stream_id=? ORDER BY stream_revision''',
                ('conversation:' + session_id,)).fetchall()
        result = []
        for row in rows:
            event = dict(row)
            event['payload'] = json.loads(event['payload'])
            result.append(event)
        return result
