"""What the harness and its worker processes must agree on."""

import os

from bap.db import DEFAULT_DSN
from bap.workflow.posting_activities import Timing
from chaos.matrix import COMMIT_DELAY

DSN = os.environ.get("BAP_DATABASE_URL", DEFAULT_DSN)
TEMPORAL = os.environ.get("BAP_TEMPORAL", "127.0.0.1:7233")
# The production proportions, shortened: a window of 6 s after the dispatch mark.
TIMING = Timing(
    commit_delay=COMMIT_DELAY, margin=4.0, poll=0.6, http_timeout=1.5, send_deadline=2.5
)
# The plain loops: one try and three retries, waiting this long before each.
BACKOFF = (0.5, 1.0, 2.0)
