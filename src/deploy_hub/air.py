"""Ancien nom de « python -m jarvis.air » : voir deploy_hub/__init__.py."""
import runpy

if __name__ == "__main__":
    runpy.run_module("jarvis.air", run_name="__main__")
