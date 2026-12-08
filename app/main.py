from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from app.api.routes import router
from app.core.auth import ApiTokenMiddleware
from app.core.log_setup import configure_logging
from app.core.orchestrator import recover_interrupted_tasks, resume_queued_orchestrations
from app.memory.backup import start_backup_thread

@asynccontextmanager
async def lifespan(_app):
    configure_logging()
    start_backup_thread()
    # Single process: nothing can be orchestrating yet, so in_progress is stale.
    recover_interrupted_tasks()
    resume_queued_orchestrations()
    yield


app = FastAPI(
    lifespan=lifespan,
    title="Astro AI Office",
    description="Central de orquestração de agentes de inteligência artificial.",
    version="0.1.0",
)

class DashboardFiles(StaticFiles):
    """Panel files: browsers may keep them but must revalidate (ETag -> 304).

    Without it a browser can reuse an old dashboard.js after an app update.
    """

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.add_middleware(ApiTokenMiddleware)
app.include_router(router)
app.mount(
    "/dashboard-ui",
    DashboardFiles(directory=Path(__file__).parent / "static", html=True),
    name="dashboard-ui",
)


@app.get("/")
def root(request: Request):
    # Browsers land on the dashboard; API clients keep the JSON status.
    if "text/html" in request.headers.get("accept", ""):
        return RedirectResponse("/dashboard-ui/", status_code=307)
    return {
        "office": "Astro AI Office",
        "status": "online",
        "version": "0.1.0",
        "message": "O escritório de IA está funcionando."
    }
