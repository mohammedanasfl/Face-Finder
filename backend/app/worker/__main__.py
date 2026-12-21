"""Lets you start the worker with `python -m app.worker`."""

import asyncio

from app.worker.main import main

asyncio.run(main())
