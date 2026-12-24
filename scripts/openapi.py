"""Print the API's OpenAPI document, developer routes included, without starting the API.

    uv run python scripts/openapi.py

`npm run gen:api --prefix apps/mobile` turns it into the phone app's types.
"""

import json

from pebblin_api.app import create_app
from pebblin_core.config import Settings


def document() -> dict:
    # No `.env`: the types must not depend on the laptop they were made on.
    settings = Settings(_env_file=None, dev_mode=True)
    return create_app(settings, warm_models=False).openapi()


if __name__ == "__main__":
    print(json.dumps(document()))
