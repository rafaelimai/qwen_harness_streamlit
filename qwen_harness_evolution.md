# Qwen Harness — evolução operacional e multi-modelo

## Missão
Evoluir o repositório existente sem reescrever o harness. Preservar LangGraph, Streamlit, histórico, coordenação de turns, ferramentas, persistência, verificação de artefatos, heartbeats e métricas. Inspecionar AGENTS.md, README, código, testes e contratos existentes antes de alterar qualquer componente. Este documento é uma especificação, não uma descrição verificada do código atual.

## 1. Seleção de modelos
- Introduzir um registry configurável de modelos e endpoints OpenAI-compatible, com ID estável, alias servido, caminho GGUF opcional, provider, URL, contexto, limites de saída, capacidades (tools, vision, reasoning), parâmetros e perfil de hardware.
- Descobrir modelos servidos via GET /v1/models; distinguir modelo instalado, carregado, disponível e indisponível. Não presumir que trocar o campo model carrega outro GGUF no llama.cpp.
- Permitir escolher modelo na criação de conversa e trocar entre turns na mesma conversa, preservando histórico e artefatos. Mostrar modelo solicitado e efetivamente usado, disponibilidade e contexto. Persistir seleção por conversa; configuração global é apenas default.
- Congelar configuração por turn; durante execução, bloquear troca ou agendá-la para o próximo turn. Não interromper jobs ativos de outras conversas. Registrar transição, motivo e versão do modelo. Não sobrescrever histórico de métricas.
- Validar orçamento de contexto ao trocar de modelo; oferecer compactação explícita ou recusar se exceder limite. Preservar mensagens originais. Validar compatibilidade de tool calling e formatos de reasoning; não inventar capacidades.
- Suportar endpoints simultâneos e seleção independente por conversa. Se dois modelos exigirem o mesmo servidor exclusivo, enfileirar ou solicitar troca segura, sem prometer simultaneidade.
- Adaptar camada de inferência existente por interface de provider; evitar acoplamento de Streamlit a subprocessos. Suportar endpoint externo, modo local gerenciado e modo Master Cockpit opcional. Não fazer fallback silencioso.

### Configuração ilustrativa
```yaml
models:
  - id: qwen-coder-next
    alias: qwen
    endpoint: http://127.0.0.1:8080/v1
    gguf: /home/rafael/models/Qwen3-Coder-Next/Qwen3-Coder-Next-Q4_K_M.gguf
    context_window: 32768
  - id: qwen-35b
    alias: qwen-35b
    endpoint: http://127.0.0.1:8080/v1
    gguf: ${QWEN_35B_GGUF}
    context_window: 32768
```
Confirmar caminho do segundo modelo, flags da versão instalada e capacidades antes de ativar. 32768 é um default inicial configurável, não limite intrínseco. Segredos via ambiente, nunca em Git.

## 2. Execução simplificada
Entregar scripts reais, documentados e testados, não apenas exemplos no README. Reaproveitar iniciar_tudo.sh se existente. Configuração única em arquivo local ignorado pelo Git, com exemplo versionado. Sem caminhos rígidos fora do exemplo.

| Script | Contrato |
|---|---|
| scripts/windows/start_harness.bat | Chamar launcher PowerShell; iniciar stack remota se necessário, aguardar health checks, abrir interface no navegador |
| scripts/windows/stop_harness.bat | Solicitar parada graciosa apenas dos serviços pertencentes ao harness; recusar se houver trabalho ativo |
| scripts/windows/status_harness.bat | Exibir saúde, modelo, serviços e logs recentes |
| scripts/windows/tunnel.bat | Encaminhar portas configuradas em uma única sessão; reconectar com backoff; evitar duplicatas |
| scripts/windows/switch_model.bat | Selecionar modelo por argumento ou menu; usar mesma API de troca segura da UI |
| scripts/linux/start.sh | Inicialização idempotente, health checks e logs persistentes |
| scripts/linux/stop.sh | Parada graciosa, sem pkill genérico |
| scripts/linux/status.sh | Status real, códigos de saída úteis |
| scripts/linux/switch_model.sh | Solicitar troca, validar disponibilidade, aguardar readiness e rollback se falhar |
| scripts/linux/setup.sh | Instalação/configuração repetível, sem sudo implícito |

Usar PowerShell para lógica complexa e BAT como atalhos. SSH com chave protegida e agente, host key verificada, sem senha embutida. Túnel bind 127.0.0.1, ExitOnForwardFailure, ServerAliveInterval=30, ServerAliveCountMax=3. Não matar processos alheios quando porta ocupada. Distinguir tunnel healthy de backend healthy. Abrir navegador somente após readiness. Permitir configuração de portas para evitar colisões. Exemplo homelab: rafael@192.168.0.23; llama.cpp 8080, ComfyUI 8188 remoto/8189 local, DreamVerse 8092; descobrir porta real do Streamlit.

## 3. Integração Master Cockpit
- Configuração `mode: external | local | cockpit`; external mantém funcionamento atual sem novo serviço.
- No modo cockpit, delegar ciclo de vida, GPU e troca de modelo ao Master Cockpit. Nunca executar systemctl paralelamente para o mesmo recurso.
- Consultar GET /v1/models, GET /v1/services e POST /v1/model-activations; acompanhar GET /v1/operations/{id}. Usar leases de inferência enquanto turn ativo, com heartbeat e release em finally. Contrato compartilhado no documento Master Cockpit.
- Tool opcional para POST /v1/jobs (ComfyUI e outros workloads), consulta, cancelamento autorizado e recuperação de artefatos. Agente não recebe shell privilegiado.
- Falha do cockpit: mostrar indisponibilidade, preservar conversa e tarefa; não iniciar servidor concorrente automaticamente.

## 4. Observabilidade e confiabilidade
Métricas por conversa, turn, modelo e provider: tokens input/output/cache quando informados, latência, tempo de fila, tempo de inferência, erros, throughput e IDs de jobs. Valores ausentes são desconhecidos, não zero. Preservar estados VERIFIED/PARTIALLY_VERIFIED e critérios de evidência existentes; sucesso HTTP não prova qualidade semântica. Persistir eventos de troca e recuperação. Evitar duplicação de turns e reentregas após restart.

## 5. Implementação incremental
1. Auditar código e criar mapa de mudanças; registrar decisões e baseline dos testes.
2. Registry e provider abstraction, migração retrocompatível da configuração.
3. UI de seleção por conversa, troca entre turns e métricas.
4. Scripts Windows/Linux, documentação de SSH e operação one-click.
5. Cliente Cockpit e tool de jobs, atrás de feature flag.
6. Testes de integração e documentação final.

## 6. Critérios de aceitação
- Conversas antigas abrem sem perda de histórico; harness funciona sem cockpit.
- Duas conversas podem selecionar endpoints diferentes sem vazamento de configuração.
- Troca entre turns mantém histórico e registra modelo efetivo; troca durante turn não altera execução em curso.
- Modelo ausente, incompatível ou contexto insuficiente gera erro acionável; falha de carregamento não é reportada como sucesso.
- Start repetido não duplica processos; stop não mata serviço compartilhado nem job ativo; falha SSH e porta ocupada são diagnosticadas.
- Testar mocks de provider e cockpit, concorrência, migração, timeouts, restart, troca malsucedida e recuperação. Smoke test real com dois GGUFs quando disponíveis, sem declarar VERIFIED se não executado.
- Entregar README, config.example, scripts, testes, changelog e relatório de evidências, incluindo limitações e comandos executados. Não alterar serviços reais nem instalar dependências privilegiadas sem autorização.
