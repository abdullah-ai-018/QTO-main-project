import type { Metadata } from "next";
import { Archivo } from "next/font/google";
import Splash from "@/components/layout/Splash";
import { THEME_BOOT } from "@/lib/theme";
import "./globals.css";
import "./theme.css";

const archivo = Archivo({ subsets: ["latin"], axes: ["wdth"], variable: "--font-archivo", display: "swap" });

export const metadata: Metadata = {
  title: "Protake",
  description: "Measure drywall from plan PDFs and get board, framing and finishing quantities",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={archivo.variable} data-theme="light" suppressHydrationWarning>
      <head>
        {/* The saved theme is applied before the first paint. */}
        <script dangerouslySetInnerHTML={{ __html: THEME_BOOT }} />
      </head>
      <body>
        <Splash />
        {children}
      </body>
    </html>
  );
}
