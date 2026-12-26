import os

from flask import Flask, jsonify

SERVICE_NAME = "Image Download Service"
SERVICE_VERSION = "2.0.0"
DEFAULT_MAX_DOWNLOAD_BYTES = 4 * 1024 * 1024
DEFAULT_REQUEST_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_REDIRECTS = 5


def _env_number(name, default, cast):
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = cast(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _env_flag(name, default=False):
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def create_app(config=None):
    app = Flask(__name__)
    app.config.from_mapping(
        MAX_DOWNLOAD_BYTES=_env_number("MAX_DOWNLOAD_BYTES", DEFAULT_MAX_DOWNLOAD_BYTES, int),
        REQUEST_TIMEOUT_SECONDS=_env_number(
            "REQUEST_TIMEOUT_SECONDS", DEFAULT_REQUEST_TIMEOUT_SECONDS, float
        ),
        MAX_REDIRECTS=_env_number("MAX_REDIRECTS", DEFAULT_MAX_REDIRECTS, int),
        ALLOW_PRIVATE_HOSTS=_env_flag("ALLOW_PRIVATE_HOSTS", False),
    )
    if config:
        app.config.update(config)

    from .api import api

    app.register_blueprint(api, url_prefix="/api")

    @app.get("/")
    def index():
        return jsonify(
            {
                "service": SERVICE_NAME,
                "version": SERVICE_VERSION,
                "status": "ok",
                "endpoints": {
                    "download": "GET|POST /api/download?url=<image-url>&filename=<optional-name>",
                    "health": "GET /api/health",
                },
            }
        )

    @app.errorhandler(404)
    def not_found(_error):
        return jsonify({"status": "error", "error": "Resource not found."}), 404

    @app.errorhandler(405)
    def method_not_allowed(_error):
        return jsonify({"status": "error", "error": "Method not allowed."}), 405

    @app.errorhandler(500)
    def internal_error(_error):
        return jsonify({"status": "error", "error": "Internal server error."}), 500

    return app
