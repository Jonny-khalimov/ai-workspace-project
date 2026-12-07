import { Suspense } from "react";

import { AuthForm } from "@/components/auth-form";

// The form reads ?invite= (per-request), so it sits inside <Suspense>.
export default function SignupPage() {
  return (
    <main className="flex flex-1 items-center justify-center p-8">
      <Suspense>
        <AuthForm mode="signup" />
      </Suspense>
    </main>
  );
}
