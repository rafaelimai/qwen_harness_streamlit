# Master Cockpit — requisitos do núcleo REST para integração com o Qwen Harness

## 1. Objetivo

Fornecer uma API REST confiável para que o Qwen Harness consuma inferência,
descoberta de modelos, ativação, telemetria e operações do Master Cockpit sem
acessar diretamente `llama.cpp`, GPU, GGUF, ComfyUI ou qualquer outro provider.

O Cockpit é o único proprietário do ciclo de vida dos runtimes de inferência.
O Harness é cliente da API e não deve conhecer caminhos físicos, PIDs,
parâmetros de GPU ou comandos de administração.

## 2. Princípios obrigatórios

- Toda inferência passa pelo Cockpit.
- O Harness não acessa portas, sockets ou processos dos providers.
- Nenhuma troca de modelo ocorre implicitamente durante uma inferência.
- Falhas não geram fallback silencioso para outro backend ou modelo.
- Operações repetidas precisam ser seguras por chave de idempotência.
- Tokens e credenciais nunca aparecem em respostas destinadas ao LLM, histórico,
  métricas públicas ou logs comuns.
- O Cockpit deve distinguir estado desejado, estado de carregamento, estado
  ativo e estado efetivamente usado numa requisição.

## 3. API e autenticação

Base URL padrão do Cockpit:

```text
http://127.0.0.1:8765
```

Configuração do cliente:

- `COCKPIT_BASE_URL`: URL configurável, sem segredo;
- `COCKPIT_API_TOKEN`: token fornecido por ambiente ou secret store;
- timeout separado para health, consulta, ativação, inferência e jobs.

Requisitos:

- aceitar `Authorization: Bearer <token>`;
- retornar `401` para token ausente ou inválido;
- retornar `403` para operação não autorizada;
- retornar `429` quando houver limite ou fila cheia;
- retornar `503` quando o serviço estiver indisponível;
- incluir `request_id` em todas as respostas e logs correlacionáveis;
- não registrar o header `Authorization`.

## 4. Endpoints mínimos

### 4.1 Health

```http
GET /health
```

Resposta mínima:

```json
{
  "status": "ok",
  "service": "master-cockpit",
  "api_version": "1",
  "request_id": "..."
}
```

`200` indica apenas que a API está viva. Não implica que algum modelo esteja
ativo ou pronto para inferência.

### 4.2 Registry de modelos

```http
GET /v1/model-registry
GET /v1/models
```

O registry deve expor identidade lógica e metadados operacionais sem expor
segredos ou exigir conhecimento de caminhos locais.

Exemplo:

```json
{
  "data": [
    {
      "id": "qwen-coder-next-80b-q4km",
      "revision": "2026-12-01",
      "alias": "qwen-coder-next",
      "provider": "llama_cpp",
      "context_window": 262144,
      "capabilities": {
        "tools": true,
        "vision": false,
        "reasoning": true
      },
      "availability": "available",
      "activation_state": "inactive",
      "effective": false
    }
  ],
  "request_id": "..."
}
```

Estados possíveis de disponibilidade:

- `registered`: conhecido pelo Cockpit;
- `available`: pode ser ativado;
- `loading`: ativação em andamento;
- `active`: runtime ativo;
- `draining`: não aceita novas requisições;
- `unavailable`: não pode ser usado;
- `failed`: última ativação falhou.

`GET /v1/models` deve manter formato OpenAI-compatible. O registry detalhado
é a fonte de capacidades, revisão e estado operacional.

### 4.3 Serviços e hardware

```http
GET /v1/services
GET /v1/hardware
```

Esses endpoints devem retornar estado resumido e seguro. Não devem permitir
comandos, shell, caminhos arbitrários ou alteração de configuração.

### 4.4 Ativação de modelo

```http
POST /v1/model-activations
```

Requisição:

```json
{
  "model_id": "qwen-coder-next-80b-q4km",
  "revision": "2026-12-01",
  "reason": "conversation-turn",
  "idempotency_key": "conversation:abc:turn:def:model:ghi"
}
```

Resposta inicial:

```json
{
  "operation_id": "op_123",
  "status": "accepted",
  "model_id": "qwen-coder-next-80b-q4km",
  "requested_revision": "2026-12-01",
  "request_id": "..."
}
```

Regras:

- mesma `idempotency_key` deve retornar a mesma operação;
- não iniciar uma segunda ativação conflitante;
- não descarregar um modelo enquanto houver requisições protegidas;
- não reportar `active` antes do health check do runtime;
- falha deve preservar o modelo anterior se ele ainda estiver saudável;
- a ativação não deve manter uma requisição de inferência bloqueada.

### 4.5 Operações assíncronas

```http
GET /v1/operations/{operation_id}
```

Resposta:

```json
{
  "id": "op_123",
  "type": "model_activation",
  "status": "running",
  "progress": 0.72,
  "model_id": "qwen-coder-next-80b-q4km",
  "started_at": "...",
  "finished_at": null,
  "error": null,
  "request_id": "..."
}
```

Estados: `queued`, `running`, `succeeded`, `failed`, `cancelled`.

### 4.6 Inferência

```http
POST /v1/chat/completions
```

Deve aceitar o formato OpenAI necessário ao LangChain, incluindo:

- mensagens multimodais conforme capacidades declaradas;
- tool calls e tool results;
- streaming;
- `temperature`, `max_tokens` e demais parâmetros permitidos;
- `model` como ID lógico, nunca como caminho de arquivo;
- `revision` ou mecanismo equivalente para fixar identidade efetiva.

Headers recomendados:

```http
X-Request-ID: harness-turn-123
Idempotency-Key: harness-turn-123-attempt-1
```

Resposta deve informar, quando disponível:

- `request_id`;
- modelo solicitado;
- modelo efetivamente usado;
- revisão efetiva;
- tokens de entrada, saída e cache;
- latência e estado de streaming.

Não repetir automaticamente uma inferência depois de timeout ambíguo. O cliente
deve consultar o estado por `request_id` quando o contrato oferecer essa
possibilidade, ou marcar o resultado como desconhecido.

## 5. Controle de identidade e concorrência

Cada requisição de inferência deve ser associada a:

- `conversation_id`;
- `turn_id`;
- `model_id` solicitado;
- revisão solicitada;
- modelo e revisão efetivamente usados;
- `request_id`;
- chave de idempotência.

O Cockpit deve rejeitar ou responder explicitamente quando não puder cumprir a
identidade solicitada. Nunca substituir silenciosamente por outro modelo.

O Cockpit controla os leases internos de runtime e GPU. O Harness não adquire
GPU diretamente. Caso seja necessário um lease de intenção por turno, ele deve
ser separado do lease de inferência e liberado antes de aguardar ativação ou
jobs externos.

## 6. Erros estruturados

Formato recomendado:

```json
{
  "error": {
    "code": "MODEL_NOT_READY",
    "message": "O modelo solicitado ainda está carregando.",
    "retryable": true,
    "operation_id": "op_123",
    "request_id": "..."
  }
}
```

Códigos mínimos:

- `COCKPIT_UNAVAILABLE`;
- `AUTHENTICATION_FAILED`;
- `MODEL_NOT_FOUND`;
- `MODEL_NOT_READY`;
- `MODEL_REVISION_MISMATCH`;
- `CAPABILITY_UNSUPPORTED`;
- `CONTEXT_LIMIT_EXCEEDED`;
- `RESOURCE_BUSY`;
- `RATE_LIMITED`;
- `AMBIGUOUS_REQUEST`;
- `OPERATION_FAILED`.

## 7. Jobs externos

Quando habilitado:

```http
POST /v1/jobs
GET /v1/jobs/{job_id}
POST /v1/jobs/{job_id}/cancel
```

Requisitos:

- schemas estritos e limites de tamanho/tipo;
- nenhum shell ou URL arbitrária fornecida pelo LLM;
- correlação com conversa e turno;
- estado `accepted` não significa execução concluída;
- artefatos devem possuir hash, tipo, tamanho e origem;
- o Harness só publica artefatos após validação;
- cancelamento deve ser autorizado e idempotente;
- a inferência deve terminar antes de o Cockpit liberar recursos para job
  incompatível.

## 8. Observabilidade

O Cockpit deve produzir logs estruturados com:

- timestamp;
- request/operation/job ID;
- identidade do modelo;
- estado anterior e novo;
- latência;
- tokens conhecidos;
- erro estruturado;
- motivo de ativação ou encerramento.

Tokens ausentes devem permanecer desconhecidos, não zero. Streaming e retries
não podem duplicar uma medição física.

## 9. Segurança

- Bind local por padrão.
- TLS ou túnel seguro quando acessado remotamente.
- Allowlist de modelos, providers e capacidades.
- Validação de todos os schemas no servidor.
- Sem exposição de caminhos host, tokens, PIDs ou comandos.
- Sem execução de shell por endpoints REST.
- Auditoria de ativações, cancelamentos e alterações de estado.
- Limites de payload, tempo, concorrência e tamanho de artefatos.

## 10. Testes de aceitação

O núcleo do Cockpit só deve ser considerado pronto após:

1. health, autenticação e erros estruturados testados;
2. discovery OpenAI e registry detalhado consistentes;
3. ativação idempotente e operação assíncrona testadas;
4. ativação concorrente conflitante rejeitada ou serializada;
5. inferência com tool calling, streaming e usage testada;
6. revisão incorreta rejeitada sem fallback;
7. timeout ambíguo não repetido automaticamente;
8. Cockpit offline diagnosticado sem acessar provider diretamente;
9. jobs externos correlacionados e artefatos validados;
10. testes confirmando que o Harness não conecta diretamente a `8080`, não
    cria `llama-server` e não acessa caminhos de GGUF;
11. smoke test real com pelo menos um modelo ativo;
12. logs e métricas contendo identidade efetiva e IDs de correlação.

Mocks podem validar o cliente e o contrato, mas não substituem o teste real de
inferência para declarar integração operacional.

## 11. Entregas do núcleo

- OpenAPI versionada;
- fixtures de respostas e erros;
- servidor REST do Cockpit;
- armazenamento de operações e idempotência;
- controlador de runtime/modelos;
- gateway de inferência OpenAI-compatible;
- autenticação e auditoria;
- testes unitários, de contrato, concorrência e integração;
- documentação de operação e recuperação;
- changelog com compatibilidade e limitações.

## 12. Critério de prontidão para o Harness

O Qwen Harness só deve migrar para o modo Cockpit quando todos os endpoints
necessários estiverem reais e testados. Durante o desenvolvimento, mocks devem
ser explicitamente identificados como mocks.

Após o cutover:

- a Harness não inicia nem acessa `llama.cpp`;
- o Cockpit é o único owner do modelo e da GPU;
- falha do Cockpit interrompe novas inferências de modo explícito;
- histórico, artefatos e tarefas continuam acessíveis;
- rollback exige coordenação operacional explícita e não fallback automático.
