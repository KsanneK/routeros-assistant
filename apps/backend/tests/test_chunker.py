"""Unit tests for the MikroTik Markdown chunker."""

from app.rag.chunker import chunk_mikrotik_manual

SAMPLE_MANUAL = """---
URL: https://manual.mikrotik.com/docs/firewall/filter
# Firewall Filter

Packet filtering in RouterOS v7 is configured under `/ip/firewall/filter`.

## Chains

There are three default chains: input, forward, and output.

```routeros
/ip/firewall/filter/add chain=input action=accept connection-state=established,related
/ip/firewall/filter/add chain=input action=drop connection-state=invalid
```

---
URL: https://manual.mikrotik.com/docs/wireguard
# WireGuard

WireGuard is a fast modern VPN available in RouterOS v7 under `/interface/wireguard`.
"""


def test_chunks_preserve_metadata_and_code_blocks() -> None:
    chunks = chunk_mikrotik_manual(SAMPLE_MANUAL, chunk_size=500, chunk_overlap=50)
    assert len(chunks) >= 3

    firewall_chunks = [c for c in chunks if "Firewall Filter" in c.title]
    assert firewall_chunks
    assert firewall_chunks[0].source_url == "https://manual.mikrotik.com/docs/firewall/filter"
    assert firewall_chunks[0].routeros_path == "/ip/firewall/filter"

    code_chunk = next(c for c in firewall_chunks if "```routeros" in c.text)
    assert code_chunk.text.count("```") == 2
    assert "Firewall Filter > Chains" in code_chunk.heading_path


def test_chunk_ids_are_deterministic() -> None:
    first = chunk_mikrotik_manual(SAMPLE_MANUAL, chunk_size=500, chunk_overlap=50)
    second = chunk_mikrotik_manual(SAMPLE_MANUAL, chunk_size=500, chunk_overlap=50)
    assert [c.chunk_id for c in first] == [c.chunk_id for c in second]
