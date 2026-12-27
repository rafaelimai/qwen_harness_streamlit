# Qwen Harness — Migração para inferência exclusiva via Master Cockpit

## 1. Objetivo

Evoluir `rafaelimai/qwen_harness_streamlit` a partir da revisão auditada `57ad20920417cbbe502a088165ca1197e2011bfb`. Reauditar HEAD antes de implementar. Preservar LangGraph, Streamlit, SQLite, Turn Coordinator, sandbox Docker sem rede, validação, token meter e histórico. Este documento substitui instruções anteriores que permitiam a Harness administrar ou acessar llama.cpp diretamente.

**Regra obrigatória:** toda inferência, inclusive chamadas auxiliares, discovery e seleção de modelo, passa pelo Master Cockpit. Não manter fallback direto para llama.cpp, nem modo standalone de inferência. A Harness pode abrir sem Cockpit para consultar histórico e artefatos, mas novas inferências devem falhar de forma explícita ou aguardar recuperação. O Cockpit pode futuramente encaminhar a outros providers; a Harness não os acessa diretamente.

## 2. Contrato de integração

Usar a especificação complementar `master_cockpit_inference_gateway.md` e OpenAPI/fixtures versionadas do Cockpit. Base URL padrão `http://127.0.0.1:8765`, configurável por `COCKPIT_BASE_URL`; token por `COCKPIT_API_TOKEN`, nunca persistido em conversas, logs ou arquivos versionados. Endpoint OpenAI-compatible para ChatOpenAI: `${COCKPIT_BASE_URL}/v1`.

| Operação | API do Cockpit |
|---|---|
| Health | GET /health |
| Discovery OpenAI | GET /v1/models |
| Metadados e modelo ativo | GET /v1/model-registry |
| Ativação | POST /v1/model-activations |
| Acompanhar ativação | GET /v1/operations/{id} |
| Inferência | POST /v1/chat/completions |
| Telemetria | GET /v1/hardware, GET /v1/services |
| Jobs multimodais | POST /v1/jobs, GET /v1/jobs/{id}, POST /v1/jobs/{id}/cancel |

Endpoints de ativação, registry e chat ainda precisam ser implementados no Cockpit conforme auditoria; usar mocks durante desenvolvimento, nunca apresentar mock como backend real.

## 3. Alterações de código

- `inference.py`: preservar `InferenceGatewayProtocol`, implementar `CockpitInferenceGateway`. Construir ChatOpenAI exclusivamente com base URL do Cockpit, token real, modelo lógico e callbacks existentes. Não aceitar URL arbitrária vinda do modelo ou conversa. Revisar `InferenceRequest`: remover base_url por conversa ou validar que coincide com configuração central; migrar registros antigos sem perder histórico. Remover gateway direto da execução de produção; testes podem usar doubles injetados.
- `cockpit_client.py`: cliente HTTP tipado para health, registry, operações, jobs e telemetria; timeouts, erros estruturados, autenticação, idempotência, retry apenas seguro. Não repetir inferência automaticamente após envio ambíguo. Separar disponibilidade do Cockpit da disponibilidade do modelo.
- `model_discovery.py` e `model_profiles.py`: consultar apenas Cockpit. Perfis da Harness guardam preferências de geração e ID lógico, não caminho GGUF, threads, GPU layers ou endpoint físico. Contexto/capacidades vêm do registry; aplicar limite efetivo. Migrar alias legado `qwen` para ID explícito somente com mapeamento confirmado; se ambíguo, pedir escolha. Não inferir identidade pelo alias.
- `app.py`, `agente.py`, `coordinator.py`, `conversation_runtime.py`: usar gateway central em todos os caminhos, inclusive pré-cálculo de perguntas, avaliação, retomada, streaming, ferramentas e chamadas auxiliares. Buscar no código por ChatOpenAI, requests, OpenAI, LLAMA_BASE_URL, 8080 e subprocessos; eliminar bypasses de produção. Revisar dependências e documentação.
- `token_meter.py`: preservar uma medição por chamada física, ID lógico, identidade/revisão efetiva quando disponível, request ID, tokens e cache fornecidos pelo gateway; valores ausentes continuam desconhecidos. Não duplicar uso em streaming ou retomada.

## 4. Seleção de modelo e ciclo do turno

UI lista modelos registrados pelo Cockpit e distingue disponível, ativo, carregando, indisponível. IDs propostos: `qwen-coder-next-80b-q4km`, `qwen-35b-a3b-q4km`; confirmar com registry. Usuário seleciona por conversa; mudança só entre turnos, preservando histórico. Fixar ID e revisão efetiva no turno; se modelo não ativo, solicitar ativação com chave idempotente, persistir operation_id e aguardar fora da inferência. Mostrar progresso sem bloquear navegador; coordinator retoma após sucesso. Se falhar, mostrar erro e permitir nova tentativa explícita; nunca substituir modelo silenciosamente.

O Cockpit mantém leases internas por requisição de inferência e controla drain. A Harness não adquire GPU diretamente. Para preservar identidade ao longo de turnos com múltiplas chamadas, validar revisão em cada chamada e solicitar novamente o mesmo modelo se necessário; não misturar resultados de outro modelo sem decisão explícita. Se contrato futuro exigir reserva por turno, definir lease de intenção separada, liberada antes de esperar job incompatível; evitar deadlock. Não manter lock de inferência enquanto aguarda ativação ou geração de mídia.

## 5. Ferramentas do agente

Criar `cockpit_tools.py` com ferramentas controladas `inspect_hardware`, `list_services`, `list_models`, posteriormente `submit_media_job`, `get_cockpit_job_status`, `cancel_cockpit_job`, `retrieve_artifact`. Validar schemas, limites e autorização; ferramentas não recebem URLs arbitrárias, shell, caminhos do host ou comandos de administração. O agente pode propor modelo/capacidade, mas ativação segue política e autorização da aplicação. Não disponibilizar token ao LLM. Não abrir rede dos containers Docker; chamadas ocorrem no processo confiável da Harness.

Jobs assíncronos: persistir ID externo e correlação com conversa/turno, encerrar inferência, permitir ao Cockpit liberar GPU, coordinator acompanha e retoma após resultado e restauração do modelo. Não confundir job aceito com executado; validar artefatos, hash, tipo e limites antes de publicar no workspace. Usar mecanismo de validação existente e não declarar sucesso sem evidência.

## 6. Scripts e migração operacional

- `iniciar_tudo.sh`: iniciar apenas interface, worker e coordinator. Remover janela modelo, detecção de porta 8080, reuse_model, validação de GGUF/llama-server, propagação de MODEL_PATH/THREADS/CONTEXT/LLAMA_SERVER. Verificar health do Cockpit e exibir estado degradado se indisponível; não iniciar Cockpit ou llama.cpp implicitamente.
- `encerrar_tudo.sh`: parar apenas processos pertencentes à Harness; não tocar Cockpit, llama.cpp ou ComfyUI.
- `iniciar_modelo.sh`: remover do fluxo e substituir por aviso de migração (ou remover após atualizar referências). Não deixar caminho operacional alternativo.
- Windows: `start_harness.bat`, `status_harness.bat`, `stop_harness.bat` ou wrappers PowerShell para SSH ao Ubuntu, túnel local configurável apenas da interface 8501 e opcional API Cockpit 18765; não abrir 8080. Reutilizar túnel existente com verificação de identidade ou reportar conflito; não matar processos desconhecidos. Preferir atalho único do Cockpit quando disponível. Linux scripts idempotentes, logs e status claros.
- Remover variáveis legadas de configuração direta; detectar configuração antiga e emitir instrução de migração, sem fallback. Fazer backup de data/ antes de migração de schema. Não alterar registros históricos de consumo ou identidade.

## 7. Testes e critérios de aceitação

1. Testes unitários com mock HTTP do contrato: health, autenticação, discovery, ativação assíncrona, erros, streaming, tool calls, usage, contexto e cancelamento.
2. Testes de todos os caminhos de inferência, inclusive chamadas auxiliares e coordinator: nenhum acesso direto a 8080 ou provider externo; nenhuma criação de processo llama.cpp. Teste de regressão de scripts e busca estática, complementado por teste de rede instrumentado.
3. Cockpit offline: histórico acessível, nova inferência bloqueada com mensagem clara, sem fallback, sem perder turno. Recuperação e retry explícito sem duplicar chamadas ou jobs.
4. Troca 35B -> 80B entre turnos: histórico preservado, ID efetivo correto, tokens atribuídos corretamente; rejeitar mudança durante turno ativo.
5. Integração real com Cockpit: conversa simples, tool calling, streaming, pergunta auxiliar, tarefa Python isolada e retomada pelo coordinator. Confirmar logs de inferência no Cockpit e ausência de conexão direta da Harness ao backend.
6. Quando jobs multimodais estiverem prontos: solicitar imagem, persistir job, liberar inferência, aguardar, retomar com artefato verificado; testar falha, cancelamento e restart.
7. Executar suíte existente e teste Docker real; preservar garantias de isolamento, idempotência e validação. Registrar evidências, falhas e limitações. Não declarar VERIFIED com mocks apenas.

## 8. Sequência de entrega

A: cliente, gateway, mocks e migração de configuração; B: integração de todos os caminhos, UI de modelos e scripts; C: homologação real após gateway do Cockpit estar pronto; D: ferramentas multimodais após scheduler. Não ativar a migração em produção antes de o Cockpit fornecer inferência real compatível. Durante desenvolvimento, manter a versão anterior implantada separadamente, sem executar dois proprietários do llama.cpp simultaneamente. Após cutover, a Harness depende do Cockpit por desenho; rollback operacional exige parada coordenada e restauração explícita da versão anterior, nunca fallback automático.
