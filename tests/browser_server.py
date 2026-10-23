"""Isolated browser-test service. The production CLI never imports this module."""

import os

import uvicorn
from test_ingestion import FakeProvider

from mace.api import create_app

app = create_app(os.environ["MACE_TEST_DATA"], port=7821, provider=FakeProvider())
uvicorn.run(app, host="127.0.0.1", port=7821, access_log=False)
