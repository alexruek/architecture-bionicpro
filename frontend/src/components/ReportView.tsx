import React from 'react';
import { Report } from '../api';

const formatShare = (share: number | null) => (share === null ? '-' : `${(share * 100).toFixed(1)}%`);

const formatMovements = (counts: Record<string, number>) =>
  Object.entries(counts)
    .map(([name, count]) => `${name}: ${count}`)
    .join(', ');

const saveAsJson = (report: Report) => {
  const blob = new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = `report-${report.username}-${report.period.from}-${report.period.to}.json`;
  link.click();
  URL.revokeObjectURL(url);
};

const ReportView: React.FC<{ report: Report }> = ({ report }) => (
  <div className="mt-6 text-sm">
    <div className="flex items-center justify-between gap-4 mb-2">
      <h2 className="text-lg font-semibold">
        Report {report.period.from} - {report.period.to}
      </h2>
      <button onClick={() => saveAsJson(report)} className="px-3 py-1 bg-gray-200 rounded hover:bg-gray-300">
        Save as JSON
      </button>
    </div>
    <p className="text-gray-600">
      {report.customer_name ?? report.username}. Data processed up to {report.processed_period.to}.
    </p>
    {!report.complete && (
      <div className="mt-2 p-2 bg-yellow-100 text-yellow-800 rounded">
        Requested period {report.requested_period.from} - {report.requested_period.to} is not fully processed yet.
        The report covers only processed days.
      </div>
    )}
    {report.prostheses.length === 0 && <p className="mt-4">No prosthesis data for this period.</p>}
    {report.prostheses.map((p) => (
      <div key={p.serial_number} className="mt-4">
        <h3 className="font-semibold">
          {p.model}, serial {p.serial_number}
        </h3>
        <p className="text-gray-600">
          Events: {p.summary.events_count}, average response: {p.summary.avg_response_ms ?? '-'} ms, responses over{' '}
          {report.slow_response_threshold_ms} ms: {formatShare(p.summary.slow_events_share)}, errors:{' '}
          {p.summary.errors_count}, minimum battery: {p.summary.min_battery_level}%
        </p>
        <p className="text-gray-600">Movements: {formatMovements(p.summary.movement_counts)}</p>
        <table className="mt-2 w-full border-collapse">
          <thead>
            <tr className="bg-gray-100 text-left">
              <th className="p-1">Date</th>
              <th className="p-1">Events</th>
              <th className="p-1">Avg, ms</th>
              <th className="p-1">P95, ms</th>
              <th className="p-1">Slow</th>
              <th className="p-1">Errors</th>
              <th className="p-1">Battery min</th>
            </tr>
          </thead>
          <tbody>
            {p.days.map((d) => (
              <tr key={d.date} className="border-t">
                <td className="p-1">{d.date}</td>
                <td className="p-1">{d.events_count}</td>
                <td className="p-1">{d.avg_response_ms}</td>
                <td className="p-1">{d.p95_response_ms}</td>
                <td className="p-1">{d.slow_events_count}</td>
                <td className="p-1">{d.errors_count}</td>
                <td className="p-1">{d.min_battery_level}%</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    ))}
  </div>
);

export default ReportView;
