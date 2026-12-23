"""Write the API description that the frontend's types are generated from.

python -m prospector.dashboard.openapi web/openapi.json
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi.openapi.utils import get_openapi

from prospector.config import AppConfig, AppContext, Settings
from prospector.dashboard.app import create_app
from prospector.storage.db import make_engine, make_session_factory


def schema() -> dict:
    ctx = AppContext(
        settings=Settings(database_url="sqlite://", _env_file=None),
        config=AppConfig(niches=["x"], footprints=["x"]),
    )
    factory = make_session_factory(make_engine("sqlite://"))
    app = create_app(ctx, factory, None, background=False)  # type: ignore[arg-type]
    return get_openapi(title=app.title, version=app.version, routes=app.routes)


if __name__ == "__main__":
    target = Path(sys.argv[1])
    target.write_text(json.dumps(schema(), indent=1) + "\n", encoding="utf-8", newline="\n")
