"""Dependency-free client for the Databricks REST APIs the assessment uses.

Every call is a read or an export, except the report upload into the caller's
own workspace folder (``mkdirs`` / ``import_file``) and the optional LLM query.
The client refuses any other write unless it is built with ``allow_writes=True``.
"""

from __future__ import annotations

import base64
import http.client
import json
import posixpath
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Iterator

from . import __version__

_RETRY_STATUSES = {429, 500, 502, 503, 504}
_DBFS_CHUNK = 1_000_000  # the DBFS read API returns at most 1 MB per call
_ALLOWED_WRITES = ("/api/2.0/workspace/mkdirs", "/api/2.0/workspace/import")


class ApiError(Exception):
    """A Databricks REST API call failed."""

    def __init__(self, status: int, error_code: str, message: str, path: str):
        super().__init__(f"{path}: HTTP {status} {error_code}: {message}")
        self.status = status
        self.error_code = error_code
        self.message = message
        self.path = path

    @property
    def short(self) -> str:
        return f"HTTP {self.status} {self.error_code}".strip()


def workspace_api_path(path: str) -> str:
    """Workspace API paths omit the ``/Workspace`` FUSE prefix."""
    return path[len("/Workspace"):] if path.startswith("/Workspace/") else path


def dbfs_api_path(path: str) -> str:
    """``dbfs:/x`` and ``/dbfs/x`` both become the DBFS API path ``/x``."""
    if path.startswith("dbfs:"):
        path = path[len("dbfs:"):]
    elif path.startswith("/dbfs/"):
        path = path[len("/dbfs"):]
    return path if path.startswith("/") else "/" + path


class ApiClient:
    """Calls the workspace REST API with headers from ``headers()`` on every request."""

    def __init__(
        self,
        host: str,
        headers: Callable[[], dict[str, str]],
        *,
        timeout: float = 60.0,
        retries: int = 3,
        sleep: Callable[[float], None] = time.sleep,
        allow_writes: bool = False,
    ):
        if not host:
            raise ValueError("a workspace host is required")
        host = host.rstrip("/")
        self.host = host if host.startswith("http") else "https://" + host
        self._headers = headers
        self._timeout = timeout
        self._retries = retries
        self._sleep = sleep
        self._allow_writes = allow_writes

    @classmethod
    def from_token(cls, host: str, token: str, **kwargs) -> "ApiClient":
        return cls(host, lambda: {"Authorization": f"Bearer {token}"}, **kwargs)

    @classmethod
    def from_notebook(cls, dbutils, **kwargs) -> "ApiClient":
        """Authenticate as the notebook's user, from the notebook context."""
        context = dbutils.notebook.entry_point.getDbutils().notebook().getContext()
        return cls.from_token(context.apiUrl().get(), context.apiToken().get(), **kwargs)

    @classmethod
    def from_sdk(cls, profile: str | None = None, **kwargs) -> "ApiClient":
        """Authenticate with databricks-sdk unified auth (CLI profiles, OAuth, env vars)."""
        try:
            from databricks.sdk.core import Config
        except ImportError as error:
            raise RuntimeError(
                "Running outside a notebook needs databricks-sdk: "
                "pip install 'dbr-assess[local]'"
            ) from error
        config = Config(profile=profile) if profile else Config()
        return cls(config.host, config.authenticate, **kwargs)

    # -- transport -----------------------------------------------------------

    def get(self, path: str, params: dict | None = None, **kwargs) -> dict:
        return self.request("GET", path, params=params, **kwargs)

    def post(self, path: str, body: dict, **kwargs) -> dict:
        return self.request("POST", path, body=body, **kwargs)

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        body: dict | None = None,
        timeout: float | None = None,
    ) -> dict:
        if method != "GET" and not self._allow_writes and not _is_allowed_write(path):
            raise PermissionError(f"dbr-assess is read-only: refusing {method} {path}")
        url = self.host + path
        if params:
            query = {
                key: _query_value(value) for key, value in params.items() if value is not None
            }
            url += "?" + urllib.parse.urlencode(query)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        for attempt in range(self._retries + 1):
            headers = {
                "Content-Type": "application/json",
                "User-Agent": f"dbr-assess/{__version__}",
                **self._headers(),
            }
            request = urllib.request.Request(url, data=data, method=method, headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=timeout or self._timeout) as response:
                    payload = response.read()
            except urllib.error.HTTPError as error:
                raw = error.read().decode("utf-8", "replace")
                if error.code in _RETRY_STATUSES and attempt < self._retries:
                    self._sleep(2 ** attempt)
                    continue
                raise _api_error(error.code, raw, path) from None
            # URLError, read timeouts and dropped connections are all OSError or HTTPException.
            except (OSError, http.client.HTTPException) as error:
                if attempt < self._retries:
                    self._sleep(2 ** attempt)
                    continue
                reason = getattr(error, "reason", None) or error
                raise ApiError(0, "CONNECTION_ERROR", f"{type(error).__name__}: {reason}", path) from None
            try:
                return json.loads(payload) if payload else {}
            except ValueError:
                raise ApiError(200, "INVALID_RESPONSE", f"not JSON: {payload[:200]!r}", path) from None
        raise AssertionError("unreachable")

    # -- jobs and compute ----------------------------------------------------

    def list_jobs(self, page_size: int = 25) -> Iterator[dict]:
        token = None
        while True:
            page = self.get(
                "/api/2.1/jobs/list",
                {"limit": page_size, "expand_tasks": True, "page_token": token},
            )
            yield from page.get("jobs", [])
            token = page.get("next_page_token")
            if not page.get("has_more") or not token:
                return

    def get_job(self, job_id: int) -> dict:
        return self.get("/api/2.1/jobs/get", {"job_id": job_id})

    def list_runs(self, job_id: int, limit: int = 5) -> list[dict]:
        page = self.get(
            "/api/2.1/jobs/runs/list",
            {"job_id": job_id, "limit": limit, "completed_only": True},
        )
        return page.get("runs", [])

    def get_cluster(self, cluster_id: str) -> dict:
        return self.get("/api/2.0/clusters/get", {"cluster_id": cluster_id})

    def cluster_libraries(self, cluster_id: str) -> list[dict]:
        page = self.get("/api/2.0/libraries/cluster-status", {"cluster_id": cluster_id})
        return page.get("library_statuses", [])

    # -- workspace and DBFS sources -----------------------------------------

    def get_status(self, path: str) -> dict:
        return self.get("/api/2.0/workspace/get-status", {"path": workspace_api_path(path)})

    def export_text(self, path: str, *, notebook: bool) -> str:
        result = self.get(
            "/api/2.0/workspace/export",
            {"path": workspace_api_path(path), "format": "SOURCE" if notebook else "AUTO"},
        )
        return base64.b64decode(result.get("content", "")).decode("utf-8", "replace")

    def dbfs_read_text(self, path: str, max_bytes: int) -> tuple[str, bool]:
        """The file's text, and whether it was cut off at ``max_bytes``."""
        api_path = dbfs_api_path(path)
        chunks: list[bytes] = []
        offset = 0
        while offset < max_bytes:
            length = min(_DBFS_CHUNK, max_bytes - offset)
            result = self.get(
                "/api/2.0/dbfs/read", {"path": api_path, "offset": offset, "length": length}
            )
            data = base64.b64decode(result.get("data", ""))
            read = int(result.get("bytes_read", len(data)))
            if read <= 0:
                break
            chunks.append(data)
            offset += read
            if read < length:
                break
        return b"".join(chunks).decode("utf-8", "replace"), offset >= max_bytes

    # -- model serving -------------------------------------------------------

    def get_serving_endpoint(self, name: str) -> dict:
        return self.get(f"/api/2.0/serving-endpoints/{urllib.parse.quote(name, safe='')}")

    def query_endpoint(self, name: str, payload: dict, timeout: float = 300.0) -> dict:
        return self.post(
            f"/serving-endpoints/{urllib.parse.quote(name, safe='')}/invocations", payload, timeout=timeout
        )

    # -- report output -------------------------------------------------------

    def current_user(self) -> str:
        return self.get("/api/2.0/preview/scim/v2/Me").get("userName", "")

    def mkdirs(self, path: str) -> None:
        self.post("/api/2.0/workspace/mkdirs", {"path": workspace_api_path(path)})

    def import_file(self, path: str, content: bytes) -> None:
        self.post(
            "/api/2.0/workspace/import",
            {
                "path": workspace_api_path(path),
                "format": "AUTO",
                "content": base64.b64encode(content).decode("ascii"),
                "overwrite": True,
            },
        )


def _is_allowed_write(path: str) -> bool:
    if posixpath.normpath(path) != path:  # no "..", which a server could resolve elsewhere
        return False
    if path in _ALLOWED_WRITES:
        return True
    return path.startswith("/serving-endpoints/") and path.endswith("/invocations")


def _query_value(value):
    if value is True:
        return "true"
    if value is False:
        return "false"
    return value


def _api_error(status: int, raw: str, path: str) -> ApiError:
    try:
        body = json.loads(raw)
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    return ApiError(
        status,
        str(body.get("error_code", "")),
        str(body.get("message", raw[:300])),
        path,
    )
