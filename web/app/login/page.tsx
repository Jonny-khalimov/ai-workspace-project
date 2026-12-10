import { Suspense } from "react";

import { LoginForm } from "@/components/login-form";

// The form reads ?deleted=1 (per-request), so it sits inside <Suspense>.
export default function LoginPage() {
  return (
    <main className="flex flex-1 items-center justify-center p-4 sm:p-8">
      <Suspense>
        <LoginForm />
      </Suspense>
    </main>
  );
}
