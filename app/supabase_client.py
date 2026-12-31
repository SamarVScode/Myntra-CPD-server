from typing import Any
import httpx

from app.config import settings


class SupabaseError(RuntimeError):
    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


class SupabaseClient:
    """
    Lightweight async PostgREST RPC client with warm HTTP keep-alive connection pooling.
    Reusing TLS sockets speeds up parallel RPC fan-outs inside composite endpoints.
    """

    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=settings.supabase_url,
                headers={
                    "apikey": settings.supabase_service_key,
                    "Authorization": f"Bearer {settings.supabase_service_key}",
                    "Content-Type": "application/json",
                },
                timeout=httpx.Timeout(30.0, connect=10.0),
                limits=httpx.Limits(max_keepalive_connections=20, max_connections=40, keepalive_expiry=60.0),
            )
        return self._client

    async def rpc(self, fn_name: str, params: dict[str, Any] | None = None) -> Any:
        client = self._get_client()
        resp = await client.post(f"/rest/v1/rpc/{fn_name}", json=params or {})
        if resp.status_code >= 300:
            raise SupabaseError(
                f"RPC {fn_name} failed (HTTP {resp.status_code}): {resp.text[:400]}",
                status_code=502,
            )
        if not resp.text:
            return None
        return resp.json()

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()


supabase = SupabaseClient()
