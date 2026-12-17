import type { Metadata } from "next";
import { Plus_Jakarta_Sans } from "next/font/google";
import Splash from "@/components/layout/Splash";
import GlassLight from "@/components/dashboard/GlassLight";
import { THEME_BOOT } from "@/lib/theme";
import "./globals.css";
import "./theme.css";
import "./cl-theme.css";

const jakarta = Plus_Jakarta_Sans({ subsets: ["latin"], weight: ["400", "500", "600", "700", "800"], variable: "--font-archivo", display: "swap" });

export const metadata: Metadata = {
  title: "Contractors List | AI Quantity Takeoff",
  description: "AI-vetted construction O.S: measure drywall from plan PDFs and get the board, framing and finishing quantities",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={jakarta.variable} data-theme="light" suppressHydrationWarning>
      <head>
        {/* The saved theme is applied before the first paint. */}
        <script dangerouslySetInnerHTML={{ __html: THEME_BOOT }} />
      </head>
      <body suppressHydrationWarning>
        <Splash />
        <GlassLight />
        {children}
      </body>
    </html>
  );
}
