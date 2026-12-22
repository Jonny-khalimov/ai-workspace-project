import { Suspense } from "react";

import { SignupForm } from "@/components/signup-form";
import { PublicHeader } from "@/components/site/public-header";

// The form reads ?type=employee and the public ?org= id (per-request), so it sits inside <Suspense>.
// The shared public header (logo -> home, language, theme) means there is always a way back.
export default function SignupPage() {
  return (
    <>
      <PublicHeader />
      <main id="main" className="flex flex-1 items-center justify-center p-4 sm:p-8">
        <Suspense>
          <SignupForm />
        </Suspense>
      </main>
    </>
  );
}
