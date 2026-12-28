import { QueryCache, QueryClient, QueryClientProvider, useQueryClient } from "@tanstack/react-query";
import { Component, type ReactNode, StrictMode, useEffect } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Link, Route, Routes, useLocation } from "react-router-dom";
import { ApiError } from "./api/client";
import { useOverview, useSession } from "./lib/data";
import { useKeys } from "./lib/keys";
import { connect } from "./lib/live";
import { overlay } from "./lib/store";
import { CommandMenu, ShortcutList } from "./screens/CommandMenu";
import { DevComponents } from "./screens/DevComponents";
import { Login } from "./screens/Login";
import { Marketplace } from "./screens/Marketplace";
import { Overview } from "./screens/Overview";
import { Review } from "./screens/Review";
import { RunPage, Runs } from "./screens/Runs";
import { Settings } from "./screens/Settings";
import { Sites } from "./screens/Sites";
import { StartRunDialog } from "./screens/StartRun";
import "./styles.css";
import { NAME } from "./ui/brand";
import { TipProvider } from "./ui/overlays";
import { Shell } from "./ui/shell";
import { Empty, Failure } from "./ui/states";
import { Toasts } from "./ui/toasts";

const client: QueryClient = new QueryClient({
  // the login ran out, or the server was restarted: back to the login page
  queryCache: new QueryCache({
    onError: (error) => {
      if (error instanceof ApiError && error.status === 401) void client.invalidateQueries({ queryKey: ["session"] });
    },
  }),
  defaultOptions: {
    queries: {
      // a clear refusal will not change by asking again
      retry: (times, error) => times < 2 && !(error instanceof ApiError && error.status >= 400 && error.status < 500),
      refetchOnWindowFocus: false,
    },
  },
});

const TITLES: Record<string, string> = { "": "Overview", sites: "Sites", marketplace: "Marketplace", review: "Review", runs: "Runs", settings: "Settings" };

function Screens() {
  const queries = useQueryClient();
  useEffect(() => connect(queries), [queries]);
  useKeys({ "?": () => overlay.set("shortcuts") });
  const { pathname } = useLocation();
  const { data } = useOverview();
  const run = data?.active ? data.run : null;
  useEffect(() => {
    const name = TITLES[pathname.split("/")[1] ?? ""] ?? NAME;
    const progress = run?.total ? `${run.finished}/${run.total} · ` : "";
    document.title = `${progress}${name} · ${NAME}`;
  }, [pathname, run?.finished, run?.total]);
  return (
    <Shell>
      <Routes>
        <Route path="/" element={<Overview />} />
        <Route path="/sites" element={<Sites />} />
        <Route path="/marketplace" element={<Marketplace />} />
        <Route path="/review" element={<Review />} />
        <Route path="/runs" element={<Runs />} />
        <Route path="/runs/:runId" element={<RunPage />} />
        <Route path="/settings" element={<Settings />} />
        {import.meta.env.DEV && <Route path="/dev/components" element={<DevComponents />} />}
        <Route path="*" element={<Empty title="There is no such page" action={<Link to="/" className="text-accent-text hover:underline">Go to Overview</Link>} />} />
      </Routes>
      <StartRunDialog />
      <CommandMenu />
      <ShortcutList />
    </Shell>
  );
}

function Gate() {
  const session = useSession();
  if (session.error && !session.data) return <Failure what="The dashboard" error={session.error} onRetry={() => void session.refetch()} />;
  if (!session.data) return null;
  if (session.data.login_required && !session.data.logged_in) return <Login onDone={() => void session.refetch()} />;
  return <Screens />;
}

/** A mistake in one screen shows a message instead of an empty window. */
class Guard extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null };
  static getDerivedStateFromError = (error: Error) => ({ error });
  render() {
    return this.state.error
      ? <Failure what="This page" error={this.state.error} onRetry={() => location.reload()} />
      : this.props.children;
  }
}

createRoot(document.getElementById("root") as HTMLElement).render(
  <StrictMode>
    <Guard>
      <QueryClientProvider client={client}>
        <TipProvider>
          <BrowserRouter><Gate /></BrowserRouter>
          <Toasts />
        </TipProvider>
      </QueryClientProvider>
    </Guard>
  </StrictMode>,
);
