"""Check expander (CLO-80): each number on a page next to the SQL that computes it.

Every page ends with render_check_expander(); a reviewer can paste each SQL into Snowsight
and get the same number. The expander opens by itself when a number does not match.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Check:
    label: str        # the number as it is named on the page
    page_value: int   # what the page shows
    sql: str          # the SQL that computes the same number on its own
    sql_value: int    # what that SQL returned

    @property
    def ok(self) -> bool:
        return self.page_value == self.sql_value


def expander_label(checks: list[Check]) -> str:
    passed = sum(c.ok for c in checks)
    mark = "✅" if passed == len(checks) else "❌"
    return f"Check {mark} {passed}/{len(checks)} numbers on this page match SQL"


def render_check_expander(checks: list[Check]) -> None:
    import streamlit as st

    with st.expander(expander_label(checks), expanded=not all(c.ok for c in checks)):
        for c in checks:
            mark = "✅" if c.ok else "❌"
            st.markdown(f"{mark} **{c.label}**: page shows `{c.page_value:,}`, SQL returns `{c.sql_value:,}`")
            st.code(c.sql, language="sql")
