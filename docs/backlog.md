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
- As instruções do QA no Ollama mandam copiar o resultado sem alterá-lo.

## Próximas (a priorizar)
- S5-04: mostrar o resultado do pytest no painel e no histórico da tarefa (persistir no banco).
- S5-05: decisão de "precisa de humano" quando o pytest continua falhando após a correção.
