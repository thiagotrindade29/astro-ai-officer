
from fastapi import FastAPI
from app.api.routes import router

app = FastAPI(
    title="Astro AI Office",
    description="Central de orquestração de agentes de inteligência artificial.",
    version="0.1.0",
)

app.include_router(router)


@app.get("/")
def root():
    return {
        "office": "Astro AI Office",
        "status": "online",
        "version": "0.1.0",
        "message": "O escritório de IA está funcionando."
    }
