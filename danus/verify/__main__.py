"""Run the verify service: ``python -m danus.verify`` (default 127.0.0.1:8091)."""

from __future__ import annotations

import os

if __name__ == "__main__":
    import uvicorn

    from .service import app

    # This launcher entrypoint supplies a bounded per-verification Pi time
    # and a 1-shot retry on transient/malformed-JSON verifier failures unless
    # the operator overrides; the library defaults stay 0 for in-process use.
    os.environ.setdefault("DANUS_VERIFY_TIMEOUT_SECONDS", "900")
    os.environ.setdefault("DANUS_VERIFY_RETRIES", "1")
    host = os.getenv("VERIFY_HOST", "127.0.0.1")
    port = int(os.getenv("VERIFY_PORT", os.getenv("PORT", "8091")))
    uvicorn.run(app, host=host, port=port)
