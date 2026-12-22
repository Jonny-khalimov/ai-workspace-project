import { Hero } from "@/components/landing/hero";
import { HowItWorks } from "@/components/landing/how-it-works";
import { Products } from "@/components/landing/products";
import { Trust } from "@/components/landing/trust";
import { PublicHeader } from "@/components/site/public-header";
import { SiteFooter } from "@/components/site/site-footer";
import { I18nProvider } from "@/lib/i18n";
import { landing } from "@/lib/i18n/messages/ko/landing";

/**
 * The landing page. A Server Component: all layout is static HTML (prerendered at build time).
 * The client parts are small islands: the header's buttons and the <T> texts for English mode.
 */
export default function Home() {
  return (
    <I18nProvider messages={{ landing }}>
      <PublicHeader tone="hero" />
      <main id="main" className="flex-1">
        <Hero />
        <Products />
        <HowItWorks />
        <Trust />
      </main>
      <SiteFooter />
    </I18nProvider>
  );
}
