import type { Metadata, Viewport } from "next";
import { Geist_Mono } from "next/font/google";
import { Suspense } from "react";

import { DeferredToaster } from "@/components/deferred-toaster";
import { FontLoader } from "@/components/fonts/font-loader";
import { I18nProvider } from "@/lib/i18n";
import { core } from "@/lib/i18n/messages/ko/core";
import { HEAD_SCRIPT } from "@/lib/head-script";

import "./globals.css";

// Pretendard (body text, Korean + Latin) is self-hosted from globals.css (see lib/fonts.ts). Geist Mono only for code.
const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
  preload: false, // code is rare and never above the fold
});

export const metadata: Metadata = {
  title: "AI Workspace",
  description: "문서·회의 어시스턴트와 로그인 없이 쓰는 이력서·전세 계약서 분석. Document and meeting assistant, resume and lease checker.",
};

export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#f7f8fa" },
    { media: "(prefers-color-scheme: dark)", color: "#0d1015" },
  ],
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html
      lang="ko"
      className={`${geistMono.variable} h-full antialiased`}
      // Browser extensions add attributes to <html> before React loads (e.g. data-qb-installed),
      // I18nProvider sets `lang` to the saved language and THEME_SCRIPT adds the `dark` class.
      // This ignores attribute differences on this one tag only; mismatches inside the page still show.
      suppressHydrationWarning
    >
      <head>
        {/* Runs before the first paint: no white flash in dark mode, Pretendard at once on repeat visits.
            Both are fixed strings written by us (no user data), so this inline script is safe. */}
        <script dangerouslySetInnerHTML={{ __html: HEAD_SCRIPT }} />
      </head>
      <body className="flex min-h-full flex-col">
        {/* Only the shared Korean text; route layouts add their own parts. */}
        <I18nProvider messages={{ core }}>
          {children}
          <DeferredToaster />
          {/* It reads the URL (usePathname), which dynamic routes only know per request. */}
          <Suspense fallback={null}>
            <FontLoader />
          </Suspense>
        </I18nProvider>
      </body>
    </html>
  );
}
