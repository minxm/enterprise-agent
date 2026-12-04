"""Keep every pytest run away from the repository-root ``.env``.

``app.core.config`` builds ``settings = Settings()`` the moment it is
imported, and ``Settings`` falls back to ``.env`` / ``../.env``. This file runs
before any test module is imported, so setting the switch here means no test
or helper can pick up real connection details by accident. Real PostgreSQL
and Redis tests get their connection settings only from
``INTEGRATION_ENV_FILE`` (see ``integration_env.py``).
"""

import os

os.environ["AGENT_DISABLE_DOTENV"] = "1"
