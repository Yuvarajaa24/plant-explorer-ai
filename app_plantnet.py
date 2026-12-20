"""Pl@ntNet-only Streamlit entrypoint.

Run with: streamlit run app_plantnet.py
The shared application source remains in app_public.py.
"""
import os
import runpy
from pathlib import Path

os.environ["PLANT_EXPLORER_PROVIDER_MODE"] = "plantnet"
_app_source = Path(__file__).resolve().with_name("app_public.py")
runpy.run_path(str(_app_source), run_name="__main__")
