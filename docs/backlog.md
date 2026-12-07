# Backlog

Registro das histórias do Astro AI Office. Cada história nasce aqui antes do código,
para o escopo não depender do histórico do chat.

## Sprint 5: testes reais do código do engenheiro

### S5-01: pytest em container isolado (feito, 874dc3c)
O código Python do engenheiro roda no `astro-sandbox` (sem rede, sem segredos,
workspace somente leitura, limites de CPU, memória e processos).

### S5-02: correção guiada pelo pytest (feito, c68ecc8)
Se o pytest falhar, o engenheiro recebe a saída do pytest e faz uma única rodada de
correção. A correção só é adotada se os testes passarem e ela não trouxer aviso de
qualidade novo. Exige `AI_PROVIDER=ollama` e `OLLAMA_CORRECTION_ENABLED=true`.

### S5-03: QA recebe o resultado real do pytest
Como responsável pela qualidade, quero que o QA veja o resultado real do pytest,
para que o relatório dele não marque como "não executado" o que já foi testado.

Critérios de aceite:
- A entrada do QA traz status, resumo e, se falhou, a saída do pytest (até 800 caracteres).
- O resultado é o do código que o QA recebe (o corrigido, se a correção do S5-02 foi adotada).
- A execução do engenheiro na resposta de `/orchestrate` traz `sandbox_tests`
  (status, resumo, saída curta).
- Sem sandbox (desligado, código não Python, sem resposta), nada muda para o QA.
- O relatório do QA começa com `Testes automáticos (pytest no sandbox): <status> (<resumo>)`,
  escrito pelo orquestrador (não pelo modelo) e gravado também no histórico da execução.
  Ajuste após teste real (tarefa 27): o qwen2.5-coder:3b ignorava a instrução de copiar a linha.

### S5-04: resultado do pytest no painel e no histórico
Como quem acompanha o escritório, quero ver no painel e no histórico da tarefa se o
código do engenheiro passou no pytest, sem precisar abrir os logs do Docker.

Critérios de aceite:
- `agent_executions` ganha `sandbox_status`, `sandbox_summary` e `sandbox_output`
  (até 800 caracteres), com migração automática de bancos já existentes.
- Cada execução do engenheiro guarda o resultado do próprio código: a original e a
  de correção (S5-02) têm cada uma o seu.
- `/tasks/{id}/executions` e `/executions/{id}` trazem os campos novos.
- As visões do painel (`/dashboard/activity`, `/dashboard/monitoring`) trazem
  `sandbox_tests` (status e resumo) e a tabela "Recent activity" mostra um selo pytest.
- Falha ao gravar o resultado não muda a orquestração; sem sandbox, os campos ficam vazios.

### S5-05: decisão humana quando o pytest continua falhando
Como responsável pela entrega, quero que a tarefa cujo código final não passa no pytest
fique marcada para revisão humana, para que código quebrado não pareça pronto.

Critérios de aceite:
- O motor de decisão ganha a categoria `quality`: `SANDBOX_TESTS_FAILED` (status
  failed/error) e `SANDBOX_TIMEOUT` (timeout) dão `NEEDS_HUMAN` com motivo em português.
- Vale para o código que segue para o QA: o corrigido, se a correção do S5-02 foi
  adotada; senão, o original (correção desligada, descartada ou com erro).
- `passed`, `no_tests`, `unavailable` ou sem sandbox não marcam nada.
- A tarefa termina `completed` (os agentes rodaram), e `tasks.needs_human_reason` guarda o
  motivo (migração automática). A resposta de `/orchestrate` traz `decision`
  (`decision`, `code`, `reason`).
- Log `quality_decision task_id=... execution_id=... code=... decision=NEEDS_HUMAN reason=...`.
- O painel conta as tarefas marcadas (`tasks.needs_human` no overview) e mostra a linha
  "Needs human" no resumo de tarefas.
- Erro ao gravar a marcação não muda a orquestração.

## Próximas (a priorizar)
- S5-06: permitir que o humano limpe a marcação (aprovar ou reabrir a tarefa) pela API.
- S5-07: tratar `no_tests` (engenheiro não escreveu testes) como aviso de qualidade.
