# Roadmap — Inferência desacoplada, telemetria e experimentação

**Atualizado em:** 2026-12-06

**Estado geral:** em implantação incremental

**Especificação:** [milestone_inferencia_telemetria_experimentos.md](milestone_inferencia_telemetria_experimentos.md)

## Objetivo

Introduzir uma fronteira estável para inferência, perfis e snapshots imutáveis,
telemetria com proveniência, gerenciamento sob demanda do `llama-server` e tracking de
experimentos, preservando os contratos atuais de conversas, jobs e validação.

## Regras de implantação

- Preservar o Turn Coordinator, Conversation Store, Token Meter e worker Docker atuais.
- Não misturar o worker de execução Python com o runtime de inferência.
- Fazer migrações SQLite aditivas, com teste sobre cópia e rollback documentado.
- Não fazer fallback silencioso de modelo ou reconstruir dados históricos ausentes.
- Tratar valores desconhecidos como `null`/`INCOMPLETE`, nunca como zero ou sucesso.
- Cada etapa deve incluir testes, evidências executadas e pendências atualizadas aqui.
- Não iniciar uma etapa dependente enquanto os critérios obrigatórios da anterior
  estiverem sem evidência, salvo decisão registrada.

## Estado das etapas

| Etapa | Entrega | Estado | Evidência atual |
|---|---|---|---|
| 0 | Baseline e contratos | CONCLUÍDA | Milestone revisado contra o código; vocabulário e autoridades documentados |
| 1 | Inference Gateway | IMPLEMENTADA; EM OBSERVAÇÃO | `inference.py`, integração em `agente.py`; 86 testes passaram, 1 foi ignorado e o usuário reportou funcionamento normal |
| 2 | Model Registry e snapshots | IMPLEMENTADA; EM VALIDAÇÃO OPERACIONAL | Catálogo versionado, seleção por conversa, snapshots e testes adicionados |
| 3 | Telemetria v2 | PENDENTE | Token Meter v1 existente; evolução ainda não iniciada |
| 4 | Runtime Controller | PENDENTE | `llama-server` continua iniciado por scripts/tmux |
| 5 | Experiment Tracking | PENDENTE | Documentação EXP-001 existe, sem entidades runtime integradas |
| 6 | Integração documental | PENDENTE | Skill inspecionada; contrato final ainda depende dos schemas |
| 7 | Resource Management avançado | PENDENTE | Fora do primeiro corte |

## Etapa 0 — Baseline e contratos

### Realizado

- Mapeado o fluxo normal da harness e seus 13 módulos Python de runtime.
- Registrado que a UI não é proprietária dos turnos; `coordinator.py` já executa o
  agente fora do Streamlit.
- Registrado que `token_meter.py` já persiste chamadas e uso em SQLite.
- Separados os conceitos de turno, tentativa de inferência, job, tentativa de job,
  tool execution, run experimental, snapshot e instância de runtime.
- Definida a submissão do turno como momento de congelamento futuro do snapshot.
- Corrigido o desenho para manter o worker Docker fora do caminho de inferência.

### Pendente

- Converter decisões arquiteturais críticas em ADRs antes das etapas 2 e 4.
- Registrar schema/digest canônico do snapshot.
- Definir política final de espera para troca incompatível de runtime.

## Etapa 1 — Inference Gateway

### Escopo

Extrair a construção do cliente OpenAI compatível de `agente.py`, sem assumir ainda o
ciclo de vida do processo `llama-server`.

### Realizado

- Criado `inference.py` com:
  - `InferenceRequest`, imutável e validada;
  - `InferenceGatewayProtocol` para injeção de implementações;
  - `OpenAICompatibleInferenceGateway` para o endpoint atual;
  - `InferenceConfigurationError` para normalizar falhas de construção do cliente.
- `build_agent` passou a aceitar `inference_gateway` opcional.
- A construção de `ChatOpenAI` foi movida para o gateway.
- Mantidos timeout, ausência de retry automático, callbacks do Token Meter e
  `stream_usage=True`.
- Mantida compatibilidade com testes e integrações que substituem `agente.ChatOpenAI`.
- Adicionados testes do repasse da configuração efetiva e da normalização de falha.

### Critérios de aceite

- [x] Suite Python completa passa: 86 testes aprovados e 1 ignorado.
- [x] `agente.py` não instancia diretamente `ChatOpenAI`.
- [x] Configuração efetiva e callbacks chegam intactos ao adapter.
- [x] Falha de construção é exposta como erro normalizado, preservando a causa.
- [ ] Backend real atual continua funcionando sem mudança operacional.
- [x] Worker Docker e scripts de inicialização não foram alterados por esta etapa.

### Pendente

- Executar smoke test com o backend local real; indisponibilidade do backend durante
  `invoke` ainda usa as exceções do cliente LangChain e precisará de contrato próprio.
- A observação informal do usuário em 2026-12-06 indica funcionamento normal até o
  momento, mas não registra cenário, comandos, duração ou logs suficientes para marcar
  o critério de backend real como verificado.
- Decidir se erros de execução devem ser normalizados pelo gateway ou por um adapter de
  runnable sem quebrar `bind_tools` e callbacks.

## Etapa 2 — Model Registry e snapshots

### Realizado

- Criado `model_profiles.yaml`, em JSON compatível com YAML, com schema, perfil default,
  revisão, provider, artefato, runtime e geração.
- Criado `model_profiles.py` com validação, catálogo, cópias defensivas, rejeição de
  credenciais, digest canônico do perfil e digest do snapshot efetivo.
- Adicionado `profile_id` às configurações permitidas por conversa em `session.json`.
- Adicionada seleção de perfil na interface, mantendo overrides explícitos de endpoint,
  alias e geração para compatibilidade operacional.
- O snapshot é criado na submissão da mensagem, antes do claim, e armazenado em
  `turns.config_snapshot` com campos planos temporários para leitores legados.
- `coordinator.py` passou a ler geração aninhada e a criar snapshot versionado para
  continuações de jobs.
- Testes cobrem dois perfis em duas conversas, edição posterior do catálogo,
  imutabilidade do turno, overrides efetivos, digests distintos, perfil desconhecido e
  rejeição de credenciais.

### Critérios de saída

- [x] Duas conversas podem selecionar perfis diferentes sem mistura.
- [x] Editar um perfil não altera snapshots ou turnos históricos.
- [x] Snapshot rejeita campos de credencial e o catálogo default não contém caminhos
  pessoais nem identificadores privados.
- [x] Não houve migração de schema SQLite: a etapa reutiliza o JSON existente do turno
  e adiciona `profile_id` ao `session.json`, cujo leitor já aceita campos ausentes.
- [ ] Seleção e troca de perfil validadas manualmente na interface real.
- [ ] Continuação de job validada manualmente após seleção de perfil não default.

### Pendente

- Avaliar se `profile_id` deve também ganhar coluna autoritativa em `conversations` ou
  se `session.json` mais o snapshot do turno são suficientes para o modelo operacional.
- Definir política para remoção de um perfil ainda selecionado por uma conversa; turnos
  já congelados continuam executáveis, mas uma nova submissão deve falhar explicitamente.
- Acrescentar verificação pública do `snapshot_digest` antes de exportações futuras.
- O hash real do GGUF permanece `null` no catálogo default até ser medido; não foi
  inferido pelo nome do arquivo.

## Etapa 3 — Telemetria v2

### Planejado

- Evoluir, sem substituir, `token_meter.sqlite3`.
- Adicionar `model_snapshot_id`, `runtime_instance_id`, `experiment_run_id`, versão do
  coletor e proveniência por métrica.
- Reconciliar chamadas órfãs `STARTED` como `INCOMPLETE`.
- Persistir tool executions separadamente.
- Manter retries físicos distintos e reentregas idempotentes.
- Expor cobertura de métricas conhecidas e desconhecidas.

## Etapa 4 — Runtime Controller

### Planejado

- Um modelo ativo e uma inferência por vez no primeiro MVP.
- Estados persistidos `UNLOADED`, `LOADING`, `READY`, `BUSY`, `STOPPING`, `FAILED`.
- Lock entre processos, lease de uso, health check e reconciliação de PID/processo.
- Lazy loading e troca serial sem preempção ou fallback silencioso.
- Permitir que UI e histórico funcionem com runtime descarregado ou indisponível.

## Etapa 5 — Experiment Tracking

### Planejado

- Criar Experiment e ExperimentRun, com associação opcional a turnos e jobs.
- Preservar snapshots, critérios, validação, falhas e referências de evidência.
- Exportar manifesto estruturado com `null` para dados desconhecidos.
- Migrar o experimento de π como caso piloto, sem inventar metadados retrospectivos.

## Etapa 6 — Integração documental

### Planejado

- Atualizar a skill somente após estabilizar os schemas das etapas 2, 3 e 5.
- Gerar documentação humana e estruturada a partir das fontes de run.
- Comparar duas runs controladas e declarar lacunas e ameaças à validade.
- Verificar catálogos, links, métricas, unidades e exposição de dados sensíveis.

## Etapa 7 — Resource Management avançado

### Planejado

- Medir antes de habilitar pools, múltiplos modelos ou inferências concorrentes.
- Definir admissão por RAM/VRAM, política de ociosidade e descarregamento seguro.
- Avaliar slots/cache e justiça entre conversas com evidência de throughput.

## Registro de validação

| Data | Escopo | Comando/evidência | Resultado |
|---|---|---|---|
| 2026-12-06 | Estrutura documental | Inspeção do milestone, código e skill local | Baseline e roadmap atualizados |
| 2026-12-06 | Sintaxe | `.venv/bin/python -m py_compile inference.py agente.py test_harness.py` | Aprovada |
| 2026-12-06 | Testes direcionados | `.venv/bin/python -m pytest test_harness.py test_token_meter.py -q` | 12 aprovados |
| 2026-12-06 | Suíte completa | `.venv/bin/python -m pytest -q` | 86 aprovados, 1 ignorado |
| 2026-12-06 | Uso normal | Observação reportada pelo usuário | Funcionamento parece normal até o momento; evidência informal |
| 2026-12-06 | Backend real | Smoke test reproduzível com cenário e logs | Não executado |
| 2026-12-06 | Etapa 2 direcionada | `.venv/bin/python -m pytest test_model_profiles.py test_harness.py test_conversation_store.py -q` | 29 aprovados antes do quinto teste de perfis |
| 2026-12-06 | Perfis por conversa | `.venv/bin/python -m pytest test_model_profiles.py -q` | 5 aprovados |
| 2026-12-06 | Suíte completa da Etapa 2 | `.venv/bin/python -m pytest -q` | 91 aprovados, 1 ignorado |

## Riscos e decisões pendentes

- A normalização de falhas durante `invoke` pode exigir wrapper compatível com
  `bind_tools`, streaming e callbacks LangChain.
- O formato de snapshot precisa ser definido antes da primeira migração persistente.
- O proprietário final do `llama-server` e a política de troca ocupada estão abertos.
- TTFT, prefill e generation throughput dependem da semântica e versão concreta do
  backend; não devem ser derivados do tempo integral sem rotulagem explícita.
- Nenhuma etapa concluída implica confirmação de hipótese experimental.
