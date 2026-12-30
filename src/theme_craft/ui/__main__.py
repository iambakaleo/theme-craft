"""Allow ``python -m theme_craft.ui`` to launch the GTK4 interface."""

from theme_craft.ui import run_gui

if __name__ == "__main__":
    raise SystemExit(run_gui())
