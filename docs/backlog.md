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

### S5-06: revisão humana pela API (aprovar ou reabrir)
Como responsável pela entrega, quero resolver a marcação "precisa de humano" pela API,
aprovando o código como está ou reabrindo a tarefa para o escritório tentar de novo.

Critérios de aceite:
- `POST /tasks/{id}/review` com `{"action": "approve" | "reopen", "note": "..."}`
  (nota opcional, até 500 caracteres).
- approve: limpa `needs_human_reason`; a tarefa continua `completed`.
- reopen: limpa `needs_human_reason` e volta a tarefa para `pending`, na mesma transação;
  `POST /tasks/{id}/orchestrate` roda de novo com uma nova revisão do plano.
- A revisão fica registrada em `tasks.human_review`, `human_review_note`,
  `human_reviewed_at` (migração automática) e no log `human_review task_id=... action=...`.
- 404 para tarefa inexistente; 409 `task_not_flagged` se a tarefa não está marcada ou
  está `in_progress`.
- Ao concluir uma orquestração sem falha de pytest, a marcação antiga é limpa
  (tarefa reaberta pelo PATCH de status também não fica com motivo velho).

### S5-07: código Python sem testes
Como responsável pela qualidade, quero que código Python sem testes pytest não passe
como pronto, porque nada verificou que ele funciona.

Critérios de aceite:
- `no_tests` no sandbox dispara a correção do S5-02 com um pedido específico: incluir
  2 ou 3 funções `def test_...` no mesmo bloco. A correção é adotada se os testes passarem.
- Se o código final continuar `no_tests`, o motor de decisão dá `NEEDS_HUMAN` com
  `SANDBOX_NO_TESTS` e a tarefa fica marcada (S5-05).
- Código que não é Python (sem sandbox) continua sem marcação.

### S5-08: tarefas no painel
Como usuário do escritório, quero criar, orquestrar e revisar tarefas pelo painel, sem
precisar de comandos no PowerShell.

Critérios de aceite:
- Seção "Tasks" no painel com as tarefas (id, título, status, selo "Needs human" com motivo).
- Formulário para criar tarefa (título e descrição, mesmos limites da API).
- Botão "Orchestrate" para tarefas `pending`; o painel avisa enquanto a orquestração roda.
- Botões "Approve" e "Reopen" para tarefas marcadas, chamando `/tasks/{id}/review`.
- `GET /` no navegador (Accept text/html) redireciona para `/dashboard-ui/`;
  clientes de API continuam recebendo o JSON de status.
- Textos da página escapados (sem HTML vindo de título ou motivo).

### S5-09: documentação e configuração
- README em português: como subir, painel, fluxo da tarefa, sandbox, correções,
  revisão humana, variáveis de ambiente.
- `.env.example` com todas as variáveis lidas pelo código.
- `requirements-dev.txt` com pytest e httpx para rodar os testes.

### S5-11: recuperar orquestrações interrompidas
Achado no teste real: a tarefa 1 ficou `in_progress` desde 29/11 porque o app reiniciou no
meio da orquestração; a API recusa mudar status `in_progress`, então ela ficava presa.

Critérios de aceite:
- Ao subir o app (lifespan do FastAPI), tarefas `in_progress` viram `failed`; planos e
  revisões `executing` viram `failed`; execuções `running` viram `failed`, todos com
  `ORCHESTRATION_INTERRUPTED` (categoria `orchestration`), numa transação.
- Motor de decisão: `ORCHESTRATION_INTERRUPTED` dá `RETRY_ELIGIBLE`. Log
  `orchestration_interrupted task_ids=... decision=... reason=...`.
- A tarefa recuperada pode voltar a `pending` (PATCH de status) e ser orquestrada de novo.
- Sem nada preso, nada muda e nada é logado.

### S5-10: teste ponta a ponta real (feito em 07/12/2026)
- Subir com `docker compose up -d --build`, criar e orquestrar tarefas reais pelo Ollama,
  conferir sandbox, QA, painel e revisão humana. Corrigir o que falhar.

Resultado (Docker + Ollama `qwen2.5-coder:3b`):
- Tarefa 28 "Funcao soma" (API): pytest `3 passed`; relatório do QA começa com a linha do pytest.
- Tarefa 29 "Validar CPF" (criada e orquestrada pelo painel): pytest falhou, correção
  descartada (`engenheiro_2.py` também falhou), `NEEDS_HUMAN`. O teste falho era do modelo
  (CPF de exemplo inválido tratado como válido), o caso certo para revisão humana.
- Reopen pelo painel: tarefa voltou a `pending`, nova orquestração com nova revisão do plano
  (`engenheiro_3.py`/`engenheiro_4.py`), marcada de novo. Approve pelo painel: `approved`.
- Tarefa 1, presa em `in_progress` desde 29/11: recuperada para `failed` ao subir (S5-11).
- Ajuste feito: a tabela de tarefas só redesenha quando os dados mudam (antes, o refresh de
  5 s trocava os botões e podia perder o clique).

## Sprint 6: uso do dia a dia

### S6-01: orquestração em segundo plano
Como usuário do painel, quero disparar a orquestração e ter resposta na hora, porque hoje
o POST fica aberto de 1 a 6 minutos e uma aba fechada ou um timeout esconde o resultado.

Critérios de aceite:
- `POST /tasks/{id}/orchestrate?background=true` responde `202` na hora com a tarefa e
  `"orchestration": "queued"`; a orquestração roda depois da resposta.
- 404 para tarefa inexistente; 409 `task_not_eligible` se a tarefa não está `pending` ou
  já foi enfileirada (dois cliques rápidos não geram duas orquestrações).
- Sem `background` (ou `false`), a rota continua síncrona como antes (PowerShell, testes).
- Fim da orquestração em segundo plano no log:
  `orchestration_background task_id=... result=completed|failed decision=... code=...`.
  Erro na orquestração não derruba o app; a tarefa fica `failed` como no modo síncrono.
- O painel usa o modo em segundo plano: mostra "Orchestrating…" enquanto a tarefa está
  enfileirada ou `in_progress` e avisa quando ela termina (completed, failed, needs human).
- Reinício no meio continua coberto pelo S5-11.

Resultado do teste real (07/12/2026, Docker + Ollama):
- Tarefa 30 (API): `202` em 0,07 s; segundo POST deu 409 `queued`; terminou em ~2 min,
  pytest `1 passed`, log `orchestration_background ... result=completed`.
- Tarefa 31 (criada e orquestrada pelo painel): aviso "orchestration queued", linha
  "Orchestrating…" (também após recarregar a página) e aviso "Task #31 completed." ao fim.
- Achado: o painel mostra só as 20 tarefas mais recentes; as pendentes antigas (#2 a #5) não
  aparecem lá (ideia anotada abaixo).

### S6-02: filtro e paginação na seção Tasks
Achado no S6-01: o painel mostrava só as 20 tarefas mais recentes, e as pendentes antigas
(#2 a #5) não apareciam para orquestrar.

Critérios de aceite:
- Filtro por status na seção Tasks: All, Pending, In progress, Completed, Failed e
  Needs human (tarefas com `needs_human_reason`), com a contagem de cada um.
- Paginação de 10 em 10 (← →) com "Showing X–Y of Z"; trocar o filtro volta à página 1.
- Todas as tarefas ficam alcançáveis pelo painel; filtro e página se mantêm no refresh de 5 s.
- Os botões não são redesenhados sem mudança nos dados (mantém o ajuste do S5-10).

### S6-03: menos testes com exemplos inventados
Achado no S5-10 (tarefa 29): o modelo escreveu um teste com um CPF "válido" inventado
(`708.389.875-05`); o código estava certo e a tarefa foi para revisão humana por causa do teste.

Critérios de aceite:
- A instrução do engenheiro (Ollama, até 10 linhas) pede que exemplos com dígito verificador
  ou regra de calendário (CPF, CNPJ, cartão, datas) não sejam digitados de memória como
  válidos: o teste gera o exemplo válido com o próprio cálculo, ou usa casos óbvios.
- A correção pelo pytest (S5-02) pede para ver primeiro se o erro está no código ou no valor
  esperado do teste; exemplo errado no teste é trocado por um gerado, sem remover a verificação
  e sem enfraquecer testes corretos.
- `timeout` no sandbox também ganha a rodada de correção, com pedido próprio (procurar laço
  sem fim; calcular exemplos direto, sem random nem `while True`). Achado na tarefa 32: o modelo
  gerou o CPF "por sorteio" num `while True` que nunca acha um válido.
- Teste real: reorquestrar "Validar CPF" com o Ollama e registrar o resultado aqui.
- Modelo maior continua opcional (`OLLAMA_MODEL`); o README cita a troca.

Resultado do teste real (07/12/2026), mesma tarefa "Validar CPF":

| Tarefa | Modelo | Resultado |
|---|---|---|
| 32 | qwen2.5-coder:3b | seguiu a instrução, mas gerou o CPF "por sorteio" num `while True` sem fim: `timeout` (levou à correção no timeout) |
| 33 | qwen2.5-coder:3b | ignorou a instrução e digitou `123.456.789-00` (inválido); correção descartada, `NEEDS_HUMAN` |
| 34 | qwen2.5-coder:7b | algoritmo correto, exemplos certos (`12345678909` válido, `11144455566` inválido), `3 passed` sem correção; ~5,5 min no total |

Conclusão: a instrução ajuda pouco no 3b; o 7b resolve a tarefa. A rede de segurança
(correção + `NEEDS_HUMAN`) funcionou nos casos do 3b.

### S6-04: detalhe da tarefa no painel
Como revisor, quero ver no painel o código do engenheiro, a saída do pytest e o relatório do
QA antes de clicar em Approve ou Reopen; hoje isso só aparece pela API.

Critérios de aceite:
- Botão "Details" em cada tarefa abre um painel (`<dialog>`) com: título, descrição, status,
  motivo do "Needs human" e revisão humana (ação, nota, data).
- Plano: agentes na ordem e status.
- Execuções agrupadas por plano (o mais recente primeiro), em ordem de execução: agente,
  status, início/fim, selo do pytest com resumo, saída do pytest e a resposta completa
  (código ou relatório) em bloco de texto. A segunda execução do engenheiro no mesmo plano
  aparece como "correção"; falhas mostram categoria e código.
- Approve/Reopen também dentro do detalhe, quando a tarefa está marcada.
- Todo texto vindo da API é escapado; fecha com Esc ou botão Close; usa só as rotas
  existentes (`/tasks/{id}`, `/tasks/{id}/plan`, `/tasks/{id}/executions`).

### S6-05: painel só na própria máquina por padrão
O painel e a API não têm login, e o Compose publicava `8000:8000` em todas as interfaces:
qualquer um na mesma rede podia criar, orquestrar e aprovar tarefas (e gastar a chave da
OpenAI, se o provedor for `openai`).

Critérios de aceite:
- O Compose publica em `${ASTRO_BIND_ADDRESS:-127.0.0.1}:8000`: por padrão só a própria máquina.
- `ASTRO_BIND_ADDRESS=0.0.0.0` no `.env` reabre para a rede, com aviso no README e no
  `.env.example` de que não há login.
- Teste automático garante o padrão 127.0.0.1 no `docker-compose.yml`.
- Teste real: `http://127.0.0.1:8000/` segue funcionando e o IP da rede local não responde.

Resultado (07/12/2026): `docker port` mostra `127.0.0.1:8000`; localhost responde 200; o IP da
rede local não responde. Na primeira recriação o Docker Desktop ainda segurava a porta antiga
("ports are not available"); um segundo `docker compose up -d` resolveu.

### S6-06: cancelar tarefa
Tarefas antigas de teste (#2 a #5, com títulos como "string") ficam `pending` para sempre e
não há como tirá-las da fila sem apagar o histórico.

Critérios de aceite:
- `POST /tasks/{id}/cancel` com `{"note": "..."}` opcional (até 500 caracteres): status
  `cancelled`, registrado em `human_review = "cancelled"`, nota e data; limpa `needs_human_reason`.
- Só tarefas `pending` ou `failed`; senão 409 `task_not_cancellable` (com o status); 404 se não existe.
- Tarefa cancelada não é orquestrada (409 `task_not_eligible`); pode voltar a `pending` pelo
  PATCH de status, se for engano.
- Log `task_cancelled task_id=... previous_status=...`.
- Overview conta `cancelled`; o painel tem botão "Cancel" (com confirmação) em tarefas
  `pending`/`failed`, filtro "Cancelled" e selo de status próprio.

### S6-07: fila de orquestração (uma por vez)
Com o `qwen2.5-coder:7b` na CPU, uma orquestração leva ~5 min. Duas ao mesmo tempo disputam
o Ollama, ficam duas vezes mais lentas e podem passar do `OLLAMA_TIMEOUT` (600 s).

Critérios de aceite:
- Só uma orquestração roda por vez; as outras esperam em fila, por ordem de chegada (FIFO).
  Vale para o modo em segundo plano e para o síncrono.
- `GET /tasks` e `GET /tasks/{id}` trazem `queue_position` (1, 2, ...) para tarefas que
  esperam a vez; ausente quando não estão na fila.
- Pedir de novo uma tarefa que já está na fila ou rodando dá 409 `task_not_eligible` (`queued`).
- Log `orchestration_queued task_id=... position=...` quando a tarefa precisa esperar outra.
- O painel mostra "Queued · #n" na tarefa que espera, também depois de recarregar a página.
- Erro numa orquestração libera a vez para a próxima.

Resultado do teste real (07/12/2026, 7b): tarefas 36 e 37 pedidas com 2 s de diferença. A 37
ficou "Queued · #1" no painel (log `orchestration_queued task_id=37 position=1`) e só começou
às 20:53:13, quando a 36 terminou (20:53:12). As duas passaram no pytest.

### S6-08: fila sobrevive a reinício
A fila do S6-07 vive na memória: um `docker compose up --build` no meio apagava a fila, e as
tarefas que esperavam ficavam `pending` sem aviso.

Critérios de aceite:
- `tasks.queued_at` (migração automática) guarda quando a tarefa entrou na fila em segundo plano.
- Ao começar a rodar, ao ser cancelada ou se deixar de estar `pending`, `queued_at` é limpo.
- Ao subir o app, depois da recuperação do S5-11, as tarefas `pending` com `queued_at` voltam à
  fila na mesma ordem e rodam sozinhas. Log `orchestration_resumed task_ids=...`.
- A tarefa que estava rodando no reinício continua indo para `failed` (S5-11), sem voltar
  sozinha (pode ter sido ela a causa do problema).
- O modo síncrono não é persistido (quem chamou perde a conexão no reinício).

Resultado do teste real (07/12/2026, 7b): tarefas 38 e 39 enfileiradas; com a 38 rodando e a
39 "Queued · #1", `docker compose restart astro-office`. Ao subir: `orchestration_interrupted
task_ids=38` (failed) e `orchestration_resumed task_ids=39`; a 39 rodou sozinha, pytest
`3 passed`, `completed`, `queued_at` limpo.

### S6-09: tentar de novo tarefa que falhou
Uma tarefa `failed` sem pedido de revisão humana (ex.: a #38, interrompida pelo reinício do
S6-08) só volta pelo PATCH de status e depois um clique em Orchestrate. Falta um "tentar de
novo" de um clique.

Critérios de aceite:
- `POST /tasks/{id}/retry`: tarefa `failed` volta a `pending` e entra na fila em segundo plano
  (202, com `queue_position` e `"orchestration": "queued"`), como o Orchestrate do S6-01.
- Só tarefas `failed` sem `needs_human_reason`; senão 409 `task_not_retryable` (com o status).
  Tarefa marcada para revisão humana segue pelo Approve/Reopen. 404 se não existe.
- O histórico (planos e execuções anteriores) é mantido; a nova rodada cria um plano novo.
- Log `task_retry task_id=...`.
- O painel mostra botão "Retry" nas tarefas `failed` sem revisão pendente, na lista e no detalhe.

Resultado do teste real (07/12/2026, 7b): a #38 (`failed` pelo reinício do S6-08) mostrou o
botão Retry no painel; um clique deu o toast "orchestration queued" e a tarefa foi para
In Progress. Logs `task_retry task_id=38` e `orchestration_background task_id=38
result=completed`; pytest `1 passed`. A execução antiga (#88, failed) continua no histórico.

### S6-10: progresso da orquestração no painel
Com o 7b, uma orquestração leva ~5 min e o painel só mostra "Orchestrating…". Não dá para saber
em que agente ela está nem há quanto tempo ele roda (e se parece travada).

Critérios de aceite:
- `GET /tasks` e `GET /tasks/{id}` trazem `progress` nas tarefas `in_progress` que têm um agente
  rodando: `{"agent_id", "started_at", "step", "total_steps"}`. `step` é a posição do agente na
  ordem do plano ativo (1, 2, ...); `total_steps` é o tamanho do plano. Sem plano, os dois ficam
  `null`. Ausente nas outras tarefas.
- Execuções `running` esquecidas em tarefas que não estão `in_progress` (ex.: reinício) não
  aparecem como progresso.
- O painel mostra "Orchestrating · software_engineer (2/3) · 1m 20s" e o tempo anda sozinho
  a cada atualização; sem `progress`, continua "Orchestrating…".

Resultado do teste real (07/12/2026, 7b): tarefa 40 em segundo plano. O painel mostrou
"Orchestrating · software_engineer (1/2) · 32s", e 3 s depois o tempo era 35s.
Sequência pela API: software_engineer 1/2 (21:11:16), sem agente entre 21:11:55 e 21:12:01
(rodando o pytest; o painel volta para "Orchestrating…"), qa_engineer 2/2 (21:12:01),
`completed` às 21:14:08. Pytest `3 passed`.

### S6-11: editar título e descrição da tarefa
Quando o modelo erra porque a descrição ficou vaga (ex.: "string" nas tarefas antigas), o único
jeito era criar outra tarefa. Corrigir o texto e usar o Retry do S6-09 mantém o histórico junto.

Critérios de aceite:
- `PATCH /tasks/{id}` com `title` e/ou `description` (mesmos limites da criação: 3–200 e
  3–5000 caracteres; espaços nas pontas são removidos). Sem nenhum dos dois: 422.
- Só tarefas `pending` (inclusive na fila: a próxima rodada já usa o texto novo) ou `failed`;
  senão 409 `task_not_editable` (com o status). 404 se não existe.
- `updated_at` muda; planos e execuções anteriores ficam como estavam.
- Log `task_edited task_id=... fields=title,description`.
- O detalhe da tarefa no painel tem botão "Edit" (tarefas `pending`/`failed`) que abre os campos
  já preenchidos, com Save e Cancel.

Resultado do teste real (07/12/2026, 7b): a tarefa 41 foi criada com a descrição "string". No
painel, Details → Edit abriu os campos já preenchidos; a descrição nova foi digitada e salva
(toast "Task #41 updated.", log `task_edited task_id=41 fields=description`). Orquestrada em
seguida: o código usa `dobro_mais_um` (5 vezes), pytest `2 passed`, `completed`.

### S6-12: cancelar tarefa que espera na fila
Bug achado na revisão do S6-07/S6-06: cancelar uma tarefa que espera na fila em segundo plano
mudava o status para `cancelled`, mas ela continuava na fila em memória. A API seguia mostrando
`queue_position` nela, as de trás ficavam com a posição errada e, quando chegava a vez, o log
dizia `orchestration_background ... result=failed`, como se tivesse falhado.

Critérios de aceite:
- Cancelar uma tarefa na fila tira ela da fila na hora; as de trás sobem de posição.
- A espera em segundo plano daquela tarefa termina sem orquestrar, com o log
  `orchestration_skipped task_id=... reason=left_queue` (e não `result=failed`).
- `queue_position` só aparece em tarefas `pending`.
- A fila continua andando: a próxima tarefa roda normalmente.
- O painel mostra o botão "Cancel" ao lado de "Queued · #n" (antes só havia o texto).

Resultado do teste real (07/12/2026, 7b): a #43 rodando, com a #44 em "Queued · #1" e a #42
(de volta pelo Retry) em "Queued · #2". O Cancel da #44 no painel deixou a #42 em
"Queued · #1" na hora. Logs: `task_cancelled task_id=44` e logo depois
`orchestration_skipped task_id=44 reason=left_queue`. A #43 terminou e a #42 rodou em seguida;
as duas `completed` e com pytest passando. A #44 não rodou e não gerou `orchestration_background`.
Observação: o navegador manteve o `dashboard.js` antigo em cache depois do restart; o servidor
não manda `Cache-Control` nos arquivos do painel.

### S6-13: painel sempre com a versão nova
No teste do S6-12, depois de reiniciar o app o navegador continuou rodando o `dashboard.js`
antigo do cache: o servidor não mandava `Cache-Control`, e o navegador decidia sozinho por
quanto tempo reaproveitar o arquivo. Quem atualiza o app pode ficar com o painel velho sem saber.

Critérios de aceite:
- Todo arquivo de `/dashboard-ui/` (HTML, JS, CSS) vai com `Cache-Control: no-cache`: o
  navegador pode guardar, mas pergunta ao servidor antes de usar.
- Se o arquivo não mudou, o servidor responde `304` pelo `ETag` (sem mandar o arquivo de novo).
- Teste real: mudar o JS e recarregar a página normalmente (sem Ctrl+Shift+R) já traz a mudança.

Resultado do teste real (07/12/2026): `curl -I` mostra `cache-control: no-cache` e `etag`;
com `If-None-Match` o servidor responde `304`. No navegador, a segunda carga sem mudança
trafegou só cabeçalhos (300 bytes, corpo 0). Uma linha temporária no fim do `dashboard.js`
apareceu na recarga normal seguinte (28 KB baixados); a linha foi removida depois do teste.

### S6-14: saber se o Ollama está pronto antes de orquestrar
Se o Ollama está desligado ou o modelo do `.env` não foi baixado, a orquestração entra na fila,
roda e só falha no primeiro agente (`PROVIDER_COMMUNICATION_ERROR`), deixando uma tarefa
`failed` à toa. O painel mostra só "Office connected", que não diz nada sobre o Ollama.

Critérios de aceite:
- `GET /health/ai` devolve `{"provider", "status", "model", "message"}`; com `AI_PROVIDER=ollama`,
  `status` é `ready`, `offline` (não responde em `OLLAMA_URL`, espera até 3 s) ou
  `model_missing` (o `OLLAMA_MODEL` não aparece em `/api/tags`). Outros provedores: `not_checked`.
- O resultado fica guardado por 10 s, para o painel (que atualiza a cada 5 s) não pesar no Ollama.
- `POST /tasks/{id}/orchestrate` (os dois modos) e `POST /tasks/{id}/retry` respondem 503
  `ai_provider_unavailable` (com `status` e `message`) quando o Ollama não está `ready`, sem
  mexer na tarefa. A retomada da fila ao subir o app não passa por essa checagem.
- O painel mostra, abaixo de "Office connected", "Ollama · qwen2.5-coder:7b" com ponto verde, ou
  o problema com ponto vermelho ("Ollama offline" / "Model not installed").

Resultado do teste real (07/12/2026): `GET /health/ai` deu `ready` com `qwen2.5-coder:7b`, e o
painel mostrou "Ollama · qwen2.5-coder:7b" com ponto verde. Contra o Ollama real, dentro do
container: com um modelo inexistente deu `model_missing` (com a dica `ollama pull`), e com uma
porta fechada deu `offline`. Um segundo uvicorn com `OLLAMA_MODEL=modelo-inexistente:1b`
respondeu 503 `ai_provider_unavailable` ao orquestrar, e foi encerrado depois. Com a resposta
`offline` simulada no navegador, o painel mostrou "Ollama offline" com ponto vermelho.

### S6-15: saber se o sandbox do pytest está no ar
Se o container `astro-sandbox` parar, cada orquestração espera 60 s pelo resultado do pytest,
segue sem teste (`sandbox não respondeu`) e o painel não mostra nada de errado.

Critérios de aceite:
- O runner do sandbox grava `heartbeat.json` (`{"at": <epoch>}`) na pasta de resultados ao
  subir e a cada 5 s, com escrita atômica. Ele continua sem rede e sem segredos.
- `GET /health/sandbox` devolve `{"status", "message", "age_seconds"}`. `status` é `ready`
  (heartbeat de até 20 s), `offline` (sem heartbeat ou mais velho que isso) ou `disabled`
  (`ASTRO_SANDBOX_TESTS` desligado).
- O painel mostra "Sandbox · pytest" com ponto verde, "Sandbox offline" com ponto vermelho, ou
  "Sandbox disabled" com ponto neutro, abaixo da linha do Ollama.
- Não bloqueia a orquestração: o pytest continua sendo melhor esforço.

Resultado do teste real (07/12/2026): depois de `docker compose up -d --build astro-sandbox`,
`heartbeat.json` apareceu (a pasta já é ignorada pelo git) e `/health/sandbox` deu `ready`
(4,4 s). Com `docker compose stop astro-sandbox`, 25 s depois deu `offline` ("silent for 27s"),
e o painel mostrou "Sandbox offline" com ponto vermelho. Com `docker compose start`, voltou
`ready` e o painel ficou verde sozinho. Um pedido manual de pytest para o código da #41 deu
`2 passed`: a imagem nova continua rodando os testes.

### S6-16: progresso mostra quando o pytest está rodando
No S6-10, entre o engenheiro e o QA (pytest no sandbox, até 60 s se o sandbox não responde) o
painel voltava a "Orchestrating…" sem dizer o que estava acontecendo.

Critérios de aceite:
- Enquanto a orquestração espera o pytest do sandbox, `progress` da tarefa vem com
  `{"phase": "pytest", "agent_id": null, "started_at", "step": null, "total_steps": null}`.
- Com um agente rodando, `progress` ganha `"phase": "agent"` (o resto como no S6-10).
- A marca do pytest some ao terminar, inclusive se der erro.
- O painel mostra "Orchestrating · pytest · 12s", com o tempo andando.

Resultado do teste real (07/12/2026, 7b): o sandbox foi parado antes, para a espera durar. A
tarefa 45 chegou à fase `pytest` às 21:55:30, e o painel mostrou "Orchestrating · pytest · 8.0s"
com "Sandbox offline" ao lado. O sandbox subiu de novo antes dos 60 s, pegou o pedido pendente e
deu `1 passed`. Às 21:55:54 o progresso passou a `agent qa_engineer`, e a tarefa terminou
`completed` às 21:57:09.

### S6-17: busca na lista de tarefas
Com 45 tarefas e só o filtro por status, achar "aquela do CPF" exige folhear páginas.

Critérios de aceite:
- Campo de busca ao lado do filtro *Show*: filtra por título e descrição, sem diferenciar
  maiúsculas nem acentos ("funcao" acha "função"). Com várias palavras, todas precisam aparecer.
- `#12` acha a tarefa 12; um número sozinho também acha o id (além do texto).
- Combina com o filtro de status e a paginação (volta à página 1 ao digitar); os números do
  filtro contam só o que bate com a busca.
- Sem resultado: "No tasks match your search". O `Esc` limpa a busca.
- A lógica fica num módulo JS puro (`task_search.js`), testado pelo pytest com o Node
  (o teste é pulado se o Node não estiver instalado).

Resultado do teste real (08/12/2026): no painel, sem reiniciar o app (o no-cache do S6-13 já
trouxe o JS novo). Digitar "cpf" mostrou as 4 tarefas "Validar CPF" (#34, #33, #32, #29), com o
filtro contando "All (4)" e "Completed (4)". "#45" mostrou só a tarefa 45; "xyz nada" mostrou
"No tasks match your search"; o Esc limpou a busca e voltou a "Showing 1–10 of 45".

### S6-18: fila espera o Ollama voltar
O S6-14 recusa novas orquestrações com o Ollama fora, mas as que já estão na fila (ou que voltam
sozinhas ao subir o app, S6-08) rodam assim mesmo e falham na hora com
`PROVIDER_COMMUNICATION_ERROR`, uma atrás da outra. Hoje de manhã o Ollama estava desligado:
qualquer fila retomada teria virado uma sequência de `failed`.

Critérios de aceite:
- Quando chega a vez de uma tarefa, se o Ollama está `offline` ou `model_missing`, ela segura a
  vez e espera, conferindo de novo a cada 15 s, em vez de rodar e falhar. As de trás continuam
  esperando, na mesma ordem.
- Logs `orchestration_waiting_ai task_id=... status=...` (uma vez, ao começar a esperar) e
  `orchestration_ai_back task_id=... waited_seconds=...` (quando o Ollama volta e ela roda).
- `GET /tasks` e `GET /tasks/{id}` trazem `waiting_for_ai` (`{"status", "since"}`) nessa
  tarefa, que continua `pending`.
- O painel mostra "Waiting for Ollama · 1m 10s" (o tempo anda), com o botão Cancel.
- Cancelar durante a espera acorda a fila na hora: a tarefa não roda e a próxima assume a vez.
- Reiniciar o app durante a espera não perde a tarefa: ela continua marcada na fila (S6-08).
- Outros provedores (mock) não esperam.

Resultado do teste real (08/12/2026, 7b): o Ollama voltou antes do teste (a tarefa 46, retomada
com ele `ready`, rodou direto, sem esperar). Para simular a queda sem mexer no Ollama do usuário,
um segundo uvicorn dentro do container, com `OLLAMA_URL` numa porta fechada, retomou a tarefa
47 (marcada na fila). Ele logou `orchestration_waiting_ai task_id=47 status=offline`, e a
tarefa ficou `pending` com `waiting_for_ai` e `queued_at`. Esse processo foi morto
(SIGKILL) no meio da espera; a 47 continuou marcada na fila. Ao reiniciar o app principal,
`orchestration_resumed task_ids=47`: ela rodou com o Ollama real, pytest `1 passed`,
`completed`. A tela "Waiting for Ollama · 1m 11s" com Cancel foi conferida no painel com uma
resposta simulada no navegador.

### S6-19: logs de auditoria sobrevivem a rebuild
Os logs do app (`task_cancelled`, `human_review`, `orchestration_*`, `sandbox_tests`...) iam só
para o stdout do container: a pasta `logs/` (já montada como volume) estava vazia. Um
`docker compose up --build` recria o container e apaga esse histórico, que é a única trilha de
quem cancelou/aprovou o quê e de por que uma tarefa falhou.

Critérios de aceite:
- Ao subir, o app grava os logs do pacote `app` também em `logs/astro.log`, com data/hora UTC,
  nível e módulo (`2026-12-08T13:41:39Z WARNING app.core.orchestrator task_cancelled ...`).
- Rotação: 5 MB por arquivo, 5 arquivos antigos (`astro.log.1` ... `.5`), no máximo ~30 MB.
- `docker compose logs` continua mostrando as mesmas linhas, agora com data/hora.
- `ASTRO_LOG_DIR` muda a pasta; vazio desliga o arquivo (os testes usam isso).
- Se a pasta não puder ser criada, o app sobe mesmo assim e avisa `log_file_unavailable`.
- Configurar de novo (reinício do app no mesmo processo) não duplica linhas.
- Teste real: depois de `docker compose up -d --force-recreate astro-office`, as linhas de
  antes continuam em `logs/astro.log`.

Resultado do teste real (08/12/2026): com o app reiniciado, o cancelamento de uma tarefa
descartável (48) gerou a mesma linha nos dois lugares:
`2026-12-08T14:31:19Z WARNING app.core.orchestrator task_cancelled task_id=48
previous_status=pending`. Depois de `docker compose up -d --force-recreate astro-office`,
o `docker compose logs` tinha 0 linhas `task_cancelled`, e `logs/astro.log` continuava com a
linha. `logs/*` já estava no `.gitignore`.

### S6-20: backup automático do banco
Todo o histórico (tarefas, planos, execuções, revisões humanas) fica num único
`data/office.db`, sem cópia nenhuma. Um arquivo corrompido ou apagado por engano perde tudo.

Critérios de aceite:
- Ao subir e depois a cada hora, o app confere: se a cópia mais nova tem mais de 24 h (ou não há
  cópia), grava `data/backups/office-AAAAMMDD-HHMMSS.db` (UTC) pela API de backup do SQLite,
  consistente mesmo com o app gravando no banco.
- Guarda as 7 mais novas (`ASTRO_DB_BACKUPS`; `0` desliga) e apaga as mais velhas.
- Escrita atômica (`.partial` e depois o nome final); se falhar, log `db_backup_failed` e o app
  segue normal.
- Log `db_backup path=... size=... kept=... removed=...` (também no `logs/astro.log` do S6-19).
- README explica como restaurar (parar o container, copiar a cópia por cima de `office.db`).

Resultado do teste real (08/12/2026): ao reiniciar o app, `data/backups/office-20261208-143349.db`
(360 KB) foi criado, com o log `db_backup ... kept=1 removed=0` em `logs/astro.log`. A cópia
passou no `PRAGMA integrity_check` (`ok`) e tinha as mesmas 48 tarefas do banco (111
execuções). Um segundo restart logo depois não criou outra cópia (menos de 24 h).

### S6-21: relatório da tarefa para baixar
O resultado de uma tarefa (código final, pytest, parecer do QA) só existe dentro do painel.
Guardar ou mandar para alguém exige copiar de vários blocos do detalhe.

Critérios de aceite:
- `GET /tasks/{id}/report` devolve um Markdown (`text/markdown`, download `task_<id>.md`) com:
  status e revisão humana, descrição, plano ativo, código final (o bloco de código do último
  engenheiro do plano ativo), resultado e saída do pytest, relatório do QA e uma tabela com
  todas as execuções (agente, status, início, duração, pytest, falha). 404 se a tarefa não existe.
- Conteúdo gerado pelo modelo vai dentro de cercas de código mais longas que qualquer sequência de
  crases do texto: o texto do modelo não quebra a formatação do relatório.
- Tarefa sem plano ou sem execuções também gera relatório ("Sem plano ainda", "Nenhum código").
- O detalhe da tarefa no painel tem o link "Download report".

Resultado do teste real (08/12/2026): `GET /tasks/46/report` deu 200, `text/markdown`, anexo
`task_46.md`. O relatório traz como código final o da execução #108 (a 2ª correção, e não a
1ª tentativa), `passed: 1 passed`, o parecer do QA cercado e a tabela com as 4 execuções e a
evolução do pytest (#107 `1 failed` → #108 `1 passed`). No painel, Details da #46 mostra
"Download report" apontando para o mesmo endereço.

### S6-22: token opcional para a API e o painel
Com `ASTRO_BIND_ADDRESS=0.0.0.0` (S6-05), qualquer pessoa na rede local pode criar, editar,
cancelar e orquestrar tarefas: não há login. O aviso no `.env.example` não protege nada.

Critérios de aceite:
- `ASTRO_API_TOKEN` no `.env`: com ele, toda rota de dados (tarefas, agentes, execuções, painel
  de dados, `/health/ai`, `/health/sandbox`) exige `Authorization: Bearer <token>`; sem ele ou
  errado, 401 `auth_required`. Comparação em tempo constante.
- Ficam abertos: os arquivos do painel (`/dashboard-ui/`, sem dados), `/`, `/health` e a
  documentação (`/docs`, `/openapi.json`).
- Sem `ASTRO_API_TOKEN` (padrão), nada muda.
- Log `auth_rejected method=... path=... client=...` (nunca o token).
- Painel: no primeiro 401, abre uma janela pedindo o token; ele fica guardado neste navegador
  (`localStorage`) e vai em todas as chamadas. Token recusado: a janela volta com o aviso. Há um
  botão para esquecer o token.
- O "Download report" (S6-21) continua funcionando com token (baixa via `fetch`, sem token na URL).
- `.env.example` e README: usar token sempre que abrir para a rede.

Resultado do teste real (08/12/2026): um token de teste foi posto temporariamente no `.env` e o
container recriado. `/tasks` respondeu 401 sem token, 401 com token errado e 200 com o certo;
`/dashboard-ui/` e `/health` deram 200. As linhas `auth_rejected` foram para o
`logs/astro.log` com o IP e sem o token. No painel, a janela "API token required" abriu sozinha;
um token errado trouxe "The saved token was rejected"; o certo carregou os dados ("Office
connected"), e o "Download report" da #46 veio pelo `fetch` com o token. Depois do teste, a
linha saiu do `.env`, o container foi recriado (de novo sem login) e o token foi apagado do
navegador. A largura da janela foi corrigida (a regra `.task-detail` sobrescrevia).

### S6-23: métricas de qualidade do escritório
O painel conta tarefas por status, mas não responde o que importa para decidir modelo (3b × 7b)
e instruções: quantas vezes o código passa no pytest de primeira, quanto a correção automática
salva e quanto tempo leva uma rodada.

Critérios de aceite:
- `GET /dashboard/quality?days=30` (1 a 365) calcula sobre as rodadas de orquestração (revisões
  de plano) criadas no período: `runs`, `completed`, `failed`, `success_rate`;
  `pytest.runs` (rodadas com resultado do sandbox), `passed_first_try`,
  `passed_after_correction`, `not_passed`, `first_try_rate`, `final_pass_rate`; e
  `average_run_seconds` (início do primeiro agente ao fim do último, só rodadas `completed`).
- Taxas em fração (0–1, 3 casas); `null` quando não há base (nada de divisão por zero).
- O painel ganha o quadro "Quality · last 30 days" na visão geral: pytest de primeira, depois da
  correção, sucesso das rodadas e tempo médio, com as contagens embaixo.
- Protegido pelo token do S6-22 como as outras rotas de dados.

Resultado do teste real (08/12/2026), dados reais dos últimos 30 dias: 42 rodadas (37
`completed`, 5 `failed`, 88%). Das 21 com pytest, 16 passaram de primeira (76%), 1 passou depois
da correção (a #46) e 4 não passaram: 81% no fim. Tempo médio de uma rodada: 3m 57s. O painel
mostra os quatro números no quadro "Quality · last 30 days". O rótulo do segundo virou
"Passed in the end (with correction)", porque o número é o total final e não só o que a
correção salvou.

### S6-24: qualidade por modelo
As métricas do S6-23 misturam rodadas do `qwen2.5-coder:3b` com as do `7b`: a execução não guarda
qual provedor/modelo respondeu, então não dá para comparar modelos, que era o objetivo.

Critérios de aceite:
- `agent_executions` ganha `provider` e `model` (migração automática), gravados ao criar a
  execução; aparecem em `/executions` e `/tasks/{id}/executions`.
- `GET /dashboard/quality` ganha `by_model`: para cada modelo, as mesmas métricas do S6-23
  (rodadas, sucesso, pytest de primeira/no fim, tempo médio). O modelo de uma rodada é o do
  `software_engineer` (ou do primeiro agente com modelo). Rodadas antigas, sem modelo gravado,
  ficam em `"model": null` ("unknown" no painel); não são adivinhadas.
- O quadro Quality ganha uma tabela por modelo, e o detalhe da tarefa mostra o modelo em cada
  execução.

Resultado do teste real (08/12/2026): ao reiniciar, a migração criou `provider` e `model`. A
tarefa 49 rodou com o Ollama; as execuções #112 (engineer, pytest `passed`) e #113 (QA) gravaram
`ollama` / `qwen2.5-coder:7b`. `by_model` trouxe `qwen2.5-coder:7b`: 1 rodada, 100% de primeira,
3m 04s. As 42 rodadas antigas ficaram em `null` (76% de primeira, 3m 57s). O painel mostra as
duas linhas ("unknown (before S6-24)" na antiga), e o detalhe da #49 mostra o modelo em cada
execução.

### S6-25: modelo por tarefa
Para comparar o `qwen2.5-coder:3b` com o `7b` (S6-24) hoje é preciso trocar `OLLAMA_MODEL` no
`.env` e recriar o container. A tarefa deveria poder dizer qual modelo usar.

Critérios de aceite:
- `tasks` ganha `model` (migração automática). `POST /tasks` e `PATCH /tasks/{id}` aceitam
  `model` (opcional; `""` ou `null` no PATCH volta para o padrão `OLLAMA_MODEL`).
- Só com `AI_PROVIDER=ollama`: com outro provedor, `model` dá 422 `task_model_unsupported`. Se o
  Ollama responde e o modelo não está instalado, 422 `model_not_installed` (com o `ollama pull`).
  Com o Ollama fora do ar o modelo é aceito (a fila espera, como no S6-18).
- Todas as execuções da tarefa (engenheiro, correções e QA) usam o modelo da tarefa, e ele fica
  gravado em cada execução (S6-24).
- `GET /health/ai` ganha `models` (modelos instalados) e aceita `?model=`; orquestrar, tentar de
  novo e a espera da fila checam o modelo da tarefa, não só o padrão.
- O painel mostra um seletor de modelo ao criar e ao editar (Default + instalados) e o modelo da
  tarefa na lista e no detalhe.

Resultado do teste real (08/12/2026): com `OLLAMA_MODEL=qwen2.5-coder:7b`, `/health/ai` listou
os dois modelos instalados; `llama3:70b` deu 422 `model_not_installed` e `PATCH {}` deu 422. Pelo
painel, a tarefa 50 foi criada com `qwen2.5-coder:3b` e orquestrada: a execução #114 (engenheiro,
pytest `failed`), a correção #115 (pytest `passed`) e o QA #116 gravaram todas `ollama` /
`qwen2.5-coder:3b`, e a tarefa ficou `completed`. A tabela Quality passou a mostrar o 3b (1 rodada,
0% de primeira, 100% no fim, 3m 11s) ao lado do 7b. A tarefa 51 trocou de modelo pelo *Edit* do
detalhe (log `task_edited fields=model`), voltou ao padrão com `"model": ""` e foi cancelada.
Achado de passagem: o README tinha `logs<BEL>stro.log` (escape `\a` do S6-19); corrigido.
Corrigida também uma corrida no `_wait_for_ai`: um aviso de cancelamento antigo podia encurtar a
espera seguinte.

### S6-26: duplicar tarefa (rodar de novo com outro modelo)
Para comparar modelos de forma justa (S6-24/S6-25) é preciso rodar a mesma tarefa com o 3b e o
7b. Hoje isso exige copiar título e descrição à mão; e uma tarefa `completed` não volta a rodar.

Critérios de aceite:
- `POST /tasks/{id}/duplicate` cria uma tarefa nova `pending` com o mesmo título e descrição, em
  qualquer status da original. O corpo é opcional: `{"model": "..."}` escolhe o modelo da cópia
  (`""` ou `null` = padrão); sem `model`, a cópia herda o modelo da original. Mesma validação do
  S6-25 (422 `model_not_installed` / `task_model_unsupported`); 404 se a original não existe.
- A cópia guarda de onde veio (`duplicated_from`, migração automática) e o log registra
  `task_duplicated task_id=<original> new_task_id=<cópia> model=<modelo>`.
- O detalhe da tarefa ganha *Duplicate*: escolhe o modelo (com o Ollama) e cria a cópia; o painel
  avisa o número da nova tarefa, e o detalhe da cópia mostra "Copy of #N".
- A cópia não é orquestrada sozinha: o usuário usa *Orchestrate*, como numa tarefa nova.

Resultado do teste real (08/12/2026): a migração criou `duplicated_from`. No painel, o detalhe da
tarefa 50 (`completed`, rodada com o 3b) abriu o *Duplicate* já com `qwen2.5-coder:3b`; com o 7b
escolhido, *Create copy* criou a 52 (`pending`, 7b, "Copy of #50") e abriu o detalhe dela; o log
gravou `task_duplicated task_id=50 new_task_id=52 model=qwen2.5-coder:7b`. Orquestrada, a 52
passou no pytest de primeira (#117) e o QA (#118) fechou `completed`, as duas com o 7b. Mesma
tarefa: 3b precisou da correção (3m 12s), 7b passou de primeira (3m 02s). Quality: 7b com 2
rodadas, 100% de primeira; 3b com 1, 0% de primeira e 100% no fim.

### S6-27: comparar a tarefa com as cópias
Com o S6-26 a mesma tarefa roda com o 3b e o 7b, mas para comparar é preciso abrir cada uma. A
tabela Quality mistura todas as tarefas; o A/B de uma tarefa só fica espalhado.

Critérios de aceite:
- `GET /tasks/{id}/compare` devolve a família da tarefa: a original (subindo por
  `duplicated_from`) e todas as cópias (e cópias de cópias), em ordem de id. Para cada uma:
  id, título, status, modelo da tarefa e a última rodada (modelo que rodou, status, pytest de
  primeira, pytest no fim, segundos) e o número de rodadas. 404 se a tarefa não existe.
- Tarefa sem rodada aparece com `last_run: null`; uma tarefa sem cópias devolve só ela.
- O detalhe da tarefa ganha a seção *Compare* quando a família tem mais de uma tarefa: uma
  tabela com tarefa, modelo, status, pytest (primeira → fim) e tempo, a tarefa aberta
  destacada; clicar numa linha abre aquela tarefa.

Resultado do teste real (08/12/2026): `GET /tasks/52/compare` devolveu `root_id` 50 e as duas
tarefas: 50 com `qwen2.5-coder:3b`, pytest `failed` → `passed`, 191.8 s; 52 com
`qwen2.5-coder:7b`, `passed` de primeira, 181.9 s. No painel, o detalhe da 52 mostrou a seção
*Compare* com as duas linhas (52 destacada, 50 marcada "original"); clicar na linha da 50 abriu o
detalhe dela, agora com a 50 destacada.

### S6-28: duplicar e já orquestrar
Rodar a mesma tarefa com outro modelo (S6-26/S6-27) ainda pede três passos: *Duplicate*, abrir a
cópia e *Orchestrate*. O comum é querer a cópia rodando logo.

Critérios de aceite:
- `POST /tasks/{id}/duplicate?orchestrate=true` cria a cópia e já a coloca na fila em segundo
  plano: responde 202 com a cópia, `"orchestration": "queued"` e `queue_position`.
- Antes de criar, confere se o Ollama está pronto para o modelo da cópia: se não, 503
  `ai_provider_unavailable` e nenhuma cópia é criada (como o *Orchestrate*, S6-14/S6-25).
- Sem `orchestrate` (ou `false`) nada muda: 200 e a cópia fica `pending`.
- O formulário *Duplicate* ganha "Orchestrate the copy now" (marcado por padrão); o painel avisa
  a posição na fila e, como no *Orchestrate*, avisa quando a cópia termina.

Resultado do teste real (08/12/2026): no detalhe da 52 (7b), *Duplicate* com o 3b e "Orchestrate
the copy now" marcado criou a 53 e já a colocou na fila: aviso "Task #53 created (copy of #52) and
queued (#1)", detalhe da 53 aberto com o *Compare* mostrando 50, 52 e 53. Log
`task_duplicated task_id=52 new_task_id=53` e, 3 minutos depois,
`orchestration_background task_id=53 result=completed`. Desta vez o 3b passou de primeira
(183.5 s): 50 (3b) failed → passed 191.8 s, 52 (7b) passed 181.9 s, 53 (3b) passed 183.5 s. O
aviso de fim foi conferido com o pedido de duplicar interceptado no navegador (devolvendo a 53 já
`completed`): o refresh seguinte mostrou "Task #53 completed.". Achado no teste: a caixa "Orchestrate
the copy now" esticava na largura do formulário (regra `.task-edit-form label`); corrigido.

### S6-29: código final no detalhe
O que o escritório entrega é o código, mas no painel ele fica dentro do cartão da execução (entre
correções) ou no relatório baixado. Para usar o resultado é preciso achar a execução certa.

Critérios de aceite:
- `GET /tasks/{id}/code` devolve o código final: o bloco de código da última execução
  `completed` do `software_engineer` no plano ativo (o mesmo do relatório, S6-21), com
  `language`, `extension`, `filename` (`task_<id>` + extensão), `execution_id`, `model` e o
  pytest daquela execução (`status`, `summary`). Sem código: `{"code": null}`. 404 se a tarefa
  não existe.
- Resposta sem bloco de código (texto puro) não vira "código": `code` fica `null`.
- O detalhe da tarefa mostra a seção *Final code* logo depois das ações, com o pytest e o modelo,
  o código em bloco rolável e os botões *Copy* (área de transferência) e *Download* (arquivo
  `task_<id>.<ext>`, sem abrir o código numa URL).

Resultado do teste real (08/12/2026): `GET /tasks/53/code` devolveu `task_53.py` (python), da
execução #119 com `qwen2.5-coder:3b` e pytest `passed` (3 passed). Na 50, a correção venceu: veio a
execução #115 (`passed`), não a #114 que falhou. A tarefa 1 (resposta sem bloco de código) deu
`code: null`. No painel, o detalhe da 53 mostrou *Final code* logo depois das ações; *Copy* avisou
"Code of task #53 copied." e *Download* (clique interceptado na página, nada salvo) gerou
`task_53.py` por blob com os mesmos 409 caracteres da API.

### S6-30: estado do backup e backup agora
O backup diário (S6-20) roda sem aparecer: só o log diz se funcionou. Se ele parar (disco cheio,
pasta sem permissão), ninguém percebe; e antes de algo arriscado não há como pedir uma cópia.

Critérios de aceite:
- `GET /health/backup` devolve `status` (`ok`, `stale` quando a cópia mais nova tem mais de 36 h,
  `none` sem cópias, `disabled` com `ASTRO_DB_BACKUPS=0`), `keep`, `count` e a última cópia
  (`file`, `taken_at`, `size`, `age_seconds`).
- `POST /backups` faz uma cópia agora (mesma rotação do S6-20): 201 com a cópia; 409
  `backups_disabled` quando desligado; 503 `backup_failed` se a cópia falhar. Log
  `db_backup ... reason=manual`.
- A barra lateral mostra o backup ("Backup · 3h ago", verde; vermelho se `stale`/`none`); clicar
  pergunta se quer fazer uma cópia agora e avisa o resultado.

Resultado do teste real (08/12/2026): `GET /health/backup` deu `ok` com a cópia das 14:33 (UTC),
360 KB, 1 de 7. A barra lateral mostrou "Backup · 5h ago" em verde. O clique perguntou "Back up the
office database now?" (respondido sim na página) e avisou "Backup saved:
office-20261208-193020.db."; o rótulo virou "Backup · 1m ago", 2 de 7. O log gravou
`db_backup ... reason=manual`, e a cópia passou no `PRAGMA integrity_check` com as 53 tarefas. Os
estados vermelhos foram conferidos simulando a resposta no navegador: "Backup old · 3 days ago" e
"No backup yet". Achado no teste: o rótulo saía maior que os outros (`font:inherit` do botão);
corrigido.

## Sprint 7: trabalhar em projetos reais
Hoje o Astro é um gerador de funções: o engenheiro recebe só o texto da tarefa, escreve um
arquivo solto (`workspace/task_<id>/engenheiro.py`) e o sandbox só tem pytest. Um projeto real
(ex.: monitor de romaneios, ~1.300 linhas com pandas, streamlit e openpyxl) precisa que o agente
leia e altere os arquivos que já existem e que a suíte do próprio projeto rode com as
dependências dele.

### S7-01: tarefa num projeto existente
Critérios de aceite:
- Cada pasta em `projects/` (`ASTRO_PROJECTS_DIR`) é um projeto. `GET /projects` lista `name`,
  `files`, `size`, `has_requirements` e `has_tests`. Pastas de ferramenta (`.git`, `.venv`,
  `__pycache__`, `node_modules`...) e arquivos que não são texto ficam de fora.
- `POST /tasks` e `PATCH /tasks/{id}` aceitam `project`; projeto inexistente: 422
  `project_not_found` com a lista dos projetos. `""`/`null` no PATCH tira o projeto. Duplicar
  mantém o projeto.
- Na tarefa com projeto, o engenheiro recebe os arquivos do projeto (os citados no título e na
  descrição primeiro, depois requirements/README, código e testes) até
  `ASTRO_PROJECT_CONTEXT_CHARS` (padrão 16000); os que não cabem são listados pelo nome. Só o
  engenheiro recebe o projeto.
- A resposta vem como `### FILE: caminho/relativo` + bloco com o arquivo completo. O Astro copia o
  projeto para `workspace/task_<id>/project/` (`project_2`... nas correções), grava os arquivos
  alterados e novos e escreve `project.diff`. O projeto original nunca é alterado (montado
  `:ro` no container). Caminhos absolutos, com `..` ou em pastas de ferramenta são ignorados.
  Log `project_context ...` e `project_changes ... created=... modified=...`.
- A checagem de eco compara a resposta com a tarefa, não com os arquivos do projeto (o engenheiro
  repete arquivos inteiros de propósito); a correção pede o mesmo formato `### FILE:`.
- Sem campo no painel ainda (S7-02).

Teste real: pendente (copiar o monitor de romaneios para `projects/` e recriar o container com
`docker compose up -d` para montar a pasta).

### S7-02 (próxima): projeto no painel
- Formulário de nova tarefa e edição com a escolha do projeto (`GET /projects`).
- Detalhe da tarefa mostra o projeto, os arquivos alterados/novos e o diff, com *Download*.

### S7-03: sandbox com as dependências e a suíte do projeto
Critérios de aceite:
- Depois de aplicar a resposta, o Astro pede ao sandbox `{"project": "project_2"}`; o runner
  aceita só `project` ou `project_<n>` da própria tarefa, copia a pasta para `/tmp` e roda
  `pytest` na raiz (a suíte do projeto + os testes novos), com `PYTHONPATH` na raiz para os
  testes importarem os módulos. Mesmo isolamento (sem rede, só leitura, sem capabilities).
- Dependências: `sandbox/requirements-projects.txt` é instalado no `docker compose build
  astro-sandbox` (rede só no build). Antes de rodar, o runner compara o `requirements.txt` do
  projeto com o que está instalado; faltando algo, devolve `error` "dependências faltando no
  sandbox: pandas, ..." sem rodar e sem gastar uma rodada de correção.
- Tempo: `SANDBOX_PROJECT_TEST_TIMEOUT` (120 s) no runner e `ASTRO_SANDBOX_PROJECT_WAIT_SECONDS`
  (180 s) no Astro. Limites do sandbox: 1 GB, 1 CPU, 128 processos, `/tmp` de 256 MB.
- O resultado vai para a execução do engenheiro, o QA e a decisão como nas tarefas soltas. A
  correção por pytest manda a saída do pytest, os arquivos do projeto e o formato `### FILE:`,
  pede de novo todos os arquivos alterados e é testada numa cópia nova (`project_2`...).
  Suíte ainda falhando: `needs_human` (`SANDBOX_TESTS_FAILED`).

Teste real (09/12/2026, parcial): a imagem nova do sandbox (`docker compose build
astro-sandbox`) rodou com `--network none --read-only --cap-drop ALL`: suíte de um projeto com
`tests/test_s.py` importando `services` → `passed` (1 passed); com `pandas`/`openpyxl` no
`requirements.txt` e fora da imagem → `error` "dependências faltando no sandbox: pandas,
openpyxl"; numa imagem com `pandas` → `passed` (2 passed em 1 s, dentro de 1 GB/1 CPU).
Pendente: tarefa inteira com o Ollama no monitor de romaneios.

### S7-04: modelo, contexto e tamanho da resposta para projeto
Com os limites das tarefas soltas (contexto de 8192 tokens, resposta de 1200), um projeto de
~1.300 linhas não cabe, e um arquivo inteiro na resposta é cortado (`done_reason=length` vira
falha do provedor). Na OpenAI a resposta era fixa em 1000 tokens.

Critérios de aceite:
- Toda chamada de agente de uma tarefa com projeto (engenheiro, designer, QA e as correções) usa
  `ASTRO_PROJECT_NUM_CTX` (32768), `ASTRO_PROJECT_MAX_TOKENS` (4096) e `ASTRO_PROJECT_TIMEOUT`
  (3600 s) no lugar dos `OLLAMA_*`. Na OpenAI, `max_output_tokens` vem do limite de projeto ou de
  `OPENAI_MAX_TOKENS` (1000). Tarefas sem projeto não mudam.
- Modelo: o da tarefa; sem ele, `ASTRO_PROJECT_MODEL` na tarefa com projeto; sem ele,
  `OLLAMA_MODEL`. A fila e o *Orchestrate* (503 `ai_provider_unavailable`) checam esse modelo.
- `ASTRO_PROJECT_CONTEXT_CHARS` sem valor passa a ser calculado: `(NUM_CTX - MAX_TOKENS - 2000) ×
  3` caracteres (80016 no padrão), para o projeto caber no contexto que o modelo recebe.
- Log `project_context ... tokens_estimate=... num_ctx=... max_tokens=... model=...` e
  `project_context_truncated ... omitted=...` quando algum arquivo ficou de fora.

Medição real (09/12/2026, Ollama desta máquina): o `qwen2.5-coder:7b` carrega com `num_ctx`
32768 só na CPU (`size_vram` 0, 6,9 GB de RAM) e responde a um prompt curto em 36 s. Com um
prompt de ~8 mil tokens e resposta de até 300, não respondeu em 15 min (o Astro não usava o
Ollama no período). Um projeto inteiro (~25 mil tokens de entrada + até 4096 de saída) fica
impraticável assim: para projetos, usar GPU, `AI_PROVIDER=openai` ou reduzir o contexto
(`ASTRO_PROJECT_CONTEXT_CHARS`, com os arquivos citados na tarefa primeiro).

### S7-05: provedor próprio para tarefas com projeto
A medição da S7-04 mostrou que o Ollama na CPU não dá conta de um projeto inteiro, mas as
tarefas soltas vão bem no 3b/7b local. `AI_PROVIDER` valia para tudo.

Critérios de aceite:
- `ASTRO_PROJECT_PROVIDER` (`openai`, `ollama` ou `mock`; vazio ou desconhecido = `AI_PROVIDER`)
  vale só para as tarefas com projeto: todas as chamadas de agente delas (e as correções) vão
  para esse provedor; as tarefas soltas continuam no `AI_PROVIDER`.
- Na OpenAI, o modelo é `ASTRO_PROJECT_MODEL` ou `OPENAI_MODEL`; o modelo do Ollama escolhido na
  tarefa é ignorado. A execução grava `provider=openai` e o modelo usado.
- Instruções e formato de entrada seguem o provedor da tarefa (instruções completas e entrada
  com `TASK TITLE` na OpenAI). Checagens de qualidade e correções (qualidade e pytest, com
  `OLLAMA_CORRECTION_ENABLED`) também rodam nas tarefas com projeto na OpenAI.
- A fila e o *Orchestrate* checam o provedor da tarefa: com `openai` não esperam pelo Ollama
  (`not_checked`); sem `OPENAI_API_KEY` a execução falha com `PROVIDER_CREDENTIALS_MISSING`.

Teste real: pendente (o `.env` ainda não tem `OPENAI_API_KEY`).

### S7-06: Claude (API da Anthropic) como provedor
Alternativa à OpenAI para as tarefas com projeto: contexto de 1 milhão de tokens (o projeto
inteiro cabe) e custo por tarefa estimado em ~US$ 0,55 no Sonnet 5.5 e ~US$ 1,10 no Opus 5.5.

Critérios de aceite:
- `anthropic` vale em `AI_PROVIDER` e em `ASTRO_PROJECT_PROVIDER`. Exige `ANTHROPIC_API_KEY`
  (sem ela: `PROVIDER_CREDENTIALS_MISSING`). Modelo: `ASTRO_PROJECT_MODEL` (tarefas com
  projeto) ou `ANTHROPIC_MODEL` (padrão `claude-opus-5-5`); o modelo do Ollama da tarefa é
  ignorado.
- Chamada por streaming (`client.beta.messages.stream`), com as instruções do agente no
  `system`, esforço `ANTHROPIC_EFFORT` (`high`) e `max_tokens` igual ao maior entre o da tarefa
  e `ANTHROPIC_MAX_TOKENS` (16000), porque o raciocínio conta no limite. Timeout: o da tarefa
  ou `ANTHROPIC_TIMEOUT` (600).
- Só o texto da resposta volta (blocos de raciocínio ficam de fora). Recusa vira
  `PROVIDER_REFUSAL`; timeout, conexão e erro da API viram as falhas de provedor existentes.
- No Opus 5.5 e no Sonnet 5.5, `fallbacks: "default"` (beta `server-side-fallback-2026-07-01`):
  se o modelo recusar, o servidor tenta outro na mesma chamada. `ANTHROPIC_FALLBACKS=false`
  desliga.
- Tarefas com projeto no Claude ganham as checagens de qualidade e a correção por pytest,
  como na OpenAI.

Validado sem chave: o SDK (`anthropic` 2.19) monta a chamada sem erro de parâmetro. Teste real:
pendente (o `.env` ainda não tem `ANTHROPIC_API_KEY`); a imagem do `astro-office` precisa de
`docker compose build astro-office` para ter o pacote `anthropic`.

### S7-07: Qwen (Alibaba Cloud Model Studio) e teto de gasto
O teste real vai ser com créditos do Model Studio (US$ 1), mais baratos que a OpenAI e a
Anthropic: o `qwen3.7-plus` custa US$ 0,40/1,60 por milhão de tokens, com contexto de 1 milhão.
Uma tarefa no monitor de romaneios (~120 mil de entrada, ~30 mil de saída) sai por ~US$ 0,10.

Critérios de aceite:
- `qwen` vale em `AI_PROVIDER` e em `ASTRO_PROJECT_PROVIDER`: API compatível com a OpenAI
  (`chat.completions`) em `QWEN_BASE_URL` (padrão Singapura), com `QWEN_API_KEY` e
  `QWEN_MODEL` (`qwen3.7-plus`); o modelo do Ollama da tarefa é ignorado.
- Cada chamada soma tokens e custo do mês em `ai_usage.json`, ao lado do banco, pela tabela de
  preços (Singapura, abaixo de 256 mil tokens de entrada; modelo desconhecido usa o preço mais
  alto, ou `QWEN_PRICE_INPUT`/`QWEN_PRICE_OUTPUT`). `GET /ai/usage` mostra o mês.
- `ASTRO_AI_BUDGET_USD`: a partir de 80% um `ai_budget_warning` no log; em 100% as chamadas
  falham com `PROVIDER_BUDGET_EXCEEDED` antes de chegar na API.

Teste real: a chave lista os 107 modelos, mas toda chamada responde 403 "Access to model
denied". Pela documentação de erros, falta ativar o Model Studio na conta principal ou dar ao
sub-workspace da chave (`sk-ws-`) a permissão de chamar os modelos ("Model calling
authorization"). Pendente até isso ser liberado no console.

### S7-08: OpenRouter (grátis agora, pago depois)
Sem cliente ainda, uma API paga não se sustenta. O OpenRouter dá uma chave para muitos modelos,
alguns grátis (`:free`: 20 por minuto, 50 por dia, ou 1000 por dia depois de comprar US$ 10 de
créditos uma vez). Quando houver cliente, a mesma chave usa um modelo pago melhor, trocando só
`OPENROUTER_MODEL`. Comparado com outras opções grátis (Google AI Studio, Groq, Z.ai), é o único
que serve aos dois momentos sem mudar código. Graphify (mapa de código) e aiapi.world (revenda
não oficial) foram descartados.

Critérios de aceite:
- `openrouter` vale em `AI_PROVIDER` e em `ASTRO_PROJECT_PROVIDER`: API compatível com a OpenAI
  em `https://openrouter.ai/api/v1`, com `OPENROUTER_API_KEY` e `OPENROUTER_MODEL` (padrão
  `nvidia/nemotron-3-ultra-550b-a55b:free`, contexto de 1 milhão); o modelo do Ollama da tarefa
  é ignorado, e a tarefa ganha as checagens de qualidade e a correção por pytest.
- `OPENROUTER_FALLBACKS` (padrão: só modelos grátis) vai no parâmetro `models`: se o primeiro
  estiver lotado ou fora, o OpenRouter tenta o próximo na mesma chamada.
- Cada chamada entra no `ai_usage.json` com o modelo que respondeu e o custo informado pelo
  OpenRouter (zero nos grátis; sem custo informado num pago, o preço mais alto da tabela).
  `ASTRO_AI_BUDGET_USD` bloqueia os pagos.
- Limite de requisições (429) vira `ProviderUnavailableFailure`, com a mensagem dos limites grátis.

Teste real (09/12/2026): a chave está no plano grátis (50 chamadas por dia). Uma chamada de
teste foi respondida pelo `nemotron-3-ultra` em 1,9 s, a US$ 0. A reserva `google/gemma-4-31b-it:free`
dava 429 e foi trocada pelo `nvidia/nemotron-3.5-super-vl:free`; o `openrouter/free` saiu da reserva
porque, com o principal lotado, escolheu um modelo de 1,7B (`liquid/lfm-3-1.7b`).
- Tarefa 54 ("validar ... testes") só passou pelo QA: o planejador não viu palavra de
  implementação. Na descrição de uma tarefa com projeto, use "Implementar", "corrigir" etc.
- Tarefa 55 (`apply_thresholds` recusa `attention_from` negativo, no monitor de romaneios):
  projeto inteiro no contexto (17 arquivos, ~44 mil tokens), 2 chamadas, ~2 min 20 s, US$ 0,
  sandbox `101 passed`. A mudança e os 2 testes novos estavam certos, mas o modelo também trocou
  um valor de um teste antigo (`12.0` por `"12.0"`) sem necessidade: o teste original passava.
  Isso levou à S7-09.

### S7-09: alterar testes existentes pede revisão humana
Uma suíte verde não prova nada se o engenheiro reescreveu os testes. Na tarefa 55 o modelo
trocou um valor de um teste antigo e a tarefa ficou `completed` sem aviso.

Critérios de aceite:
- Ao aplicar as mudanças de uma tarefa com projeto, linhas alteradas ou apagadas em arquivos de
  teste que já existiam (`tests/...`, `test_*.py`, `*_test.py`) são contadas por arquivo
  (`project_tests_changed` no log). Acrescentar testes novos não conta.
- Vale a última cópia aplicada (depois de uma correção por pytest, a `project_2`).
- No fim da orquestração, se a cópia mexeu em testes antigos, a tarefa fica `completed` com
  `needs_human_reason` ("O engenheiro alterou ou apagou linhas de testes que já existiam...
  Testes alterados: tests/test_core.py (1 linha).") e a decisão `PROJECT_TESTS_CHANGED`. Se o
  pytest também falhou, vale a decisão do pytest.
- A instrução de formato do projeto diz ao engenheiro para só acrescentar testes.

### S7-10: testes novos que passam no projeto original pedem revisão
Na tarefa 56 (desempate por Kg e por nome em `summarize_by_carrier`) o código estava certo e o
sandbox deu `103 passed`, mas os 2 testes novos também passavam no `core.py` antigo: o
`groupby` já devolve as transportadoras em ordem alfabética, e os nomes escolhidos pelo modelo
(`T_HIGH_KG` antes de `T_LOW_KG`) coincidiam com a ordem esperada. Um teste que passa sem a
mudança não prova a mudança.

Critérios de aceite:
- Depois que a cópia final passa na suíte, os arquivos de teste novos ou alterados pela tarefa
  (`test_*.py`, `*_test.py`) rodam numa cópia `workspace/task_<id>/baseline/`: o projeto
  ORIGINAL mais esses arquivos. O sandbox aceita `{"project": "baseline", "tests": [...]}` e
  roda só os arquivos pedidos (caminhos relativos validados, no máximo 20).
- Se todos passarem no original, a tarefa fica `completed` com `needs_human_reason` ("Os testes
  novos também passam no projeto original, sem a mudança...") e a decisão
  `PROJECT_TESTS_NOT_COVERING`. Se algum falhar no original, nada muda.
- Não roda sem testes novos, nem quando a suíte falhou ou os testes antigos foram alterados
  (essas decisões vêm antes).

Teste real (sem gastar chamadas do modelo): a tarefa 56 reproduzida no sandbox, com o projeto
de antes da mudança. Os testes do modelo deram `21 passed` (seria sinalizada); com o teste de Kg
corrigido (`A_LEVE` 5 kg, `Z_PESADA` 10 kg), `1 failed` (sem aviso).

## Próximas (ideias)
