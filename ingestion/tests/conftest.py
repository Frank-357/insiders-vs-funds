import sys
from pathlib import Path

# Make `import ingestion...` work when running plain `pytest` from anywhere.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
