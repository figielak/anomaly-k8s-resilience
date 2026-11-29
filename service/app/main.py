"""Atrapa usługi detekcji anomalii.

Na tym etapie nie ma jeszcze modelu – endpointy zwracają stałą odpowiedź,
a etap „ładowania modelu” symuluje STARTUP_DELAY (sekundy, domyślnie 3).
"""

import asyncio
import os
import socket
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response, status

STARTUP_DELAY = float(os.getenv("STARTUP_DELAY", "3"))
POD_NAME = socket.gethostname()  # w Kubernetes hostname kontenera = nazwa poda

state = {"ready": False}


async def load_model() -> None:
    """Symulacja ładowania modelu (później: wczytanie ONNX)."""
    await asyncio.sleep(STARTUP_DELAY)
    state["ready"] = True


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Ładowanie w tle: proces od razu przyjmuje połączenia (healthz = 200),
    # ale readyz zwraca 503, dopóki model się nie „załaduje”.
    task = asyncio.create_task(load_model())
    yield
    task.cancel()


app = FastAPI(title="ad-service", lifespan=lifespan)


def _ok() -> dict:
    return {"status": "ok", "pod": POD_NAME}


@app.get("/")
def root() -> dict:
    return _ok()


@app.post("/predict")
def predict() -> dict:
    return _ok()


@app.get("/healthz")
def healthz() -> dict:
    """Liveness: proces żyje i odpowiada."""
    return {"status": "alive"}


@app.get("/readyz")
def readyz(response: Response) -> dict:
    """Readiness: gotowy do obsługi ruchu dopiero po załadowaniu modelu."""
    if not state["ready"]:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "loading"}
    return {"status": "ready"}
