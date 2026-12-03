import sys
from pathlib import Path

SPARK_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SPARK_DIR.parent

# `import jobs...` the way the notebooks do on Databricks (their sys.path is
# spark/), and `import ingestion...` for the tests that check the two agree.
for path in (str(SPARK_DIR), str(REPO_ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)
