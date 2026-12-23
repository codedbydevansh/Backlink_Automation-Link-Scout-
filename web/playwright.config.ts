import { defineConfig } from "@playwright/test";

// demo:  needs `prospector seed-demo`, then `prospector dashboard --demo` (port 8700)
// login: the demo again on port 8702, with DASHBOARD_PASSWORD=only-for-tests
// stack: started by tests/e2e/test_docker_stack.py, with fake sites and real workers
export default defineConfig({
  testDir: "e2e",
  workers: 3,
  fullyParallel: true,
  timeout: 30_000,
  reporter: [["list"]],
  use: { viewport: { width: 1440, height: 900 }, trace: "retain-on-failure" },
  projects: [
    { name: "demo", testIgnore: ["stack.spec.ts", "login.spec.ts"], use: { baseURL: process.env.WAYPOST_URL ?? "http://127.0.0.1:8700" } },
    { name: "login", testMatch: "login.spec.ts", use: { baseURL: process.env.WAYPOST_LOGIN_URL ?? "http://127.0.0.1:8702" } },
    { name: "stack", testMatch: "stack.spec.ts", timeout: 150_000, use: { baseURL: process.env.WAYPOST_STACK_URL ?? "http://127.0.0.1:8799" } },
  ],
});
