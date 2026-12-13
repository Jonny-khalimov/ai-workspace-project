import { Suspense } from "react";

import { SignupForm } from "@/components/signup-form";

// The form reads ?type=employee and the public ?org= id (per-request), so it sits inside <Suspense>.
export default function SignupPage() {
  return (
    <main className="flex flex-1 items-center justify-center p-4 sm:p-8">
      <Suspense>
        <SignupForm />
      </Suspense>
    </main>
  );
}
