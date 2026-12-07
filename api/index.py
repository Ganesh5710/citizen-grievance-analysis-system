"""Vercel Serverless Python ASGI entrypoint exporting the FastAPI application."""

from backend.main import app

__all__ = ["app"]
