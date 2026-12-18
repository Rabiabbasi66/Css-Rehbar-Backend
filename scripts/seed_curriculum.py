import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db import close_client, get_database  # noqa: E402
from app.services.curriculum_service import seed_curriculum  # noqa: E402


def main() -> int:
    db = get_database()
    summary = seed_curriculum(db)
    print(json.dumps({"seeded": summary}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    finally:
        close_client()
