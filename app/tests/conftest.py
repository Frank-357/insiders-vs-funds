import sys
from pathlib import Path

# The app imports its modules as siblings (`import db`), the way `streamlit run app/streamlit_app.py`
# and Streamlit in Snowflake load them, so the tests put app/ itself on the path.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
