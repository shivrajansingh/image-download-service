from flask import Blueprint, Response, current_app, jsonify, request

from .downloader import DownloadError, download_image

api = Blueprint("api", __name__)


def _error(message, status_code):
    return jsonify({"status": "error", "error": message}), status_code


def _read_request_parameters():
    if request.method == "POST":
        if request.is_json:
            payload = request.get_json(silent=True)
            if isinstance(payload, dict):
                return payload.get("url"), payload.get("filename")
            return None, None
        return request.form.get("url"), request.form.get("filename")
    return request.args.get("url"), request.args.get("filename")


@api.get("/health")
def health():
    return jsonify({"status": "ok"})


@api.route("/download", methods=["GET", "POST"])
def download():
    url, filename = _read_request_parameters()
    try:
        image = download_image(
            url,
            filename=filename,
            max_bytes=current_app.config["MAX_DOWNLOAD_BYTES"],
            timeout=current_app.config["REQUEST_TIMEOUT_SECONDS"],
            max_redirects=current_app.config["MAX_REDIRECTS"],
            allow_private_hosts=current_app.config["ALLOW_PRIVATE_HOSTS"],
        )
    except DownloadError as exc:
        return _error(exc.message, exc.status_code)

    response = Response(image.data, status=200, content_type=image.content_type)
    response.headers["Content-Disposition"] = f'attachment; filename="{image.filename}"'
    response.headers["Content-Length"] = str(len(image.data))
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-store"
    return response
