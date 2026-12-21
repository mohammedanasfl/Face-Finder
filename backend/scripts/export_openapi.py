"""Print the API's OpenAPI description (JSON):  make openapi

The frontend generates its TypeScript types from this file, so the browser code
always matches the API. CI fails if it is out of date.
"""

import json

from app.main import app

print(json.dumps(app.openapi(), indent=2, sort_keys=True))
