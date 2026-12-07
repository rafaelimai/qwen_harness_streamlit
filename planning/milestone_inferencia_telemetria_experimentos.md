# Milestone — Inferência desacoplada, telemetria e experimentação

**Status:** proposta revisada contra o estado atual do repositório; pronta para decomposição em entregas, ainda não implementada integralmente.
**Escopo:** harness local, Streamlit, workers, llama.cpp e persistência SQLite.

## 1. Motivação e objetivos

Desacoplar o ciclo de vida dos modelos da interface Streamlit, permitir a seleção de configurações de inferência por conversa e transformar a telemetria em evidência persistente e consultável. A arquitetura deve permitir comparar execuções de um mesmo experimento sem confundir qualidade, desempenho e consumo de recursos.

Objetivos:

- Abrir e consultar a interface sem carregar um modelo.
- Selecionar modelo e configuração por conversa; carregar sob demanda quando houver inferência.
- Reutilizar instâncias compatíveis sem misturar contextos ou históricos.
- Persistir métricas por chamada, tarefa, conversa e execução experimental.
- Preservar configurações efetivas, evidências de validação e artefatos para comparações reproduzíveis.
- Manter compatibilidade com os workers, filas, contratos de validação e históricos existentes.
- Preparar a abstração para backends externos sem exigir sua implementação imediata.

## 2. Arquitetura lógica

### Baseline já implementado

Este milestone evolui mecanismos existentes; não parte de uma arquitetura em que o
Streamlit executa inferências diretamente. O baseline observado no repositório é:

- `app.py` submete mensagens e consulta estado, sem ser proprietário dos turnos;
- `coordinator.py` reivindica e executa turnos fora do processo Streamlit, com lease,
  fencing token e commit transacional;
- `conversation_store.py` persiste conversas, mensagens, turnos e eventos em SQLite;
- `token_meter.py` já persiste início e término de chamadas físicas, uso reportado,
  falhas `INCOMPLETE` e correlações com conversa, turno, tarefa, ciclo, agente e modelo;
- `worker.py` executa exclusivamente jobs Python em Docker e não deve adquirir
  responsabilidade por inferência;
- `iniciar_tudo.sh` ainda trata o `llama-server` como serviço iniciado junto com a
  harness, embora a interface possa tecnicamente operar sem ele.

Consequentemente, não recriar o Turn Coordinator, o Conversation Store nem o Token
Meter. A primeira mudança deve introduzir um contrato estreito de inferência entre o
coordenador/agente e o backend atual.

```mermaid
flowchart TD
    UI[Streamlit] --> CS[Conversation Store]
    CS --> TC[Turn Coordinator]
    TC --> A[Agent Runtime]
    A --> IG[Inference Gateway]
    A --> Q[(Job Queue)]
    Q --> EW[Execution Worker]
    EW --> D[Docker Runner]
    CS --> MR[Model Registry]
    MR --> IG
    IG --> IM[Runtime Controller]
    IM --> L[llama.cpp]
    IM -. futuro .-> API[Backend externo]
    A --> T[Telemetry Collector]
    IG --> T
    IM --> T
    T --> DB[(SQLite)]
    CS --> DB
    E[Experiment Manager] --> DB
    DB --> UI
```

Os componentes representam responsabilidades lógicas, não serviços independentes obrigatórios. `Execution Worker` significa o worker de jobs Python; ele não executa o agente nem controla modelos. `Inference Gateway` é o contrato consumido pelo agente. `Runtime Controller` é a evolução posterior responsável pelo processo `llama-server`. Manter o monólito modular e as abstrações existentes quando adequadas, evitando duplicar mecanismos já disponíveis.

### Vocabulário normativo

| Termo | Significado |
|---|---|
| Conversation | Histórico lógico e seleção de perfil do usuário |
| Turn | Unidade lógica conversacional submetida e publicada uma única vez |
| Inference call | Invocação lógica de inferência associada a um turno ou finalidade |
| Inference attempt | Requisição física ao backend; retries geram tentativas distintas |
| Job | Execução de um script Python enfileirada para o worker Docker |
| Job attempt | Tentativa física de execução do job, protegida por token ativo |
| Tool execution | Uma chamada de ferramenta do agente, com status e duração próprios |
| Experiment run | Agrupamento experimental explícito de turnos, jobs e evidências |
| Model snapshot | Configuração efetiva, imutável e independente da revisão futura do perfil |
| Runtime instance | Processo/backend concreto que serviu uma tentativa de inferência |

## 3. Model Registry e configuração por conversa

Criar perfis reutilizáveis de inferência (`ModelProfile`), com identificação do backend, artefato do modelo, parâmetros de runtime e geração. Exemplo ilustrativo:

```yaml
id: qwen-coder-next-32k
provider: llama_cpp
model: Qwen3-Coder-Next
quantization: Q4_K_M
runtime:
  context_size: 32768
  threads: 20
  gpu_layers: 0
generation:
  temperature: 0.2
  max_tokens: 8192
```

- Separar parâmetros de inicialização do servidor dos parâmetros por requisição.
- Registrar caminho/identificador do GGUF, versão ou hash do artefato, configuração efetiva e revisão do perfil.
- Persistir snapshot imutável da configuração associada à execução; alterações futuras no catálogo não devem modificar o histórico.
- Conversas novas selecionam um perfil explicitamente ou por default configurável. Conversas antigas sem metadados confiáveis devem ser marcadas como configuração desconhecida ou legada, sem reconstrução fictícia.
- Não trocar silenciosamente de modelo durante uma run. Mudanças de perfil devem ser explícitas, registradas e, para o MVP experimental, ocorrer em uma nova run.
- Registrar modelo efetivo por chamada, permitindo distinguir futuramente executor, planejador, validador e fallback.
- Não armazenar credenciais de APIs em perfis, snapshots, logs ou artefatos exportados.

### Autoridade e momento do snapshot

- `Conversation.selected_model_id` representa a seleção vigente para turnos futuros.
- A seleção é resolvida e congelada na submissão do turno, não no momento posterior
  do claim. Alterações feitas enquanto o turno aguarda não o modificam.
- O snapshot inclui `profile_id`, revisão do perfil, identidade do backend, parâmetros
  efetivos de runtime e geração e um digest canônico. O snapshot pertence à execução
  que o congelou e pode existir sem conversa quando associado diretamente a uma run.
- `turns.config_snapshot` continua sendo a autoridade para o turno. Configurações de
  sessão e variáveis de ambiente são defaults de criação, nunca meios de reescrever um
  snapshot existente.
- Continuações de jobs preservam o snapshot do turno causal ou registram explicitamente
  um novo snapshot e o motivo da mudança; não devem reler silenciosamente o default.
- Conversas legadas mantêm `legacy`/`unknown` nos campos não comprováveis. A migração
  não calcula retrospectivamente revisão, hash do modelo ou parâmetros ausentes.

## 4. Inference Manager e ciclo de vida

A interface deve permanecer funcional independentemente do estado do servidor de inferência. O Turn Coordinator, por meio do Inference Gateway, solicita capacidade ao gerenciador, que resolve um perfil compatível e adquire uma instância. O worker de jobs Python não participa desse caminho.

### Evolução incremental

O gerenciamento de processos não faz parte do primeiro corte. Implementar em três
estágios para evitar que supervisão de `llama-server` bloqueie registry e telemetria:

1. `Inference Gateway`: adapter único, identidade da chamada, erros normalizados e
   telemetria, ainda apontando para um servidor administrado externamente.
2. Registry e snapshots: seleção por conversa e configurações imutáveis; o servidor
   continua externo, e incompatibilidades são recusadas explicitamente.
3. Runtime Controller: lazy loading, troca serial, leases e reconciliação de processo.

### MVP do Runtime Controller

- Um servidor local gerenciado ativo por vez; serializar solicitações incompatíveis.
- Lazy loading, health check com timeout, reutilização de instâncias compatíveis e encerramento controlado.
- Evitar inicializações concorrentes duplicadas mediante lock/coordenação entre processos.
- Não encerrar uma instância enquanto houver requisição ativa. Usar lease ou mecanismo equivalente para controlar uso.
- Definir identidade de runtime por modelo e parâmetros relevantes de inicialização, e não por ID de conversa nem temperatura por requisição.
- Se o modelo necessário não puder ser iniciado, registrar falha explícita e preservar a conversa. Não fazer fallback silencioso.
- Tratar cancelamento, falha de inicialização, processo órfão, morte de worker e reinicialização do gerenciador; reconciliar estado persistido com processos reais.

O proprietário do runtime deve ser um componente único e explícito. O Turn Coordinator
solicita capacidade por meio do gateway; o worker Docker permanece fora deste fluxo.
O controller persiste intenção e estado, mas reconcilia esses registros com PID,
identidade do executável e health check antes de considerar uma instância `READY`.

### Estados conceituais

```mermaid
stateDiagram-v2
    [*] --> UNLOADED
    UNLOADED --> LOADING: demanda
    LOADING --> READY: health check aprovado
    LOADING --> FAILED: falha ou timeout
    READY --> BUSY: lease / requisição
    BUSY --> READY: conclusão ou cancelamento confirmado
    BUSY --> FAILED: falha de runtime
    READY --> STOPPING: ociosidade ou troca
    STOPPING --> UNLOADED: processo encerrado
    STOPPING --> FAILED: falha de encerramento
    FAILED --> UNLOADED: limpeza / reconciliação
```

No MVP, BUSY representa execução serial. Em versões concorrentes, separar disponibilidade da instância da contagem de leases/slots ativos.

### Evolução posterior

Pool de instâncias, política de descarregamento por ociosidade, limites de RAM/VRAM, admissão de recursos, múltiplas requisições quando suportadas, isolamento de slots/cache e integração com APIs externas. Não pressupor que modelos cabem na GPU apenas pelo tamanho do arquivo GGUF: considerar KV cache, buffers e demais overheads. Validar capacidade de forma empírica.

## 5. Telemetria persistente e token meter

O Token Meter atual já é persistente e append-only. Ele deve ser evoluído, não
substituído, para que suas agregações continuem sendo projeções dos registros físicos
de inferência. O esquema existente já cobre início/fim, tentativa, tokens, cache,
elapsed time, falhas e correlação básica. A versão seguinte acrescentará os vínculos e
a proveniência que faltam para experimentação, preservando os registros legados.

| Métrica | Granularidade | Observação |
|---|---|---|
| Tokens de entrada e saída | Chamada | Conforme backend e semântica documentada |
| Tokens de entrada em cache | Chamada | Não somar novamente ao total se já inclusos na entrada |
| Tokens de entrada não recuperados do cache | Chamada | Derivar apenas quando a semântica permitir |
| Ocupação efetiva do contexto | Chamada/estado | Diferente do consumo acumulado |
| TTFT, prefill e generation tokens/s | Chamada | Se disponíveis; documentar método |
| Tempo de inferência e status | Chamada | Incluir falhas, cancelamentos e tentativas |
| Tempo de carregamento | Instância | Distinguir cold start de warm start |
| Tempo de fila | Tarefa | Separado da execução |
| Tempo e status de tools | Tool call | Associar à tarefa correspondente |
| RAM/VRAM, CPU/GPU | Instância/run | Registrar escopo e método de medição |
| Custo de API externa | Chamada | Futuro; moeda e tarifa aplicável |
| Tempo total decorrido | Run | Wall-clock, não soma de etapas concorrentes |
| Resultado da validação | Tarefa/run | Preservar evidências e proveniência |

### Contrato de coleta

- IDs de correlação: `conversation_id`, `task_execution_id`, `inference_call_id`, `attempt_id`, `experiment_run_id` (opcional), `model_snapshot_id` e `runtime_instance_id` quando aplicável.
- Timestamps UTC e durações medidas por relógio monotônico quando possível.
- Registrar chamadas iniciadas e finalizadas, inclusive falhas; reconciliar chamadas interrompidas sem resultado final.
- Escritas idempotentes e transacionais; deduplicar reentregas do mesmo evento, sem eliminar tentativas reais distintas.
- Métrica ausente é `null`/desconhecida, não zero. Registrar fonte, versão do coletor e cobertura das métricas.
- Distinguir métricas reportadas pelo backend, medidas pelo cliente e derivadas. Não inferir throughput de geração pela divisão de tokens de saída pelo tempo integral de inferência sem rotular a métrica como vazão efetiva.
- Persistir métricas parciais disponíveis; não inventar uso de tokens em chamadas interrompidas.
- Preservar o histórico existente. Caso haja contadores antigos sem granularidade, marcar como agregados legados.
- Acrescentar `experiment_run_id`, `model_snapshot_id`, `runtime_instance_id`, versão
  do coletor e proveniência por métrica sem renomear retroativamente IDs existentes.
- Reconciliar requisições deixadas em `STARTED` após crash como `INCOMPLETE`, mantendo
  `null` para tokens que não chegaram a ser persistidos.
- Medir tool executions e recursos em tabelas/eventos próprios; não sobrecarregar uma
  linha de uso de LLM com dados de granularidade ou frequência diferentes.
- Versionar o schema com migrações aditivas, backup verificável e caminho de rollback.

## 6. Experiment Tracking e modelo de dados

Separar conversa, tarefa, experimento e execução experimental. Uma conversa pode existir sem experimento; uma run pode ter múltiplas conversas/tarefas ou ser executada sem interface.

```mermaid
erDiagram
    MODEL_PROFILE ||--o{ MODEL_PROFILE_REVISION : versions
    MODEL_PROFILE_REVISION ||--o{ MODEL_SNAPSHOT : freezes
    EXPERIMENT ||--o{ EXPERIMENT_RUN : contains
    EXPERIMENT_RUN o|--o{ TURN : groups
    EXPERIMENT_RUN o|--o{ JOB : groups
    CONVERSATION ||--o{ TURN : contains
    TURN ||--o{ INFERENCE_ATTEMPT : invokes
    TURN ||--o{ TOOL_EXECUTION : invokes
    MODEL_SNAPSHOT ||--o{ INFERENCE_ATTEMPT : identifies
    RUNTIME_INSTANCE o|--o{ INFERENCE_ATTEMPT : serves
```

O diagrama é conceitual e deve ser adaptado às entidades existentes. O snapshot pertence
à execução que o congelou, não obrigatoriamente à conversa. Runs sem conversa podem
referenciar snapshots diretamente; não criar conversas artificiais para satisfazer o
esquema. Relações entre runs e turnos/jobs podem ser tabelas de associação para permitir
reuso controlado sem alterar a identidade histórica dessas entidades.

| Entidade | Responsabilidade |
|---|---|
| Experiment | Hipótese, protocolo versionado, variáveis, critérios e dataset |
| ExperimentRun | Execução individual, configuração, ambiente, status e resultados |
| Conversation | Histórico, perfil selecionado e agregações |
| ModelSnapshot | Configuração imutável efetivamente usada |
| Turn | Unidade lógica conversacional e autoridade de publicação |
| InferenceAttempt | Requisição física, telemetria e identidade do modelo efetivo |
| Job / JobAttempt | Execução Python e suas tentativas no worker Docker |
| ToolExecution | Execução de ferramenta e evidências |
| RuntimeInstance | Identidade do processo, configuração e ciclo de vida |

Uma run deve registrar commit da harness, versão do llama.cpp, hash/identificador dos pesos, prompts e tools versionados, parâmetros efetivos, seed quando aplicável, hardware, estado de cache, protocolo de teste, resultados de validação, artefatos e falhas. A seed isoladamente não garante reprodução bit a bit; explicitar limitações de determinismo.

Preservar a política de validação existente: `VERIFIED` apenas quando todos os critérios obrigatórios estiverem resolvidos por evidências ou aceite humano autorizado; `PARTIALLY_VERIFIED` quando aplicável; registrar overrides com autoria, justificativa, timestamp, versão e reprovação original. Comparar separadamente aprovação automática e aprovação manual.

## 7. Integração com a skill de documentação de experimentos

Esta seção define somente o contrato de dados que a documentação consumirá. A alteração
da skill é uma entrega própria, posterior à estabilização dos schemas de run e
telemetria, para não acoplar a arquitetura da harness ao processo editorial.

**Ação explícita posterior:** revisar a skill de documentação de experimentos já
existente para mapear hardware, software e runtime relevantes e incluí-los no registro
padronizado. A skill deve identificar fontes disponíveis no repositório e no ambiente,
reutilizar a telemetria persistida e indicar lacunas, sem inventar valores.

### Metadados de hardware a mapear

| Grupo | Campos relevantes |
|---|---|
| CPU | Fabricante/modelo, sockets, núcleos físicos/lógicos, threads efetivamente usados, afinidade, NUMA, frequência/governor quando relevante |
| RAM | Capacidade instalada e disponível antes do teste, canais, velocidade/tipo quando verificáveis, RSS/PSS ou métrica equivalente e pico com escopo explícito |
| GPU | Modelo, quantidade, VRAM total/disponível, driver, backend CUDA/Vulkan/CPU, camadas/tensores offloaded, uso máximo de VRAM |
| Armazenamento | Tipo/dispositivo do modelo e artefatos, carregamento frio/quente, velocidade de I/O se relevante |
| Sistema | OS/kernel, arquitetura, versão/build do llama.cpp, flags de compilação, versões de bibliotecas relevantes |
| Runtime | Contexto configurado e efetivo por slot, batch/ubatch, paralelismo, tipo do KV cache, flash attention, mmap/mlock quando aplicável |
| Condições | Temperatura, throttling, consumo energético/potência quando medidos, processos concorrentes, estado inicial de caches e horário da coleta |
| Proveniência | Fonte/comando, timestamp, unidade, ferramenta/versão e status da coleta |

Priorizar os campos que influenciam a hipótese investigada. No homelab, diferenças de CPU/NUMA, uso de RAM, offload parcial e VRAM podem alterar materialmente os resultados. Não presumir que um componente comprado está instalado ou ativo: verificar o ambiente real.

### Comportamento esperado da skill

1. Consultar manifesto da run, logs e telemetria; identificar quais campos são necessários para interpretar e repetir o experimento.
2. Reutilizar mecanismos de coleta já implementados. Se faltar algum, indicar como pendência ou sugerir coleta somente leitura (ex.: `lscpu`, `free`, `numactl --hardware`, `nvidia-smi`, `lsblk`, `uname`, informações do servidor llama.cpp), conforme disponibilidade e autorização.
3. Distinguir capacidade instalada, disponibilidade no início, configuração efetiva e consumo observado. Registrar picos apenas se houver amostragem adequada; documentar intervalo e atribuição da medição.
4. Marcar campos como medidos, declarados, desconhecidos ou não aplicáveis; nunca preencher lacunas com estimativas não identificadas.
5. Produzir seção legível por humanos no README do experimento e manifesto estruturado JSON/YAML para consumo automatizado, referenciando os dados brutos e a revisão do protocolo.
6. Não expor hostname privado, IP, serial de hardware, credenciais, caminhos pessoais ou outros identificadores desnecessários em documentação pública.
7. Manter a documentação histórica imutável ou versionada; correções devem preservar a proveniência.

Exemplo de manifesto (esqueleto, não representa uma medição real):

```yaml
schema_version: 1
experiment_id: null
run_id: null
harness_commit: null
hardware:
  cpu: {model: null, sockets: null, physical_cores: null, logical_cores: null}
  ram: {installed_bytes: null, available_at_start_bytes: null}
  gpu: {model: null, vram_total_bytes: null, driver_version: null}
  storage: {type: null}
runtime:
  backend: null
  backend_version: null
  model_hash: null
  quantization: null
  context_size: null
  threads: null
  gpu_layers: null
  cache_initial_state: unknown
measurement:
  source: null
  collected_at_utc: null
  sample_interval_ms: null
  limitations: []
```

**Critério de aceite da integração:** a skill consegue documentar duas runs com configurações de hardware/runtime diferentes, explicitar as diferenças e lacunas, produzir registros estruturados e não atribuir ao hardware resultados que não foram medidos. A conclusão documental não implica que o experimento foi validado ou que sua hipótese foi confirmada.

## 8. Experimentos viabilizados

- Impacto do tamanho de contexto (16k, 32k, 64k, 128k etc.).
- Quantização, offload GPU e comparação de modelos.
- Compactação de contexto e estratégias de planejamento.
- Descrição, seleção e implementação de tools.
- Validação automática, híbrida e diferentes modelos validadores.
- Comparação local/API externa, quando implementada.

Usar protocolos versionados, critérios de aceitação fixados previamente, controle de variáveis, repetições e distinção entre cold/warm cache. Apresentar taxa de sucesso, dispersão, latência, tokens, custo e consumo por tarefa validada; não excluir falhas das estatísticas sem explicitar a regra. Comparações devem distinguir mudanças de hardware, modelo, harness e protocolo. O experimento de dígitos de pi pode servir como primeiro caso de migração, sem atribuir retrospectivamente metadados ausentes.

## 9. Plano de implementação incremental

Cada entrega deve ser pequena o bastante para preservar o fluxo atual e incluir sua
migração, testes e rollback. “Continuar funcionando” não é critério suficiente sem
cenários observáveis.

| Etapa | Entrega | Critério de aceite mínimo |
|---|---|---|
| 0 | Baseline e contratos | Vocabulário, autoridades, precedência de configuração e schemas versionados aprovados; inventário identifica o que será reutilizado |
| 1 | Inference Gateway | `agente.py` usa um único adapter; servidor externo atual continua suportado; indisponibilidade encerra a tentativa explicitamente sem corromper o turno |
| 2 | Model Registry e snapshots | Seleção é congelada na submissão; duas conversas preservam perfis distintos; editar um perfil não altera snapshots ou turnos antigos |
| 3 | Telemetria v2 | Dados atuais migram sem perda; retries físicos permanecem distintos; reentrega idempotente não altera agregados; registros órfãos viram `INCOMPLETE` |
| 4 | Runtime Controller | UI abre com runtime `UNLOADED`; uma demanda inicia o modelo; demandas incompatíveis são serializadas; crash durante carga é reconciliado |
| 5 | Experiment Tracking | Duas runs têm snapshots, critérios, hardware, métricas com proveniência, falhas preservadas e manifesto exportável |
| 6 | Integração documental | Skill consome o contrato estabilizado, documenta diferenças e desconhecidos e mantém catálogos humano e estruturado consistentes |
| 7 | Resource Management avançado | Limites, concorrência medida e descarregamento seguro operam sem preempção silenciosa nem indisponibilidade da UI |

O Runtime Controller não é pré-requisito para registry, telemetria ou primeiras runs:
essas etapas podem usar o servidor externo atual. Experiment Tracking também não deve
depender de pool de modelos ou scheduling avançado.

## 10. Testes e Definition of Done

- Com runtime ausente, a interface abre, lista conversas e permite consultar histórico;
  uma inferência falha de modo explícito ou dispara loading conforme a etapa entregue.
- Submeter uma mensagem cria um único turno persistido com snapshot completo; mudar a
  seleção em seguida não altera esse turno.
- Editar ou remover uma revisão de perfil não altera snapshots históricos; referências
  ausentes são reportadas como erro de integridade, não substituídas pelo default.
- Duas demandas incompatíveis nunca criam dois runtimes quando o limite é um; uma fica
  aguardando ou falha segundo política registrada.
- Matar o controller durante `LOADING` deixa demanda e runtime reconciliáveis após
  restart, sem declarar `READY` apenas porque havia estado persistido.
- Cancelamento durante `BUSY` impede publicação tardia por fencing mesmo se o backend
  não puder ser interrompido imediatamente.
- Testar isolamento entre conversas, inclusive ausência de vazamento de histórico/cache.
- Reentregar o mesmo evento de telemetria não altera totais; um retry real cria outra
  tentativa e entra separadamente nas agregações.
- Uma chamada interrompida sem usage fica `INCOMPLETE`, com tokens `null`, e aparece na
  cobertura de métricas sem ser tratada como consumo zero.
- Reiniciar UI, coordenador ou controller não altera agregações históricas.
- Testar migração de dados antigos sobre cópia realista, backup, rollback e campos
  desconhecidos preservados; comparar contagens e IDs antes e depois.
- Testar comparação de runs, associação opcional ao experimento e exportação de manifesto.
- Testar regressão dos ciclos agênticos, tools e contrato de validação.
- Incluir testes unitários com backend simulado, integração com llama.cpp e ao menos um experimento real controlado no homelab.
- Registrar evidência de cada critério obrigatório e atualizar diagramas, documentação e instruções de execução.

Para cada etapa, registrar comandos executados, resultados, limitações e evidências. A
completude documental não prova correção do experimento. Métricas, tabelas e manifestos
devem concordar, links relativos devem resolver e dados sensíveis devem ser excluídos.

## 11. Fora do escopo inicial e decisões pendentes

Não introduzir Redis, Kubernetes, Prometheus, MLflow ou microsserviços apenas para esta mudança. Não implementar roteamento inteligente, múltiplos validadores ou otimização de scheduling antes do MVP, salvo necessidade comprovada.

Decisões ainda pendentes: proprietário final do processo `llama-server`, política de
espera para troca incompatível, formato canônico e digest dos snapshots, estratégia de
migração SQLite, semântica de cache e métricas por versão do backend, cardinalidades
finais, limites de armazenamento, retenção e redação de telemetria.

A arquitetura e a divisão de etapas são propostas, não constatações de implementação.
Esta revisão foi confrontada com `app.py`, `coordinator.py`, `conversation_store.py`,
`token_meter.py`, `worker.py`, `iniciar_tudo.sh`, `iniciar_modelo.sh` e com a skill local
de documentação de experimentos. Antes de cada etapa, confirmar se o baseline mudou e
registrar divergências e decisões arquiteturais. Priorizar simplicidade, compatibilidade
e evidências sobre a introdução de novas abstrações.
