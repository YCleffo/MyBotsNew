"""Export deterministic DTOs without starting the Telegram client or opening PostgreSQL."""

import json
from pathlib import Path

from mybots.modules.api.app import create_app

if __name__ == "__main__":
    target = Path(__file__).resolve().parents[1] / "frontend" / "openapi.json"
    schema = create_app().openapi()
    target.write_text(
        json.dumps(schema, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"{len(schema['paths'])} paths · {len(schema['components']['schemas'])} models")
