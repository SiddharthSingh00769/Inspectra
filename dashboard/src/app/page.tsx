"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

import { getRole, roleView } from "@/lib/roles";

/** The dashboard root opens the selected role's home page. */
export default function Home() {
  const router = useRouter();
  useEffect(() => {
    const role = getRole();
    router.replace(role ? roleView(role).home : "/login");
  }, [router]);
  return null;
}
