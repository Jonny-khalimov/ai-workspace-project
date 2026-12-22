import { Suspense } from "react";

import { LoginForm } from "@/components/login-form";
import { PublicHeader } from "@/components/site/public-header";

// The form reads ?deleted=1 (per-request), so it sits inside <Suspense>.
// The shared public header (logo -> home, language, theme) means there is always a way back.
export default function LoginPage() {
  return (
    <>
      <PublicHeader />
      <main id="main" className="flex flex-1 items-center justify-center p-4 sm:p-8">
        <Suspense>
          <LoginForm />
        </Suspense>
      </main>
    </>
  );
}
