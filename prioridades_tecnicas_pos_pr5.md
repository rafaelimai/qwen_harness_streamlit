# Harness — problemas prioritários após o PR 5

**Projeto:** `rafaelimai/qwen_harness_streamlit`
**Referência:** PR 5 — *Add token metering and automatic conversation continuations*
**Objetivo:** registrar os problemas que devem ser endereçados a seguir, suas justificativas, a direção de solução e critérios objetivos de aceite.

## 1. Contexto

O PR 5 representou uma evolução relevante da harness. Foram introduzidos, entre outros elementos:

- retomada automática da conversa depois da conclusão de jobs;
- outbox persistente de continuações;
- *fencing tokens* e leases para tentativas de continuação;
- reconciliação de continuações ausentes;
- medição persistente de chamadas físicas à LLM;
- persistência transacional de conversas e turnos no `ConversationStore`;
- interrupção de ciclos consecutivos de ferramentas sem progresso.

Entretanto, a harness está em uma etapa de transição. O novo modelo transacional existe, mas o fluxo operacional ainda utiliza `conversation.json`, `st.session_state` e execução de `graph.stream()` dentro do Streamlit. Assim, parte das garantias implementadas ainda não protege o caminho efetivamente utilizado pela aplicação.

O objetivo imediato não deve ser acrescentar mais funcionalidades, mas consolidar uma única fonte de verdade e estender as garantias de idempotência e autoridade até os efeitos persistidos.

## 2. Ordem recomendada de tratamento

| Prioridade | Problema | Risco principal |
|---|---|---|
| P0 | `ConversationStore` não integrado ao fluxo principal | Duas fontes de verdade e atualizações perdidas |
| P0 | *Fencing* não protege a gravação de mensagens e outros efeitos | Tentativa obsoleta ainda pode alterar a conversa |
| P0 | Continuação `failed` sem recuperação operacional | A conversa pode ficar sem análise e sem fallback |
| P1 | Ausência de serialização completa por conversa | Duas continuações podem atuar concorrentemente no mesmo histórico |
| P1 | Lease do coordenador sem renovação | Execuções longas podem ser retomadas em duplicidade |
| P1 | Modelo e configuração não congelados no turno efetivo | Retomada pode usar configuração diferente da original |
| P1 | Ordem entre mensagem humana e continuação não formalizada | Respostas automáticas podem atravessar entradas recentes |
| P2 | Token Meter pouco correlacionado ao fluxo lógico | Consumo é conhecido, mas sua finalidade permanece ambígua |
| P2 | Falta de CI e testes concorrentes | Condições de corrida permanecem sem validação sistemática |

## 3. P0 — Integrar o `ConversationStore` como fonte de verdade

### Problema

O `ConversationStore` implementa mensagens ordenadas, turnos, seleção de modelo, leases, *fencing*, commit transacional e eventos auditáveis. Contudo, `app.py`, `coordinator.py` e o fluxo do agente continuam usando principalmente `conversation.json` e `save_messages()`.

### Justificativa

Enquanto o histórico puder ser gravado tanto pela interface quanto pelo coordenador por meio de substituição de arquivo, existe a possibilidade de:

- o Streamlit sobrescrever uma resposta gerada em segundo plano;
- o coordenador trabalhar sobre uma cópia antiga do histórico;
- duas gravações válidas, feitas em processos diferentes, perderem uma das atualizações;
- o estado apresentado pela UI divergir do estado considerado pelo agente;
- as garantias de revisão, ordem e autoridade do SQLite não alcançarem a conversa real.

Além disso, o navegador ainda é proprietário dos turnos normais porque o Streamlit executa `graph.stream()` diretamente. A retomada pós-job foi desacoplada, mas a inferência conversacional comum ainda pode depender do ciclo de vida da sessão web.

### Direção recomendada

1. A UI deve submeter mensagens por `submit_user_message()` com um `client_message_id` estável.
2. O coordenador deve reivindicar o turno por `claim_turn()`.
3. O LangGraph deve executar fora do processo Streamlit.
4. A resposta definitiva deve ser publicada por `commit_turn()`.
5. A UI deve apenas consultar uma projeção persistida da conversa.
6. `conversation.json` deve permanecer temporariamente apenas como migração, exportação ou compatibilidade de leitura.
7. Depois da migração, nenhuma parte do fluxo operacional deve substituir diretamente o arquivo JSON.

### Critérios de aceite

- Fechar ou recarregar o navegador não interrompe um turno já submetido.
- Duas instâncias da UI exibem a mesma sequência autoritativa de mensagens.
- Não há gravação operacional em `conversation.json` por UI ou coordenador.
- Toda mensagem persistida possui identidade, sequência e associação com um turno.
- O histórico não pode ser alterado por uma tentativa que não detenha a autoridade vigente.

## 4. P0 — Estender o fencing até os efeitos persistidos

### Problema

O token da continuação protege a chamada a `finish_continuation()`, mas a resposta é gravada no histórico antes dessa confirmação. Assim, uma tentativa pode perder o lease, continuar executando e ainda modificar a conversa.

### Justificativa

O *fencing* só é efetivo quando protege o efeito, não apenas o status administrativo. Um cenário possível é:

1. o coordenador A reivindica a continuação;
2. sua execução demora e o lease expira;
3. o coordenador B reivindica a mesma continuação;
4. A grava uma resposta no histórico;
5. B também grava uma resposta;
6. apenas B consegue concluir formalmente a continuação.

Nesse caso, a tabela de controle parecerá correta, mas a conversa conterá um efeito produzido por uma tentativa obsoleta.

### Direção recomendada

- Produzir mensagens candidatas fora do histórico autoritativo.
- Verificar o *fencing token* imediatamente antes da publicação.
- Gravar as mensagens e concluir o turno na mesma transação.
- Fazer operações com efeitos colaterais utilizarem chaves idempotentes estáveis por operação lógica.
- Interromper a execução quando a renovação ou a verificação de autoridade falhar.

### Critérios de aceite

- Uma tentativa com token obsoleto não grava mensagens.
- Reexecutar o mesmo commit não duplica a resposta definitiva.
- Falha depois da geração, mas antes do commit, não torna a resposta visível.
- Falha depois do commit não provoca uma segunda resposta em uma nova tentativa.
- Uma ferramenta já executada não é repetida apenas porque a chamada à LLM foi retomada.

## 5. P0 — Criar recuperação para continuações com falha

### Problema

O fallback manual de “Analisar resultado” foi removido. Ao mesmo tempo, uma continuação marcada como `failed` não volta a ser reivindicada automaticamente e não possui um caminho claro de recuperação pelo usuário.

### Justificativa

Falhas transitórias são esperadas: servidor de modelo indisponível, timeout, reinício do processo, erro de parsing ou falha temporária de uma ferramenta. Sem política de retry ou ação manual, um job pode terminar corretamente, mas nunca receber análise final.

Retentar indefinidamente também não é adequado, porque erros determinísticos criariam ciclos permanentes e consumo desnecessário.

### Direção recomendada

- Registrar `attempt_number`, erro da última tentativa e `next_attempt_at`.
- Aplicar número máximo de tentativas automáticas e *backoff*.
- Após esgotamento, permitir “Tentar análise novamente”.
- Permitir “Dispensar análise automática” com registro da decisão.
- Diferenciar falha transitória, perda de autoridade e falha determinística quando possível.

### Critérios de aceite

- Uma falha transitória pode ser retomada automaticamente.
- Uma falha determinística não gera loop infinito.
- A UI informa quantidade de tentativas e último erro.
- O usuário consegue solicitar nova tentativa após o limite.
- A decisão de dispensar a análise fica auditável.

## 6. P1 — Garantir somente um turno ativo por conversa

### Problema

A deduplicação atual é forte por `job_id`, mas duas continuações pertencentes à mesma conversa podem ser reivindicadas simultaneamente por processos diferentes.

### Justificativa

Se dois jobs terminarem próximos um do outro, dois coordenadores podem carregar o mesmo histórico e produzir respostas concorrentes. Mesmo que cada continuação individual seja idempotente, a conversa compartilhada não estará serializada.

Esse problema deve ser resolvido no nível da conversa, não por convenção de executar apenas uma instância do coordenador.

### Direção recomendada

- Converter continuações em entradas da mesma fila de turnos usada para mensagens humanas; ou
- aplicar uma restrição transacional equivalente a um único turno `running` por `session_id`.
- Preservar todos os eventos de jobs terminados, mesmo quando forem consolidados no mesmo turno.

### Critérios de aceite

- Dois coordenadores não conseguem executar turnos simultâneos da mesma conversa.
- Conversas diferentes continuam podendo avançar concorrentemente.
- Dois jobs concluídos não perdem seus eventos.
- A ordem final dos eventos é determinística e auditável.

## 7. P1 — Renovar o lease durante a execução

### Problema

O coordenador recebe um lease com duração definida, mas não o renova enquanto o LangGraph está executando.

### Justificativa

Uma inferência local, uma análise extensa ou uma ferramenta lenta pode ultrapassar o período do lease. Nesse caso, uma segunda tentativa pode começar enquanto a primeira continua ativa.

O lease representa liveness, não prova de autoridade permanente. Por isso, sua renovação reduz retomadas desnecessárias, mas não substitui a verificação do token no commit.

### Direção recomendada

- Renovar o lease periodicamente por heartbeat.
- Usar intervalo significativamente menor que a duração total do lease.
- Encerrar ou invalidar a execução local quando a renovação falhar.
- Verificar novamente o token antes de todo commit autoritativo.
- Registrar perda de lease como evento específico.

### Critérios de aceite

- Um turno saudável de longa duração não é reivindicado novamente.
- A perda de autoridade impede a publicação da resposta.
- A morte do processo permite retomada após expiração do lease.
- O sistema distingue timeout da LLM de perda de autoridade do coordenador.

## 8. P1 — Congelar modelo e configuração por turno

### Problema

O `ConversationStore` possui seleção de modelo e snapshot por turno, mas o coordenador operacional ainda carrega configurações da sessão no momento da continuação.

### Justificativa

Se o usuário trocar o modelo depois que um trabalho foi iniciado, a continuação poderá utilizar uma configuração diferente da que originou aquele fluxo. Isso prejudica reprodutibilidade, auditoria e interpretação do Token Meter.

### Direção recomendada

Persistir no turno, no momento da submissão:

- `model_id`;
- endpoint ou backend lógico;
- temperatura;
- máximo de tokens;
- limite de contexto;
- versão ou digest do modelo, quando disponível;
- versão da configuração de ferramentas e políticas relevantes.

Alterações na UI devem afetar apenas turnos futuros. Qualquer fallback de modelo deve ser explícito e auditável.

### Critérios de aceite

- Trocar o modelo na UI não altera um turno pendente ou ativo.
- Uma retomada utiliza o snapshot do turno original.
- O Token Meter registra a identidade efetivamente usada.
- Fallback de modelo produz evento contendo motivo e modelos anterior e substituto.

## 9. P1 — Formalizar a ordem entre mensagens humanas e continuações

### Problema

Ainda não existe uma política operacional completa para o caso em que uma mensagem humana chega enquanto há resultado de job aguardando continuação.

### Justificativa

Sem uma única sequência autoritativa, a continuação pode responder a um contexto antigo, atravessar uma orientação nova do usuário ou fazer uma nova execução que o usuário acabou de cancelar verbalmente.

### Direção recomendada

- Registrar mensagens humanas e eventos estruturais na mesma ordem persistida.
- Dar prioridade à mensagem humana recebida antes do claim da continuação.
- Quando apropriado, processar a nova mensagem e o resultado do job no mesmo turno.
- Se a continuação já estiver ativa, criar o turno humano seguinte sem sobrescrever o contexto.
- Tornar explícita a regra para agrupar múltiplas mensagens recebidas antes do claim.

### Critérios de aceite

- Uma mensagem anterior ao claim é observada pelo próximo turno.
- Uma mensagem posterior ao claim não altera silenciosamente o snapshot já executado.
- Nenhum evento ou mensagem é perdido.
- A sequência que determinou cada resposta pode ser reconstruída.

## 10. P2 — Completar a correlação do Token Meter

### Problema

O Token Meter registra corretamente chamadas físicas por sessão e modelo, mas os campos `turn_id`, `task_id`, `cycle_id` e propósito específico ainda não estão plenamente alimentados pelo runtime.

### Justificativa

O total de tokens é útil, mas não responde sozinho:

- qual turno consumiu mais;
- quanto custou a análise pós-job;
- quanto foi gasto em revisão de segurança;
- quanto foi consumido por ciclos de validação;
- quais chamadas falharam antes de produzir resultado útil.

### Direção recomendada

- Propagar o contexto lógico para cada chamada à LLM.
- Distinguir resposta principal, revisão semântica, análise pós-job, validação e chamadas auxiliares.
- Tratar chamadas iniciadas sem evento terminal após crash.
- Considerar conhecido o total informado diretamente pelo provedor, mesmo quando entrada e saída não vierem separadas.
- Futuramente, calcular custo equivalente e tokens por resultado validado.

### Critérios de aceite

- Toda chamada possui sessão, modelo, turno e propósito quando aplicável.
- É possível agregar consumo por conversa, turno, job, ciclo, modelo e finalidade.
- Chamadas abandonadas ficam visíveis.
- Métricas não tratam ausência de informação como zero.

## 11. P2 — Adicionar CI e testes de concorrência

### Problema

O PR informa uma suíte local aprovada, mas não há execução associada de GitHub Actions. Além disso, os riscos restantes estão concentrados em falhas entre processos e condições de corrida.

### Justificativa

Testes unitários sequenciais não demonstram que leases, fencing e gravações concorrentes funcionam sob interleavings adversos. A presença de CI também torna a evolução do repositório mais verificável e reduz regressões.

### Cenários mínimos

1. Dois coordenadores reivindicando continuações da mesma conversa.
2. Lease expirando durante inferência.
3. Crash depois da geração e antes do commit.
4. Crash depois do commit e antes da confirmação externa.
5. Mensagem humana chegando durante uma continuação.
6. Duas instâncias tentando gravar no mesmo histórico.
7. Troca de modelo durante turno ativo.
8. Ferramenta executada seguida de perda da resposta da LLM.
9. Reinício com medições de tokens ainda em `STARTED`.

### Critérios de aceite

- A suíte é executada automaticamente em cada pull request.
- Os testes exercitam processos ou conexões SQLite realmente concorrentes.
- Uma tentativa obsoleta nunca consegue publicar efeitos.
- Os testes demonstram recuperação após crash nos limites transacionais relevantes.

## 12. Escopo recomendado para o próximo PR

### Nome sugerido

**Integrate transactional conversation turns**

### Escopo

1. Integrar `ConversationStore` ao coordenador.
2. Representar continuações como turnos persistidos.
3. Publicar respostas somente por commit transacional protegido por fencing.
4. Garantir um turno ativo por conversa.
5. Adicionar renovação de lease.
6. Criar testes com dois coordenadores concorrentes.
7. Manter o Streamlit como projeção de leitura e entrada de comandos.

### Fora do escopo desse PR

- roteamento automático entre múltiplos modelos;
- paralelismo de GPU;
- orçamento rígido de tokens;
- supervisor completo de processos;
- dashboards avançados;
- troca automática de modelo por subtarefa.

Essa limitação de escopo é importante porque o risco atual não decorre da ausência de funcionalidades. Ele decorre da coexistência de duas fontes de verdade e da diferença entre proteger o status de uma tentativa e proteger os efeitos que ela produz.

## 13. Definição de pronto para esta etapa

Esta etapa pode ser considerada concluída quando:

- o Streamlit não executa diretamente turnos do agente;
- o SQLite é a única fonte autoritativa da conversa;
- existe no máximo um turno ativo por conversa;
- modelo e configuração são imutáveis durante o turno;
- mensagens só são publicadas por tentativa com fencing válido;
- perda do navegador não interrompe o trabalho;
- falhas de continuação possuem retry limitado e recuperação manual;
- mensagens humanas e eventos estruturais obedecem a uma ordem persistida;
- consumo de tokens pode ser correlacionado ao turno;
- testes automatizados demonstram recuperação após concorrência, perda de lease e crash.

## 14. Síntese

O PR 5 criou boa parte das abstrações corretas, especialmente outbox, reconciliação, fencing, medição de inferências e persistência transacional de turnos. O próximo passo não é redesenhar essas abstrações, mas conectá-las ao fluxo real.

A prioridade arquitetural é transformar o `ConversationStore` na única autoridade da conversa e garantir que o fencing alcance a gravação das respostas e os demais efeitos. Depois disso, recuperação de falhas, ordenação de eventos, snapshots de modelo e observabilidade poderão ser aprofundados sobre uma base coerente.

## 15. Decisões de implementação

Decisões confirmadas pelo responsável do projeto em 29/11/2026:

1. **Migração gradual por conversa:** importar `conversation.json`, verificar a
   equivalência e efetuar um corte autoritativo para SQLite. Não manter *dual-write*
   operacional.
2. **Retry de ferramentas:** repetir automaticamente somente operações de leitura ou
   ferramentas comprovadamente idempotentes. Efeitos incertos exigem reconciliação ou
   decisão humana.
3. **Prioridade causal do resultado:** resultados de jobs aguardando análise têm
   prioridade sobre mensagens comuns. Ações explícitas de controle — cancelar, pausar ou
   dispensar — podem preemptar a continuação. Texto livre não deve ser interpretado como
   controle por heurística ambígua; a ação precisa entrar por comando estruturado.
4. **Continuações legadas:** não executar estados `RESUME_PENDING` do esquema antigo.
   Preservar a tabela, registrar a dispensa de forma auditável e expor a quantidade e os
   `job_id` afetados.
5. **Falhas de continuação:** realizar até três tentativas automáticas com *backoff*.
   Depois do limite, permitir nova tentativa manual ou dispensa auditável.
