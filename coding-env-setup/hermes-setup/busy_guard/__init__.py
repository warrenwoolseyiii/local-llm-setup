"""Busy-aware admission checks for local workers."""


def register(ctx):
    """Hermes plugin entry point; pure admission helpers do not import Hermes."""
    from .plugin import register as register_provider

    register_provider(ctx)