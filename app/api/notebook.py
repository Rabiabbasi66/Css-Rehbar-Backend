from fastapi import APIRouter, Depends

from app.auth.dependencies import get_verified_user
from app.db import get_database
from app.services.notebook_service import (
    BookmarkCreate,
    MistakeCreate,
    delete_bookmark,
    delete_mistake,
    list_bookmarks,
    list_mistakes,
    toggle_bookmark,
    upsert_mistake,
)

router = APIRouter(tags=["notebook"])


def _uid(user: dict) -> str:
    return user.get("uid") or user.get("_id")


@router.get("/mistakes")
def get_mistakes(
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return {"mistakes": list_mistakes(db, _uid(user))}


@router.post("/mistakes")
def post_mistake(
    payload: MistakeCreate,
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return {"mistakes": upsert_mistake(db, _uid(user), payload)}


@router.delete("/mistakes/{mistake_id}")
def delete_mistake_route(
    mistake_id: str,
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return {"mistakes": delete_mistake(db, _uid(user), mistake_id)}


@router.get("/bookmarks")
def get_bookmarks(
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return {"bookmarks": list_bookmarks(db, _uid(user))}


@router.post("/bookmarks")
def post_bookmark(
    payload: BookmarkCreate,
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    bookmarked, bookmarks = toggle_bookmark(db, _uid(user), payload)
    return {"bookmarked": bookmarked, "bookmarks": bookmarks}


@router.delete("/bookmarks/{item_id}")
def delete_bookmark_route(
    item_id: str,
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return {"bookmarks": delete_bookmark(db, _uid(user), item_id)}
