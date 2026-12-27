import { createContext, type ReactNode, useCallback, useContext, useRef, useState } from "react";

type Kind = "good" | "bad";
/** Null takes the message away. */
type Say = (message: string | null, kind?: Kind) => void;

const ToastContext = createContext<Say>(() => {});

export const useToast = () => useContext(ToastContext);

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toast, setToast] = useState<{ message: string; kind: Kind } | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);

  const say = useCallback<Say>((message, kind = "good") => {
    clearTimeout(timer.current);
    setToast(message ? { message, kind } : null);
    timer.current = setTimeout(() => setToast(null), kind === "bad" ? 9000 : 5000);
  }, []);

  return (
    <ToastContext value={say}>
      {children}
      <div
        aria-live="polite"
        className="pointer-events-none fixed inset-x-4 bottom-20 z-50 flex justify-center lg:bottom-8"
      >
        {toast && (
          <div
            className={`pointer-events-auto flex max-w-lg items-center gap-1 rounded-xl py-1 pl-4 pr-1 text-sm shadow-lg ${
              toast.kind === "bad" ? "bg-bad text-page" : "bg-ink text-page"
            }`}
          >
            <p className="py-2">{toast.message}</p>
            <button
              type="button"
              aria-label="Close this message"
              onClick={() => say(null)}
              className="size-10 shrink-0 rounded-lg text-lg leading-none"
            >
              ×
            </button>
          </div>
        )}
      </div>
    </ToastContext>
  );
}
