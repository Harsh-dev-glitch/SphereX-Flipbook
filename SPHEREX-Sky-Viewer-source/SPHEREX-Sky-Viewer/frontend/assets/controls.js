export function coordinateDegrees(ra, dec) {
  function parse(value, isRa) {
    const text = String(value).trim();
    if (!text) throw new Error('Enter both RA and Dec.');
    if (/^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$/.test(text)) return Number(text);
    const sexagesimal = text.match(/^([+-]?)(\d+(?:\.\d+)?)[hHdD:\s]+(\d+(?:\.\d+)?)(?:[mM:\s]+(\d+(?:\.\d+)?)[sS]?)?$/);
    if (!sexagesimal) throw new Error('Use decimal degrees or explicit sexagesimal coordinates.');
    const [, sign, first, second, third = '0'] = sexagesimal;
    if (Number(second) >= 60 || Number(third) >= 60) throw new Error('Coordinate minutes and seconds must be below 60.');
    const hours = isRa && !/[dD]/.test(text);
    return (sign === '-' ? -1 : 1) * (Number(first) + Number(second) / 60 + Number(third) / 3600) * (hours ? 15 : 1);
  }
  const raDeg = parse(ra, true), decDeg = parse(dec, false);
  if (!Number.isFinite(raDeg) || raDeg < 0 || raDeg >= 360) throw new Error('RA must be at least 0 and less than 360 degrees.');
  if (!Number.isFinite(decDeg) || decDeg < -90 || decDeg > 90) throw new Error('Dec must be between −90 and +90 degrees.');
  return { ra: raDeg, dec: decDeg };
}

export function dateLabel(value, includeTime = true) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toISOString().replace('T', ' ').slice(0, includeTime ? 19 : 10) + (includeTime ? ' UTC' : '');
}

export function nextFrameIndex(index, count, direction, loop) {
  if (count <= 0) return null;
  const next = index + direction;
  if (next >= 0 && next < count) return next;
  if (!loop) return null;
  return (next + count) % count;
}

export function coordinateLink(origin, query, embed = false) {
  const url = new URL('/explore', origin);
  for (const name of ['ra', 'dec', 'fov_arcmin', 'detector', 'channel', 'release', 'mode']) {
    if (query[name] != null) url.searchParams.set(name, String(query[name]));
  }
  if (embed) url.searchParams.set('embed', '1');
  return url.href;
}
