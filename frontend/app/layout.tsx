import type { Metadata } from "next";
import { Archivo } from "next/font/google";
import Splash from "@/components/layout/Splash";
import GlassLight from "@/components/dashboard/GlassLight";
import { THEME_BOOT } from "@/lib/theme";
import "./globals.css";
import "./theme.css";
import "./cl-theme.css";

const archivo = Archivo({ subsets: ["latin"], axes: ["wdth"], variable: "--font-archivo", display: "swap" });

export const metadata: Metadata = {
  title: "Contractors List",
  description: "AI-vetted construction O.S: measure drywall from plan PDFs and get the board, framing and finishing quantities",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={archivo.variable} data-theme="dark" suppressHydrationWarning>
      <head>
        {/* The saved theme is applied before the first paint. */}
        <script dangerouslySetInnerHTML={{ __html: THEME_BOOT }} />
      </head>
      <body>
        <Splash />
        <GlassLight />
        {children}
      </body>
    </html>
  );
}
