from abc import ABC, abstractmethod
from pathlib import Path

from bson.binary import Binary
from fastapi import Depends

from app.config import BACKEND_DIR, get_settings
from app.db import get_database


class FileStorageError(Exception):
    pass


class FileStorage(ABC):
    @abstractmethod
    def save(self, key: str, data: bytes) -> None:
        raise NotImplementedError

    @abstractmethod
    def read(self, key: str) -> bytes | None:
        raise NotImplementedError

    @abstractmethod
    def delete(self, key: str) -> None:
        raise NotImplementedError


def _safe_local_path(root: Path, key: str) -> Path:
    if not key or "/" in key or "\\" in key or key in (".", "..") or ".." in key:
        raise FileStorageError("Invalid storage key.")
    root_resolved = root.resolve()
    target = (root_resolved / key).resolve()
    if target.parent != root_resolved:
        raise FileStorageError("Invalid storage key.")
    return target


class LocalFileStorage(FileStorage):
    def __init__(self, root: Path) -> None:
        self.root = root

    def save(self, key: str, data: bytes) -> None:
        path = _safe_local_path(self.root, key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        except OSError as exc:
            raise FileStorageError("Could not save file.") from exc

    def read(self, key: str) -> bytes | None:
        path = _safe_local_path(self.root, key)
        try:
            if not path.is_file():
                return None
            return path.read_bytes()
        except OSError as exc:
            raise FileStorageError("Could not read file.") from exc

    def delete(self, key: str) -> None:
        path = _safe_local_path(self.root, key)
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            raise FileStorageError("Could not delete file.") from exc


class MongoFileStorage(FileStorage):
    def __init__(self, db) -> None:
        self.collection = db.past_paper_files

    def save(self, key: str, data: bytes) -> None:
        try:
            self.collection.replace_one(
                {"_id": key},
                {"_id": key, "data": Binary(data)},
                upsert=True,
            )
        except Exception as exc:
            raise FileStorageError("Could not save file.") from exc

    def read(self, key: str) -> bytes | None:
        try:
            document = self.collection.find_one({"_id": key})
        except Exception as exc:
            raise FileStorageError("Could not read file.") from exc
        if not document:
            return None
        raw = document.get("data")
        if isinstance(raw, Binary):
            return bytes(raw)
        if isinstance(raw, (bytes, bytearray)):
            return bytes(raw)
        return None

    def delete(self, key: str) -> None:
        try:
            self.collection.delete_one({"_id": key})
        except Exception as exc:
            raise FileStorageError("Could not delete file.") from exc


def create_file_storage(settings, db) -> FileStorage:
    if settings.storage_backend == "local":
        root = Path(settings.storage_local_path)
        if not root.is_absolute():
            root = BACKEND_DIR / root
        return LocalFileStorage(root)
    if settings.storage_backend == "mongodb":
        return MongoFileStorage(db)
    raise FileStorageError("Unsupported storage backend.")


def get_file_storage(db=Depends(get_database)) -> FileStorage:
    return create_file_storage(get_settings(), db)
