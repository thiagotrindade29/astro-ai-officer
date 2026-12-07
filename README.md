# Ollama provider

The default provider remains `mock`. To use Ollama, set `AI_PROVIDER=ollama`.
On Windows, add these values to `.env` (or set them in PowerShell):

```powershell
$env:AI_PROVIDER = "ollama"
$env:OLLAMA_URL = "http://localhost:11434"
```

When the app runs in Docker and Ollama runs on the host, set
`OLLAMA_URL=http://host.docker.internal:11434` in `.env`. The same URL works
in the Compose `env_file` configuration used by this project.

Configure `OLLAMA_MODEL` (default `qwen2.5-coder:3b`), `OLLAMA_TIMEOUT`
(seconds, default `600`), `OLLAMA_MAX_TOKENS` (default `1200`), and
`OLLAMA_NUM_CTX` (default `8192`). Ollama does not require `OPENAI_API_KEY`.
Set `OLLAMA_CORRECTION_ENABLED=true` to allow one correction call when the
software engineer response has quality warnings. It defaults to `false` and
only applies when `AI_PROVIDER=ollama`.

When the `astro-sandbox` container runs the engineer's pytest tests and they
fail (or pytest stops with an error that has output), and both
`AI_PROVIDER=ollama` and `OLLAMA_CORRECTION_ENABLED=true` are set, the engineer
gets one correction call with the pytest output. The corrected code is saved as
`engenheiro_2.py` (next free name) and tested again. It is adopted only if its
tests pass and it adds no new quality warning; otherwise the original code is
kept. The log line `sandbox_correction ... result=adotada|descartada|falhou`
records the outcome.
