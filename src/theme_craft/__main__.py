"""Allow ``python -m theme_craft`` to run the command-line interface."""

from theme_craft.cli.main import main

if __name__ == "__main__":
    raise SystemExit(main())
