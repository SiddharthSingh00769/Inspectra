import type { Metadata, Viewport } from "next";
import "./globals.css";
import { QueryProvider } from "@/lib/query-provider";
import { Sidebar } from "@/components/layout/Sidebar";
import { Header } from "@/components/layout/Header";
import Script from "next/script";

export const metadata: Metadata = {
  title: "Inspectra | PCB Inspection Dashboard",
  description: "Intelligent PCB optical inspection platform",
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  themeColor: "#151b27",
  colorScheme: "light dark",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body className="antialiased">
        <Script id="theme-init" strategy="beforeInteractive">
          {`try {
            const theme = localStorage.getItem("inspectra-theme");
            document.documentElement.classList.add(theme === "light" ? "light" : "dark");
          } catch (error) {
            console.error("Could not read the saved theme preference.", error);
            document.documentElement.classList.add("dark");
          }`}
        </Script>
        <QueryProvider>
          <Sidebar />

          <div className="min-h-screen md:pl-64">
            <Header />
            <main className="mx-auto w-full max-w-[1400px] p-4 animate-in fade-in slide-in-from-bottom-2 duration-500 sm:p-6 lg:p-8">
              {children}
            </main>
          </div>
        </QueryProvider>
      </body>
    </html>
  );
}
