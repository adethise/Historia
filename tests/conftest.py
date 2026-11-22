import os
import tempfile

# Keep test runs out of the operator's real log directory.
os.environ.setdefault("HISTORIA_LOG_DIR", tempfile.mkdtemp(prefix="historia-test-logs-"))
