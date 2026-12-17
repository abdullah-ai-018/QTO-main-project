import type { Metadata } from "next";
import Splash from "@/components/layout/Splash";
import { THEME_BOOT } from "@/lib/theme";
import "@fontsource-variable/plus-jakarta-sans";
import "./globals.css";
import "./theme.css";
import "./cl-theme.css";
import "./flat.css";

export const metadata: Metadata = {
  title: "Contractors List | AI Quantity Takeoff",
  description: "AI-vetted construction O.S: measure drywall from plan PDFs and get the board, framing and finishing quantities",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" data-theme="light" suppressHydrationWarning>
      <head>
        {/* The saved theme is applied before the first paint. */}
        <script dangerouslySetInnerHTML={{ __html: THEME_BOOT }} />
      </head>
      <body suppressHydrationWarning>
        <Splash />
        {children}
      </body>
    </html>
  );
}
