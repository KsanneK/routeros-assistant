type Entry = { value: string; status: string };
type Resource = 'ipv4' | 'dhcp';

export interface VlanReport {
  total: number;
  missing: Partial<Record<Resource, number>>;
  rows: ({
    name: string;
    id: string | number | null;
    disabled: boolean;
  } & Partial<Record<Resource, Entry[]>>)[];
}

const labels = { ipv4: 'IPv4', dhcp: 'Local DHCP' };

function Entries({ entries }: { entries?: Entry[] }) {
  if (!entries) return <>Unknown</>;
  if (!entries.length) return <strong>None</strong>;
  return entries.map(({ value, status }, i) => (
    <div key={i}>
      {value}
      <small className={/disabled|invalid/.test(status) ? 'flagged' : undefined}>
        {status}
      </small>
    </div>
  ));
}

export function VlanTable({ report }: { report: VlanReport }) {
  const columns = (['ipv4', 'dhcp'] as const).filter((key) => key in report.missing);
  if (!report.total) return <p>No VLAN interfaces returned.</p>;
  return (
    <div className="vlan-report" role="region" aria-label="VLAN interface configuration" tabIndex={0}>
      <table>
        <caption>
          VLAN interfaces · {report.total}
          {columns.map((key) => (
            <small key={key}>{labels[key]} configured on {report.total - report.missing[key]!} of {report.total}</small>
          ))}
        </caption>
        <thead>
          <tr>
            <th scope="col">VLAN</th>
            {columns.map((key) => <th key={key} scope="col">{labels[key]}</th>)}
          </tr>
        </thead>
        <tbody>
          {report.rows.map((row) => (
            <tr key={row.name}>
              <th scope="row">
                {row.name}
                {row.id != null && <small>ID {row.id}</small>}
                {row.disabled && <small className="flagged">disabled</small>}
              </th>
              {columns.map((key) => <td key={key}><Entries entries={row[key]} /></td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
