"""Starlette ASGI web application and CLI server for the PatramGuard production reviewer.

Zero new third-party dependencies beyond the workspace's pinned environment
(starlette, uvicorn, python-multipart, pillow, pydantic).
"""

from __future__ import annotations

import argparse
import base64
from collections import OrderedDict
import io
import json
from pathlib import Path
import secrets
from threading import RLock
from typing import Any

from PIL import Image
from starlette.applications import Starlette
from starlette.datastructures import UploadFile
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from patramguard.readers.image_io import (
    ImageValidationError,
    MAX_FILE_BYTES,
    image_sha256,
    load_sanitized_image,
)
from submission.application.backend import BackendError, PatramGuardService
from submission.application.config import (
    APP_NAME,
    APP_TAGLINE,
    APP_VERSION,
    OPERATING_MODES,
    OperatingMode,
    OperationMode,
    TASKS,
    UPLOAD_LIMITS,
    resolve_default_operating_mode,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
FONTS_DIR = Path(__file__).resolve().parents[2] / "patramguard" / "assets" / "fonts"


class _SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault(
            "Content-Security-Policy",
            (
                "default-src 'self'; "
                "img-src 'self' data: blob:; "
                "style-src 'self'; "
                "script-src 'self'; "
                "connect-src 'self'; "
                "font-src 'self'; "
                "base-uri 'none'; "
                "form-action 'self'; "
                "frame-ancestors 'none'"
            ),
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cache-Control", "no-store")
        return response


class UploadStore:
    """Bounded, token-keyed in-memory store for sanitized user uploads.

    Never writes uploaded documents to disk and never shares entries across tokens.
    """

    def __init__(self, max_items: int = 24) -> None:
        self._max_items = max_items
        self._lock = RLock()
        self._items: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def put(self, image: Image.Image, filename: str) -> dict[str, Any]:
        digest = image_sha256(image)
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        png_bytes = buf.getvalue()
        token = secrets.token_urlsafe(24)
        entry = {
            "token": token,
            "image": image,
            "image_sha256": digest,
            "filename": filename,
            "width": image.width,
            "height": image.height,
            "png_bytes": png_bytes,
        }
        with self._lock:
            self._items[token] = entry
            self._items.move_to_end(token)
            while len(self._items) > self._max_items:
                self._items.popitem(last=False)
        return entry

    def get(self, token: str) -> dict[str, Any] | None:
        if not token or not isinstance(token, str):
            return None
        with self._lock:
            item = self._items.get(token)
            if item is not None:
                self._items.move_to_end(token)
            return item

    def delete(self, token: str) -> None:
        if not token or not isinstance(token, str):
            return
        with self._lock:
            self._items.pop(token, None)


def _safe_filename(raw: str | None) -> str:
    if not raw:
        return "uploaded_document"
    name = Path(raw).name.strip()
    cleaned = "".join(ch for ch in name if ch.isprintable() and ch not in "/\\<>:\"|?*")
    return cleaned[:120] or "uploaded_document"


def _friendly_upload_error(exc: ImageValidationError) -> str:
    msg = str(exc).lower()
    base = "Choose one supported still image up to 25 MiB and 64 megapixels."
    if "single still image" in msg or "n_frames" in msg:
        return f"{base} Animated or multi-frame images are not supported."
    if "exceeds max size" in msg:
        return f"{base} This file exceeds the 25 MiB limit."
    if "dimensions out of bounds" in msg:
        return f"{base} This image exceeds the 64-megapixel ceiling or has invalid dimensions."
    if "unsupported image format" in msg:
        return f"{base} Supported formats: PNG, JPEG, WebP, TIFF, and BMP."
    return f"{base} The selected file could not be decoded as a valid image."


def create_app(
    *,
    service: PatramGuardService | None = None,
    default_operating_mode: OperatingMode | None = None,
    initial_operation_mode: str = "auto",
    repo_root: Path | None = None,
    recorded_bundle_path: Path | None = None,
) -> Starlette:
    """Construct the Starlette ASGI application."""
    svc = service or PatramGuardService(
        repo_root=repo_root,
        recorded_bundle_path=recorded_bundle_path,
    )
    resolved_default_mode = resolve_default_operating_mode(default_operating_mode)
    uploads = UploadStore(max_items=24)

    def _resolve_initial_operation_mode() -> OperationMode:
        if initial_operation_mode == "live":
            return "live"
        if initial_operation_mode == "fixture":
            return "fixture"
        if initial_operation_mode == "recorded" and svc.has_recorded_results():
            return "recorded"
        return "live" if svc.live_status()["available"] else "fixture"

    async def index(_request: Request) -> Response:
        html_path = STATIC_DIR / "index.html"
        return HTMLResponse(html_path.read_text(encoding="utf-8"))

    async def api_health(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "ok": True,
                "app": APP_NAME,
                "version": APP_VERSION,
                "integrity_ok": svc.integrity.ok,
                "live_available": svc.live_status()["available"],
                "default_operating_mode": resolved_default_mode,
            }
        )

    async def api_config(_request: Request) -> JSONResponse:
        live = svc.live_status()
        modes_list = [
            {
                "id": spec.id,
                "label": spec.label,
                "policy_key": spec.policy_key,
                "policy_digest": (
                    svc.integrity.b4_policy_digest
                    if spec.id == "high_assurance"
                    else svc.integrity.b3_v21_policy_digest
                ),
                "short_description": spec.short_description,
                "verification_summary": spec.verification_summary,
                "clearance_note": spec.clearance_note,
                "is_default": spec.id == resolved_default_mode,
            }
            for spec in OPERATING_MODES.values()
        ]
        tasks_list = [
            {
                "id": t.id,
                "label": t.label,
                "target_heading": t.target_heading,
                "description": t.description,
            }
            for t in TASKS.values()
        ]
        return JSONResponse(
            {
                "app_name": APP_NAME,
                "tagline": APP_TAGLINE,
                "app_version": APP_VERSION,
                "release_id": svc.integrity.release_id,
                "model_id": svc.integrity.model_id,
                "model_revision": svc.integrity.model_revision,
                "integrity": {
                    "ok": svc.integrity.ok,
                    "errors": list(svc.integrity.errors),
                },
                "default_operating_mode": resolved_default_mode,
                "initial_operation_mode": _resolve_initial_operation_mode(),
                "live": live,
                "recorded_available": svc.has_recorded_results(),
                "operating_modes": modes_list,
                "tasks": tasks_list,
                "upload_limits": UPLOAD_LIMITS,
                "fictional_examples": svc.fixtures.list_public(),
            }
        )

    async def api_example_image(request: Request) -> Response:
        example_id = request.path_params["example_id"]
        ex = svc.fixtures.get(example_id)
        if ex is None:
            return JSONResponse(
                {"ok": False, "error": {"code": "EXAMPLE_NOT_FOUND", "message": "Unknown fictional example."}},
                status_code=404,
            )
        return Response(content=ex.png_bytes, media_type="image/png")

    async def api_upload_preview(request: Request) -> JSONResponse:
        try:
            form = await request.form()
        except Exception:
            return JSONResponse(
                {
                    "ok": False,
                    "error": {
                        "code": "INVALID_UPLOAD",
                        "message": "Choose one supported still image up to 25 MiB and 64 megapixels.",
                    },
                },
                status_code=400,
            )

        file_obj = form.get("file")
        if not isinstance(file_obj, UploadFile):
            return JSONResponse(
                {
                    "ok": False,
                    "error": {
                        "code": "EMPTY_UPLOAD",
                        "message": "Choose one supported still image up to 25 MiB and 64 megapixels.",
                    },
                },
                status_code=400,
            )

        # Read with strict byte ceiling (+1 byte sentinel to reject oversized payloads early).
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = await file_obj.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_FILE_BYTES:
                return JSONResponse(
                    {
                        "ok": False,
                        "error": {
                            "code": "FILE_TOO_LARGE",
                            "message": (
                                "Choose one supported still image up to 25 MiB and 64 megapixels. "
                                "This file exceeds the 25 MiB limit."
                            ),
                        },
                    },
                    status_code=400,
                )
            chunks.append(chunk)

        raw_bytes = b"".join(chunks)
        if not raw_bytes:
            return JSONResponse(
                {
                    "ok": False,
                    "error": {
                        "code": "EMPTY_FILE",
                        "message": (
                            "Choose one supported still image up to 25 MiB and 64 megapixels. "
                            "The selected file is empty."
                        ),
                    },
                },
                status_code=400,
            )

        try:
            sanitized = load_sanitized_image(raw_bytes)
        except ImageValidationError as exc:
            return JSONResponse(
                {
                    "ok": False,
                    "error": {
                        "code": "IMAGE_VALIDATION_FAILED",
                        "message": _friendly_upload_error(exc),
                    },
                },
                status_code=400,
            )

        safe_name = _safe_filename(file_obj.filename)
        stored = uploads.put(sanitized, safe_name)
        b64 = base64.b64encode(stored["png_bytes"]).decode("ascii")
        return JSONResponse(
            {
                "ok": True,
                "upload_token": stored["token"],
                "filename": stored["filename"],
                "image_sha256": stored["image_sha256"],
                "width": stored["width"],
                "height": stored["height"],
                "preview_data_url": f"data:image/png;base64,{b64}",
                "sanitized": True,
            }
        )

    async def api_upload_delete(request: Request) -> JSONResponse:
        token = request.path_params["token"]
        uploads.delete(token)
        return JSONResponse({"ok": True})

    async def api_verify(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse(
                {
                    "ok": False,
                    "error": {"code": "INVALID_JSON", "message": "Malformed verification request."},
                },
                status_code=400,
            )
        if not isinstance(body, dict):
            return JSONResponse(
                {
                    "ok": False,
                    "error": {"code": "INVALID_REQUEST", "message": "Request body must be a JSON object."},
                },
                status_code=400,
            )

        operation_mode = body.get("operation_mode")
        operating_mode = body.get("operating_mode") or resolved_default_mode
        task = body.get("task")
        example_id = body.get("example_id")
        upload_token = body.get("upload_token")
        expected_sha = body.get("document_sha256")

        if operation_mode not in ("live", "fixture", "recorded"):
            return JSONResponse(
                {
                    "ok": False,
                    "error": {"code": "INVALID_OPERATION_MODE", "message": "Select Live Patram or Demonstration (Fixture) mode."},
                },
                status_code=400,
            )
        if operating_mode not in OPERATING_MODES:
            return JSONResponse(
                {
                    "ok": False,
                    "error": {"code": "INVALID_OPERATING_MODE", "message": "Select High-assurance (B4) or Balanced (B3_v21) mode."},
                },
                status_code=400,
            )
        if task not in TASKS:
            return JSONResponse(
                {
                    "ok": False,
                    "error": {"code": "INVALID_TASK", "message": "Select Invoice payable or Receipt sale total."},
                },
                status_code=400,
            )

        # Resolve image source strictly from either uploaded token or registered fictional example.
        image: Image.Image | None = None
        doc_label = ""
        resolved_example_id: str | None = None

        if upload_token:
            stored = uploads.get(str(upload_token))
            if stored is None:
                return JSONResponse(
                    {
                        "ok": False,
                        "error": {
                            "code": "UPLOAD_EXPIRED",
                            "message": "The uploaded document is no longer in session memory. Please upload it again.",
                        },
                    },
                    status_code=400,
                )
            image = stored["image"]
            doc_label = stored["filename"]
            if expected_sha and stored["image_sha256"] != expected_sha:
                return JSONResponse(
                    {
                        "ok": False,
                        "error": {
                            "code": "DOCUMENT_MISMATCH",
                            "message": "Document hash mismatch. Please re-select the document and try again.",
                        },
                    },
                    status_code=409,
                )
        elif example_id:
            ex = svc.fixtures.get(str(example_id))
            if ex is None:
                return JSONResponse(
                    {
                        "ok": False,
                        "error": {"code": "EXAMPLE_NOT_FOUND", "message": "Selected fictional example was not found."},
                    },
                    status_code=404,
                )
            image = ex.image
            doc_label = ex.label
            resolved_example_id = ex.example_id
        else:
            return JSONResponse(
                {
                    "ok": False,
                    "error": {"code": "NO_DOCUMENT", "message": "Upload a document or select a fictional example first."},
                },
                status_code=400,
            )

        try:
            payload = svc.verify_document(
                image=image,
                document_label=doc_label,
                task=task,
                operating_mode=operating_mode,
                operation_mode=operation_mode,
                example_id=resolved_example_id,
            )
        except BackendError as exc:
            return JSONResponse(
                {
                    "ok": False,
                    "error": {"code": exc.code, "message": exc.message},
                },
                status_code=exc.status_code,
            )
        return JSONResponse(payload)

    routes = [
        Route("/", index, methods=["GET"]),
        Route("/api/health", api_health, methods=["GET"]),
        Route("/api/config", api_config, methods=["GET"]),
        Route("/api/examples/{example_id}/image", api_example_image, methods=["GET"]),
        Route("/api/upload/preview", api_upload_preview, methods=["POST"]),
        Route("/api/upload/{token}", api_upload_delete, methods=["DELETE"]),
        Route("/api/verify", api_verify, methods=["POST"]),
        Mount("/static", app=StaticFiles(directory=str(STATIC_DIR)), name="static"),
    ]
    if FONTS_DIR.is_dir():
        routes.append(Mount("/fonts", app=StaticFiles(directory=str(FONTS_DIR)), name="fonts"))

    app = Starlette(
        debug=False,
        routes=routes,
        middleware=[Middleware(_SecurityHeadersMiddleware)],
    )
    app.state.service = svc
    app.state.uploads = uploads
    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Launch the PatramGuard production financial document reviewer."
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8502, help="Bind port (default: 8502)")
    parser.add_argument(
        "--default-mode",
        choices=["high_assurance", "balanced", "B4", "B3_v21"],
        default=None,
        help="Override the default operating mode (default: config.DEFAULT_OPERATING_MODE)",
    )
    parser.add_argument(
        "--operation-mode",
        choices=["auto", "live", "fixture", "recorded"],
        default="auto",
        help="Initial UI operation mode: auto (live if GPU ready else fixture), live, or fixture",
    )
    parser.add_argument(
        "--recorded-bundle",
        type=Path,
        default=None,
        help="Optional path to an authenticated archived Patram example results JSON bundle",
    )
    args = parser.parse_args(argv)

    import uvicorn

    resolved = resolve_default_operating_mode(args.default_mode)
    app = create_app(
        default_operating_mode=resolved,
        initial_operation_mode=args.operation_mode,
        recorded_bundle_path=args.recorded_bundle,
    )
    print(
        f"[PatramGuard] Starting reviewer on http://{args.host}:{args.port} "
        f"(default_mode={resolved}/{OPERATING_MODES[resolved].policy_key}, "
        f"initial_operation={args.operation_mode})",
        flush=True,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
