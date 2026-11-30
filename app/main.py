
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from app.api.routes import router

app = FastAPI(
    title="Astro AI Office",
    description="Central de orquestração de agentes de inteligência artificial.",
    version="0.1.0",
)

app.include_router(router)
app.mount(
    "/dashboard-ui",
    StaticFiles(directory=Path(__file__).parent / "static", html=True),
    name="dashboard-ui",
)


@app.get("/")
def root():
    return {
        "office": "Astro AI Office",
        "status": "online",
        "version": "0.1.0",
        "message": "O escritório de IA está funcionando."
    }
