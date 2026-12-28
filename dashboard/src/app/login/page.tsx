"use client";

import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { Eye, EyeOff, LockKeyhole } from "lucide-react";
import { Brand } from "@/components/layout/Sidebar";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { DEFAULT_ROLE, login, ROLES, roleView, type Role } from "@/lib/roles";

export default function LoginPage() {
  const [role, setRole] = useState<Role>(DEFAULT_ROLE);
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState("");
  const router = useRouter();

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!login(role, password)) {
      setError("Incorrect password or session storage is unavailable. Please try again.");
      return;
    }
    setPassword("");
    router.replace(roleView(role).home);
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-background px-4 py-10">
      <div className="w-full max-w-md space-y-6">
        <div className="flex justify-center"><Brand large /></div>
        <Card className="border-foreground/10 shadow-xl shadow-black/20">
          <CardHeader className="space-y-2">
            <div className="flex size-10 items-center justify-center rounded-xl bg-primary/12 text-primary"><LockKeyhole className="size-5" /></div>
            <CardTitle className="text-xl">Sign in to Inspectra</CardTitle>
            <p className="text-sm text-muted-foreground">Select your role and enter its demo password.</p>
          </CardHeader>
          <CardContent>
            <form onSubmit={submit} className="space-y-5">
              <div className="space-y-2">
                <label htmlFor="login-role" className="text-sm font-medium">Role</label>
                <select id="login-role" value={role} onChange={(event) => { setRole(event.target.value as Role); setError(""); }} className="h-11 w-full rounded-lg border border-input bg-background px-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring">
                  {ROLES.map((item) => <option value={item.id} key={item.id}>{item.label}</option>)}
                </select>
              </div>
              <div className="space-y-2">
                <label htmlFor="login-password" className="text-sm font-medium">Password</label>
                <div className="relative">
                  <input id="login-password" type={showPassword ? "text" : "password"} value={password} onChange={(event) => { setPassword(event.target.value); setError(""); }} autoComplete="current-password" required className="h-11 w-full rounded-lg border border-input bg-background px-3 pr-12 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring" />
                  <button type="button" onClick={() => setShowPassword((shown) => !shown)} aria-label={showPassword ? "Hide password" : "Show password"} className="absolute inset-y-0 right-0 flex items-center px-3 text-muted-foreground hover:text-foreground">
                    {showPassword ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
                  </button>
                </div>
              </div>
              {error && <p role="alert" className="text-sm text-decision-fail">{error}</p>}
              <Button type="submit" className="w-full">Log in</Button>
            </form>
          </CardContent>
        </Card>
      </div>
    </main>
  );
}
