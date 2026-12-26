/** One icon set: 16px grid, 1.5px stroke, currentColor. Decorative, so always hidden from assistive tech. */
const PATHS = {
  overview: "M2.5 13.5V9M6.2 13.5V5.5M9.8 13.5V8M13.5 13.5V2.5",
  live: "M1.5 8.5h3l2-5.5 3 10 2-4.5h3",
  alerts: "M8 2.5 14.2 13H1.8zM8 6.5v3M8 11.2v.1",
  networks: "M1.8 4h12.4v8.5H1.8zM1.8 7h12.4M4.3 10h2.4",
  merchants: "M2.5 6.5V13.5h11V6.5M1.8 6.5 3.3 2.5h9.4l1.5 4zM6.3 13.5V9.5h3.4v4",
  fraud: "M8 1.8 13.5 4v4c0 3.2-2.3 5.3-5.5 6.3C4.8 13.3 2.5 11.2 2.5 8V4zM5.7 8l1.7 1.7 3-3.3",
  settlement: "M2 5.5h11M10.3 2.8 13 5.5l-2.7 2.7M14 10.5H3M5.7 7.8 3 10.5l2.7 2.7",
  studio: "M6.2 2h3.6v3H6.2zM1.5 11h3.6v3H1.5zM10.9 11h3.6v3h-3.6zM8 5v3M3.3 11V8h9.4v3",
  monitoring: "M1.5 8S4 3.7 8 3.7 14.5 8 14.5 8 12 12.3 8 12.3 1.5 8 1.5 8zM8 6.2a1.8 1.8 0 1 0 0 3.6 1.8 1.8 0 0 0 0-3.6",
  chat: "M2 3h12v8H7.2L4 13.8V11H2zM5 6h6M5 8.2h3.5",
  governance: "M3 2h7l3 3v9H3zM5.6 9l1.5 1.5L10.3 7",
  context: "M8 1.8a6.2 6.2 0 1 0 0 12.4A6.2 6.2 0 0 0 8 1.8M1.8 8h12.4M8 1.8c3.4 3.6 3.4 8.8 0 12.4M8 1.8c-3.4 3.6-3.4 8.8 0 12.4",
  sun: "M8 5.2a2.8 2.8 0 1 0 0 5.6 2.8 2.8 0 0 0 0-5.6M8 1.5v1.2M8 13.3v1.2M1.5 8h1.2M13.3 8h1.2M3.4 3.4l.8.8M11.8 11.8l.8.8M12.6 3.4l-.8.8M4.2 11.8l-.8.8",
  system: "M2 3h12v8H2zM5.5 13.5h5",
  moon: "M13.3 9.7A5.7 5.7 0 0 1 6.3 2.7a5.7 5.7 0 1 0 7 7",
  menu: "M2 4.5h12M2 8h12M2 11.5h12",
  close: "M4 4l8 8M12 4l-8 8",
  chevron: "M4 6l4 4 4-4",
  restart: "M3 3v10M13 3.5v9L5.5 8z",
  up: "M8 13V3M4 7l4-4 4 4",
  check: "M3 8.5l3.2 3.2L13 4.8",
  arrow: "M3 8h10M9 4l4 4-4 4",
  // the four agent patterns, drawn as what they do
  orchestrator: "M8 1.8a1.4 1.4 0 1 0 0 2.8 1.4 1.4 0 0 0 0-2.8M8 4.6v2.2M2.9 9.2V6.8h10.2v2.4M8 6.8v2.4M2.9 9.2a1.4 1.4 0 1 0 0 2.8 1.4 1.4 0 0 0 0-2.8M8 9.2A1.4 1.4 0 1 0 8 12a1.4 1.4 0 0 0 0-2.8M13.1 9.2a1.4 1.4 0 1 0 0 2.8 1.4 1.4 0 0 0 0-2.8",
  single: "M8 5.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5M1.5 8h4M10.5 8h4",
  investigator: "M3 1.5a1.4 1.4 0 1 0 0 2.8 1.4 1.4 0 0 0 0-2.8M3 4.3v3.2h3.6M8 6.1a1.4 1.4 0 1 0 0 2.8 1.4 1.4 0 0 0 0-2.8M8 8.9v3.2h3.6M13 10.7a1.4 1.4 0 1 0 0 2.8 1.4 1.4 0 0 0 0-2.8",
  monitor: "M13.5 8A5.5 5.5 0 1 1 11.7 4M12 1.5V4.3H9.2M8 5v3l2 1.3",
} as const;
export type IconName = keyof typeof PATHS;

export function Icon({ name, size = 16 }: { name: IconName; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={size > 20 ? 1.1 : 1.5} strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <path d={PATHS[name]} />
    </svg>
  );
}

/** Product mark: one request fanning out to three agents. */
export function Mark({ size = 26 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden>
      <rect width="32" height="32" rx="7" fill="#0d1738" />
      <path d="M8 16h5m0 0c4 0 3-7 8-7m-8 7h8m-8 0c4 0 3 7 8 7" fill="none" stroke="#a79bff" strokeWidth="2.2" strokeLinecap="round" />
      <circle cx="7.5" cy="16" r="2.6" fill="#fff" /><circle cx="23" cy="9" r="2.4" fill="#fff" /><circle cx="23" cy="16" r="2.4" fill="#4fd08a" /><circle cx="23" cy="23" r="2.4" fill="#fff" />
    </svg>
  );
}
