const PATHS = {
  // Screens
  today:
    "M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6 7 7M17 17l1.4 1.4M5.6 18.4 7 17M17 7l1.4-1.4M12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8Z",
  cases: "M4 8h16v11H4zM9 8V5h6v3M4 13h16",
  customers:
    "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7ZM3 19c.6-2.8 3-4.5 6-4.5s5.4 1.7 6 4.5M16 4.5a3.5 3.5 0 0 1 0 6.5M18 14.7c1.6.7 2.7 2.2 3 4.3",
  instructions: "M4 5h16v11H9l-5 4V5ZM8 9h8M8 12h5",
  settings: "M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4",
  // Who did it
  agent: "M12 3v3M6 8h12v10H6zM9.5 12v1.5M14.5 12v1.5M3 12v3M21 12v3",
  owner: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8ZM5 20c.8-3.3 3.6-5 7-5s6.2 1.7 7 5",
  customer: "M4 6h16v12H4zM4 7l8 6 8-6",
  stripe: "M3 7h18v10H3zM3 11h18",
  // Records
  time: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM12 7v5l3 2",
  clause: "M6 3h9l4 4v14H6zM14 3v5h5M9 13h6M9 17h6",
  email: "M4 6h16v12H4zM4 7l8 6 8-6",
  invoice: "M7 3h10a1 1 0 0 1 1 1v17l-3-2-3 2-3-2-3 2V4a1 1 0 0 1 1-1ZM9 8h6M9 12h6",
  // Everything else
  back: "M15 5l-7 7 7 7",
  up: "M4 17l6-6 4 4 6-8M14 7h6v6",
  check: "M5 12.5l4.5 4.5L19 7.5",
  pause: "M9 6v12M15 6v12",
} as const;

export type IconName = keyof typeof PATHS;

export function Icon({ name, className = "size-5" }: { name: IconName; className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.7}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className={`shrink-0 ${className}`}
    >
      <path d={PATHS[name]} />
    </svg>
  );
}
