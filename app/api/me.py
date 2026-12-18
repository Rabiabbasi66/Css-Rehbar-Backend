from fastapi import APIRouter, Depends

from app.auth.dependencies import get_current_user, get_token_identity, get_verified_user
from app.auth.types import TokenIdentity
from app.db import get_database
from app.services.account_service import delete_account
from app.services.user_service import SettingsUpdate, serialize_user, update_user_settings

router = APIRouter(tags=["profile"])


@router.get("/me")
def get_me(user: dict = Depends(get_current_user)) -> dict:
    return serialize_user(user)


@router.patch("/me/settings")
def patch_me_settings(
    payload: SettingsUpdate,
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    uid = user.get("uid") or user.get("_id")
    updated = update_user_settings(db, uid, payload)
    return serialize_user(updated)


@router.delete("/me")
def delete_me(
    identity: TokenIdentity = Depends(get_token_identity),
    db=Depends(get_database),
) -> dict:
    delete_account(db, identity.uid)
    return {"deleted": True}
