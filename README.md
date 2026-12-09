# Astro AI Office

Escritório de agentes de IA: você cria uma tarefa e o escritório planeja, escreve o
código, testa de verdade em um container isolado, revisa e avisa quando precisa de você.

Agentes: **UI/UX Designer**, **Software Engineer** e **QA Engineer**. O planejador escolhe
quais entram em cada tarefa (por exemplo: tela/formulário passa pelo designer; API e
funções vão do engenheiro para o QA).

## Subir o projeto

Pré-requisitos: Docker Desktop e, para IA local, [Ollama](https://ollama.com) com o modelo
`qwen2.5-coder:3b` (`ollama pull qwen2.5-coder:3b`).

```powershell
Copy-Item .env.example .env   # edite os valores
docker compose up -d --build
```

- Painel: <http://127.0.0.1:8000/> (o navegador é levado para `/dashboard-ui/`)
- Documentação da API: <http://127.0.0.1:8000/docs>

Por padrão o painel só responde nesta máquina e não pede login. Para abrir na rede local, use
`ASTRO_BIND_ADDRESS=0.0.0.0` **junto com** `ASTRO_API_TOKEN` (veja abaixo): com o token, a API
exige `Authorization: Bearer <token>` e o painel pede o token uma vez (fica guardado no navegador;
"Forget token" apaga). Os arquivos do painel, `/health` e `/docs` continuam abertos.

Dois containers sobem:

| Container | Função |
|---|---|
| `astro-ai-office` | API FastAPI, painel e orquestração |
| `astro-sandbox` | Roda o pytest do código gerado: sem rede, sem segredos, workspace somente leitura, sem capabilities, limites de CPU/memória/processos |

## Fluxo de uma tarefa

Antes de orquestrar, confira o Ollama: o painel mostra "Ollama · <modelo>" com ponto verde
quando está pronto, ou "Ollama offline" / "Model not installed" com ponto vermelho
(`GET /health/ai`). Sem o Ollama pronto, *Orchestrate* e *Retry* respondem 503
`ai_provider_unavailable` e a tarefa não é tocada. Se o Ollama cair com tarefas já na fila
(ou na retomada ao subir o app), a fila espera: a tarefa da vez mostra "Waiting for Ollama · 1m"
(`waiting_for_ai` na API), confere de novo a cada 15 s e roda quando ele volta; Cancel libera a vez.
Logo abaixo, "Sandbox · pytest" (verde) ou "Sandbox offline" (vermelho; `GET /health/sandbox`)
diz se o `astro-sandbox` está no ar. Sem ele a orquestração continua, mas sem pytest
(cada execução espera até 60 s pelo resultado). Para subir: `docker compose up -d astro-sandbox`.

1. **Criar**: pelo painel (seção *Tasks*) ou `POST /tasks`.
   Na lista, o campo de busca filtra por título/descrição (sem acento nem maiúscula) ou `#id`;
   combina com o filtro *Show*, e o Esc limpa.
2. **Orquestrar**: botão *Orchestrate* (roda em segundo plano; o painel avisa quando termina)
   ou `POST /tasks/{id}/orchestrate`. Com `?background=true` a API responde `202` na hora;
   sem ele, a chamada espera o fim (1 a 6 minutos com Ollama). Só uma orquestração roda por
   vez; as outras esperam em fila (`queue_position` em `GET /tasks`, "Queued · #n" no painel).
   A fila em segundo plano sobrevive a reinício: ao subir, as tarefas que esperavam voltam sozinhas.
   Enquanto roda, o painel mostra o agente atual, a etapa do plano e o tempo
   ("Orchestrating · software_engineer (1/2) · 1m 20s"), ou "Orchestrating · pytest · 12s" enquanto
   espera o sandbox; na API, campo `progress` da tarefa (`phase`: `agent` ou `pytest`).
3. **Engenheiro**: o código vai para `workspace/task_<id>/engenheiro.py` (nunca é sobrescrito;
   versões seguintes viram `engenheiro_2.py`...).
4. **Checagens sem IA**: sintaxe Python, segredos fixos, debug ligado, chamadas perigosas,
   formulário HTML sem `<form>`/rótulos.
5. **Sandbox**: o `astro-sandbox` roda o pytest do código Python.
6. **Correção** (com `OLLAMA_CORRECTION_ENABLED=true`): se as checagens apontarem problemas,
   ou se o pytest falhar ou não houver testes, o engenheiro recebe uma rodada de correção.
   A correção só é adotada se melhorar (testes passando, sem aviso novo).
7. **QA**: recebe o código e o resultado real do pytest. O relatório começa com
   `Testes automáticos (pytest no sandbox): <status> (<resumo>)`, escrito pelo sistema.
8. **Decisão**: se o código final continua falhando no pytest, passa do tempo ou não tem
   testes, a tarefa termina `completed` mas marcada **Needs human** com o motivo.
9. **Revisão humana**: *Details* no painel mostra plano, código, saída do pytest e relatório do QA;
   os botões *Approve*/*Reopen* ficam na lista e no detalhe, ou
   `POST /tasks/{id}/review` com `{"action": "approve" | "reopen", "note": "..."}`.
   *Reopen* volta a tarefa para `pending` para orquestrar de novo.
10. **Cancelar**: botão *Cancel* (tarefas `pending`/`failed`, inclusive as que esperam na fila)
    ou `POST /tasks/{id}/cancel` com `{"note": "..."}` opcional. A tarefa sai da fila na hora e as
    de trás sobem. O histórico fica; para desfazer, PATCH de status para `pending`.
11. **Tentar de novo**: botão *Retry* (tarefas `failed` sem revisão humana pendente) ou
    `POST /tasks/{id}/retry`. A tarefa volta a `pending` e entra na fila em segundo plano (202);
    o histórico anterior fica. Tarefa marcada *Needs human* segue pelo *Approve*/*Reopen*.
12. **Editar**: botão *Edit* no detalhe (tarefas `pending`/`failed`) ou `PATCH /tasks/{id}` com
    `{"title": "...", "description": "..."}` (um ou os dois). Bom para corrigir uma descrição
    vaga antes do *Retry*; a próxima rodada já usa o texto novo.
13. **Relatório**: *Download report* no detalhe ou `GET /tasks/{id}/report` baixa `task_<id>.md`
    com descrição, plano, código final, pytest, parecer do QA e a tabela de execuções.
14. **Modelo por tarefa** (só Ollama): o seletor *Model* ao criar (ou no *Edit*) escolhe o modelo
    daquela tarefa entre os instalados; *Default* usa `OLLAMA_MODEL`. Pela API, `"model"` no
    `POST /tasks` ou no `PATCH /tasks/{id}` (`""` volta ao padrão). Modelo não instalado dá 422
    `model_not_installed`; todas as execuções da tarefa usam e gravam esse modelo. Bom para
    comparar o 3b com o 7b sem mexer no `.env` (veja Qualidade).
15. **Duplicar**: *Duplicate* no detalhe (qualquer status) ou `POST /tasks/{id}/duplicate` cria
    uma tarefa nova `pending` com o mesmo texto. `{"model": "..."}` escolhe o modelo da cópia;
    sem ele, a cópia herda o da original. A cópia mostra "Copy of #N" (`duplicated_from`). Para
    comparar modelos: rode a tarefa com um, duplique com o outro e veja a tabela Quality.
    "Orchestrate the copy now" (marcado por padrão; pela API, `?orchestrate=true`) já coloca a
    cópia na fila (202); se o Ollama não estiver pronto para o modelo da cópia, dá 503 e nenhuma
    cópia é criada.
16. **Comparar**: o detalhe de uma tarefa com cópias mostra *Compare* (ou
    `GET /tasks/{id}/compare`): a original e as cópias lado a lado, com modelo, status, pytest
    (de primeira → no fim) e tempo da última rodada. Clique numa linha para abrir a tarefa.
17. **Código final**: o detalhe mostra *Final code* (ou `GET /tasks/{id}/code`): o código da
    última execução do engenheiro no plano ativo, com o pytest e o modelo, e os botões *Copy* e
    *Download* (`task_<id>.py`).

## Pelo PowerShell

```powershell
$t = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/tasks -ContentType "application/json" -Body (@{title="Funcao soma"; description="Implementar funcao soma(a,b) em Python"} | ConvertTo-Json)
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/tasks/$($t.id)/orchestrate"                    # espera o fim
# ou: Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/tasks/$($t.id)/orchestrate?background=true"  # responde na hora
Invoke-RestMethod "http://127.0.0.1:8000/tasks/$($t.id)"
Invoke-RestMethod "http://127.0.0.1:8000/tasks/$($t.id)/executions"
docker compose logs --tail 300 | Select-String "sandbox_tests|sandbox_correction|quality_decision|orchestration_background"
Select-String -Path logs\astro.log -Pattern "task_cancelled|human_review|task_retry"   # sobrevive a rebuild
```

Os logs do app também ficam em `logs/astro.log` (UTC; 5 MB por arquivo, até 5 antigos). O
`docker compose logs` some quando o container é recriado (`up --build`); o arquivo fica.

## Tarefa num projeto existente

Copie o projeto para `projects/<nome>/` (a pasta é montada só leitura no container; depois de
criá-la pela primeira vez rode `docker compose up -d`). Crie a tarefa com `project`:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/projects
$t = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/tasks -ContentType "application/json" -Body (@{title="Status CRITICO"; description="Em services.py, status CRITICO com mais de 2 dias"; project="romaneios"; model="qwen2.5-coder:7b"} | ConvertTo-Json)
```

O engenheiro recebe os arquivos do projeto (os citados na tarefa primeiro, até
`ASTRO_PROJECT_CONTEXT_CHARS`, ~80 mil caracteres com os limites de projeto: contexto de 32k
tokens, resposta de 4096 e `ASTRO_PROJECT_MODEL`) e responde com `### FILE: caminho` + o arquivo completo. O Astro
aplica numa cópia, `workspace/task_<id>/project/`, e grava `workspace/task_<id>/project.diff`; o
projeto original não muda. O sandbox roda a suíte do projeto (`pytest` na raiz da cópia) e, se
falhar, o engenheiro tem uma rodada de correção (nova cópia `project_2`).

Na CPU o Ollama não dá conta de um projeto inteiro (medido: um prompt de ~8 mil tokens no 7b
passou de 15 min). Para mandar só as tarefas com projeto para a OpenAI, deixando as outras no
Ollama, ponha no `.env` `ASTRO_PROJECT_PROVIDER=openai` e `OPENAI_API_KEY=...` e rode
`docker compose up -d`. Para usar o Claude, ponha `ASTRO_PROJECT_PROVIDER=anthropic` e
`ANTHROPIC_API_KEY=...` (opcional: `ANTHROPIC_MODEL=claude-sonnet-5-5`, mais barato) e rode
`docker compose build astro-office; docker compose up -d`. O Claude lê até 1 milhão de tokens:
suba `ASTRO_PROJECT_CONTEXT_CHARS` (ex.: `300000`) para o projeto entrar inteiro. Sem gastar
nada: `ASTRO_PROJECT_PROVIDER=openrouter` e `OPENROUTER_API_KEY=...` usam um modelo grátis do
OpenRouter (limite de 50 chamadas por dia; cada tarefa faz algumas).

As dependências do projeto precisam estar na imagem do sandbox (ele não tem rede):

```powershell
Get-Content projects\romaneios\requirements.txt | Add-Content sandbox\requirements-projects.txt
docker compose build astro-sandbox; docker compose up -d
```

Se faltar alguma, o pytest volta `error` com "dependências faltando no sandbox: ...".

## Qualidade

O quadro *Quality · last 30 days* (ou `GET /dashboard/quality?days=30`) mostra, sobre as rodadas
de orquestração do período: quantas passaram no pytest de primeira, quantas passaram no fim
(com a correção automática), quantas rodadas terminaram `completed` e o tempo médio de uma
rodada. Bom para comparar modelos (`OLLAMA_MODEL` ou o modelo por tarefa) ou mudanças nas instruções dos agentes:
a tabela abaixo dos números (e `by_model` na API) separa as métricas por modelo. Cada execução
guarda `provider` e `model`; rodadas anteriores a essa gravação aparecem como "unknown".

## Backup do banco

Uma vez por dia (ao subir e depois conferindo a cada hora) o app copia `data/office.db` para
`data/backups/office-AAAAMMDD-HHMMSS.db` (UTC) e guarda as 7 mais novas. Para restaurar:

```powershell
docker compose stop astro-office
Copy-Item data\backups\office-20261208-143349.db data\office.db
docker compose start astro-office
```

A barra lateral do painel mostra o último backup ("Backup · 3h ago"; vermelho se tiver mais de
36 h ou se não houver nenhum). Clique nele para fazer uma cópia agora, por exemplo antes de algo
arriscado. Pela API: `GET /health/backup` e `POST /backups`.

## Variáveis de ambiente

Veja `.env.example`. Principais:

| Variável | Padrão | Uso |
|---|---|---|
| `AI_PROVIDER` | `mock` | `mock`, `ollama`, `openai`, `anthropic`, `qwen` ou `openrouter` |
| `OLLAMA_URL` | `http://localhost:11434` | No Docker com Ollama no Windows: `http://host.docker.internal:11434` |
| `OLLAMA_MODEL` | `qwen2.5-coder:3b` | Modelo do Ollama (um maior, como `qwen2.5-coder:7b`, erra menos testes; é mais lento) |
| `OLLAMA_TIMEOUT` / `OLLAMA_MAX_TOKENS` / `OLLAMA_NUM_CTX` | `600` / `1200` / `8192` | Limites da chamada |
| `OLLAMA_CORRECTION_ENABLED` | `false` | Liga as rodadas de correção (qualidade e pytest) |
| `OPENAI_API_KEY` / `OPENAI_MODEL` | — / `gpt-5.5` | Só com `AI_PROVIDER=openai` |
| `ANTHROPIC_API_KEY` / `ANTHROPIC_MODEL` | — / `claude-opus-5-5` | Claude, com `AI_PROVIDER=anthropic` ou `ASTRO_PROJECT_PROVIDER=anthropic` (`claude-sonnet-5-5` custa metade) |
| `ANTHROPIC_EFFORT` / `ANTHROPIC_MAX_TOKENS` / `ANTHROPIC_TIMEOUT` | `high` / `16000` / `600` | Esforço de raciocínio (`low` a `max`); o raciocínio conta no limite de tokens (vale o maior entre este e o da tarefa) |
| `QWEN_API_KEY` / `QWEN_MODEL` | — / `qwen3.7-plus` | Qwen pelo Alibaba Cloud Model Studio (API compatível com a OpenAI, `QWEN_BASE_URL` padrão em Singapura) |
| `QWEN_MAX_TOKENS` / `QWEN_TIMEOUT` / `QWEN_THINKING` | `8192` / `600` / (padrão do modelo) | Limites da chamada; `QWEN_THINKING=true/false` liga ou desliga o raciocínio |
| `OPENROUTER_API_KEY` / `OPENROUTER_MODEL` | — / `nvidia/nemotron-3-ultra-550b-a55b:free` | OpenRouter: modelos grátis (`:free`, 50 chamadas/dia ou 1000 depois de US$ 10 em créditos) e, na mesma chave, pagos (ex.: `qwen/qwen3-coder`) |
| `OPENROUTER_FALLBACKS` / `OPENROUTER_MAX_TOKENS` / `OPENROUTER_TIMEOUT` | `nvidia/nemotron-3.5-super-vl:free,openrouter/free` / `8192` / `600` | Modelos tentados na mesma chamada se o primeiro estiver lotado (`none` desliga); limites da chamada |
| `ASTRO_AI_BUDGET_USD` | (vazio = sem teto) | Teto de gasto mensal das chamadas pagas (`qwen` e `openrouter`, com o custo informado pelo OpenRouter). Aviso no log a partir de 80%; em 100% as chamadas falham com `PROVIDER_BUDGET_EXCEEDED`. Consumo em `GET /ai/usage` |
| `ANTHROPIC_FALLBACKS` | `true` | Se o modelo recusar, o servidor tenta outro na mesma chamada (Opus 5.5 e Sonnet 5.5) |
| `ASTRO_SANDBOX_TESTS` | `false` (o Compose liga) | Envia o código Python ao sandbox |
| `ASTRO_SANDBOX_WAIT_SECONDS` | `60` | Espera máxima pelo resultado do sandbox |
| `ASTRO_SANDBOX_PROJECT_WAIT_SECONDS` | `180` | Espera pela suíte de um projeto (no sandbox: `SANDBOX_PROJECT_TEST_TIMEOUT`, `120`) |
| `ASTRO_PROJECTS_DIR` | `projects` | Pasta dos projetos existentes |
| `ASTRO_PROJECT_PROVIDER` | (vazio = `AI_PROVIDER`) | Provedor das tarefas com projeto (`openai`, `anthropic`, `qwen`, `openrouter`, `ollama`, `mock`); as outras continuam no `AI_PROVIDER` |
| `ASTRO_PROJECT_MODEL` | (vazio = `OLLAMA_MODEL` / `OPENAI_MODEL` / `ANTHROPIC_MODEL`) | Modelo das tarefas com projeto (ex.: `qwen2.5-coder:7b`, `gpt-5.5` ou `claude-sonnet-5-5`). Na OpenAI e no Claude o modelo do Ollama escolhido na tarefa é ignorado |
| `ASTRO_PROJECT_NUM_CTX` / `ASTRO_PROJECT_MAX_TOKENS` / `ASTRO_PROJECT_TIMEOUT` | `32768` / `4096` / `3600` | Limites das chamadas de uma tarefa com projeto (no lugar dos `OLLAMA_*`; `MAX_TOKENS` vale também para a OpenAI) |
| `ASTRO_PROJECT_CONTEXT_CHARS` | (calculado) | Quanto do projeto entra no contexto; sem valor: `(NUM_CTX - MAX_TOKENS - 2000) × 3` = 80016 caracteres |
| `OPENAI_MAX_TOKENS` | `1000` | Tamanho máximo da resposta da OpenAI nas tarefas sem projeto |
| `ASTRO_DB_BACKUPS` | `7` | Quantas cópias diárias do banco guardar em `data/backups`; `0` desliga |
| `ASTRO_LOG_DIR` | `logs` | Pasta do `astro.log`; vazio desliga o arquivo |
| `ASTRO_API_TOKEN` | (vazio) | Token da API e do painel; vazio = sem login. Obrigatório na prática com `0.0.0.0` |
| `ASTRO_BIND_ADDRESS` | `127.0.0.1` | Onde o Docker publica a porta 8000. O painel não tem login: `0.0.0.0` abre para toda a rede local |

## Testes

```powershell
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q
```

## Logs úteis

| Linha | Significado |
|---|---|
| `quality_check_warnings` | Checagens sem IA encontraram problemas |
| `ollama_correction` | Rodada de correção por qualidade (adotada/descartada/falhou) |
| `sandbox_tests` | Resultado do pytest no sandbox |
| `sandbox_correction` | Rodada de correção pelo pytest |
| `quality_decision` | Tarefa marcada `NEEDS_HUMAN` |
| `orchestration_queued` | Tarefa entrou na fila esperando outra orquestração terminar |
| `orchestration_resumed` | Ao subir, tarefas que estavam na fila voltaram a ela |
| `orchestration_background` | Fim de uma orquestração em segundo plano (resultado, decisão, código) |
| `task_cancelled` | Tarefa cancelada (status anterior) |
| `task_edited` | Título/descrição alterados (campos) |
| `orchestration_skipped` | Tarefa saiu da fila (cancelada) antes da vez; não roda |
| `orchestration_waiting_ai` | Tarefa da vez segura a fila esperando o Ollama (status) |
| `orchestration_ai_back` | Ollama voltou; a tarefa roda (segundos esperados) |
| `db_backup` / `db_backup_failed` | Cópia diária do banco (arquivo, tamanho, quantas ficaram) |
| `auth_rejected` | Pedido sem token ou com token errado (método, rota, IP; nunca o token) |
| `task_retry` | Tarefa `failed` voltou para a fila pelo *Retry* |
| `human_review` | Revisão humana (approve/reopen) |
| `orchestration_interrupted` | Ao subir, tarefas presas por reinício viraram `failed` (pode voltar a `pending` e rodar de novo) |

O histórico das histórias está em [docs/backlog.md](docs/backlog.md).
