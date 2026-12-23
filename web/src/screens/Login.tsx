import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { http, ok } from "../api/client";
import { Button, Field, Input } from "../ui/basics";

export function Login({ onDone }: { onDone: () => void }) {
  const [password, setPassword] = useState("");
  const login = useMutation({ mutationFn: () => ok(http.POST("/api/login", { body: { password } })), onSuccess: onDone });
  return (
    <main className="flex h-full items-center justify-center p-6">
      <form className="flex w-72 flex-col gap-4" onSubmit={(e) => { e.preventDefault(); login.mutate(); }}>
        <h1 className="text-title font-semibold">Waypost</h1>
        <Field label="Password" htmlFor="password" error={login.error?.message}>
          <Input id="password" type="password" autoComplete="current-password" autoFocus value={password} onChange={(e) => setPassword(e.target.value)} />
        </Field>
        <Button kind="primary" type="submit" className="h-8" busy={login.isPending} disabled={!password}>Log in</Button>
      </form>
    </main>
  );
}
