"""Writes the API description that the web app's TypeScript types are generated from.

python export_api.py && npm --prefix ../frontend run types
"""

import json
from pathlib import Path

from receivables.api.app import create_app
from receivables.config import Settings

if __name__ == "__main__":
    app = create_app(Settings(_env_file=None, run_every_minutes=0))  # type: ignore[call-arg]
    text = json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n"
    target = Path(__file__).parents[1] / "frontend" / "openapi.json"
    target.write_text(text, encoding="utf-8", newline="\n")
