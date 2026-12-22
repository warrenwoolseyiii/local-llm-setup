"""Command line entrypoint: load config, set up logging, start uvicorn."""

from __future__ import annotations

import argparse
import logging
import sys

from pydantic import ValidationError

from ollama_gateway import __version__
from ollama_gateway.bind import BindError, serve
from ollama_gateway.config import load_settings
from ollama_gateway.logging_setup import setup_logging
from ollama_gateway.routes import create_app

logger = logging.getLogger("ollama_gateway.cli")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ollama-gateway", description="Fail-fast Ollama gateway")
    p.add_argument("--config", "-c", help="path to gateway.yaml (or set OLLAMA_GW_CONFIG)")
    p.add_argument("--version", action="version", version=__version__)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings(args.config)
    except (ValidationError, FileNotFoundError) as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    setup_logging(settings.logging)

    app = create_app(settings)
    try:
        serve(app, settings)
    except BindError as exc:
        logger.error("%s", exc)
        print(f"bind error: {exc}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
