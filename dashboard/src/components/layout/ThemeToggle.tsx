"use client";

import { useEffect } from "react";
import { Moon, Sun } from "lucide-react";

import { Button } from "@/components/ui/button";

const STORAGE_KEY = "inspectra-theme";

export function ThemeToggle() {
  useEffect(() => {
    const storedTheme = window.localStorage.getItem(STORAGE_KEY);
    const theme = storedTheme === "light" ? "light" : "dark";
    const root = document.documentElement;

    root.classList.remove("light", "dark");
    root.classList.add(theme);
  }, []);

  function toggleTheme() {
    const root = document.documentElement;
    const nextTheme = root.classList.contains("light") ? "dark" : "light";

    root.classList.remove("light", "dark");
    root.classList.add(nextTheme);
    window.localStorage.setItem(STORAGE_KEY, nextTheme);
  }

  return (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      onClick={toggleTheme}
      aria-label="Toggle light and dark theme"
      title="Toggle light and dark theme"
      className="gap-1.5 px-2 text-muted-foreground"
    >
      <Sun aria-hidden="true" />
      <Moon className="hidden sm:block" aria-hidden="true" />
      <span className="hidden sm:inline">Light / Dark</span>
    </Button>
  );
}
