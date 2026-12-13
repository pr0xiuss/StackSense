function categoryFor(kind) {
  const value = String(kind || '').toLowerCase();
  if (value.includes('application')) return 'application';
  if (value.includes('controller') || value.includes('endpoint')) return 'interface';
  if (value.includes('database') || value.includes('repository') || value.includes('model')) return 'persistence';
  if (value.includes('worker') || value.includes('service')) return 'processing';
  if (value.includes('broker') || value.includes('queue') || value.includes('topic')) return 'messaging';
  return 'generic';
}

export function diagramIconPath(kind) {
  switch (categoryFor(kind)) {
    case 'application': return 'M3 3h18v18H3z M8 8h8v8H8z';
    case 'interface': return 'M4 4h6v6H4z M14 4h6v6h-6z M4 14h6v6H4z M14 14h6v6h-6z';
    case 'persistence': return 'M3 6c0-4 18-4 18 0v12c0 4-18 4-18 0z M3 6c0 4 18 4 18 0 M3 12c0 4 18 4 18 0';
    case 'processing': return 'M12 2 22 12 12 22 2 12z';
    case 'messaging': return 'M3 8h15l-3-3 M21 16H6l3 3';
    default: return 'M12 2 22 12 12 22 2 12z M9 9h6v6H9z';
  }
}
