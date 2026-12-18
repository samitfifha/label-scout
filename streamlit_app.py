"""Streamlit Community Cloud entry point (runs the dashboard with the repository config)."""

from pathlib import Path

from label_scout.dashboard import main

main(Path(__file__).resolve().parent / "config.yaml")
