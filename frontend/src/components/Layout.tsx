import { NavLink, Outlet } from "react-router";
import { type Shapes, useRunAgent, useSignOut, useToday } from "../api/client";
import { longDay, time } from "../format";
import { DemoTools } from "./DemoTools";
import { Icon, type IconName } from "./icons";
import { Button } from "./ui";

const SCREENS: { to: string; label: string; icon: IconName }[] = [
  { to: "/", label: "Today", icon: "today" },
  { to: "/cases", label: "Cases", icon: "cases" },
  { to: "/customers", label: "Customers", icon: "customers" },
  { to: "/instructions", label: "Instructions", icon: "instructions" },
  { to: "/settings", label: "Settings", icon: "settings" },
];

export function Layout({ session }: { session: Shapes["SessionView"] }) {
  const waiting = useToday().data?.waiting_for_you.count ?? 0;
  const run = useRunAgent();
  const signOut = useSignOut();
  return (
    <div className="min-h-dvh lg:grid lg:grid-cols-[14rem_1fr]">
      <a
        href="#content"
        className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-50 focus:rounded-lg focus:bg-surface focus:px-4 focus:py-2"
      >
        Skip to content
      </a>

      <header className="flex items-center justify-between gap-4 border-b border-line bg-surface px-4 py-2.5 lg:sticky lg:top-0 lg:h-dvh lg:flex-col lg:items-stretch lg:justify-start lg:gap-6 lg:border-b-0 lg:border-r lg:px-3 lg:py-6">
        <div className="min-w-0 lg:px-3">
          <p className="truncate font-semibold">{session.agency_name}</p>
          <p className="text-sm text-muted">
            {longDay(session.now, session.timezone)}, {time(session.now, session.timezone)}
          </p>
        </div>
        <nav aria-label="Screens" className="hidden lg:block">
          <ul className="space-y-1">
            {SCREENS.map((screen) => (
              <li key={screen.to}>
                <NavLink
                  to={screen.to}
                  end={screen.to === "/"}
                  className={({ isActive }) =>
                    `flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium ${
                      isActive ? "bg-accent-soft text-accent-ink" : "text-muted hover:bg-sunken"
                    }`
                  }
                >
                  <Icon name={screen.icon} />
                  {screen.label}
                  {screen.to === "/" && <Count value={waiting} className="ml-auto" />}
                </NavLink>
              </li>
            ))}
          </ul>
        </nav>
        <div className="flex shrink-0 gap-2 lg:mt-auto lg:flex-col">
          <Button busy={run.isPending} onClick={() => run.mutate(undefined)}>
            {run.isPending ? "Checking…" : "Check now"}
          </Button>
          {session.login_needed && (
            <span className="hidden lg:contents">
              <Button look="quiet" onClick={() => signOut.mutate(undefined)}>
                Sign out
              </Button>
            </span>
          )}
        </div>
      </header>

      <div className="min-w-0 pb-24 lg:pb-12">
        <DemoTools session={session} />
        <main id="content" className="mx-auto max-w-5xl px-4 py-6 sm:px-6 lg:px-10 lg:py-8">
          <Outlet />
        </main>
      </div>

      <nav
        aria-label="Screens"
        className="fixed inset-x-0 bottom-0 z-40 border-t border-line bg-surface pb-[env(safe-area-inset-bottom)] lg:hidden"
      >
        <ul className="grid grid-cols-5">
          {SCREENS.map((screen) => (
            <li key={screen.to}>
              <NavLink
                to={screen.to}
                end={screen.to === "/"}
                className={({ isActive }) =>
                  `relative flex flex-col items-center gap-0.5 py-2 text-[0.7rem] font-medium ${
                    isActive ? "text-accent-ink" : "text-muted"
                  }`
                }
              >
                <Icon name={screen.icon} />
                {screen.label}
                {screen.to === "/" && <Count value={waiting} className="absolute right-3 top-1" />}
              </NavLink>
            </li>
          ))}
        </ul>
      </nav>
    </div>
  );
}

function Count({ value, className }: { value: number; className: string }) {
  if (value === 0) return null;
  return (
    <span
      className={`min-w-5 rounded-full bg-accent px-1.5 text-center text-xs font-semibold leading-5 text-white ${className}`}
    >
      {value}
      <span className="sr-only"> waiting</span>
    </span>
  );
}
