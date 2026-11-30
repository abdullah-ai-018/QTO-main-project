/** Small stroke icons drawn for this app (24px grid, 1.75 stroke). */
const PATHS: Record<string, string> = {
  select: "M5 3l13 8-6 1.5L9.5 19z",
  pan: "M8 11V5.5a1.5 1.5 0 013 0V10m0-1.5V4a1.5 1.5 0 013 0v6m0-3.5a1.5 1.5 0 013 0V13a7 7 0 01-7 7h-.5a6 6 0 01-5-2.7L3.6 14a1.5 1.5 0 012.4-1.8L8 14",
  wall: "M3 17L21 7M3 17h0M21 7h0",
  area: "M4 7l6-3 10 4-2 11-12-2z",
  count: "M12 12m-3 0a3 3 0 106 0 3 3 0 10-6 0M12 3v3M12 18v3M3 12h3M18 12h3",
  cutout: "M4 4h16v16H4zM9 9h6v6H9z",
  calibrate: "M3 17l14-14 4 4L7 21zM7 13l2 2M10 10l2 2M13 7l2 2",
  ai: "M12 3l1.8 4.7L18.5 9.5l-4.7 1.8L12 16l-1.8-4.7L5.5 9.5l4.7-1.8zM18 15l.9 2.1L21 18l-2.1.9L18 21l-.9-2.1L15 18l2.1-.9z",
  walls: "M4 20V4h16v16M4 12h9M13 4v8",
  rooms: "M4 4h16v16H4zM4 12h7v8M11 4v5",
  doors: "M6 20V4h7v16M13 20a7 7 0 00-7-7",
  undo: "M9 14L4 9l5-5M4 9h10a6 6 0 010 12h-3",
  redo: "M15 14l5-5-5-5M20 9H10a6 6 0 000 12h3",
  fit: "M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5",
  ortho: "M5 4v15h15M5 13h6v6",
  double: "M4 6h16M4 12h16M4 18h16M8 4v4M16 10v4M8 16v4",
  plus: "M12 5v14M5 12h14",
  minus: "M5 12h14",
  back: "M15 18l-6-6 6-6",
  next: "M9 18l6-6-6-6",
  upload: "M12 16V4M7 9l5-5 5 5M4 20h16",
  sheets: "M7 3h10l4 4v14H7zM3 7v14h12",
  logout: "M15 17l5-5-5-5M20 12H9M9 4H4v16h5",
  search: "M11 11m-7 0a7 7 0 1014 0 7 7 0 10-14 0M21 21l-5-5",
  trash: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13",
  download: "M12 4v12M7 11l5 5 5-5M4 20h16",
  check: "M5 12l5 5 9-10",
  close: "M6 6l12 12M18 6L6 18",
  panel: "M4 4h16v16H4zM15 4v16",
  strip: "M4 4h16v16H4zM9 4v16",
  alert: "M12 3l10 18H2zM12 10v5M12 18v.5",
  folder: "M3 6h7l2 2h9v11H3z",
  rect: "M4 6h16v12H4z",
  fill: "M5 11l7-7 7 7-7 7zM19 15c1.2 1.6 2 2.8 2 3.8a2 2 0 01-4 0c0-1 .8-2.2 2-3.8",
  measure: "M3 12h18M3 8v8M21 8v8M8 12v-2M12 12v-3M16 12v-2",
  zoom: "M11 11m-6 0a6 6 0 1012 0 6 6 0 10-12 0M21 21l-5-5M9 11h4M11 9v4",
  copy: "M9 9h11v11H9zM5 15V4h11",
  paste: "M9 4h6v3H9zM7 5H5v16h14V5h-2M9 13h6M9 17h4",
  chat: "M4 5h16v11H9l-5 4z",
  excel: "M5 3h10l4 4v14H5zM9 11l6 6M15 11l-6 6",
  pdf: "M5 3h10l4 4v14H5zM8 17v-4h1.5a1.2 1.2 0 010 2.4H8M13 17v-4h1a2 2 0 010 4z",
  help: "M12 12m-9 0a9 9 0 1018 0 9 9 0 10-18 0M9.5 9.5a2.5 2.5 0 114 2c-.8.6-1.5 1-1.5 2M12 17v.5",
  resize: "M4 20V10h10v10zM14 10V4h6v6h-6zM14 14l6-6",
  layers: "M12 3l9 5-9 5-9-5zM3 13l9 5 9-5",
};

export type IconName = keyof typeof PATHS;

export default function Icon({ name, size = 18, className }: { name: IconName; size?: number; className?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}
      strokeLinecap="round" strokeLinejoin="round" aria-hidden className={className}>
      <path d={PATHS[name]} />
    </svg>
  );
}
