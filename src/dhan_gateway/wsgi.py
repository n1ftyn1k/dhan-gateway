"""WSGI entry point: `gunicorn --workers 1 dhan_gateway.wsgi:app`.

Importing this module builds the app and starts the in-process scheduler, so
it must be imported exactly once: keep gunicorn at ONE worker (use threads).
"""

from dhan_gateway.app import create_app

app = create_app()
