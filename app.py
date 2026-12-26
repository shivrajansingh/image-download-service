import os

from image_download_service import create_app

app = create_app()


def _local_port():
    try:
        port = int(os.environ.get("PORT", "8085"))
    except ValueError:
        return 8085
    return port if 1 <= port <= 65535 else 8085


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=_local_port(), debug=False)
