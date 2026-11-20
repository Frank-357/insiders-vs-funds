"""Importable logic behind the Databricks notebooks in spark/ (CLO-52 onwards).

The notebooks (``spark/NN_*.py``) hold only the Databricks-specific glue:
widgets, ``dbutils.secrets``, the GCS download. Everything that can be checked
without a cluster lives here, so ``spark/tests/`` can run it under plain pytest.
"""
