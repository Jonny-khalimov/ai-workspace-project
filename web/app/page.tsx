import Link from "next/link";

import { ApiStatus } from "@/components/api-status";
import { Button } from "@/components/ui/button";

export default function Home() {
  return (
    <main className="flex min-h-screen flex-col items-center justify-center gap-4 p-8 text-center">
      <h1 className="text-4xl font-bold">AI Workspace</h1>
      <p className="text-lg">Hello 👋</p>
      <ApiStatus />
      <div className="flex gap-3">
        <Button nativeButton={false} render={<Link href="/login" />}>
          Log in
        </Button>
        <Button variant="outline" nativeButton={false} render={<Link href="/signup" />}>
          Sign up
        </Button>
      </div>
      <Link href="/lease" className="text-sm underline underline-offset-4">
        전세·월세 계약서 위험 분석 / Lease contract checker (no login)
      </Link>
      <Link href="/career" className="text-sm underline underline-offset-4">
        이력서·채용공고 분석 / Career assistant (no login)
      </Link>
    </main>
  );
}
