from fastapi import FastAPI

from drx import __version__

app = FastAPI(title="DevRelay-X", version=__version__)


@app.get("/")
def root() -> dict[str, str]:
    return {"name": "DevRelay-X", "version": __version__}


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
