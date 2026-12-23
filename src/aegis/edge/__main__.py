"""CLI entry point for ``python -m aegis.edge``."""

from aegis.edge.daemon import main

if __name__ == "__main__":
    raise SystemExit(main())
