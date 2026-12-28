"""Async client for MikroTik RouterOS v7 REST API (/rest/...)."""

from __future__ import annotations

from typing import Any

import httpx

from app.schemas import ActionOperation


class RouterOSClientError(RuntimeError):
    """Raised when RouterOS REST API communication fails."""


class RouterOSClient:
    """Thin, safe async wrapper around RouterOS v7 REST API."""

    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        *,
        verify_tls: bool = True,
        timeout: float = 15.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.auth = httpx.BasicAuth(username, password)
        self.verify_tls = verify_tls
        self.timeout = timeout

    def _url(self, rest_path: str) -> str:
        path = rest_path if rest_path.startswith("/") else f"/{rest_path}"
        if not path.startswith("/rest/"):
            path = f"/rest{path}"
        return f"{self.base_url}{path}"

    async def get(self, rest_path: str) -> Any:
        try:
            async with httpx.AsyncClient(
                auth=self.auth,
                follow_redirects=False,
                verify=self.verify_tls,
                timeout=self.timeout,
            ) as client:
                response = await client.get(self._url(rest_path))
                response.raise_for_status()
                return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RouterOSClientError(f"GET {rest_path} failed: {exc}") from exc

    async def get_system_resource(self) -> dict[str, Any]:
        data = await self.get("/rest/system/resource")
        return data if isinstance(data, dict) else {}

    async def execute_operation(
        self,
        operation: ActionOperation,
        rest_path: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Execute a validated RouterOS REST operation."""
        url = self._url(rest_path)
        try:
            async with httpx.AsyncClient(
                auth=self.auth,
                follow_redirects=False,
                verify=self.verify_tls,
                timeout=self.timeout,
            ) as client:
                if operation == "add":
                    response = await client.put(url, json=payload)
                elif operation == "set":
                    response = await client.patch(url, json=payload)
                elif operation == "enable":
                    response = await client.patch(url, json={"disabled": "false"})
                elif operation == "disable":
                    response = await client.patch(url, json={"disabled": "true"})
                elif operation == "remove":
                    response = await client.delete(url)
                else:
                    raise RouterOSClientError(f"Unsupported operation: {operation}")

                response.raise_for_status()
                if response.text.strip():
                    parsed = response.json()
                    return parsed if isinstance(parsed, dict) else {"result": parsed}
                return {"ok": True}
        except (httpx.HTTPError, ValueError) as exc:
            raise RouterOSClientError(f"{operation.upper()} {rest_path} failed: {exc}") from exc
