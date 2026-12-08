"""Gate the SITL tests behind an explicit opt-in.

Nothing in this directory is collected unless ``AEGIS_SITL=1``, so an
ordinary test run never depends on a simulator being up.
"""

import os

ENABLED = os.environ.get("AEGIS_SITL") == "1"

collect_ignore_glob = [] if ENABLED else ["test_*.py"]
