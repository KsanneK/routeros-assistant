"""Correlate projected RouterOS rows by exact VLAN interface name, before sampling."""

from collections import defaultdict


def _index(rows: list[dict], field: str) -> dict[str, list[dict]]:
    index = defaultdict(list)
    for row in rows:
        name = row.get("interface")
        value = row.get(field)
        if not isinstance(name, str) or not name or not isinstance(value, str) or not value:
            raise ValueError("Missing interface or value")
        flags = [key for key in ("disabled", "invalid") if row.get(key) in (True, "true", "yes")]
        if not flags and row.get("disabled") in (False, "false", "no"):
            flags.append("enabled")
        index[name].append({"value": value, "status": ", ".join(flags) or "configured"})
    return index


def vlan_report(
    vlans: list[dict], addresses: list[dict] | None, servers: list[dict] | None
) -> dict:
    """An omitted resource means 'not requested'. An empty list means no matches."""
    indexes = {}
    if addresses is not None:
        indexes["ipv4"] = _index(addresses, "address")
    if servers is not None:
        indexes["dhcp"] = _index(servers, "name")

    rows = []
    missing = dict.fromkeys(indexes, 0)
    seen = set()
    for vlan in vlans:
        name = vlan.get("name")
        if not isinstance(name, str) or not name or name in seen:
            raise ValueError("Missing or duplicate VLAN interface name")
        seen.add(name)
        row = {
            "name": name,
            "id": vlan.get("vlan-id"),
            "disabled": vlan.get("disabled") in (True, "true", "yes"),
        }
        for key, index in indexes.items():
            row[key] = index.get(name, [])
            if not row[key]:
                missing[key] += 1
        rows.append(row)
    return {"total": len(rows), "missing": missing, "rows": rows}
