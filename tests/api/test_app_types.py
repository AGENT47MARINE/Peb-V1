"""The phone app's generated API types are kept up with the API."""

import re
from pathlib import Path

from pebblin_api.app import create_app
from pebblin_core.config import Settings

SCHEMA = Path(__file__).resolve().parents[2] / "apps/mobile/src/api/schema.d.ts"


def test_the_apps_types_list_every_route():
    app = create_app(Settings(_env_file=None, dev_mode=True), warm_models=False)
    served = set(app.openapi()["paths"])
    listed = set(re.findall(r'^    "(/[^"]*)": \{$', SCHEMA.read_text("utf-8"), re.MULTILINE))
    assert listed == served, (
        f"{SCHEMA.name} is out of date: it lacks {sorted(served - listed)} and still has "
        f"{sorted(listed - served)}. Run `npm run gen:api --prefix apps/mobile`."
    )
