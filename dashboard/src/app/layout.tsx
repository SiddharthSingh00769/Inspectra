import type { Metadata } from "next";
import "./globals.css";
import { QueryProvider } from "@/lib/query-provider";
import { Sidebar } from "@/components/layout/Sidebar";
import { Header } from "@/components/layout/Header";

export const metadata: Metadata = {
  title: "Inspectra | PCB Inspection Dashboard",
  description: "Intelligent PCB optical inspection platform",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body className="bg-slate-50 text-slate-900 antialiased">
        <QueryProvider>
          <Sidebar />

          <div className="min-h-screen md:pl-64">
            <Header />
            <main className="p-5 md:p-8">{children}</main>
          </div>
        </QueryProvider>
      </body>
    </html>
  );
}