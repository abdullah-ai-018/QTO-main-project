"""Minimal client for the Kreo AI Search API (https://kreo-software.readme.io), used only to evaluate it.

Written from Kreo's public documentation and not yet run against the live service: field names and the pixel
coordinate space of results must be confirmed on the first real response. Every call that starts work on Kreo's
side is counted, because Kreo bills per "launch" and the exact definition of a launch is not published.
"""

import time

import httpx

BASE = "https://takeoff.kreo.net/api/ai-search/v1/takeoff2D"
TYPES = ("wall", "door", "window", "space")
DPIS = (150, 300, 450, 600)


class KreoError(Exception):
    pass


class KreoClient:
    def __init__(self, api_key: str, *, client: httpx.Client | None = None, poll_seconds: float = 3.0,
                 timeout_seconds: float = 300.0):
        if not api_key:
            raise KreoError("Set KREO_API_KEY in .env first.")
        self.http = client or httpx.Client(timeout=120)
        self.headers = {"X-API-KEY": api_key}
        self.poll_seconds, self.timeout_seconds = poll_seconds, timeout_seconds
        self.uploads = self.projects = self.searches = 0

    def _call(self, method: str, path: str, **kwargs):
        try:
            response = self.http.request(method, BASE + path, headers=self.headers, **kwargs)
        except httpx.HTTPError as exc:
            raise KreoError(f"Could not reach Kreo: {type(exc).__name__}") from exc
        if response.status_code >= 400:
            raise KreoError(f"Kreo returned HTTP {response.status_code}: {response.text[:300]}")
        return response

    def upload(self, name: str, pdf: bytes) -> str:
        self.uploads += 1
        return self._call("POST", "/upload", files={"file": (name, pdf, "application/pdf")}).text.strip().strip('"')

    def create_project(self, file_key: str, *, page_index: int, scale_ratio: float) -> int:
        """`scale_ratio` is the N of a 1:N drawing scale (1/8" = 1'-0" is 96, 3/16" = 1'-0" is 64)."""
        self.projects += 1
        body = {"fileKey": file_key, "pageIndex": page_index,
                "scale": {"drawingCalibrationLineLength": 1, "originalCalibrationLineLength": scale_ratio}}
        return self._call("POST", "/project", json=body).json()["projectId"]

    def _wait(self, fetch, what: str) -> dict:
        deadline = time.monotonic() + self.timeout_seconds
        while True:
            data = fetch()
            status = data.get("status") or data.get("name")
            if status == "Ready":
                return data
            if status == "Failed":
                raise KreoError(f"Kreo reported {what} as Failed.")
            if time.monotonic() > deadline:
                raise KreoError(f"Timed out waiting for {what} (last status {status}).")
            time.sleep(self.poll_seconds)

    def wait_for_project(self, project_id: int) -> dict:
        return self._wait(lambda: self._call("GET", f"/projects/{project_id}/status").json(), "the project")

    def search(self, project_id: int, kind: str, *, dpi: int = 300, confidence: float | None = None) -> dict:
        if kind not in TYPES or dpi not in DPIS:
            raise KreoError(f"Unsupported search: type {kind!r}, dpi {dpi}.")
        self.searches += 1
        job = self._call("POST", f"/projects/{project_id}/search", json={"dpi": dpi, "type": kind}).json()["jobId"]
        params = {} if confidence is None else {"confidence": confidence}
        return self._wait(lambda: self._call("GET", f"/projects/{project_id}/search/{job}", params=params).json(),
                          f"the {kind} search")

    def delete_project(self, project_id: int) -> None:
        self._call("DELETE", f"/projects/{project_id}")

    @property
    def counts(self) -> dict:
        return {"uploads": self.uploads, "projects": self.projects, "searches": self.searches}
