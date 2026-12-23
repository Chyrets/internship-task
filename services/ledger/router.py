from hashlib import sha256
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from python_models import RequestTransactionModel, TransactionModel
from services.ledger.service import LedgerService

router = APIRouter()

IdempotencyHeader = Annotated[str | None, Header(alias="Idempotency-Key")]


async def get_ledger_service(session: Annotated[AsyncSession, Depends(get_session)]) -> LedgerService:
    return LedgerService(session)


async def request_fingerprint(request: Request, key: str | None) -> tuple[str, str]:
    if not key or not key.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Idempotency-Key is required")
    prefix = f"{request.method}\n{request.url.path}\n".encode()
    return key, sha256(prefix + await request.body()).hexdigest()


@router.get("/transactions", response_model=list[TransactionModel])
async def get_transactions(
    service: Annotated[LedgerService, Depends(get_ledger_service)],
    user_id: int | None = None,
    limit: Annotated[int, Query(ge=1)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[TransactionModel]:
    return await service.list_transactions(user_id, limit, offset)


@router.post("/users/{user_id}/transactions", response_model=TransactionModel, status_code=status.HTTP_201_CREATED)
async def post_transaction(
    user_id: int,
    transaction: RequestTransactionModel,
    request: Request,
    service: Annotated[LedgerService, Depends(get_ledger_service)],
    idempotency_key: IdempotencyHeader = None,
) -> JSONResponse:
    key, request_hash = await request_fingerprint(request, idempotency_key)
    result = await service.create_transaction(user_id, transaction, key, request_hash)
    return JSONResponse(content=result.body, status_code=result.status_code)


@router.patch("/{user_id}/transactions/{transaction_id}", response_model=TransactionModel)
async def patch_rollback_transaction(
    user_id: int,
    transaction_id: int,
    request: Request,
    service: Annotated[LedgerService, Depends(get_ledger_service)],
    idempotency_key: IdempotencyHeader = None,
) -> JSONResponse:
    key, request_hash = await request_fingerprint(request, idempotency_key)
    result = await service.rollback_transaction(user_id, transaction_id, key, request_hash)
    return JSONResponse(content=result.body, status_code=result.status_code)
