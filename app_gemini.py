"""Gemini Research-only Streamlit entrypoint.

Run with: streamlit run app_gemini.py
Public release remains on hold until Google clarifies API audience/use terms.
The shared application source remains in app_public.py.
"""
import os
from pathlib import Path

os.environ["PLANT_EXPLORER_PROVIDER_MODE"] = "gemini"
_app_source = Path(__file__).resolve().with_name("app_public.py")
exec(compile(_app_source.read_text(encoding="utf-8"), str(_app_source), "exec"), globals())
