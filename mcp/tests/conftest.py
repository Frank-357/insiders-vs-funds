import sys
from pathlib import Path

# server.py imports signal_tools as a sibling, the way `python mcp/server.py` loads it, so the tests put
# mcp/ itself on the path. There is no mcp/__init__.py on purpose: the repo's mcp/ folder must not shadow
# the `mcp` SDK package that server.py imports.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
