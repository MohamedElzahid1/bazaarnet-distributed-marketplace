"""BazaarNet application server (Flask)."""
import logging
import os

import pymysql
from flask import Flask, request, send_from_directory
from werkzeug.exceptions import HTTPException

from . import tpc
from .api import api
from .config import load_settings, resource_dir
from .db import Database
from .protocol import PROTOCOL_VERSION, ApiError, BazaarJSONProvider, error

log = logging.getLogger("bazaarnet")


def create_app(settings=None) -> Flask:
    settings = settings or load_settings()
    web_dir = os.path.join(resource_dir(), "web")
    app = Flask(__name__, static_folder=web_dir, static_url_path="/static")
    app.json = BazaarJSONProvider(app)
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
    app.config["SESSION_MINUTES"] = settings.session_minutes
    app.extensions["bazaar_db"] = Database(settings)
    app.extensions["bazaar_settings"] = settings
    app.register_blueprint(api)

    @app.get("/")
    def index():
        return send_from_directory(web_dir, "index.html")

    @app.errorhandler(ApiError)
    def handle_api_error(err):
        return error(err)

    @app.errorhandler(404)
    def handle_404(_):
        return error(ApiError("NOT_FOUND", "Not found", 404))

    @app.errorhandler(405)
    def handle_405(_):
        return error(ApiError("VALIDATION_ERROR", "Method not allowed for this end-point", 405))

    @app.errorhandler(413)
    def handle_413(_):
        return error(ApiError("VALIDATION_ERROR", "Request is too large", 413))

    @app.errorhandler(Exception)
    def handle_unexpected(exc):
        if isinstance(exc, HTTPException):
            return error(ApiError("VALIDATION_ERROR", exc.description or "Bad request",
                                  exc.code or 400))
        if isinstance(exc, pymysql.err.MySQLError):
            err = tpc.translate_db_error(exc)
            if err.code != "TRANSACTION_ABORTED":
                return error(err)
        log.exception("Unhandled error")
        return error(ApiError("INTERNAL_ERROR", "Internal server error", 500))

    @app.after_request
    def headers(resp):
        resp.headers["X-Protocol-Version"] = PROTOCOL_VERSION
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:")
        if request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
            log.info("%s %s -> %s", request.method, request.path, resp.status_code)
        return resp

    return app
