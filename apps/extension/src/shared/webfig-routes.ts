export interface WebFigRoute {
  label: string;
  hash: string;
  cliPath: string;
}

/**
 * Deterministic mapping from RouterOS v7 CLI paths to WebFig hash routes.
 * Ordered from most-specific to least-specific so prefix matching picks the best panel.
 */
const ROUTE_MAP: Array<{ prefix: string; label: string; hash: string }> = [
  { prefix: '/ip/firewall/filter', label: 'IP → Firewall → Filter', hash: '#IP:Firewall.Filter' },
  { prefix: '/ip/firewall/nat', label: 'IP → Firewall → NAT', hash: '#IP:Firewall.NAT' },
  { prefix: '/ip/firewall/mangle', label: 'IP → Firewall → Mangle', hash: '#IP:Firewall.Mangle' },
  { prefix: '/ip/firewall/raw', label: 'IP → Firewall → Raw', hash: '#IP:Firewall.Raw' },
  { prefix: '/ip/firewall/address-list', label: 'IP → Firewall → Address Lists', hash: '#IP:Firewall.Address_Lists' },
  { prefix: '/ip/firewall', label: 'IP → Firewall', hash: '#IP:Firewall.Filter' },
  { prefix: '/ipv6/firewall/filter', label: 'IPv6 → Firewall → Filter', hash: '#IPv6:Firewall.Filter' },
  { prefix: '/ipv6/firewall', label: 'IPv6 → Firewall', hash: '#IPv6:Firewall.Filter' },
  { prefix: '/ip/address', label: 'IP → Addresses', hash: '#IP:Addresses' },
  { prefix: '/ip/route', label: 'IP → Routes', hash: '#IP:Routes' },
  { prefix: '/ip/dhcp-server/lease', label: 'IP → DHCP Server → Leases', hash: '#IP:DHCP_Server.Leases' },
  { prefix: '/ip/dhcp-server', label: 'IP → DHCP Server', hash: '#IP:DHCP_Server' },
  { prefix: '/ip/dhcp-client', label: 'IP → DHCP Client', hash: '#IP:DHCP_Client' },
  { prefix: '/ip/dns/static', label: 'IP → DNS → Static', hash: '#IP:DNS.Static' },
  { prefix: '/ip/dns', label: 'IP → DNS', hash: '#IP:DNS' },
  { prefix: '/ip/pool', label: 'IP → Pool', hash: '#IP:Pool' },
  { prefix: '/ip/service', label: 'IP → Services', hash: '#IP:Services' },
  { prefix: '/ip/arp', label: 'IP → ARP', hash: '#IP:ARP' },
  { prefix: '/interface/wireguard/peers', label: 'WireGuard → Peers', hash: '#WireGuard.Peers' },
  { prefix: '/interface/wireguard', label: 'WireGuard', hash: '#WireGuard' },
  { prefix: '/interface/bridge/vlan', label: 'Bridge → VLANs', hash: '#Bridge.VLANs' },
  { prefix: '/interface/bridge/port', label: 'Bridge → Ports', hash: '#Bridge.Ports' },
  { prefix: '/interface/bridge', label: 'Bridge', hash: '#Bridge.Bridge' },
  { prefix: '/interface/vlan', label: 'Interfaces → VLAN', hash: '#Interfaces.VLAN' },
  { prefix: '/interface/list', label: 'Interfaces → Interface List', hash: '#Interfaces.Interface_List' },
  { prefix: '/interface/wifi', label: 'WiFi', hash: '#WiFi' },
  { prefix: '/interface/wireless', label: 'Wireless', hash: '#Wireless' },
  { prefix: '/interface', label: 'Interfaces', hash: '#Interfaces.Interface' },
  { prefix: '/routing/bgp', label: 'Routing → BGP', hash: '#Routing:BGP' },
  { prefix: '/routing/ospf', label: 'Routing → OSPF', hash: '#Routing:OSPF' },
  { prefix: '/routing/filter', label: 'Routing → Filters', hash: '#Routing:Filters' },
  { prefix: '/queue/simple', label: 'Queues → Simple Queues', hash: '#Queues.Simple_Queues' },
  { prefix: '/queue/tree', label: 'Queues → Queue Tree', hash: '#Queues.Queue_Tree' },
  { prefix: '/ppp/secret', label: 'PPP → Secrets', hash: '#PPP.Secrets' },
  { prefix: '/ppp', label: 'PPP', hash: '#PPP.Interface' },
  { prefix: '/system/identity', label: 'System → Identity', hash: '#System:Identity' },
  { prefix: '/system/users', label: 'System → Users', hash: '#System:Users' },
  { prefix: '/user', label: 'System → Users', hash: '#System:Users' },
  { prefix: '/system/ntp', label: 'System → NTP Client', hash: '#System:NTP_Client' },
  { prefix: '/system/scheduler', label: 'System → Scheduler', hash: '#System:Scheduler' },
  { prefix: '/system/script', label: 'System → Scripts', hash: '#System:Scripts' },
  { prefix: '/system/logging', label: 'System → Logging', hash: '#System:Logging' },
  { prefix: '/system/package', label: 'System → Packages', hash: '#System:Packages' },
  { prefix: '/tool/ping', label: 'Tools → Ping', hash: '#Tools:Ping' },
  { prefix: '/tool/traceroute', label: 'Tools → Traceroute', hash: '#Tools:Traceroute' },
  { prefix: '/log', label: 'Log', hash: '#Log' },
  { prefix: '/file', label: 'Files', hash: '#Files' },
];

const CLI_PATH_RE = /\/(?:ip|ipv6|interface|routing|queue|ppp|system|user|tool|log|file)(?:\/[a-z0-9-]+|\s+[a-z0-9-]+){0,4}/gi;

function normalizeCandidate(raw: string): string {
  return raw
    .trim()
    .toLowerCase()
    .replace(/\s+/g, '/')
    .replace(/\/+(?:add|set|print|remove|enable|disable|get|find|export)$/i, '');
}

/**
 * Extract unique WebFig navigation routes referenced inside a RouterOS code block.
 */
export function extractWebFigRoutes(code: string): WebFigRoute[] {
  const seenHashes = new Set<string>();
  const routes: WebFigRoute[] = [];

  for (const match of code.matchAll(CLI_PATH_RE)) {
    const normalized = normalizeCandidate(match[0]);
    for (const entry of ROUTE_MAP) {
      if (normalized === entry.prefix || normalized.startsWith(`${entry.prefix}/`)) {
        if (!seenHashes.has(entry.hash)) {
          seenHashes.add(entry.hash);
          routes.push({
            label: entry.label,
            hash: entry.hash,
            cliPath: entry.prefix,
          });
        }
        break;
      }
    }
  }

  return routes.slice(0, 3);
}
