"""Ancien nom de « python -m jarvis.air_jarvis » : voir deploy_hub/__init__.py."""
import runpy

if __name__ == "__main__":
    runpy.run_module("jarvis.air_jarvis", run_name="__main__")
