"""Run the shared command-line entry point with ``python -m``."""

from .command_dispatch import main


if __name__ == "__main__":
    raise SystemExit(main())
