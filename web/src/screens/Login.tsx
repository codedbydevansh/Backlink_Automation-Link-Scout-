import { useMutation } from "@tanstack/react-query";
import { ContactRound, Eye, EyeOff, Info, Link2, Loader, Moon, Search, Sun } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { http, ok } from "../api/client";
import { setTheme, theme } from "../lib/theme";
import { IconButton, Input } from "../ui/basics";
import { Logo, NAME, Orbit } from "../ui/brand";

const POINTS = [
  [Search, "Searches for guest post pages in your niches"],
  [Link2, "Checks which links are really dofollow"],
  [ContactRound, "Collects guidelines and contacts for each site"],
] as const;

const systemIsLight = () => matchMedia("(prefers-color-scheme: light)").matches;

function ThemeButton() {
  const chosen = theme.use();
  const light = chosen === "system" ? systemIsLight() : chosen === "light";
  return (
    <IconButton label={light ? "Switch to dark" : "Switch to light"} className="absolute top-5 right-5 size-9" onClick={() => setTheme(light ? "dark" : "light")}>
      {light ? <Moon size={18} /> : <Sun size={18} />}
    </IconButton>
  );
}

/** The one page in the company's own look; behind it is the plain working tool. */
export function Login({ onDone }: { onDone: () => void }) {
  const [password, setPassword] = useState("");
  const [shown, setShown] = useState(false);
  const field = useRef<HTMLInputElement>(null);
  const login = useMutation({
    mutationFn: () => ok(http.POST("/api/login", { body: { password } })),
    onSuccess: onDone,
    onError: () => field.current?.select(),
  });
  useEffect(() => {
    document.title = `Sign in · ${NAME}`;
  }, []);
  return (
    <div className="grid h-full overflow-y-auto bg-panel font-brand max-md:grid-rows-[auto_1fr] md:grid-cols-[minmax(0,9fr)_minmax(380px,11fr)]">
      <aside aria-label={NAME} className="brand-night relative isolate flex flex-col justify-between gap-10 overflow-hidden p-6 text-white md:p-12">
        <Orbit className="absolute right-[-13%] bottom-[-15%] -z-10 w-[min(64%,50vh)] max-md:hidden" />
        <Logo onDark large />
        <div>
          <p className="max-w-[11ch] text-[clamp(34px,4.6vw,68px)] leading-[1.03] font-bold tracking-[-0.045em] text-balance max-md:max-w-none">
            Find the sites worth a backlink
          </p>
          <ul className="mt-9 flex flex-col gap-4 max-md:hidden">
            {POINTS.map(([Icon, text]) => (
              <li key={text} className="flex items-center gap-3.5 text-[16px] leading-6 font-medium text-brand-mist">
                <Icon size={18} aria-hidden className="shrink-0 text-brand-sub-dark" />
                {text}
              </li>
            ))}
          </ul>
        </div>
        <p className="text-[14px] leading-5 font-medium text-brand-mist max-md:hidden">Synapse Solutions</p>
      </aside>

      <main className="relative flex justify-center px-6 py-12 md:items-center">
        <ThemeButton />
        <form
          className="flex w-full max-w-[380px] flex-col"
          onSubmit={(e) => {
            e.preventDefault();
            if (password && !login.isPending) login.mutate();
          }}
        >
          <h1 className="text-[38px] leading-11 font-bold tracking-[-0.035em]">Sign in</h1>
          <p className="mt-1.5 text-[16px] leading-6 font-medium text-text-3">Enter the team password to open the tool.</p>

          <label htmlFor="password" className="mt-8 mb-2 text-[15px] font-semibold text-text">Password</label>
          <div className="relative">
            <Input
              ref={field} id="password" type={shown ? "text" : "password"} autoComplete="current-password" autoFocus required
              aria-invalid={login.isError || undefined} aria-describedby={login.isError ? "wrong" : undefined}
              value={password} onChange={(e) => setPassword(e.target.value)} className="h-12 w-full rounded-panel px-3.5 pr-12 text-[15px]"
            />
            <IconButton label={shown ? "Hide password" : "Show password"} tip={false} className="absolute top-2 right-2 size-8" onClick={() => setShown(!shown)}>
              {shown ? <EyeOff size={17} /> : <Eye size={17} />}
            </IconButton>
          </div>
          {login.error && <p id="wrong" role="alert" className="mt-2 text-[14px] font-medium text-bad">{login.error.message}</p>}

          <button
            type="submit" aria-busy={login.isPending || undefined} aria-disabled={!password || undefined} disabled={login.isPending}
            className="press brand-button mt-6 flex h-12 items-center justify-center gap-2 rounded-panel text-[16px] font-semibold text-white"
          >
            {login.isPending && <Loader size={16} aria-hidden className="animate-spin" />}
            {login.isPending ? "Signing in…" : "Sign in"}
          </button>

          <p className="mt-6 flex gap-2.5 text-[14px] leading-5 font-medium text-text-3">
            <Info size={16} aria-hidden className="mt-0.5 shrink-0" />
            Forgot the password? You can set a new one on the computer that runs this tool.
          </p>
        </form>
      </main>
    </div>
  );
}
