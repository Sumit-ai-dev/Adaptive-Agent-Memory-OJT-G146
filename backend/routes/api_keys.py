from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from backend.security.api_keys import (
    create_user_api_key,
    list_user_api_keys,
    revoke_user_api_key,
)
from backend.security.auth import AuthContext, get_auth_context

router = APIRouter(prefix="/api/v1/auth", tags=["API Keys"])


class CreateApiKeyRequest(BaseModel):
    name: str = Field(default="Default Key", min_length=1, max_length=64)


@router.get("/api-keys")
async def get_api_keys(auth: AuthContext = Depends(get_auth_context)):
    if not auth.is_authenticated:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    return {"keys": list_user_api_keys(auth.user_id)}


@router.post("/api-keys", status_code=status.HTTP_201_CREATED)
async def create_api_key(
    body: CreateApiKeyRequest,
    auth: AuthContext = Depends(get_auth_context),
):
    if not auth.is_authenticated:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    return create_user_api_key(auth.user_id, auth.email, body.name)


@router.delete("/api-keys/{key_id}")
async def delete_api_key(
    key_id: str,
    auth: AuthContext = Depends(get_auth_context),
):
    if not auth.is_authenticated:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    revoked = revoke_user_api_key(auth.user_id, key_id)
    if not revoked:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found.")
    return {"status": "revoked", "id": key_id}
