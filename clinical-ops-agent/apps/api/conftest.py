"""
pytest configuration – ensures `apps/api` is on sys.path so that
`from agent.xxx import yyy` works without package installation.
"""
import sys
from pathlib import Path

# Insert the api directory (parent of the `agent` package) into the path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
