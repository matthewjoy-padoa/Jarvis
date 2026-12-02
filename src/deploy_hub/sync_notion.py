"""Ancien nom de « python -m jarvis.sync_notion » : voir deploy_hub/__init__.py."""
import runpy

if __name__ == "__main__":
    runpy.run_module("jarvis.sync_notion", run_name="__main__")
