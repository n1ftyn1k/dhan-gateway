"""WSGI entry point of `dhan-gateway --demo`: the gateway on made-up prices, without a Dhan account.

Only this module turns demo mode on. No environment variable or `.env` line can, so a real gateway
never becomes a demo by accident. The flag has to be set before anything imports `config`.
"""

from datetime import datetime, timedelta, timezone

import dhan_gateway

dhan_gateway.DEMO = True

from dhan_gateway.app import create_app  # noqa: E402
from dhan_gateway.database import save_token  # noqa: E402

app = create_app(start_scheduler=False)
save_token('demo', 'DEMO', 'Demo', datetime.now(timezone.utc) + timedelta(days=365), 'demo')
