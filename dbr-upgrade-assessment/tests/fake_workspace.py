"""A local HTTP server that answers the Databricks REST calls from a FakeApi and records each one.

It exercises the real HTTP client and lets tests run the notebooks end to end, then
check every request they made, in particular that nothing but the report upload writes.
"""

from __future__ import annotations

import base64
import json
import threading
import time
import urllib.parse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from dbr_assess.api import ApiError


class FakeWorkspace:
    def __init__(self, api, *, delay: float = 0.0):
        self.api = api
        self.delay = delay  # seconds to wait before answering, to cause client timeouts
        self.url = ""
        self.calls: list[tuple[str, str, dict]] = []  # (method, path, query parameters or body)

    @property
    def writes(self) -> list[tuple[str, str]]:
        return [(method, path) for method, path, _ in self.calls if method != "GET"]

    def answer(self, method: str, path: str, args: dict):
        api = self.api
        if method == "GET" and path.startswith("/api/2.0/serving-endpoints/"):
            return api.get_serving_endpoint(urllib.parse.unquote(path.rsplit("/", 1)[1]))
        if method == "POST" and path.startswith("/serving-endpoints/"):
            return api.query_endpoint(urllib.parse.unquote(path.split("/")[2]), args)
        routes = {
            ("GET", "/api/2.1/jobs/list"): lambda: {"jobs": list(api.list_jobs()), "has_more": False},
            ("GET", "/api/2.1/jobs/get"): lambda: api.get_job(int(args["job_id"])),
            ("GET", "/api/2.1/jobs/runs/list"): lambda: {"runs": api.list_runs(int(args["job_id"]))},
            ("GET", "/api/2.0/clusters/get"): lambda: api.get_cluster(args["cluster_id"]),
            ("GET", "/api/2.0/libraries/cluster-status"): lambda: {
                "library_statuses": api.cluster_libraries(args["cluster_id"])
            },
            ("GET", "/api/2.0/workspace/get-status"): lambda: api.get_status(args["path"]),
            ("GET", "/api/2.0/workspace/export"): lambda: {"content": _base64(
                api.export_text(args["path"], notebook=args["format"] == "SOURCE").encode()
            )},
            ("GET", "/api/2.0/dbfs/read"): lambda: _dbfs_read(api, args),
            ("GET", "/api/2.0/preview/scim/v2/Me"): lambda: {"userName": api.current_user()},
            ("POST", "/api/2.0/workspace/mkdirs"): lambda: api.mkdirs(args["path"]),
            ("POST", "/api/2.0/workspace/import"): lambda: api.import_file(
                args["path"], base64.b64decode(args["content"])
            ),
            ("POST", "/api/2.0/workspace/delete"): lambda: api.uploads.pop(args["path"], None) and {},
        }
        if (method, path) not in routes:
            raise ApiError(404, "ENDPOINT_NOT_FOUND", f"no fake for {method} {path}", path)
        return routes[(method, path)]() or {}


def _base64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _dbfs_read(api, args: dict) -> dict:
    offset, length = int(args.get("offset", 0)), int(args["length"])
    text, _ = api.dbfs_read_text(args["path"], offset + length)
    data = text.encode()[offset:offset + length]
    return {"bytes_read": len(data), "data": _base64(data)}


def _handler(workspace: FakeWorkspace):
    class Handler(BaseHTTPRequestHandler):
        def _serve(self):
            url = urllib.parse.urlsplit(self.path)
            if self.command == "GET":
                args = dict(urllib.parse.parse_qsl(url.query))
            else:
                args = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            workspace.calls.append((self.command, url.path, args))
            time.sleep(workspace.delay)
            try:
                status, body = 200, workspace.answer(self.command, url.path, args)
            except ApiError as error:
                status, body = error.status, {"error_code": error.error_code, "message": error.message}
            payload = json.dumps(body).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except OSError:  # the client gave up waiting
                pass

        do_GET = do_POST = _serve

        def log_message(self, *args):
            pass

    return Handler


@contextmanager
def serve(api, **kwargs):
    """Serve ``api`` on a free local port for the duration of the block."""
    workspace = FakeWorkspace(api, **kwargs)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(workspace))
    workspace.url = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield workspace
    finally:
        server.shutdown()
        server.server_close()
