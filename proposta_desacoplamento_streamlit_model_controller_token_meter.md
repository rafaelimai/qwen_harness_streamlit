# Harness — desacoplamento do Streamlit, coordenação de turnos, múltiplos modelos e Token Meter

**Versão:** 0.1 — proposta arquitetural para discussão e devolutiva ao Codex
**Data:** 28/11/2026
**Projeto:** `rafaelimai/qwen_harness_streamlit`
**Natureza:** especificação e critérios de aceite; **não autoriza implementar tudo de uma vez**.

## 1. Motivação

A interface atual executa o LangGraph diretamente durante o ciclo de vida de uma sessão Streamlit. Na prática, trocar de conversa enquanto uma inferência está em andamento pode interromper a execução ou deixar progresso não persistido. A solução não é aumentar o número de abas nem apenas adicionar slots ao `llama-server`.

Queremos permitir que:

1. Uma conversa continue executando quando o usuário muda para outra, recarrega a página ou fecha o navegador.
2. Conversas diferentes possam usar modelos diferentes sem depender das configurações do Streamlit.
3. Um modelo seja trocado para **turnos futuros**, sem modificar silenciosamente turnos já iniciados.
4. O sistema escolha entre carregar modelos sob demanda, alternar modelos ou servir inferências simultâneas, conforme recursos disponíveis.
5. O consumo de tokens seja medido no backend por chamada, turno, tarefa, ciclo, conversa, modelo e total da harness.
6. Persistência, idempotência, segurança, validação e recuperação existentes não sejam enfraquecidas.

### Fora do escopo inicial

- Criar um novo servidor de inferência, tokenizer ou substituto do router do `llama.cpp`.
- Prometer paralelismo real de GPU com hardware insuficiente.
- Dividir automaticamente um único agente entre vários modelos, ou automatizar seleção de modelo por subtarefa.
- Implantar Redis, Kubernetes, múltiplas máquinas, autenticação multiusuário ou um *billing system*.
- Implementar orçamento rígido de tokens antes de termos medições consistentes.

## 2. Situação atual e pontos de integração

*Referência: estrutura pública da branch `main` consultada em 28/11/2026; comparar com o código local antes de editar.*

| Arquivo / componente | Situação observada | Adaptação sugerida |
|---|---|---|
| `app.py` | Chama `build_agent()` e percorre `graph.stream()` dentro da renderização Streamlit | Deixar de executar turnos; submeter comandos e ler projeções persistidas |
| `app.py` + `storage.py` | Histórico em `st.session_state.messages` e `conversation.json`; `save_messages()` substitui arquivo | SQLite transacional como fonte de verdade, com revisão/ordem por conversa; JSON apenas migração/exportação |
| `agente.py` | `build_agent(root, base_url, model, ...)` recebe endpoint e modelo diretamente | Injetar cliente/adapter de inferência resolvido pelo backend, com identidade de modelo fixada por turno |
| `agente.py` | `run_python` enfileira, entrega `job_id` e encerra o turno para a UI | Retomada gerenciada por `Turn Coordinator`, sem mensagem humana sintética |
| `jobs.py` | Fila SQLite, `session_id`, *claim* atômico, token por tentativa e lease | Preservar; adicionar barreira de publicação/integração com evento de continuação |
| `worker.py` | Docker, logs/artefatos por tentativa e atualização condicional pelo token ativo | Não acoplar à interface/modelo; publicar resultado pronto apenas depois da evidência relevante |
| `validation.py` | Contratos e decisões preservados em log SQLite separado | Disponibilizar prontidão/coerência da avaliação para continuação sem falsificar `VERIFIED` |
| `iniciar_modelo.sh` | Inicia um único GGUF com alias `qwen` em `127.0.0.1:8080` | Tornar modo router configurável, com fallback para servidor de modelo único |
| `iniciar_tudo.sh` | Orquestra modelo, worker e Streamlit via `tmux` | Adicionar serviços independentes de coordenação/controle; checagem de saúde e inicialização idempotente |

A implementação local pode já conter partes do coordenador e da observabilidade discutidos anteriormente. **Não reimplementar mecanismos já presentes sem verificar seu contrato.**

## 3. Decisões previamente estabelecidas a preservar

1. **SQLite continua sendo a base inicial** para persistência, fila e coordenação. Não introduzir Redis sem necessidade demonstrada.
2. **Um turno conversacional ativo por conversa**, com lock/lease e *fencing*; conversas diferentes podem avançar concorrentemente, sujeitas à capacidade de inferência.
3. **Idempotência de efeitos persistidos**, não promessa de chamada à LLM exatamente uma vez: a inferência pode ser repetida após falha, mas uma única resposta definitiva deve ser aceita por turno lógico.
4. **`ContinuationRequest` e outbox durável:** evento terminal de job gera, no máximo, uma continuação lógica, quando o resultado já estiver pronto.
5. **`JOB_RESULT_AVAILABLE` é entrada estrutural**, não `HumanMessage` artificial.
6. **Nova mensagem humana anterior ao *claim* da continuação tem prioridade**, sem perder nem sobrescrever eventos; ordem registrada de forma durável.
7. Na continuação, o agente **pode criar novas tarefas necessárias ao objetivo**, respeitando a política de segurança e aprovações; *retry* não pode duplicar operações já autorizadas/executadas.
8. `PARTIALLY_VERIFIED` e `UNVERIFIED` não bloqueiam automaticamente a retomada, mas continuam explicitamente incompletos. `VERIFIED` exige aceitação de **todos** os critérios obrigatórios. Decisões humanas autorizadas e *overrides* continuam auditáveis.
9. O sistema deve distinguir **liveness, atividade e progresso**, com incidentes e diagnósticos independentes do Streamlit.
10. O isolamento de *workspaces*, os limites de Docker, a proteção de caminhos e a separação entre execução e validação permanecem.

## 4. Arquitetura proposta

```mermaid
flowchart TB
    UI[Streamlit: apresentação e entrada] -->|submete mensagem / seleciona modelo| DB[(SQLite: conversas, turnos, outbox, medição)]
    DB <--> TC[Turn Coordinator]
    TC --> AG[LangGraph / Agent Runtime]
    AG --> MC[Model Controller: catálogo, admissão, roteamento, medição]
    MC --> LR[llama.cpp router / API compatível]
    LR --> M1[Modelo A]
    LR --> M2[Modelo B]
    AG --> JQ[JobStore / Job Scheduler]
    JQ --> WK[Workers Docker]
    WK --> VAL[Validação e artefatos]
    VAL -->|resultado pronto| DB
    DB -->|projeções, eventos e métricas| UI
    OBS[Supervisor independente] --> DB
    OBS -. observa .-> TC
    OBS -. observa .-> MC
    OBS -. observa .-> WK
```

**Separação de responsabilidades:**

- **Streamlit:** apresenta conversas, progresso, métricas, seleção de modelo e autorizações humanas; não executa `graph.stream()`.
- **Turn Coordinator:** controla a ordem das mensagens, a execução lógica de turnos, *claim*, *fencing*, continuação, cancelamento e recuperação.
- **Agent Runtime / LangGraph:** produz raciocínio e chamadas de ferramentas dentro das permissões recebidas; não controla processos do `llama.cpp` nem grava livremente em histórico compartilhado.
- **Model Controller:** resolve `model_id`, verifica disponibilidade, aplica políticas de admissão/prioridade, encaminha inferências e registra consumo. Não é fonte de verdade da conversa.
- **llama.cpp router:** mecanismo de carga/descarga e execução concreta de modelos; evitar duplicar funções existentes.
- **Jobs/Workers/Validation:** preservam os protocolos de execução, *fencing*, artefatos e avaliação.
- **Supervisor:** registra *health*, ausência de progresso, incidentes e snapshots sem depender da UI nem do worker bloqueado.

## 5. Contrato de mensagens e coordenação

### 5.1 Envio de uma mensagem

1. Streamlit envia `SubmitUserMessage(session_id, client_message_id, payload)` ao backend.
2. Backend valida a conversa e persiste mensagem e intenção de turno atomicamente; `client_message_id` evita duplicação por clique/reenvio.
3. Turn Coordinator reivindica o turno com token/revisão de autoridade.
4. Configuração de modelo é **fixada para esse turno** (`model_id`, opções, versão de configuração). Alterações feitas na UI não mudam uma inferência iniciada.
5. Agent Runtime trabalha fora do processo Streamlit e publica eventos/progresso duráveis.
6. Resultado definitivo + resolução do turno são confirmados numa operação transacional protegida por *fencing*.
7. UI consulta o estado persistido em intervalos adequados e renderiza sem assumir propriedade da execução.

### 5.2 Retomada após job

- Não acordar a conversa só porque `jobs.status = succeeded/failed`.
- Primeiro tornar visível uma condição **`RESULT_READY`**, com artefatos/manifesto e estado da validação observáveis; preservar situações de validação inconclusiva como tal.
- Como `jobs.sqlite3` e `validation.sqlite3` são separados, explicitar **reconciliação** para falhas entre gravações. Só a transição de publicação da prontidão e sua outbox devem compartilhar fronteira transacional.
- Enfileirar `ContinuationRequest` idempotente com `trigger = JOB_RESULT_AVAILABLE`, `job_id`, versão de resultado e `session_id`.
- Se dois jobs terminarem simultaneamente, preservar ambos; o coordenador serializa ou consolida eventos sem executar dois turnos concorrentes da mesma conversa.

### 5.3 Troca de conversa e desconexão

- A UI não pode cancelar inferência por rerun, mudança de aba ou perda de WebSocket.
- A conversa A continua mesmo que usuário esteja na B, inclusive se o navegador estiver fechado.
- Dois clientes exibindo a **mesma** conversa recebem a mesma sequência persistida e não podem sobrescrevê-la com cópias antigas em memória.
- `conversation.json` pode permanecer apenas como exportação/compatibilidade, não como arquivo compartilhado gravado por dois processos.

### 5.4 Persistência e deduplicação

Aplicar identificadores explícitos a `message_id`, `turn_id`, `continuation_id`, `llm_call_id` e `tool_operation_id`. A chave idempotente da operação com efeito colateral deve ser estável entre tentativas de geração, e não derivada exclusivamente de um novo `tool_call_id` aleatório.

O *fencing* deve proteger o **commit** de respostas, artefatos e transições que alterem a conversa. Cancelar uma inferência antiga é desejável, mas não substitui a checagem de autoridade na persistência.

## 6. Model Controller: contrato mínimo

Interface interna proposta (não uma API que já exista no projeto):

```python
list_models() -> list[ModelDescriptor]
get_model_status(model_id: str) -> ModelStatus
submit_inference(turn_id: str, model_id: str, request: InferenceRequest) -> InferenceHandle
get_inference_status(llm_call_id: str) -> InferenceStatus
cancel_inference(llm_call_id: str) -> CancelResult
```

`submit_inference` pode encapsular uma chamada síncrona inicial ou um fluxo de eventos; não exige inventar de imediato uma segunda fila geral se o Turn Coordinator já fornece admissão suficiente.

### 6.1 Catálogo e configuração

Cada `ModelDescriptor` contém no mínimo:

- `model_id` estável e legível, único na harness;
- endpoint/backend (router ou API compatível);
- localização e identidade do modelo: nome, digest/revisão GGUF quando possível;
- capacidades declaradas: ferramentas, contexto, visão etc. (testar, não presumir);
- configuração por modelo: contexto, offload, threads, limites de saída e política de admissão;
- estado observado: `AVAILABLE`, `LOADING`, `READY`, `BUSY`, `UNAVAILABLE` (projeção de observabilidade, não verdade sobre sucesso do turno).

**A seleção é persistida na conversa, mas copiada imutavelmente para cada turno.** Em retomadas, usar configuração e modelo fixados pela tentativa/turno, salvo decisão explícita e auditável de *fallback*.

### 6.2 Políticas de execução

Distinguir, sem misturar:

- **Vários modelos configurados:** ambos disponíveis no catálogo.
- **Troca sob demanda:** por exemplo, `models-max = 1`; mudança envolve carga/descarga e espera.
- **Residência simultânea:** `models-max >= 2` somente com memória suficiente.
- **Inferência simultânea:** exige slots e recursos disponíveis; dois modelos residentes não implicam que duas inferências terão desempenho bom.

Política inicial sugerida para o homelab: **um modelo carregado por vez**, fila previsível, sem preempção de inferência ativa e com possibilidade de evoluir para dois quando RAM/VRAM e throughput forem medidos. A RTX 3060 12 GB, se instalada e configurada, não garante espaço para dois modelos grandes mais KV caches.

### 6.3 Integração ao `llama.cpp`

A documentação oficial recente oferece modo router, incluindo `--models-dir`, `--models-preset`, `--models-max` e opções de margem de memória. Preferir esse recurso à implementação própria de carregamento/descarregamento. Confirmar **versão do executável local** e suporte com `llama-server --help`; não assumir que flags recentes existem no build instalado.

Exemplo exploratório, **não executar sem validar paths/versão/configurações**:

```bash
llama-server \
  --models-preset /CAMINHO/models.ini \
  --models-max 1 \
  --host 127.0.0.1 --port 8080
```

O arquivo de presets deve ser construído conforme a documentação da versão instalada. Um *fallback* temporário é continuar no servidor de modelo único e permitir seleção apenas dentre endpoints realmente disponíveis.

Registrar períodos de carregamento e falta de capacidade como `WAITING_FOR_MODEL`/`LOADING_MODEL` ou equivalentes observacionais, distinguindo-os de `STALLED` da LLM.

## 7. Token Meter — parte integrante da arquitetura

### 7.1 Objetivo

Medição **passiva e persistida**, independente de Streamlit, que responda:

- Quantos tokens de **entrada**, **saída** e **cache** foram consumidos em uma chamada, turno, job/tarefa, ciclo, agente, modelo, conversa e no total da harness?
- Quanto tempo foi gasto em fila, carregamento de modelo, processamento do prompt e geração?
- Qual foi a velocidade observada de geração (*tokens/s*) e de processamento do prompt, quando disponível?
- Qual é o consumo acumulado versus a **ocupação atual do contexto**? Não são a mesma métrica.
- Quanto foi gasto em tentativas/retries, inclusive em chamadas não aproveitadas como resposta final?

**Token Meter ≠ tokens de execução de workers.** `execution_token`/`active_token` é um mecanismo de *fencing*; `input_tokens`/`output_tokens` mede consumo de inferência.

### 7.2 Ponto de captura

A contabilização deve ocorrer no adapter/model client usado pelo Agent Runtime (ou no Model Controller), capturando **todas** as invocações — incluindo revisores de segurança, planejamento, validação semântica, análise de resultados e continuações, não apenas a resposta de chat principal.

Não contabilizar por renderização no Streamlit, por tamanho de texto salvo ou pela contagem de eventos de streaming.

Se o endpoint retornar uso no objeto `usage` e/ou tempos próprios do `llama.cpp`, preservar medições com sua **proveniência**. Na ausência de um contador confiável, registrar `UNKNOWN`/`null` (ou estimativa expressamente identificada), nunca `0` como se a chamada não tivesse consumido tokens.

### 7.3 Contrato lógico `LLMUsageEvent`

```json
{
  "event_id": "usage_evt_...",
  "llm_call_id": "llm_call_...",
  "attempt_id": "llm_attempt_...",
  "session_id": "conversation_...",
  "turn_id": "turn_...",
  "task_id": null,
  "cycle_id": null,
  "agent_id": "main_agent",
  "model_id": "qwen-coder",
  "model_revision": "digest-or-null",
  "purpose": "agent_response",
  "status": "COMPLETED",
  "input_tokens": 1800,
  "output_tokens": 240,
  "cached_input_tokens": 600,
  "queue_ms": 100,
  "model_load_ms": 0,
  "prompt_eval_ms": 1200,
  "generation_ms": 2000,
  "elapsed_ms": 3500,
  "context_tokens_observed": 1800,
  "usage_source": "provider",
  "recorded_at": "2026-11-28T13:00:00Z"
}
```

Valores ilustrativos. `null` significa desconhecido; não interpretar como zero. `cached_input_tokens` deve ser tratado como **subconjunto** do input quando o provedor assim o definir, e não somado novamente ao total.

Uma tentativa de inferência repetida após crash pode ter *usage event* próprio. `turn_id` permanece lógico; `llm_call_id`/`attempt_id` permitem contabilizar **todas as chamadas físicas**, sem duplicar a mesma medição entregue novamente.

### 7.4 Garantias de contabilização

- Deduplicar eventos pelo identificador físico da medição, com restrição única no banco.
- Não confundir **resposta definitiva única** com **consumo único**: duas chamadas reais após retry devem ser contadas duas vezes, quando observáveis.
- Se o processo morrer após receber tokens mas antes de gravar as métricas, não afirmar total exato. Registrar tentativa de uso com estado `UNKNOWN`/`INCOMPLETE` e explicar a lacuna.
- Para streaming, gravar resultado consolidado ao completar e, quando possível, checkpoints parciais; não incrementar *counters* duas vezes ao reprocessar chunks.
- Distinguir `input_tokens`, `output_tokens`, `cached_input_tokens`, `total_tokens` e `context_occupancy`; especificar claramente definições da fonte e diferenças de tokenizer entre modelos.
- `tokens/s`: informar base de cálculo (somente tempo de geração, ou tempo total). Evitar apresentar um número sintético enganoso.
- Uso por `task_id` é um vínculo causal aos turnos/chamadas daquela tarefa, **não** a contagem de tokens de um script Docker que não chama LLM.
- Estimativa financeira de economia versus API é opcional, com tabela de tarifas parametrizada e data de referência; **não** tratar custo equivalente como gasto monetário real de inferência local.

### 7.5 Visões da interface

1. **Por conversa:** input/output/total, cache, chamadas, tempo, modelo atual e total por modelo.
2. **Por tarefa/ciclo:** consumo associado, retries, tempo total, fases de espera e relação com o status de validação.
3. **Global:** acumulado da harness e evolução ao longo do tempo, com filtros por modelo e período.
4. **Por inferência:** duração de fila/carregamento/prompt/geração, velocidade e se uso é medido ou estimado.
5. **Alertas:** ausência de métricas, contexto próximo do limite e anomalia de consumo, sem criar mensagens artificiais para a LLM.

O Streamlit exibe **projeções derivadas do banco**, com atualização periódica. Não é fonte de verdade das métricas.

### 7.6 Token Budget — etapa posterior

Separar subsistema futuro de orçamento por turno/ciclo/conversa/modelo, com alertas configuráveis (ex.: 80%) e bloqueio **antes de iniciar nova inferência** ao exceder limite (ex.: 100%). O comportamento de uma requisição já ativa e a política de exceções exigem decisão separada.

A interrupção por orçamento deve levar a `BUDGET_EXHAUSTED`/estado equivalente e **nunca** promover tarefa incompleta a `VERIFIED`. Os limites devem ser por política explícita, não arbitrários dentro da LLM.

## 8. Esquema de persistência — entidades lógicas

As tabelas exatas e sua normalização cabem à análise do Codex; contratos mínimos:

| Entidade | Chave e campos fundamentais | Requisito |
|---|---|---|
| `conversation` | `session_id`, `revision`, `selected_model_id` | Configuração persistente e CAS |
| `conversation_message` | `message_id`, `session_id`, `sequence`, `role`, `payload`, `turn_id` | Escrita imutável/deduplicada, ordem única por conversa |
| `turn` | `turn_id`, `session_id`, `status`, `model_id`, `config_snapshot`, `fencing_token` | Um turno ativo por conversa, *commit* autorizado |
| `continuation_outbox` | `continuation_id`, `trigger_id`, `session_id`, `status` | Deduplicação e reentrega segura |
| `model_catalog` | `model_id`, `backend`, `capabilities`, `config`, `revision` | Identidade estável e configuração versionada |
| `inference_request` | `llm_call_id`, `turn_id`, `model_id`, `status`, `attempt_id`, tempos | Diagnóstico e deduplicação |
| `llm_usage_event` | `event_id`, `llm_call_id`, `attempt_id`, `usage`, `source` | Append-only/idempotente, análise agregada |

Reutilizar o *event store* existente onde fizer sentido. Evitar transação distribuída ilusória entre `jobs.sqlite3`, `validation.sqlite3`, arquivos e servidor de inferência; usar fronteiras explícitas de confirmação e reconciliação.

## 9. Supervisão e diagnóstico

- Monitorar **turnos de LLM** e **workers Docker** separadamente.
- Registrar `last_heartbeat`, `last_activity_at`, `last_progress_at` (quando mensuráveis), fila, carregamento, consumo de tokens e duração.
- Distinguir `WAITING_FOR_MODEL`, `WAITING_FOR_USER`, `RUNNING`, `SUSPECTED_STALL`, `STALLED`, `RECOVERING` conforme contrato já especificado; evitar multiplicar estados terminais inconsistentes.
- Após limite configurável sem progresso, coletar snapshot estruturado (processo, slot, modelo, tempo, fila, RAM/VRAM, logs filtrados, estado DB, última atividade e razão do alerta).
- Persistir incidente e mostrar aviso na **conversa**, não somente na aba Tarefas. Evitar repetir dumps incessantemente.
- Captura de logs e diagnósticos deve redigir prompts sensíveis, segredos, headers de autorização e dados privados. Não executar comandos Docker arbitrários a pedido da LLM.

## 10. Plano de implementação incremental

### Fase 0 — Reconciliação com código local

- Inspecionar branch atual, testes, migrações já aplicadas, novo `turn_coordinator.py` se existir e as especificações anteriores.
- Identificar precisamente o que foi implementado versus o que é apenas design.
- Medir modelo e desempenho atuais para registrar *baseline*.

### Fase 1 — Backend conversacional independente

- Armazenamento transacional/versionado de mensagens.
- Todos os turnos (humanos e automáticos) executados pelo coordenador, não pelo Streamlit.
- Lock/*fencing* por conversa, outbox, checkpoint/commit e *fault injection*.
- UI de leitura por polling, mensagens e status atualizados sem reexecutar o agente.

**Aceite:** iniciar conversa A, trocar para B e fechar navegador sem interromper A; reabrir e observar progresso íntegro.

### Fase 2 — Model Controller mínimo, modelo único

- Adapter único para inferência com `model_id`, telemetria e erros normalizados.
- Inicialmente reutilizar o `llama-server` de modelo único para não misturar mudanças.
- Catalogar um modelo e fixar sua identidade por turno; registrar `llm_call_id`.

**Aceite:** comportamento funcional idêntico ao atual, mas sem endereço/alias determinado pela sessão Streamlit.

### Fase 3 — Token Meter passivo

- Gravar `llm_usage_event` por chamada, agregar por turno/tarefa/ciclo/conversa/modelo/global.
- Mostrar consumo no chat e painel, inclusive chamadas auxiliares, retries e ausência de dados.
- Separar medição de tokens de métricas de contexto e tempo de fila.

**Aceite:** totais reproduzíveis após reinício e deduplicação de eventos, sem dupla contagem.

### Fase 4 — Router multimodelo

- Atualizar/validar build local do `llama.cpp`, habilitar presets e *model catalog*.
- Começar com `models-max = 1` e dois modelos cadastrados; testar troca sob demanda sem perder estado de conversas.
- Medir custo de carga, memória e throughput; só então considerar dois residentes/inferências concorrentes.

**Aceite:** conversa A usa modelo A; conversa B usa B; cada turno registra seu modelo real; troca de conversa não interrompe trabalho.

### Fase 5 — Políticas avançadas (posterior)

- Prioridades por conversa, admissão por VRAM/RAM, *fallback* explícito, Token Budget e modelos diferentes por papel/agente.
- Somente introduzir após métricas demonstrarem necessidade.

## 11. Testes de aceitação — mínimos

| ID | Cenário | Condição de aprovação |
|---|---|---|
| T01 | Gerar resposta em A e trocar para B | A não é cancelada, e seu histórico permanece íntegro |
| T02 | Fechar navegador durante geração | Backend conclui ou registra falha independentemente da UI |
| T03 | Duas abas acessando a mesma conversa | Mensagens preservadas em ordem, sem *lost update* |
| T04 | Mensagem humana durante continuação pendente | Ordem registrada; mensagem priorizada se anterior ao *claim* |
| T05 | Dois jobs da mesma conversa terminam juntos | Um único turno ativo; eventos preservados |
| T06 | Evento terminal entregue em duplicidade | Uma `ContinuationRequest` lógica |
| T07 | Crash após resposta LLM antes do commit | Pode repetir inferência, mas há uma resposta definitiva única |
| T08 | Crash depois de tool call com efeitos | Não duplica job/efeito só por retry do turno |
| T09 | Artefato publicado antes da validação | Não dispara continuação prematura; reconcilia após crash |
| T10 | Dois modelos cadastrados, limite de 1 residente | Alternância correta e espera explícita, sem descarregar modelo ativo abruptamente |
| T11 | Modelos A e B em conversas diferentes | Respostas e métricas atribuídas ao `model_id` correto |
| T12 | Usuário muda modelo com turno em execução | Turno atual mantém modelo fixado; próximo usa seleção nova |
| T13 | Reentrega do mesmo evento de uso | Total de tokens permanece estável |
| T14 | Retry que causa duas chamadas físicas à LLM | Ambas contabilizadas se observadas; só uma resposta definitiva |
| T15 | API não retorna contagem de tokens | Uso marcado desconhecido, nunca falsificado como zero |
| T16 | Tokens em cache reportados | Subconjunto contado corretamente, sem duplicação |
| T17 | Qwen ocioso, outro modelo carregando | Diferenciar fila/carregamento de `STALLED` |
| T18 | Supervisor gera incidente sem UI aberta | Snapshot persistido e aviso aparece ao reabrir |
| T19 | Continuação com `PARTIALLY_VERIFIED` | Prossegue com ressalva explícita, sem promoção a `VERIFIED` |
| T20 | Regressão de segurança | Políticas de aprovação, Docker e *fencing* existentes preservadas |

Usar *fakes* de modelos, relógios injetáveis e pontos controlados de *fault injection* para testes determinísticos; reservar teste real com Qwen e Docker para integração final.

## 12. Pontos em aberto — **não decidir silenciosamente**

1. **Fonte de uso de tokens:** quais campos estão disponíveis com a versão concreta do `llama.cpp` e com `ChatOpenAI/LangChain` usados localmente? Como capturar streaming e chamadas auxiliares?
2. **Persistência de medição durante crashes:** qual perda máxima aceitável de dados quando a requisição ao modelo terminou, mas a medição não foi gravada?
3. **Número de inferências concorrentes:** um modelo/slot, múltiplos slots ou duas instâncias/modelos? Definir depois de medir hardware e throughput.
4. **Política de prioridade:** FIFO global, prioridade humana ou alternância justa entre conversas? Evitar *starvation*.
5. **Troca de modelo enquanto ocupado:** aguardar, rejeitar seleção ou aceitar solicitação para próximo turno? Recomenda-se não preemptar inferências ativas.
6. **Fallback entre modelos:** proibido por padrão ou permitido sob consentimento explícito? Como registrar diferenças de capacidades e tokenizer?
7. **Configuração do router:** presets concretos, caminhos GGUF, flags suportadas no build, memória disponível, limites de contexto por modelo e compatibilidade de tool calling.
8. **Política de contexto:** truncamento, sumarização, limite ou bloqueio; o *Token Meter* mede, mas não resolve sozinho saturação de contexto.
9. **Budget futuro:** limites por escopo, alertas, comportamento após 100%, exceções autorizadas e tratamento de chamadas em curso.
10. **Ingestão de mensagens simultâneas e checkpoints:** especificar algoritmo de ordenação e migração reversível do `conversation.json`.
11. **Fronteira `RESULT_READY`:** como reconciliar bancos distintos e artefatos de filesystem após crash.
12. **Diagnóstico/privacidade:** campos de logs e snapshots, retenção, limpeza, redaction e limites de armazenamento.
13. **Operação do serviço:** reinício/supervisão via tmux inicialmente, ou `systemd` futuro; checagem de saúde e encerramento gracioso.
14. **Política de quotas internas por conversa:** se necessário, limitar fila/inferência de uma conversa para não monopolizar o homelab.
15. **Compatibilidade de provedores:** manter adapter aberto a outras APIs compatíveis sem assumir todos os recursos específicos do `llama.cpp`.

## 13. Instruções para o Codex

1. **Antes de alterar código**, comparar esta proposta com o estado real da branch local e documentos anteriores (`contrato_validacao_maquina_estados_harness.md`, propostas de tokens de execução e supervisão, e decisões de continuidade/idempotência).
2. Produzir mapa do código existente, dependências, migrações e lacunas. **Não declarar funcionalidades implementadas apenas porque constam neste MD.**
3. Propor arquitetura mínima e etapas pequenas com testes de regressão e contratos de compatibilidade.
4. Validar se o build local de `llama-server` possui router e identificar exatamente os endpoints/campos de `usage` disponibilizados; documentar limitações.
5. Preservar sem regressão: SQLite, Docker isolado, autorização humana, artefatos versionados, *fencing* de worker, validação totalidade-ou-nada e overrides auditáveis.
6. Não trocar todas as camadas de uma vez. Entregar primeiro persistência/turnos independentes; depois adapter de modelo; depois medição; e só então multimodelo.
7. Não introduzir respostas humanas fictícias, não promover validação parcial a sucesso e não duplicar operações em retries.
8. Devolver **pontos em aberto**, decisões técnicas propostas e casos de teste antes de implementar etapas irreversíveis.

## 14. Referências técnicas

- [llama.cpp — documentação oficial do servidor e router](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)
- [llama.cpp — gestão de modelos (ggml-org)](https://huggingface.co/blog/ggml-org/model-management-in-llamacpp)
- [Repositório da harness](https://github.com/rafaelimai/qwen_harness_streamlit)

## 15. Decisões ratificadas em 28/11/2026

Estas decisões encerram os pontos anteriormente deixados para escolha. Mudanças futuras
devem ser explícitas e auditáveis.

1. Mensagens recebidas antes do *claim* são agrupadas no mesmo próximo turno. O *claim*
   fecha o grupo; mensagens posteriores formam outro turno.
2. Mensagens humanas pendentes têm prioridade sobre continuações automáticas, sem
   descartar os eventos adiados.
3. `JOB_RESULT_AVAILABLE` permanece evento estrutural no banco e é convertido em
   contexto efêmero; não vira mensagem permanente.
4. Somente ferramentas declaradamente idempotentes admitem *retry* automático.
   Operações incertas ficam `UNKNOWN` até reconciliação.
5. Cada `result_version_id` pode gerar uma continuação, deduplicada por
   (`job_id`, `result_version_id`).
6. Tabelas transacionais mantêm o estado corrente; eventos *append-only* preservam
   auditoria e integração.
7. `llm_call_id` identifica a chamada lógica e `llm_attempt_id` cada requisição física.
8. Cancelamento é cooperativo e protegido por *fencing*; commits tardios são rejeitados.
9. Uso perdido em crash fica `INCOMPLETE`; estimativas exigem o tokenizer exato e
   permanecem separadas de totais medidos.
10. Não existe *fallback* silencioso de modelo. Toda troca é explícita e auditável.
11. A admissão usa FIFO com no máximo um turno consecutivo por conversa enquanto
    houver outras conversas aguardando.
12. Saturação de contexto usa sumarização versionada e auditável, sem apagar o
    histórico original.
13. `RESULT_READY` exige manifesto imutável e término operacional de todos os
    validadores previstos, mas não exige `VERIFIED`.
14. Validador definitivamente indisponível encerra como inconclusivo, permitindo
    continuação com ressalva.
15. `conversation.json` será importado de forma preguiçosa, idempotente e reversível,
    preservando o original e seu digest.
16. A operação inicial continua em `tmux`, com inicialização idempotente, *health
    checks* e logs separados.
17. Logs detalhados e snapshots têm retenção configurável, inicialmente de 30 dias;
    redação ocorre antes da persistência.
18. Detecção de travamento ocorre em duas etapas: `SUSPECTED_STALL` com diagnóstico,
    seguido de cancelamento somente após outro limite específico da fase.
19. Token Budget começa passivo, com medição e alertas sem bloqueio.
20. O primeiro marco usa um modelo residente e uma inferência por vez.
21. Erros transitórios da LLM admitem poucas tentativas com *backoff*; falhas
    permanentes encerram o turno.
22. A interface usa *polling* adaptativo.
23. Chunks de streaming são projeção temporária; somente a resposta consolidada e
    autorizada entra no histórico.
24. Ações concorrentes de clientes usam compare-and-swap e conflito explícito.
25. O coordenador encerra graciosamente: deixa de reivindicar trabalho, tenta concluir
    ou checkpointar o turno atual e, após prazo máximo, depende de lease e fencing.

### Verificações do ambiente local

- `llama-server` 0.9.0-dev, build 12352, commit `5676dfbe0`, oferece
  `--models-dir`, `--models-preset`, `--models-max`, `--models-memory-margin` e
  controle de autoload.
- A resposta OpenAI-compatível oferece `prompt_tokens`, `completion_tokens`,
  `total_tokens` e `prompt_tokens_details.cached_tokens`; streaming aceita
  `include_usage`.
- `langchain-openai` 1.7.4 converte esses campos em `usage_metadata`, incluindo
  `input_token_details.cache_read`. Tempos detalhados permanecem telemetria separada
  do objeto padrão de uso.

---

**Princípio orientador:** o Streamlit é uma janela para o sistema; não deve ser o proprietário dos turnos. O Turn Coordinator é a autoridade para a continuidade conversacional. O Model Controller fornece inferência mensurável, sem controlar o estado das conversas. O Token Meter contabiliza o trabalho real, sem confundir quantidade de chamadas com respostas definitivas nem consumo com correção dos resultados.
