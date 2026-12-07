"""
FastAPI application assembly mapping service-layer errors cleanly to HTTP status codes.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from backend.routers import admin, auth, complaints, locations, public
from core.database import DatabaseUnavailableError

app = FastAPI(
    title="Citizen Grievance Analysis System API",
    version="2.0.0",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)


@app.exception_handler(PermissionError)
async def permission_error_handler(_request: Request, exc: PermissionError) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": str(exc)})


@app.exception_handler(ValueError)
async def value_error_handler(_request: Request, exc: ValueError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(DatabaseUnavailableError)
async def db_error_handler(_request: Request, exc: DatabaseUnavailableError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(exc)})


app.include_router(public.router)
app.include_router(auth.router)
app.include_router(locations.router)
app.include_router(complaints.router)
app.include_router(admin.router)
