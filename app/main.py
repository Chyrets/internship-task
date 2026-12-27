from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI

from app.db.session import sessionmanager
from services.ledger.router import router as ledger_router
from services.reports.router import router as reports_router
from services.reports.tasks import broker
from services.users.router import router as users_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    sessionmanager.init()
    try:
        if not broker.is_worker_process:
            await broker.startup()
        try:
            yield
        finally:
            if not broker.is_worker_process:
                await broker.shutdown()
    finally:
        await sessionmanager.close()


def create_app() -> FastAPI:
    app = FastAPI(lifespan=lifespan)
    app.include_router(users_router)
    app.include_router(ledger_router)
    app.include_router(reports_router)
    return app


app = create_app()


if __name__ == "__main__":
    uvicorn.run("app.main:app", host="0.0.0.0", port=7999, reload=True)
