"""WebFig context endpoint mapping active panel path to RouterOS documentation hints."""

from fastapi import APIRouter

from app.rag.store import normalize_webfig_path
from app.schemas import ContextResponse, WebFigContext

router = APIRouter(prefix="/api/v1", tags=["context"])

_DOC_HINTS: dict[str, list[str]] = {
    "/ip/firewall": ["Firewall Filter", "NAT", "Connection Tracking", "Address Lists"],
    "/ip/route": ["IP Routing", "Static Routes", "Recursive Routing", "ECMP"],
    "/ip/dhcp-server": ["DHCP Server", "Leases", "Networks", "Options"],
    "/ip/dns": ["DNS Cache", "Static DNS Entries", "DoH"],
    "/interface/bridge": ["Bridge VLAN Filtering", "STP/RSTP", "Hardware Offloading"],
    "/interface/wireguard": ["WireGuard Peers", "Allowed Addresses", "Key Exchange"],
    "/interface/wifi": ["WiFiWave2 / WiFi", "CAPsMAN", "Security Profiles"],
    "/routing/bgp": ["BGP RouterOS v7", "Routing Filters", "Connection Templates"],
    "/routing/ospf": ["OSPF Instances", "Areas", "Interface Templates"],
    "/system": ["System Identity", "Packages", "Users & Services", "Safe Mode"],
}


@router.post("/context", response_model=ContextResponse)
async def register_context(payload: WebFigContext) -> ContextResponse:
    normalized = normalize_webfig_path(payload)
    hints: list[str] = []
    if normalized:
        for prefix, doc_list in _DOC_HINTS.items():
            if normalized.startswith(prefix):
                hints = doc_list
                break

    return ContextResponse(
        accepted=True,
        normalized_path=normalized,
        menu_label=payload.active_menu or payload.page_title,
        doc_hints=hints,
    )
